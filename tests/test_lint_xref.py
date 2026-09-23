#!/usr/bin/env python3
"""Tests for the cross-reference categories of scripts/debug/lint_project.py.

These five checks answer "does the thing this name refers to exist anywhere in
the project?" — an input action in `project.godot`'s `[input]`, a group some node
joins, a file on disk, an animation inside a SpriteFrames/AnimationLibrary — plus
the Godot 3 shader renames. Godot reports none of them usefully: an undefined
action silently answers `false` forever, `get_nodes_in_group("enemeis")` returns
an empty array, and a shader that does not compile renders as the default
material with no runtime error at all.

Two properties are asserted, in this order of importance:

- **No false positives.** `test_no_findings_on_working_projects` runs the whole
  thing over the bundled templates, the shader templates and the fixture
  project. Every one of those is known-good, so any finding is a bug. The
  categories are deliberately silent whenever resolution needs a guess: an
  action added with `InputMap.add_action()` or probed with
  `InputMap.has_action()`, a group joined in code, a `res://` path the script
  writes itself, an animation on a node whose SpriteFrames is not readable.
- **The message names the fix.** An undefined action lists the actions that do
  exist, the nearest name, and the `project_batch` call that creates it; an
  unknown animation lists the animations that exist.

The shader rules carry a third: `test_shader_rules_were_verified_on_this_engine`
compiles the Godot 3 spelling *and* its replacement on the installed Godot and
requires the first to fail and the second to succeed. A rule that flags code 4.7
accepts is a bug; a replacement that does not compile is a bug.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
LINTER = SKILL_ROOT / "scripts/debug/lint_project.py"
DISPATCHER = SKILL_ROOT / "scripts/core/dispatcher.gd"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
TEMPLATES_DIR = SKILL_ROOT / "templates/gdscript"
SHADERS_DIR = SKILL_ROOT / "templates/shaders"
TESTS_TEMPLATE_DIR = SKILL_ROOT / "templates/tests"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# The InputMap and groups the templates' own headers tell their caller to create.
TEMPLATE_ACTIONS = ["interact", "jump", "look_down", "look_left", "look_right", "look_up",
                    "move_back", "move_down", "move_forward", "move_left", "move_right",
                    "move_up", "shoot", "sprint"]
TEMPLATE_GROUPS = ["player"]


# --- the synthetic bad project ---------------------------------------------
# One instance of every cross-reference failure, next to the shapes that must
# stay silent. Line numbers are looked up by `line_of`, never hard-coded.

PROJECT_GODOT = """config_version=5

[application]

config/name="xref"
config/features=PackedStringArray("4.7")

[input]

jump={
"deadzone": 0.5,
"events": []
}

[global_group]

boss="every boss body"
"""

INPUT_USE = '''extends Node

func _physics_process(_delta: float) -> void:
\tif Input.is_action_just_pressed("jmup"):
\t\tprint("typo of an action that does exist")
\tif Input.is_action_pressed("jump"):
\t\tprint("defined in project.godot")
\tif Input.is_action_pressed("ui_accept"):
\t\tprint("engine built-in")
\tvar move := Input.get_vector("move_left", "move_right", "move_up", "move_down")
\tprint(move)

func _unhandled_input(event: InputEvent) -> void:
\tif event.is_action_pressed(&"fire"):
\t\tprint("a StringName literal counts")
\tif event.is_action_pressed(action_name):
\t\tprint("a variable is never guessed at")

var action_name: StringName = &"whatever"
'''

INPUT_RUNTIME = '''extends Node

func _ready() -> void:
\tInputMap.add_action("dash")
\tif InputMap.has_action("optional_look"):
\t\tprint(Input.get_action_strength("optional_look"))

func _process(_delta: float) -> void:
\tif Input.is_action_pressed("dash"):
\t\tprint("added at runtime, so never reported")
'''

GROUPS = '''extends Node

func _ready() -> void:
\tprint(get_tree().get_nodes_in_group("enemeis"))
\tprint(get_tree().get_nodes_in_group("enemies"))
\tprint(get_tree().get_first_node_in_group("boss"))
\tget_tree().call_group("pickups", "collect")
\tget_tree().call_group_flags(1, "spawned_at_runtime", "ping")

func _later() -> void:
\tadd_to_group("spawned_at_runtime")
'''

PATHS = '''extends Node

const REAL := "res://art/hero.png"
const GONE := "res://art/villain.png"
const WRONG_CASE := "res://art/Hero.png"
const PROBED := "res://saves/maybe.cfg"

func _ready() -> void:
\tvar template := "res://art/%s.png" % "hero"
\tvar joined := "res://art/" + "hero.png"
\tvar handle := FileAccess.open("res://saves/state.json", FileAccess.WRITE)
\tvar reread := FileAccess.open("res://saves/state.json", FileAccess.READ)
\tvar sliced := REAL.begins_with("res://art/")
\tprint(REAL, GONE, WRONG_CASE, template, joined, handle, reread, sliced)

func _probe() -> bool:
\treturn FileAccess.file_exists(PROBED)
'''

EXTENDS_MISSING = '''extends "res://scripts/no_such_base.gd"

func _ready() -> void:
\tprint("a path-extends of a missing file is a parse error")
'''

ANIM = '''extends Node2D

func _ready() -> void:
\t$Sprite.play("wlak")
\t$Sprite.play("walk")
\t%Player.play("nope")
\t$Anim.play("blnik")
\t$Anim.play("blink")
\t$Unknown.play("whatever")
'''

# The house style everywhere in templates/gdscript: bind the node once with
# `@onready`, then call through the member. Only a binding that is certain —
# declared once, one node lookup, never reassigned or shadowed — resolves.
ANIM_BOUND = '''extends Node2D

@onready var sprite: AnimatedSprite2D = $Sprite
@onready var via_get_node: AnimatedSprite2D = get_node("Sprite")
@onready var unique_sprite: AnimatedSprite2D = %Player
@onready var casted := $Sprite as AnimatedSprite2D
@onready var player: AnimationPlayer = $Anim
@onready var reassigned: AnimatedSprite2D = $Sprite
@onready var built: AnimatedSprite2D = get_node("Spr" + "ite")

func _ready() -> void:
\tsprite.play("wlak")
\tsprite.play("walk")
\tsprite.animation = "jgo"
\tvia_get_node.play_backwards("wlak")
\tunique_sprite.play("nope")
\tcasted.play("wlak")
\tplayer.play("blnik")
\tplayer.queue("blnik")
\tplayer.play("blink")
\tsprite.queue("wlak")
\treassigned = $Other
\treassigned.play("wlak")
\tbuilt.play("wlak")
\tvar local_sprite = $Sprite
\tlocal_sprite.play("wlak")
\t_shadowed($Sprite)

func _shadowed(shadowed_sprite) -> void:
\tshadowed_sprite.play("wlak")
'''

# Identical, except a parameter elsewhere in the file shares the member's name.
ANIM_SHADOWED = '''extends Node2D

@onready var sprite: AnimatedSprite2D = $Sprite

func _ready() -> void:
\tsprite.play("wlak")

func _elsewhere(sprite) -> void:
\tsprite.play("wlak")
'''

CONSTS = '''extends Node

const FIRE: StringName = &"fire"
const JUMP := "jump"
const GROUP_MISSING := "enemeis"
const GROUP_OK := "enemies"
const BUILT := "pre" + "fix"
static var LATE_ACTION := "late_action"
var mutable_action := "mutable_action"

func _ready() -> void:
\tprint(Input.is_action_pressed(FIRE))
\tprint(Input.is_action_pressed(JUMP))
\tprint(Input.is_action_pressed(LATE_ACTION))
\tprint(Input.is_action_pressed(mutable_action))
\tprint(Input.is_action_pressed(Elsewhere.REMOTE))
\tprint(Input.is_action_pressed(BUILT))
\tprint(get_tree().get_nodes_in_group(GROUP_MISSING))
\tprint(get_tree().get_nodes_in_group(GROUP_OK))
'''

ELSEWHERE = '''class_name Elsewhere
extends RefCounted

const REMOTE := "remote_action"
'''

SUPPRESSED = '''extends Node

func _ready() -> void:
\tif Input.is_action_pressed("hand_rolled"):  # lint:ignore input_action
\t\tprint("suppressed by the trailing comment")
\t# lint:ignore input_action,group_ref
\tif Input.is_action_pressed("also_hand_rolled") and is_in_group("also_hand_rolled"):
\t\tprint("suppressed by the comment above, both categories")
\t# lint:ignore
\tif Input.is_action_pressed("bare_ignore"):
\t\tprint("a bare lint:ignore covers every category")
\t# lint:ignore not_a_category
\tprint("the comment above matched nothing")
'''

LEGACY_SHADER = """shader_type canvas_item;

uniform vec4 tint : hint_color = vec4(1.0);
uniform sampler2D mask : hint_black;

void vertex() {
\tVERTEX = (WORLD_MATRIX * vec4(VERTEX, 0.0, 1.0)).xy;
}

void fragment() {
\tCOLOR = texture(SCREEN_TEXTURE, SCREEN_UV) * tint * texture(mask, UV);
\t// hint_color in a comment must not be reported
\t/* neither must
\t   CLEARCOAT_GLOSS in a block comment */
}
"""

MODERN_SHADER = """shader_type canvas_item;

uniform vec4 tint : source_color = vec4(1.0);
uniform sampler2D SCREEN_TEXTURE : hint_screen_texture, filter_linear_mipmap;

void fragment() {
\tCOLOR = texture(SCREEN_TEXTURE, SCREEN_UV) * tint;
}
"""

ANIM_SCENE = '''[gd_scene format=3]

[ext_resource type="Script" path="res://scripts/anim.gd" id="1_a"]
[ext_resource type="SpriteFrames" path="res://art/player_frames.tres" id="2_f"]

[sub_resource type="SpriteFrames" id="SpriteFrames_1"]
animations = [{
"frames": [],
"loop": true,
"name": &"idle",
"speed": 5.0
}, {
"frames": [],
"loop": true,
"name": &"walk",
"speed": 5.0
}]

[sub_resource type="Animation" id="Animation_1"]
resource_name = "blink"

[sub_resource type="AnimationLibrary" id="AnimationLibrary_1"]
_data = {
&"blink": SubResource("Animation_1")
}

[node name="Root" type="Node2D"]
script = ExtResource("1_a")

[node name="Sprite" type="AnimatedSprite2D" parent="." groups=["enemies"]]
sprite_frames = SubResource("SpriteFrames_1")
animation = &"jog"

[node name="Player" type="AnimatedSprite2D" parent="."]
unique_name_in_owner = true
sprite_frames = ExtResource("2_f")

[node name="Anim" type="AnimationPlayer" parent="."]
libraries/ = SubResource("AnimationLibrary_1")

[node name="Mystery" type="AnimatedSprite2D" parent="."]
'''

# The same tree, with the @onready-binding script on its root.
ANIM_BOUND_SCENE = ANIM_SCENE.replace(
    'path="res://scripts/anim.gd" id="1_a"', 'path="res://scripts/anim_bound.gd" id="1_a"')
ANIM_SHADOWED_SCENE = ANIM_SCENE.replace(
    'path="res://scripts/anim.gd" id="1_a"', 'path="res://scripts/anim_shadowed.gd" id="1_a"')

PLAYER_FRAMES = '''[gd_resource type="SpriteFrames" format=3]

[resource]
animations = [{
"frames": [],
"loop": true,
"name": &"stand",
"speed": 5.0
}]
'''

EMBEDDED_SHADER_SCENE = '''[gd_scene format=3]

[sub_resource type="Shader" id="Shader_1"]
code = "shader_type canvas_item;\\n\\nuniform vec4 glow : hint_color = vec4(1.0);\\n\\nvoid fragment() {\\n\\tCOLOR = glow;\\n}\\n"

[node name="Level" type="Node2D"]
'''

IGNORED_SCRIPT = '''extends KinematicBody2D

onready var label = $Label

func _ready():
\tyield(get_tree(), "idle_frame")
\tprint(Input.is_action_pressed("ancient_action"), preload("res://gone/forever.tscn"), label)
'''

BAD_PROJECT = {
    "project.godot": PROJECT_GODOT,
    "scripts/input_use.gd": INPUT_USE,
    "scripts/input_runtime.gd": INPUT_RUNTIME,
    "scripts/groups.gd": GROUPS,
    "scripts/paths.gd": PATHS,
    "scripts/extends_missing.gd": EXTENDS_MISSING,
    "scripts/anim.gd": ANIM,
    "scripts/anim_bound.gd": ANIM_BOUND,
    "scripts/anim_shadowed.gd": ANIM_SHADOWED,
    "scripts/consts.gd": CONSTS,
    "scripts/elsewhere.gd": ELSEWHERE,
    "scripts/suppressed.gd": SUPPRESSED,
    "art/hero.png": "not really a png, but it is a file",
    "art/player_frames.tres": PLAYER_FRAMES,
    "shaders/legacy.gdshader": LEGACY_SHADER,
    "shaders/modern.gdshader": MODERN_SHADER,
    "shaders/ancient.shader": "shader_type canvas_item;\n",
    "scenes/anim.tscn": ANIM_SCENE,
    "scenes/anim_bound.tscn": ANIM_BOUND_SCENE,
    "scenes/anim_shadowed.tscn": ANIM_SHADOWED_SCENE,
    "scenes/level.tscn": EMBEDDED_SHADER_SCENE,
    "backup/.gdignore": "",
    "backup/old_player.gd": IGNORED_SCRIPT,
}


def main() -> None:
    test_input_action_reports_only_provably_undefined_names()
    test_group_ref_reports_only_groups_nothing_provides()
    test_res_path_reports_missing_and_mis_cased_files()
    test_godot3_shader_covers_files_embedded_code_and_the_extension()
    test_animation_ref_speaks_only_when_it_can_resolve()
    test_animation_ref_follows_an_onready_binding()
    test_action_and_group_names_resolve_through_a_same_file_const()
    test_inline_suppression()
    test_gdignore_directories_are_invisible()
    test_only_filter_and_rule_table_cover_the_new_categories()
    test_no_findings_on_working_projects()
    test_typed_containers_are_never_infer_subscript()
    test_deprecated_class_can_be_named_with_a_suppression()
    test_shader_rules_were_verified_on_this_engine()
    print("All lint_xref tests passed.")


# --- input actions ----------------------------------------------------------

def test_input_action_reports_only_provably_undefined_names() -> None:
    with bad_project() as project:
        report, code = lint(project, "--only", "input_action")
        assert code == 1, report
        hits = {(entry["file"], entry["line"]) for entry in report["diagnostics"]}
        script = "res://scripts/input_use.gd"

        # Reported: a typo, four names in one get_vector(), a StringName literal.
        assert (script, line_of(INPUT_USE, '"jmup"')) in hits, hits
        assert (script, line_of(INPUT_USE, "get_vector")) in hits, hits
        assert (script, line_of(INPUT_USE, '&"fire"')) in hits, hits
        assert sum(1 for entry in report["diagnostics"]
                   if entry["line"] == line_of(INPUT_USE, "get_vector")) == 4, \
            report["diagnostics"]

        # Silent: defined in project.godot, an engine built-in, a variable.
        for needle in ('"jump"', '"ui_accept"', "action_name)"):
            assert (script, line_of(INPUT_USE, needle)) not in hits, needle
        # Silent: added at runtime, and probed with InputMap.has_action().
        assert not [entry for entry in report["diagnostics"]
                    if entry["file"].endswith("input_runtime.gd")], report["diagnostics"]

        entry = next(d for d in report["diagnostics"]
                     if d["line"] == line_of(INPUT_USE, '"jmup"'))
        assert entry["severity"] == "error", entry
        assert entry["category"] == "input_action", entry
        # The message lists what IS defined and offers the nearest name.
        assert "jump" in entry["message"], entry["message"]
        assert "Did you mean `jump`" in entry["message"], entry["message"]
        # The fix is the command that creates the action.
        assert "add_input_action" in entry["suggested_fix"], entry["suggested_fix"]
        assert "add_input_event" in entry["suggested_fix"], entry["suggested_fix"]
        assert '"action_name":"jmup"' in entry["suggested_fix"], entry["suggested_fix"]
        assert "InputMap.add_action" in entry["suggested_fix"], entry["suggested_fix"]
        # The `project_batch` payload in the fix has to be valid JSON, because a
        # weak model will paste it verbatim. (Verified end to end in the probe:
        # running that exact command makes this diagnostic disappear.)
        payload = entry["suggested_fix"].split("project_batch '", 1)[1].split("'\n", 1)[0]
        actions = json.loads(payload)["actions"]
        assert [a["type"] for a in actions] == ["add_input_action", "add_input_event"], actions


# --- groups -----------------------------------------------------------------

def test_group_ref_reports_only_groups_nothing_provides() -> None:
    with bad_project() as project:
        report, code = lint(project, "--only", "group_ref")
        assert code == 0, "group_ref is a warning, never an error"
        hits = {entry["line"]: entry for entry in report["diagnostics"]}
        assert line_of(GROUPS, '"enemeis"') in hits, hits
        assert line_of(GROUPS, '"pickups"') in hits, hits
        # Silent: a groups=[…] in a .tscn, a [global_group], add_to_group() in
        # code (even when the call is *below* the use), and the flags variant's
        # group argument being the second one.
        for needle in ('"enemies"', '"boss"', "call_group_flags"):
            assert line_of(GROUPS, needle) not in hits, needle

        entry = hits[line_of(GROUPS, '"enemeis"')]
        assert entry["severity"] == "warning", entry
        assert "Did you mean `enemies`" in entry["message"], entry["message"]
        assert "enemies" in entry["message"] and "boss" in entry["message"], entry["message"]
        assert "add_to_group" in entry["suggested_fix"], entry["suggested_fix"]


# --- res:// paths -----------------------------------------------------------

def test_res_path_reports_missing_and_mis_cased_files() -> None:
    with bad_project() as project:
        report, _ = lint(project, "--only", "res_path")
        by_line = {(entry["file"], entry["line"]): entry for entry in report["diagnostics"]}
        paths = "res://scripts/paths.gd"

        missing = by_line[(paths, line_of(PATHS, "villain.png"))]
        assert missing["rule"] == "res_path_missing" and missing["severity"] == "warning", missing

        cased = by_line[(paths, line_of(PATHS, "Hero.png"))]
        assert cased["rule"] == "res_path_case", cased
        assert "res://art/hero.png" in cased["message"], cased["message"]
        assert "case-sensitive" in cased["message"], cased["message"]

        # Silent: the file that exists, a format string, a concatenation prefix,
        # a path opened for WRITE (and then read back), a String method
        # argument, and a const that is only ever probed with file_exists().
        for needle in ("hero.png\"", "%s.png", '"res://art/" +', "FileAccess.WRITE",
                       "FileAccess.READ", "begins_with", "maybe.cfg"):
            assert (paths, line_of(PATHS, needle)) not in by_line, needle

        # A path-extends of a missing script is a parse error, so: error.
        extends = by_line[("res://scripts/extends_missing.gd", 1)]
        assert extends["rule"] == "res_path_extends" and extends["severity"] == "error", extends
        assert "parse error" in extends["message"], extends["message"]


# --- shaders ----------------------------------------------------------------

def test_godot3_shader_covers_files_embedded_code_and_the_extension() -> None:
    with bad_project() as project:
        report, code = lint(project, "--only", "godot3_shader")
        assert code == 1, report
        rules = {(entry["file"], entry["rule"]): entry for entry in report["diagnostics"]}
        legacy = "res://shaders/legacy.gdshader"
        for rule_id, line_needle in (("shader_hint_color", "hint_color ="),
                                     ("shader_hint_black", "hint_black"),
                                     ("shader_world_matrix", "WORLD_MATRIX"),
                                     ("shader_screen_texture", "SCREEN_TEXTURE")):
            entry = rules[(legacy, rule_id)]
            assert entry["severity"] == "error", entry
            assert entry["line"] == line_of(LEGACY_SHADER, line_needle), (rule_id, entry)

        # `//` and `/* */` comments are not code.
        assert (legacy, "shader_clearcoat_gloss") not in rules, rules
        assert len([e for e in report["diagnostics"]
                    if e["file"] == legacy and e["rule"] == "shader_hint_color"]) == 1

        # A shader that declares `uniform sampler2D SCREEN_TEXTURE :
        # hint_screen_texture` is the engine's own migration — never reported.
        assert not [e for e in report["diagnostics"] if e["file"].endswith("modern.gdshader")], \
            report["diagnostics"]

        # Embedded `code = "…"` inside a .tscn, reported at the .tscn line.
        embedded = rules[("res://scenes/level.tscn", "shader_hint_color")]
        assert embedded["line"] == line_of(EMBEDDED_SHADER_SCENE, "code ="), embedded
        assert "embedded shader line 3" in embedded["message"], embedded["message"]
        assert "source_color" in embedded["suggested_fix"], embedded

        # The Godot 3 file extension is inert in Godot 4.
        extension = rules[("res://shaders/ancient.shader", "shader_file_extension")]
        assert extension["severity"] == "error", extension
        assert ".gdshader" in extension["suggested_fix"], extension


def test_shader_rules_were_verified_on_this_engine() -> None:
    """Compile every shader rule's before/after pair on the installed Godot.

    This is the rule table's ground truth, not a claim in a comment: the Godot 3
    spelling has to FAIL to compile on 4.7 and the documented replacement has to
    compile. Rules whose "before" turned out to still compile (`hint_normal`,
    `OUTPUT_IS_SRGB`, `AT_LIGHT_PASS`, `ATTENUATION`, `specular_toon`) were
    dropped from the table rather than shipped, and the controls below keep them
    out.
    """
    if shutil.which(GODOT_BIN) is None:
        print("SKIP test_shader_rules_were_verified_on_this_engine (no godot)")
        return
    sys.path.insert(0, str(SKILL_ROOT / "scripts/debug"))
    import lint_project  # noqa: E402

    cases: dict[str, str] = {}
    for name, (before, after) in SHADER_PAIRS.items():
        cases["before_" + name] = before
        cases["after_" + name] = after
    for name, source in SHADER_CONTROLS.items():
        cases["control_" + name] = source

    results = compile_shaders(cases)
    broken_after = sorted(n for n, ok in results.items() if n.startswith("after_") and not ok)
    assert not broken_after, f"documented replacements that do not compile on 4.7: {broken_after}"
    passing_before = sorted(n for n, ok in results.items() if n.startswith("before_") and ok)
    assert not passing_before, (
        f"rules that flag code godot 4.7 accepts: {passing_before}")
    broken_controls = sorted(n for n, ok in results.items()
                             if n.startswith("control_") and not ok)
    assert not broken_controls, f"controls must compile on 4.7: {broken_controls}"

    # Every pair above belongs to a real rule, and the linter finds it.
    rule_ids = {rule["id"] for rule in lint_project.SHADER_RULES}
    for name in SHADER_PAIRS:
        assert f"shader_{name}" in rule_ids, (name, sorted(rule_ids))
    with shader_project(SHADER_PAIRS) as project:
        report, _ = lint(project, "--only", "godot3_shader")
        found = {entry["rule"] for entry in report["diagnostics"]}
        missing = {f"shader_{name}" for name in SHADER_PAIRS} - found
        assert not missing, f"rules that did not fire on their own before-shader: {missing}"
        # And nothing fires on the after-shaders.
        noisy = [e for e in report["diagnostics"] if "/after_" in e["file"]]
        assert not noisy, noisy


# --- animations -------------------------------------------------------------

def test_animation_ref_speaks_only_when_it_can_resolve() -> None:
    with bad_project() as project:
        report, code = lint(project, "--only", "animation_ref")
        assert code == 0, "animation_ref is a warning, never an error"
        hits = {(entry["file"], entry["line"]): entry for entry in report["diagnostics"]}
        script = "res://scripts/anim.gd"

        # An inline SpriteFrames, an on-disk .tres, an inline AnimationLibrary.
        assert (script, line_of(ANIM, '"wlak"')) in hits, hits
        assert (script, line_of(ANIM, '"nope"')) in hits, hits
        assert (script, line_of(ANIM, '"blnik"')) in hits, hits
        # The names that do exist, and a node whose frames cannot be resolved.
        for needle in ('"walk"', '"blink"', "$Unknown"):
            assert (script, line_of(ANIM, needle)) not in hits, needle

        entry = hits[(script, line_of(ANIM, '"wlak"'))]
        assert entry["severity"] == "warning" and entry["rule"] == "unknown_animation", entry
        assert "idle, walk" in entry["message"], entry["message"]
        assert "Did you mean `walk`" in entry["message"], entry["message"]
        assert "AnimatedSprite2D" in entry["message"], entry["message"]

        player = hits[(script, line_of(ANIM, '"nope"'))]
        assert "res://art/player_frames.tres" in player["message"], player["message"]
        assert "stand" in player["message"], player["message"]

        # A `.tscn` property is checked too, against the same frames.
        scene = hits[("res://scenes/anim.tscn", line_of(ANIM_SCENE, 'animation = &"jog"'))]
        assert "jog" in scene["message"] and "idle, walk" in scene["message"], scene["message"]


def test_animation_ref_follows_an_onready_binding() -> None:
    """`@onready var anim := $Sprite` then `anim.play("walk")` — the house style.

    Every controller in `templates/gdscript` binds the node once and calls
    through the member, so checking only `$Sprite.play(...)` would miss the
    common case. The binding has to be *certain*: declared exactly once as an
    `@onready var` whose whole right-hand side is one node lookup, and never
    reassigned, re-declared, or shadowed by a parameter or a `for` variable.
    """
    with bad_project() as project:
        report, _ = lint(project, "--only", "animation_ref")
        hits = {(entry["file"], entry["line"]): entry for entry in report["diagnostics"]}
        bound = "res://scripts/anim_bound.gd"

        # Reported: `$Path`, `get_node("Path")`, `%Unique`, an `as Type` cast, an
        # AnimationPlayer's play()/queue(), and the `animation =` property.
        for needle in ('sprite.play("wlak")', 'sprite.animation = "jgo"',
                       'via_get_node.play_backwards', 'unique_sprite.play("nope")',
                       'casted.play("wlak")', 'player.play("blnik")',
                       'player.queue("blnik")'):
            assert (bound, line_of(ANIM_BOUND, needle)) in hits, needle

        # Silent: the name that exists, a member that is reassigned, one bound to
        # an expression, a plain local `var`, an AnimationPlayer-only method on an
        # AnimatedSprite2D, and a parameter of another function.
        for needle in ('sprite.play("walk")', 'player.play("blink")',
                       'reassigned.play', 'built.play', 'local_sprite.play',
                       'sprite.queue("wlak")', 'shadowed_sprite.play'):
            assert (bound, line_of(ANIM_BOUND, needle)) not in hits, needle

        # A member shadowed by a parameter anywhere in the file is not certain,
        # even where the member itself is the obvious reading.
        assert not [e for e in report["diagnostics"] if e["file"].endswith("anim_shadowed.gd")], \
            report["diagnostics"]

        entry = hits[(bound, line_of(ANIM_BOUND, 'sprite.play("wlak")'))]
        assert "`sprite` is bound to `$Sprite` by an `@onready var`" in entry["message"], \
            entry["message"]
        assert "idle, walk" in entry["message"], entry["message"]
        assert hits[(bound, line_of(ANIM_BOUND, 'sprite.animation = "jgo"'))]["message"].startswith(
            '`sprite.animation = "jgo"`'), hits[(bound, line_of(ANIM_BOUND, 'sprite.animation'))]

        # Multi-scene policy matches node_ref's: the same script attached to two
        # scenes is checked against each, and each reports in its own right.
        assert (("res://scenes/anim.tscn", line_of(ANIM_SCENE, 'animation = &"jog"')) in hits
                and ("res://scenes/anim_bound.tscn",
                     line_of(ANIM_SCENE, 'animation = &"jog"')) in hits), sorted(hits)


def test_action_and_group_names_resolve_through_a_same_file_const() -> None:
    """`const FIRE: StringName = &"fire"` is as certain as the literal.

    A const cannot be reassigned, so `Input.is_action_pressed(FIRE)` names
    exactly one action. Nothing else is chased: not a `static var`, not a plain
    `var`, not a const in another file, not a built expression.
    """
    with bad_project() as project:
        report, _ = lint(project, "--only", "input_action,group_ref")
        hits = {(entry["file"], entry["line"]): entry for entry in report["diagnostics"]}
        consts = "res://scripts/consts.gd"

        fire = hits[(consts, line_of(CONSTS, "is_action_pressed(FIRE)"))]
        assert fire["category"] == "input_action" and fire["severity"] == "error", fire
        assert "the action `fire`" in fire["message"], fire["message"]
        group = hits[(consts, line_of(CONSTS, "get_nodes_in_group(GROUP_MISSING)"))]
        assert group["category"] == "group_ref", group
        assert "the group `enemeis`" in group["message"], group["message"]
        assert "Did you mean `enemies`" in group["message"], group["message"]

        # Silent: a const naming a defined action, a defined group, a `static
        # var`, a plain `var`, a const from another file, and — the one that used
        # to read as the literal `pre` — a concatenation.
        for needle in ("is_action_pressed(JUMP)", "is_action_pressed(LATE_ACTION)",
                       "is_action_pressed(mutable_action)", "is_action_pressed(Elsewhere.REMOTE)",
                       "is_action_pressed(BUILT)", "get_nodes_in_group(GROUP_OK)"):
            assert (consts, line_of(CONSTS, needle)) not in hits, needle


# --- suppression and .gdignore ----------------------------------------------

def test_inline_suppression() -> None:
    with bad_project() as project:
        report, _ = lint(project)
        suppressed = [entry for entry in report["diagnostics"]
                      if entry["file"].endswith("suppressed.gd")]
        assert not suppressed, suppressed

        info = report["suppressions"]
        assert info["total"] == 4, info
        assert info["used"] == 3, info
        unused = info["unused"]
        assert len(unused) == 1, unused
        assert unused[0]["line"] == line_of(SUPPRESSED, "not_a_category"), unused
        assert "unknown category not_a_category" in unused[0]["reason"], unused
        # An unused suppression must never move the needle.
        assert report["counts"]["errors"] == errors_without_suppression_file(project), report

        # Remove the comments and the same lines are reported again — the
        # suppression is doing the work, not some other silence.
        text = (project / "scripts/suppressed.gd").read_text(encoding="utf-8")
        (project / "scripts/suppressed.gd").write_text(
            text.replace("# lint:ignore input_action,group_ref", "")
                .replace("# lint:ignore input_action", "")
                .replace("  # lint:ignore", "")
                .replace("# lint:ignore", ""),
            encoding="utf-8")
        again, _ = lint(project)
        rules = {entry["rule"] for entry in again["diagnostics"]
                 if entry["file"].endswith("suppressed.gd")}
        assert rules == {"undefined_input_action", "unknown_group"}, rules


def test_gdignore_directories_are_invisible() -> None:
    """Godot never imports a directory holding `.gdignore`, so neither do we."""
    with bad_project() as project:
        report, _ = lint(project)
        assert report["scan_summary"]["skipped_gdignore_dirs"] == 1, report["scan_summary"]
        assert not [d for d in report["diagnostics"] if "/backup/" in d["file"]], \
            [d["rule"] for d in report["diagnostics"] if "/backup/" in d["file"]]

        # Drop the marker and every one of those findings comes back.
        (project / "backup/.gdignore").unlink()
        again, _ = lint(project)
        rules = {entry["rule"] for entry in again["diagnostics"] if "/backup/" in entry["file"]}
        assert {"onready_var", "yield_call", "kinematicbody2d_class", "missing_load",
                "undefined_input_action"} <= rules, rules
        assert again["scan_summary"]["skipped_gdignore_dirs"] == 0, again["scan_summary"]


def test_only_filter_and_rule_table_cover_the_new_categories() -> None:
    sys.path.insert(0, str(SKILL_ROOT / "scripts/debug"))
    import lint_project  # noqa: E402

    for category in ("input_action", "group_ref", "res_path", "godot3_shader",
                     "animation_ref"):
        assert category in lint_project.CATEGORIES, category
    with bad_project() as project:
        report, _ = lint(project, "--only", "input_action,animation_ref")
        assert {d["category"] for d in report["diagnostics"]} == {"input_action",
                                                                  "animation_ref"}, report
        full, _ = lint(project)
        assert set(full["categories"]) >= set(lint_project.CATEGORIES), full["categories"]

    # The shader rules reach the generated rename table under their own group.
    table = subprocess.run(["python3", str(LINTER), "--list-rules"],
                           capture_output=True, text=True, check=False)
    assert "### Shaders" in table.stdout, table.stdout[-500:]
    for rule in lint_project.SHADER_RULES:
        assert rule["id"] in table.stdout, rule["id"]


# --- the false-positive gate ------------------------------------------------

def test_no_findings_on_working_projects() -> None:
    """The bundled templates, the shader templates and the fixture project.

    Every file here is known-good — the templates compile warning-free under
    `check_project --debug`, the 24 shaders compile under all three renderers —
    so a single finding of any category is a false positive.
    """
    with fixture_copy() as project:
        report, code = lint(project)
        assert report["counts"]["total"] == 0 and code == 0, report["diagnostics"]

    with templates_copy() as project:
        report, code = lint(project)
        assert report["scan_summary"]["shader"] == len(list(SHADERS_DIR.glob("*.gdshader"))), \
            report["scan_summary"]
        assert report["scan_summary"]["gd"] >= len(list(TEMPLATES_DIR.glob("*.gd"))), \
            report["scan_summary"]
        assert report["counts"]["total"] == 0 and code == 0, "\n".join(
            f"  {d['rule']} {d['file']}:{d['line']} {d['message'][:140]}"
            for d in report["diagnostics"])


def test_typed_containers_are_never_infer_subscript() -> None:
    """`var x := packed[i]` on a typed container compiles on 4.7.

    Measured by compiling one script per declaration form: a packed array, an
    `Array[T]`, a `Dictionary[K, V]`, a String, a `:=` from any expression that
    is not an array/dict literal, and every `const` all give `x` a type. Only a
    plain `Array`/`Dictionary`/`Variant` annotation, a bare `var x`, a plain `=`
    assignment (even `var p = PackedByteArray()`) and a `:=` from `[]`/`{}`
    leave it Variant.
    """
    with fixture_copy() as project:
        (project / "scripts/containers.gd").write_text(TYPED_CONTAINERS, encoding="utf-8")
        report, _ = lint(project, "--only", "inference")
        flagged = {entry["line"] for entry in report["diagnostics"]
                   if entry["rule"] == "infer_subscript"}
        for needle in ("ok_param :=", "ok_walrus :=", "ok_annot :=", "ok_typed_array :=",
                       "ok_typed_dict :=", "ok_text :=", "ok_from_call :=", "ok_from_cast :=",
                       "ok_member :=", "ok_const :=", "ok_nested_row :=", "ok_nested_cell :="):
            assert line_of(TYPED_CONTAINERS, needle) not in flagged, needle
        for needle in ("bad_param :=", "bad_loose :=", "bad_plain_array :=", "bad_plain_dict :=",
                       "bad_assigned :=", "bad_declared_only :="):
            assert line_of(TYPED_CONTAINERS, needle) in flagged, needle
        linted = {name_of_declaration(TYPED_CONTAINERS, line) for line in flagged}

    # And the engine agrees, exactly: compiling that same file reports
    # `Cannot infer the type of "x"` for those variables and no others.
    if shutil.which(GODOT_BIN) is None:
        print("SKIP the godot half of test_typed_containers_are_never_infer_subscript (no godot)")
        return
    assert linted == uninferable_variables(TYPED_CONTAINERS), (
        linted, uninferable_variables(TYPED_CONTAINERS))


def test_deprecated_class_can_be_named_with_a_suppression() -> None:
    """`ParallaxBackground` is deprecated but real in 4.7, and
    scripts/core/node_config_rules.gd has to name it to re-implement the
    engine's own "ParallaxLayer only works under a ParallaxBackground" warning.
    The `# lint:ignore godot3_api` on that line is the intended escape hatch."""
    source = SKILL_ROOT / "scripts/core/node_config_rules.gd"
    text = source.read_text(encoding="utf-8")
    assert "ParallaxBackground):  # lint:ignore godot3_api" in text, \
        "the suppression on the ParallaxLayer parent check went missing"
    with fixture_copy() as project:
        shutil.copytree(SKILL_ROOT / "scripts", project / "scripts", dirs_exist_ok=True)
        report, code = lint(project)
        assert report["counts"]["total"] == 0 and code == 0, "\n".join(
            f"  {d['rule']} {d['file']}:{d['line']} {d['message'][:140]}"
            for d in report["diagnostics"])
        assert report["suppressions"]["used"] >= 1, report["suppressions"]


# --- shader before/after pairs ----------------------------------------------
# Keyed by the rule id with the `shader_` prefix dropped.

CI = "shader_type canvas_item;\n"
SP = "shader_type spatial;\n"

SHADER_PAIRS: dict[str, tuple[str, str]] = {
    "hint_color": (
        CI + "uniform vec4 tint : hint_color = vec4(1.0);\nvoid fragment() { COLOR *= tint; }\n",
        CI + "uniform vec4 tint : source_color = vec4(1.0);\nvoid fragment() { COLOR *= tint; }\n"),
    "hint_albedo": (
        SP + "uniform vec4 a : hint_albedo = vec4(1.0);\nvoid fragment() { ALBEDO = a.rgb; }\n",
        SP + "uniform vec4 a : source_color = vec4(1.0);\nvoid fragment() { ALBEDO = a.rgb; }\n"),
    "hint_black": (
        CI + "uniform sampler2D t : hint_black;\nvoid fragment() { COLOR = texture(t, UV); }\n",
        CI + "uniform sampler2D t : hint_default_black;\n"
             "void fragment() { COLOR = texture(t, UV); }\n"),
    "hint_white": (
        CI + "uniform sampler2D t : hint_white;\nvoid fragment() { COLOR = texture(t, UV); }\n",
        CI + "uniform sampler2D t : hint_default_white;\n"
             "void fragment() { COLOR = texture(t, UV); }\n"),
    "hint_aniso": (
        SP + "uniform sampler2D f : hint_aniso;\nvoid fragment() { ALBEDO = texture(f, UV).rgb; }\n",
        SP + "uniform sampler2D f : hint_anisotropy;\n"
             "void fragment() { ALBEDO = texture(f, UV).rgb; }\n"),
    "screen_texture": (
        CI + "void fragment() { COLOR = texture(SCREEN_TEXTURE, SCREEN_UV); }\n",
        CI + "uniform sampler2D screen_tex : hint_screen_texture, filter_linear_mipmap;\n"
             "void fragment() { COLOR = texture(screen_tex, SCREEN_UV); }\n"),
    "depth_texture": (
        SP + "void fragment() { ALBEDO = vec3(texture(DEPTH_TEXTURE, SCREEN_UV).r); }\n",
        SP + "uniform sampler2D depth_tex : hint_depth_texture;\n"
             "void fragment() { ALBEDO = vec3(texture(depth_tex, SCREEN_UV).r); }\n"),
    "normal_roughness_texture": (
        SP + "void fragment() { ALBEDO = texture(NORMAL_ROUGHNESS_TEXTURE, SCREEN_UV).rgb; }\n",
        SP + "uniform sampler2D nr : hint_normal_roughness_texture;\n"
             "void fragment() { ALBEDO = texture(nr, SCREEN_UV).rgb; }\n"),
    "world_matrix": (
        SP + "void vertex() { VERTEX = (WORLD_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n",
        SP + "void vertex() { VERTEX = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n"),
    "extra_matrix": (
        CI + "void vertex() { VERTEX = (EXTRA_MATRIX * vec4(VERTEX, 0.0, 1.0)).xy; }\n",
        CI + "void vertex() { VERTEX = (MODEL_MATRIX * vec4(VERTEX, 0.0, 1.0)).xy; }\n"),
    "camera_matrix": (
        SP + "void vertex() { VERTEX = (CAMERA_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n",
        SP + "void vertex() { VERTEX = (INV_VIEW_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n"),
    "inv_camera_matrix": (
        SP + "void vertex() { VERTEX = (INV_CAMERA_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n",
        SP + "void vertex() { VERTEX = (VIEW_MATRIX * vec4(VERTEX, 1.0)).xyz; }\n"),
    "transmission": (
        SP + "void fragment() { TRANSMISSION = vec3(0.5); }\n",
        SP + "void fragment() { BACKLIGHT = vec3(0.5); }\n"),
    "alpha_scissor": (
        SP + "void fragment() { ALPHA_SCISSOR = 0.5; }\n",
        SP + "void fragment() { ALPHA_SCISSOR_THRESHOLD = 0.5; }\n"),
    "normalmap": (
        SP + "void fragment() { NORMALMAP = vec3(0.0, 0.0, 1.0); }\n",
        SP + "void fragment() { NORMAL_MAP = vec3(0.0, 0.0, 1.0); }\n"),
    "normalmap_depth": (
        SP + "void fragment() { NORMAL_MAP = vec3(0.0, 0.0, 1.0); NORMALMAP_DEPTH = 1.0; }\n",
        SP + "void fragment() { NORMAL_MAP = vec3(0.0, 0.0, 1.0); NORMAL_MAP_DEPTH = 1.0; }\n"),
    "side": (
        SP + "void fragment() { ALBEDO = SIDE ? vec3(1.0) : vec3(0.0); }\n",
        SP + "void fragment() { ALBEDO = FRONT_FACING ? vec3(1.0) : vec3(0.0); }\n"),
    "clearcoat_gloss": (
        SP + "void fragment() { CLEARCOAT_GLOSS = 0.5; }\n",
        SP + "void fragment() { CLEARCOAT_ROUGHNESS = 1.0 - 0.5; }\n"),
    "shadow_attenuation": (
        SP + "void light() { DIFFUSE_LIGHT += SHADOW_ATTENUATION; }\n",
        SP + "void light() { DIFFUSE_LIGHT += ATTENUATION * LIGHT_COLOR; }\n"),
    "light_height": (
        CI + "void light() { LIGHT = vec4(LIGHT_HEIGHT); }\n",
        CI + "void fragment() { LIGHT_VERTEX.z = 8.0; }\n"),
    "modulate": (
        CI + "void fragment() { COLOR *= MODULATE; }\n",
        CI + "uniform vec4 modulate_color : source_color = vec4(1.0);\n"
             "void fragment() { COLOR *= modulate_color; }\n"),
    "depth_draw_alpha_prepass": (
        SP + "render_mode depth_draw_alpha_prepass;\nvoid fragment() { ALBEDO = vec3(1.0); }\n",
        SP + "render_mode depth_prepass_alpha;\nvoid fragment() { ALBEDO = vec3(1.0); }\n"),
    "depth_test_disable": (
        SP + "render_mode depth_test_disable;\nvoid fragment() { ALBEDO = vec3(1.0); }\n",
        SP + "render_mode depth_test_disabled;\nvoid fragment() { ALBEDO = vec3(1.0); }\n"),
    "async_render_mode": (
        SP + "render_mode async_visible;\nvoid fragment() { ALBEDO = vec3(1.0); }\n",
        SP + "void fragment() { ALBEDO = vec3(1.0); }\n"),
}

# 4.7 accepts every one of these, so no rule may exist for them.
SHADER_CONTROLS: dict[str, str] = {
    "hint_normal": SP + "uniform sampler2D n : hint_normal;\n"
                        "void fragment() { NORMAL_MAP = texture(n, UV).rgb; }\n",
    "output_is_srgb": SP + "void fragment() { ALBEDO = OUTPUT_IS_SRGB ? vec3(1.0) : vec3(0.0); }\n",
    "at_light_pass": CI + "void fragment() { COLOR = AT_LIGHT_PASS ? vec4(1.0) : vec4(0.0); }\n",
    "attenuation": SP + "void light() { DIFFUSE_LIGHT += ATTENUATION * LIGHT_COLOR; }\n",
    "specular_toon": SP + "render_mode specular_toon;\nvoid fragment() { ALBEDO = vec3(1.0); }\n",
    "specular_disabled": SP + "render_mode specular_disabled;\n"
                              "void fragment() { ALBEDO = vec3(1.0); }\n",
    "hint_roughness_gray": SP + "uniform sampler2D r : hint_roughness_gray;\n"
                                "void fragment() { ROUGHNESS = texture(r, UV).r; }\n",
    "canvas_matrix": CI + "void vertex() { VERTEX = (CANVAS_MATRIX * vec4(VERTEX, 0.0, 1.0)).xy; }\n",
    "projection_matrix": SP + "void vertex() { POSITION = PROJECTION_MATRIX * vec4(VERTEX, 1.0); }\n",
}

# One `var x := <base>[i]` per declaration form. Every line here was compiled on
# godot 4.7 in its own script; the `ok_` reads all compile, the `bad_` reads all
# fail with `Cannot infer the type of "x" variable because the value doesn't
# have a set type.`
TYPED_CONTAINERS = '''extends Node

const NAMES := ["alpha", "beta"]
var member_packed := PackedByteArray([1, 2])
var nested: Array[PackedInt32Array] = []

func make() -> PackedByteArray:
\treturn PackedByteArray([1])

func typed(param_packed: PackedFloat32Array, param_untyped) -> void:
\tvar ok_param := param_packed[0]
\tvar bad_param := param_untyped[0]
\tprint(ok_param, bad_param)

func demo() -> void:
\tvar packed_walrus := PackedFloat32Array([1.0])
\tvar packed_annot: PackedVector2Array = PackedVector2Array()
\tvar typed_array: Array[int] = [1]
\tvar typed_dict: Dictionary[String, int] = {"a": 1}
\tvar text := "abc"
\tvar from_call := make()
\tvar from_cast := [1] as Array[int]
\tvar loose_array := [1, 2]
\tvar plain_array: Array = [1]
\tvar plain_dict: Dictionary = {"a": 1}
\tvar assigned = PackedByteArray([1])
\tvar declared_only
\tdeclared_only = [1]
\tvar ok_walrus := packed_walrus[0]
\tvar ok_annot := packed_annot[0]
\tvar ok_typed_array := typed_array[0]
\tvar ok_typed_dict := typed_dict["a"]
\tvar ok_text := text[0]
\tvar ok_from_call := from_call[0]
\tvar ok_from_cast := from_cast[0]
\tvar ok_member := member_packed[0]
\tvar ok_const := NAMES[0]
\tvar ok_nested_row := nested[0]
\tvar ok_nested_cell := ok_nested_row[0]
\tvar bad_loose := loose_array[0]
\tvar bad_plain_array := plain_array[0]
\tvar bad_plain_dict := plain_dict["a"]
\tvar bad_assigned := assigned[0]
\tvar bad_declared_only := declared_only[0]
\tprint(ok_walrus, ok_annot, ok_typed_array, ok_typed_dict, ok_text, ok_from_call,
\t\tok_from_cast, ok_member, ok_const, ok_nested_cell, bad_loose, bad_plain_array,
\t\tbad_plain_dict, bad_assigned, bad_declared_only)
'''


# --- helpers ----------------------------------------------------------------

class _TempProject:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-xref-"))
        self.project = self.root / "project"
        self.build()
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def build(self) -> None:
        raise NotImplementedError


class bad_project(_TempProject):
    def build(self) -> None:
        for name, text in BAD_PROJECT.items():
            target = self.project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")


class fixture_copy(_TempProject):
    def build(self) -> None:
        shutil.copytree(FIXTURE_ROOT, self.project)


class templates_copy(_TempProject):
    """The fixture plus every bundled template, with the InputMap and groups the
    templates' own headers tell the caller to create."""

    def build(self) -> None:
        shutil.copytree(FIXTURE_ROOT, self.project)
        for source, folder in ((TEMPLATES_DIR, "templates_check"),
                               (SHADERS_DIR, "shaders_check"),
                               (TESTS_TEMPLATE_DIR, "tests")):
            (self.project / folder).mkdir(parents=True, exist_ok=True)
            for path in sorted(source.iterdir()):
                if path.is_file():
                    shutil.copy(path, self.project / folder / path.name)
        settings = self.project / "project.godot"
        settings.write_text(
            settings.read_text(encoding="utf-8")
            + "\n[input]\n\n"
            + "".join('%s={\n"deadzone": 0.5,\n"events": []\n}\n' % name
                      for name in TEMPLATE_ACTIONS)
            + "\n[global_group]\n\n"
            + "".join('%s="required by the templates"\n' % name for name in TEMPLATE_GROUPS),
            encoding="utf-8")


class shader_project(_TempProject):
    def __init__(self, pairs: dict[str, tuple[str, str]]) -> None:
        self.pairs = pairs

    def build(self) -> None:
        (self.project / "shaders").mkdir(parents=True)
        (self.project / "project.godot").write_text(
            'config_version=5\n\n[application]\n\nconfig/name="shaders"\n', encoding="utf-8")
        for name, (before, after) in self.pairs.items():
            (self.project / "shaders" / f"before_{name}.gdshader").write_text(
                before, encoding="utf-8")
            (self.project / "shaders" / f"after_{name}.gdshader").write_text(
                after, encoding="utf-8")


def compile_shaders(cases: dict[str, str]) -> dict[str, bool]:
    """{name: compiles on the installed Godot}, through `check_project`.

    `load()` alone never compiles a shader — the code only reaches the rendering
    server when a material uses it — which is exactly what check_project does.
    """
    root = Path(tempfile.mkdtemp(prefix="godot-skill-shader-"))
    try:
        project = root / "project"
        (project / "shaders").mkdir(parents=True)
        (project / "project.godot").write_text(
            'config_version=5\n\n[application]\n\nconfig/name="shaderprobe"\n', encoding="utf-8")
        for name, source in cases.items():
            (project / "shaders" / f"{name}.gdshader").write_text(source, encoding="utf-8")
        completed = subprocess.run(
            [GODOT_BIN, "--headless", "--path", str(project), "--script", str(DISPATCHER),
             "check_project", json.dumps({"project_path": "res://shaders",
                                          "instantiate": False})],
            capture_output=True, text=True, check=False, timeout=600,
            stdin=subprocess.DEVNULL)
        payload = None
        for line in reversed(completed.stdout.splitlines()):
            line = line.strip()
            if line.startswith("{") and '"failed"' in line:
                payload = json.loads(line)
                break
        assert payload is not None, completed.stdout[-2000:] + completed.stderr[-2000:]
        assert payload["checked"] == len(cases), (payload["checked"], len(cases))
        results = {name: True for name in cases}
        for entry in payload["failed"]:
            results[Path(entry["path"]).stem] = False
        return results
    finally:
        shutil.rmtree(root, ignore_errors=True)


def errors_without_suppression_file(project: Path) -> int:
    """The error count with suppressed.gd removed — the suppressions in it must
    not have changed any other number."""
    backup = (project / "scripts/suppressed.gd").read_text(encoding="utf-8")
    (project / "scripts/suppressed.gd").unlink()
    try:
        report, _ = lint(project)
        return report["counts"]["errors"]
    finally:
        (project / "scripts/suppressed.gd").write_text(backup, encoding="utf-8")


def name_of_declaration(text: str, number: int) -> str:
    line = text.splitlines()[number - 1]
    match = re.search(r"\bvar\s+(\w+)", line)
    assert match, line
    return match.group(1)


def uninferable_variables(source: str) -> set:
    """The variables godot itself refuses to infer, by compiling `source`.

    `Parse Error: Cannot infer the type of "x" variable because the value
    doesn't have a set type.` is the exact message the `inference` category is
    about, so this is the ground truth the linter is measured against.
    """
    root = Path(tempfile.mkdtemp(prefix="godot-skill-infer-"))
    try:
        project = root / "project"
        (project / "cases").mkdir(parents=True)
        (project / "project.godot").write_text(
            'config_version=5\n\n[application]\n\nconfig/name="infer"\n', encoding="utf-8")
        (project / "cases/subject.gd").write_text(source, encoding="utf-8")
        (project / "reload.gd").write_text(
            "extends SceneTree\n\n"
            "func _init() -> void:\n"
            "\tvar script: GDScript = GDScript.new()\n"
            "\tscript.source_code = FileAccess.get_file_as_string("
            "\"res://cases/subject.gd\")\n"
            "\tprint(\"reload: \", script.reload())\n"
            "\tquit()\n", encoding="utf-8")
        completed = subprocess.run(
            [GODOT_BIN, "--headless", "--path", str(project),
             "--script", str(project / "reload.gd")],
            capture_output=True, text=True, check=False, timeout=300,
            stdin=subprocess.DEVNULL)
        output = completed.stdout + completed.stderr
        assert "reload: " in output, output[-2000:]
        return set(re.findall(r'Cannot infer the type of "(\w+)" variable', output))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def line_of(text: str, needle: str) -> int:
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    raise AssertionError(f"{needle!r} not found in the fixture text")


def lint(project: Path, *extra: str) -> tuple[dict, int]:
    result = subprocess.run(["python3", str(LINTER), str(project), *extra],
                            capture_output=True, text=True, check=False, timeout=300)
    assert result.stdout.strip(), result.stderr
    return json.loads(result.stdout), result.returncode


if __name__ == "__main__":
    main()
