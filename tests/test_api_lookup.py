#!/usr/bin/env python3
"""Tests for scripts/docs/api_lookup.py: the anti-hallucination API lookup.

Everything here runs against the *installed* engine's own `--doctool` dump, so
the assertions are deliberately about shapes a Godot 4.x release cannot change
(`CharacterBody2D.move_and_slide() -> bool`, `position` living on `Node2D`,
`Area2D.body_entered(body: Node2D)`) rather than exact counts.

The API cache is built once for the whole module into a temp directory, which is
also what proves the cache works: every test after the first reuses it, and the
index file's mtime is asserted not to move.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_LOOKUP = REPO_ROOT / "skill/godot/scripts/docs/api_lookup.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

CACHE: Path = Path()
TEMP_ROOTS: list = []


def main() -> None:
    global CACHE
    if shutil.which(GODOT_BIN) is None:
        print("SKIP: godot is not on PATH; skipping api_lookup tests.")
        return
    root = Path(tempfile.mkdtemp(prefix="godot-skill-api-lookup-"))
    TEMP_ROOTS.append(root)
    CACHE = root / "cache"
    try:
        test_cache_is_built_once_and_reused()
        test_class_card()
        test_member_resolves_through_the_inheritance_chain()
        test_signal_and_theme_items()
        test_variant_types_and_globals()
        test_enum_constants_and_values()
        test_search_ranking()
        test_kind_filter_and_inherited()
        test_json_output()
        test_godot3_names_point_at_the_replacement()
        test_misspellings_and_unknown_members()
        test_project_classes()
        test_usage_errors()
        test_read_only_cache_and_missing_godot()
        print("All api_lookup tests passed.")
    finally:
        for path in TEMP_ROOTS:
            shutil.rmtree(str(path), ignore_errors=True)


# --- tests -----------------------------------------------------------------

def test_cache_is_built_once_and_reused() -> None:
    """First call builds the doctool cache; later calls must not rebuild it."""
    first = run(["Node2D"])
    assert first.stdout.startswith("Node2D < CanvasItem < Node < Object"), first.stdout

    indexes = list(CACHE.glob("api/*/index.json"))
    assert len(indexes) == 1, indexes
    stamp = indexes[0].stat().st_mtime_ns
    xml_files = list((indexes[0].parent / "xml").rglob("*.xml"))
    assert len(xml_files) > 500, len(xml_files)

    second = run(["Node2D"])
    assert second.stdout == first.stdout, second.stdout
    assert indexes[0].stat().st_mtime_ns == stamp, "the cache was rebuilt on the second run"


def test_class_card() -> None:
    result = run(["CharacterBody2D"])
    lines = result.stdout.splitlines()
    assert lines[0] == ("CharacterBody2D < PhysicsBody2D < CollisionObject2D < Node2D "
                        "< CanvasItem < Node < Object"), lines[0]
    assert "  move_and_slide() -> bool" in lines, lines
    assert "  velocity: Vector2 = Vector2(0, 0)" in lines, lines
    assert any(line.startswith("  get_floor_angle(up_direction: Vector2 = Vector2(0, -1)) -> float [const]")
               for line in lines), lines
    assert any(line.startswith("  MotionMode: MOTION_MODE_GROUNDED = 0") for line in lines), lines
    # Every ancestor gets one line with counts and the command that lists it.
    inherited = [line for line in lines if line.strip().startswith("Node2D ")]
    assert inherited and "api_lookup.py Node2D" in inherited[0], lines
    assert "properties" in inherited[0] and "methods" in inherited[0], inherited


def test_member_resolves_through_the_inheritance_chain() -> None:
    own = run(["CharacterBody2D.move_and_slide"])
    assert own.stdout.splitlines()[0] == "CharacterBody2D.move_and_slide  (method)", own.stdout
    assert "  move_and_slide() -> bool" in own.stdout, own.stdout

    inherited = run(["CharacterBody2D.position"])
    lines = inherited.stdout.splitlines()
    assert lines[0] == "Node2D.position  (property)", lines
    assert "  position: Vector2 = Vector2(0, 0)" in lines, lines
    assert any("inherited: CharacterBody2D < PhysicsBody2D < CollisionObject2D < Node2D" in line
               for line in lines), lines
    assert any("set_position" in line and "get_position" in line for line in lines), lines

    # Trailing () is how a caller writes a method, and must not break the split.
    parens = run(["Node2D.move_local_x()"])
    assert parens.stdout.splitlines()[0] == "Node2D.move_local_x  (method)", parens.stdout
    assert "delta: float" in parens.stdout, parens.stdout


def test_signal_and_theme_items() -> None:
    signal = run(["Area2D.body_entered"])
    assert signal.stdout.splitlines()[0] == "Area2D.body_entered  (signal)", signal.stdout
    assert "  body_entered(body: Node2D)" in signal.stdout, signal.stdout
    assert "node.body_entered.connect(_on_body_entered)" in signal.stdout, signal.stdout
    assert "func _on_body_entered(body: Node2D) -> void:" in signal.stdout, signal.stdout

    theme = run(["Button", "--kind", "theme_items"])
    assert "theme items (" in theme.stdout, theme.stdout
    assert "  font_color: Color [color] = Color(" in theme.stdout, theme.stdout
    assert any(line.strip().startswith("normal: StyleBox [style]") for line in theme.stdout.splitlines()), theme.stdout
    # A card filtered to theme items must not also dump 100 methods.
    assert "methods (" not in theme.stdout, theme.stdout

    one_item = run(["Button.font_color"])
    assert "add_theme_color_override(\"font_color\"" in one_item.stdout, one_item.stdout


def test_variant_types_and_globals() -> None:
    string = run(["String.begins_with"])
    assert "  begins_with(text: String) -> bool [const]" in string.stdout, string.stdout

    array = run(["Array.map"])
    assert "  map(method: Callable) -> Array [const]" in array.stdout, array.stdout

    bare = run(["lerp"])
    assert bare.stdout.splitlines()[0] == "@GlobalScope.lerp  (method)", bare.stdout
    assert "lerp(from: Variant, to: Variant, weight: Variant) -> Variant" in bare.stdout, bare.stdout

    gdscript = run(["preload"])
    assert gdscript.stdout.splitlines()[0] == "@GDScript.preload  (method)", gdscript.stdout

    tween = run(["Tween.tween_property"])
    assert ("tween_property(object: Object, property: NodePath, final_val: Variant, "
            "duration: float) -> PropertyTweener") in tween.stdout, tween.stdout

    vector = run(["Vector2"])
    assert "operators (" in vector.stdout, vector.stdout
    assert "constructors (" in vector.stdout, vector.stdout


def test_enum_constants_and_values() -> None:
    flag = run(["Control.SIZE_EXPAND_FILL"])
    assert flag.stdout.splitlines()[0] == "Control.SIZE_EXPAND_FILL  (constant)", flag.stdout
    assert "SIZE_EXPAND_FILL = 3" in flag.stdout and "bitfield" in flag.stdout, flag.stdout
    assert "SIZE_SHRINK_BEGIN = 0" in flag.stdout, flag.stdout

    key = run(["KEY_SPACE"])
    assert key.stdout.splitlines()[0] == "@GlobalScope.KEY_SPACE  (constant)", key.stdout
    assert "KEY_SPACE = 32" in key.stdout, key.stdout
    # The Key enum has ~200 members: the inline hint has to stay short.
    assert "+" in key.stdout and "more" in key.stdout, key.stdout
    assert len(key.stdout) < 1200, len(key.stdout)

    mouse = run(["MOUSE_BUTTON_LEFT"])
    assert "MOUSE_BUTTON_LEFT = 1" in mouse.stdout, mouse.stdout

    # An int default whose enum the XML names is printed with the constant name.
    process_mode = run(["Node.process_mode"])
    assert "process_mode: Node.ProcessMode = 0 (PROCESS_MODE_INHERIT)" in process_mode.stdout, process_mode.stdout

    whole_enum = run(["Control.SizeFlags"])
    assert whole_enum.stdout.splitlines()[0] == "Control.SizeFlags  (enum)", whole_enum.stdout
    assert "SIZE_SHRINK_END = 8" in whole_enum.stdout, whole_enum.stdout


def test_search_ranking() -> None:
    result = run(["--search", "slide", "--limit", "8"])
    lines = result.stdout.splitlines()
    assert lines[0].startswith("61 match") or "match" in lines[0], lines[0]
    assert len(lines) == 9, lines
    joined = "\n".join(lines)
    # Whole-word hits must beat the SLIDER_* prefix noise.
    assert "CharacterBody2D.move_and_slide() -> bool" in joined, joined
    assert "Vector2.slide(n: Vector2) -> Vector2 [const]" in joined, joined

    exact = run(["--search", "tween_property"])
    assert exact.stdout.splitlines()[0].startswith("1 match"), exact.stdout
    assert "Tween.tween_property(" in exact.stdout, exact.stdout

    classes = run(["--search", "CharacterBody"])
    assert "class        CharacterBody2D < PhysicsBody2D" in classes.stdout, classes.stdout

    nothing = run(["--search", "zzzznotathing"], expected_returncode=1)
    assert "0 matches" in nothing.stderr, nothing.stderr


def test_kind_filter_and_inherited() -> None:
    signals = run(["Area2D", "--kind", "signals"])
    assert "signals (" in signals.stdout, signals.stdout
    assert "properties (" not in signals.stdout, signals.stdout

    plural = run(["Node2D", "--kind", "properties,methods"])
    assert "properties (" in plural.stdout and "methods (" in plural.stdout, plural.stdout
    assert "constants (" not in plural.stdout, plural.stdout

    summarised = run(["Area2D", "--kind", "signals"])
    expanded = run(["Area2D", "--kind", "signals", "--inherited"])
    assert "--inherited to expand" in summarised.stdout, summarised.stdout
    assert "--- inherited from CollisionObject2D" in expanded.stdout, expanded.stdout
    assert "  mouse_entered()" in expanded.stdout, expanded.stdout
    assert len(expanded.stdout) > len(summarised.stdout), (len(expanded.stdout), len(summarised.stdout))


def test_json_output() -> None:
    result = run(["CharacterBody2D.position", "Area2D.body_entered", "--json"])
    payload = json.loads(result.stdout)
    assert payload["ok"] is True, payload
    assert payload["godot_version"].startswith("4."), payload
    assert payload["counts"] == {"found": 2, "not_found": 0}, payload
    first = payload["results"][0]
    assert first["declared_in"] == "Node2D" and first["inherited"] is True, first
    assert first["member"]["signature"] == "position: Vector2 = Vector2(0, 0)", first
    second = payload["results"][1]
    assert second["kind"] == "signals", second
    assert second["member"]["params"] == [
        {"name": "body", "type": "Node2D", "enum": None, "default": None}], second

    card = json.loads(run(["Button", "--kind", "theme_items", "--json", "--pretty"]).stdout)
    names = [item["name"] for item in card["results"][0]["sections"]["theme_items"]]
    assert "font_color" in names and "normal" in names, names

    missing = run(["Nope2D", "--json"], expected_returncode=1)
    failed = json.loads(missing.stdout)
    assert failed["ok"] is False, failed
    assert failed["results"][0]["found"] is False, failed


def test_godot3_names_point_at_the_replacement() -> None:
    body = run(["KinematicBody2D"], expected_returncode=1)
    assert "`KinematicBody2D` is a Godot 3 name" in body.stderr, body.stderr
    assert "use `CharacterBody2D`" in body.stderr, body.stderr
    assert "run: api_lookup.py CharacterBody2D" in body.stderr, body.stderr

    spatial = run(["Spatial"], expected_returncode=1)
    assert "use `Node3D`" in spatial.stderr, spatial.stderr

    # A Godot 3 *member* name gets the same treatment.
    rect = run(["Control.rect_position"], expected_returncode=1)
    assert "Godot 3 name" in rect.stderr and "`position`" in rect.stderr, rect.stderr

    payload = json.loads(run(["Spatial", "--json"], expected_returncode=1).stdout)
    assert payload["results"][0]["godot3_replacement"] == "Node3D", payload


def test_misspellings_and_unknown_members() -> None:
    typo = run(["CharcterBody2D"], expected_returncode=1)
    assert "no such class" in typo.stderr, typo.stderr
    assert "CharacterBody2D" in typo.stderr, typo.stderr

    member = run(["Vector2.lenght"], expected_returncode=1)
    assert "Vector2 has no member `lenght`" in member.stderr, member.stderr
    assert "length" in member.stderr, member.stderr

    # A failing query must not swallow the queries that did resolve.
    mixed = run(["Node2D.position", "Nope2D"], expected_returncode=1)
    assert "Node2D.position  (property)" in mixed.stdout, mixed.stdout
    assert "Nope2D: no such class" in mixed.stderr, mixed.stderr


def test_project_classes() -> None:
    project = Path(tempfile.mkdtemp(prefix="godot-skill-api-lookup-project-"))
    TEMP_ROOTS.append(project)
    (project / "project.godot").write_text(
        'config_version=5\n\n[application]\n\nconfig/name="ApiLookupProbe"\n'
        'config/features=PackedStringArray("4.7")\n', encoding="utf-8")
    (project / "scripts").mkdir()
    (project / "scripts/pickup.gd").write_text(
        "class_name Pickup\nextends Area2D\n\n"
        "signal collected(by: Node2D)\n\n"
        "@export var points: int = 5\n\n"
        "func award(multiplier: float) -> int:\n"
        "    return int(points * multiplier)\n", encoding="utf-8")

    card = run(["--project", str(project), "Pickup"])
    assert card.stdout.splitlines()[0].startswith("Pickup < Area2D < CollisionObject2D"), card.stdout
    assert "[project class_name]" in card.stdout.splitlines()[0], card.stdout
    assert "  award(multiplier: float) -> int" in card.stdout, card.stdout
    assert "  points: int = 5" in card.stdout, card.stdout
    assert "  collected(by: Node2D)" in card.stdout, card.stdout

    # A project class inherits the engine chain, so engine members resolve on it.
    inherited = run(["--project", str(project), "Pickup.monitoring"])
    assert inherited.stdout.splitlines()[0] == "Area2D.monitoring  (property)", inherited.stdout

    # A script with NO class_name is documented too, addressed by its path.
    (project / "scripts/hud.gd").write_text(
        "extends Control\n\nvar shown: bool = false\n\n"
        "func refresh(points: int) -> String:\n"
        "    return str(points)\n", encoding="utf-8")
    for spelling in ("res://scripts/hud.gd", "scripts/hud.gd", "hud.gd"):
        anonymous = run(["--project", str(project), spelling])
        assert anonymous.stdout.splitlines()[0].startswith(
            "res://scripts/hud.gd < Control < CanvasItem"), (spelling, anonymous.stdout)
        assert "[project script]" in anonymous.stdout.splitlines()[0], anonymous.stdout
        assert "  refresh(points: int) -> String" in anonymous.stdout, anonymous.stdout
    member = run(["--project", str(project), "scripts/hud.gd.refresh"])
    assert member.stdout.splitlines()[0] == "res://scripts/hud.gd.refresh  (method)", member.stdout
    engine_member = run(["--project", str(project), "res://scripts/hud.gd.set_anchors_preset"])
    assert engine_member.stdout.splitlines()[0] == "Control.set_anchors_preset  (method)", engine_member.stdout

    # Without --project the class does not exist, and that is said plainly.
    absent = run(["Pickup"], expected_returncode=1)
    assert "no such class" in absent.stderr, absent.stderr

    # A project that does not compile degrades with a note instead of dying.
    (project / "scripts/broken.gd").write_text("this is not gdscript ((\n", encoding="utf-8")
    degraded = run(["--project", str(project), "Pickup"])
    assert "project scripts did not all compile" in degraded.stderr, degraded.stderr
    assert "Pickup < Area2D" in degraded.stdout, degraded.stdout


def test_usage_errors() -> None:
    nothing = run([], expected_returncode=2)
    assert "Nothing to look up" in nothing.stderr, nothing.stderr

    kind = run(["Node", "--kind", "wibble"], expected_returncode=2)
    assert "unknown --kind 'wibble'" in kind.stderr, kind.stderr
    assert "theme_items" in kind.stderr, kind.stderr

    limit = run(["--search", "node", "--limit", "0"], expected_returncode=2)
    assert "--limit must be 1 or more" in limit.stderr, limit.stderr

    project = run(["Node", "--project", "/definitely/not/here"], expected_returncode=2)
    assert "has no project.godot" in project.stderr, project.stderr

    binary = run(["Node", "--godot", "/definitely/not/a/binary"], expected_returncode=2)
    assert "is not an executable Godot binary" in binary.stderr, binary.stderr


def test_read_only_cache_and_missing_godot() -> None:
    """A shared, read-only cache still answers, and no engine at all says so."""
    if os.geteuid() == 0:
        print("  (running as root: skipping the read-only cache check)")
    else:
        version_dirs = [path.parent for path in CACHE.glob("api/*/index.json")]
        for directory in version_dirs:
            _chmod_tree(directory, 0o555, 0o444)
        try:
            frozen = run(["Node2D.position"])
            assert "position: Vector2" in frozen.stdout, frozen.stdout
        finally:
            for directory in version_dirs:
                _chmod_tree(directory, 0o755, 0o644)

    stripped = dict(os.environ)
    stripped["PATH"] = "/usr/bin:/bin"
    stripped.pop("GODOT_BIN", None)
    if shutil.which("godot", path=stripped["PATH"]) is None:
        cached = run(["Node2D.position"], env=stripped)
        assert "godot was not found on PATH" in cached.stderr, cached.stderr
        assert "position: Vector2" in cached.stdout, cached.stdout

        empty = Path(tempfile.mkdtemp(prefix="godot-skill-api-empty-"))
        TEMP_ROOTS.append(empty)
        blank = run(["Node2D"], expected_returncode=2, env=stripped, cache=empty)
        assert "no Godot binary" in blank.stderr, blank.stderr
        assert "--godot" in blank.stderr, blank.stderr
    else:
        print("  (godot is in /usr/bin or /bin: skipping the missing-engine check)")


# --- helpers ---------------------------------------------------------------

def _chmod_tree(root: Path, directory_mode: int, file_mode: int) -> None:
    for path in sorted(root.rglob("*"), reverse=True):
        os.chmod(str(path), directory_mode if path.is_dir() else file_mode)
    os.chmod(str(root), directory_mode)


def run(args, expected_returncode: int = 0, env=None, cache=None):
    command = [sys.executable, str(API_LOOKUP), "--cache-dir", str(cache or CACHE)] + list(args)
    result = subprocess.run(command, capture_output=True, text=True, check=False,
                            timeout=300, env=env)
    if result.returncode != expected_returncode:
        raise AssertionError(
            "%s returned %d, expected %d.\n%s\n%s"
            % (" ".join(command), result.returncode, expected_returncode,
               result.stdout, result.stderr))
    return result


if __name__ == "__main__":
    main()
