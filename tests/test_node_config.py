#!/usr/bin/env python3
"""Integration tests for node configuration warnings and the physics-layer survey.

Godot's node configuration warnings (the editor's yellow triangles) come from
``Node::get_configuration_warnings()``, which is not bound outside the editor in
4.7 — a ``--script`` run cannot read a single one. ``core/node_config_rules.gd``
re-implements the high-signal subset over the *instantiated* tree; these tests
pin the triggers, the editor-parity wording, the ``root/...`` node paths, the
runnable ``fix`` strings (each one is applied and the warning must disappear),
the instanced/inherited de-duplication, and the zero-false-positive requirement
on the fixture project.

The log-parser tests are pure Python and run everywhere; the rest need a local
``godot`` (GODOT_BIN or ``godot`` on PATH) and skip with a notice without it.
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
SKILL_ROOT = REPO_ROOT / "skill/godot"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
DISPATCHER = SKILL_ROOT / "scripts/core/dispatcher.gd"
VALIDATE_PROJECT = SKILL_ROOT / "scripts/debug/validate_project.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

sys.path.insert(0, str(SKILL_ROOT / "scripts/debug"))
from godot_log_parser import parse_log  # noqa: E402


# --- scene sources ----------------------------------------------------------

BROKEN_2D = """[gd_scene format=3 uid="uid://cnodecfg00001"]

[node name="Level" type="Node2D"]

[node name="Player" type="CharacterBody2D" parent="."]

[node name="Enemy" type="CharacterBody2D" parent="."]

[node name="CollisionShape2D" type="CollisionShape2D" parent="Enemy"]

[node name="Loose" type="CollisionShape2D" parent="."]

[node name="Anim" type="AnimatedSprite2D" parent="."]

[node name="FX" type="GPUParticles2D" parent="."]

[node name="Scroll" type="ScrollContainer" parent="."]

[node name="A" type="Label" parent="Scroll"]
text = "a"

[node name="B" type="Label" parent="Scroll"]
text = "b"

[node name="Follow" type="PathFollow2D" parent="."]
"""

BROKEN_3D = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00002"]

[sub_resource type="BoxMesh" id="BoxMesh_1"]

[node name="World" type="Node3D"]

[node name="Ground" type="MeshInstance3D" parent="."]
mesh = SubResource("BoxMesh_1")
"""

# A CollisionShape2D as its own scene root: no warning, because a scene root has
# no parent of its own — whoever instantiates it decides where it lands.
SHAPE_PART = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00010"]

[sub_resource type="RectangleShape2D" id="R1"]

[node name="ShapePart" type="CollisionShape2D"]
shape = SubResource("R1")
"""

HITBOX = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00011"]

[sub_resource type="RectangleShape2D" id="R2"]

[node name="Hitbox" type="Area2D"]

[node name="CollisionShape2D" type="CollisionShape2D" parent="."]
shape = SubResource("R2")
"""

BODY_DIRECT = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00012"]

[ext_resource type="PackedScene" uid="uid://cnodecfg00010" path="res://scenes/shape_part.tscn" id="1"]

[node name="BodyDirect" type="CharacterBody2D"]

[node name="ShapePart" parent="." instance=ExtResource("1")]
"""

BODY_NESTED = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00013"]

[ext_resource type="PackedScene" uid="uid://cnodecfg00011" path="res://scenes/hitbox.tscn" id="1"]

[node name="BodyNested" type="CharacterBody2D"]

[node name="Hitbox" parent="." instance=ExtResource("1")]
"""

BASE_BROKEN = """[gd_scene format=3 uid="uid://cnodecfg00020"]

[node name="BaseBroken" type="CharacterBody2D"]

[node name="Sprite" type="Sprite2D" parent="."]
"""

DERIVED_BROKEN = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00021"]

[ext_resource type="PackedScene" uid="uid://cnodecfg00020" path="res://scenes/base_broken.tscn" id="1"]

[node name="BaseBroken" instance=ExtResource("1")]

[node name="Extra" type="Node2D" parent="."]
"""

LAYERS_LEVEL = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00030"]

[sub_resource type="RectangleShape2D" id="R1"]

[node name="Level" type="Node2D"]

[node name="Floor" type="StaticBody2D" parent="."]
collision_layer = 1
collision_mask = 0

[node name="Shape" type="CollisionShape2D" parent="Floor"]
shape = SubResource("R1")

[node name="Player" type="CharacterBody2D" parent="."]
collision_layer = 2
collision_mask = 9

[node name="Shape" type="CollisionShape2D" parent="Player"]
shape = SubResource("R1")

[node name="Blind" type="CharacterBody2D" parent="."]
collision_layer = 2
collision_mask = 0

[node name="Shape" type="CollisionShape2D" parent="Blind"]
shape = SubResource("R1")

[node name="Ghost" type="StaticBody2D" parent="."]
collision_layer = 0
collision_mask = 0

[node name="Shape" type="CollisionShape2D" parent="Ghost"]
shape = SubResource("R1")
"""

LAYER_NAMES = """
[layer_names]

2d_physics/layer_1="world"
2d_physics/layer_2="player"
2d_physics/layer_3="enemy"
2d_physics/layer_4="pickup"
"""

# A TileMapLayer floor occupies the layer its TileSet physics layer declares, so
# a player that masks it must not be reported as scanning an empty layer.
TILE_LEVEL = """[gd_scene load_steps=4 format=3 uid="uid://cnodecfg00040"]

[sub_resource type="RectangleShape2D" id="R1"]

[sub_resource type="TileSet" id="TS1"]
physics_layer_0/collision_layer = 1

[node name="TileLevel" type="Node2D"]

[node name="Ground" type="TileMapLayer" parent="."]
tile_set = SubResource("TS1")

[node name="Player" type="CharacterBody2D" parent="."]
collision_layer = 2
collision_mask = 1

[node name="Shape" type="CollisionShape2D" parent="Player"]
shape = SubResource("R1")
"""

# One scene per remaining rule id, so the whole table is covered by a single
# check_project run.
KITCHEN_SINK_2D = """[gd_scene load_steps=2 format=3 uid="uid://cnodecfg00050"]

[sub_resource type="SpriteFrames" id="SF1"]
animations = [{"frames": [], "loop": true, "name": &"idle", "speed": 5.0}]

[node name="Sink2D" type="Node2D"]

[node name="Poly" type="CollisionPolygon2D" parent="."]

[node name="Cast" type="ShapeCast2D" parent="."]

[node name="Parallax" type="ParallaxLayer" parent="."]

[node name="NavRegion" type="NavigationRegion2D" parent="."]

[node name="Tree" type="AnimationTree" parent="."]

[node name="Mod1" type="CanvasModulate" parent="."]

[node name="Mod2" type="CanvasModulate" parent="."]

[node name="Remote" type="RemoteTransform2D" parent="."]

[node name="Occluder" type="LightOccluder2D" parent="."]

[node name="Light" type="PointLight2D" parent="."]

[node name="SubCont" type="SubViewportContainer" parent="."]

[node name="Pin" type="PinJoint2D" parent="."]

[node name="Sync" type="MultiplayerSynchronizer" parent="."]
root_path = NodePath("Nope")

[node name="Spawner" type="MultiplayerSpawner" parent="."]

[node name="Rigid" type="RigidBody2D" parent="."]
scale = Vector2(2, 2)

[node name="RigidShape" type="CollisionShape2D" parent="Rigid"]

[node name="WrongAnim" type="AnimatedSprite2D" parent="."]
sprite_frames = SubResource("SF1")
animation = &"walk"

[node name="Sprite" type="Sprite2D" parent="."]

[node name="Tiles" type="TileMapLayer" parent="."]

[node name="Sound" type="AudioStreamPlayer2D" parent="."]

[node name="Btn" type="Button" parent="."]
"""

KITCHEN_SINK_3D = """[gd_scene format=3 uid="uid://cnodecfg00051"]

[node name="Sink3D" type="Node3D"]

[node name="Body" type="StaticBody3D" parent="."]
transform = Transform3D(2, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)

[node name="Poly3" type="CollisionPolygon3D" parent="Body"]

[node name="Cast3" type="ShapeCast3D" parent="."]

[node name="Nav3" type="NavigationRegion3D" parent="."]

[node name="Bad" type="Node" parent="."]

[node name="Agent3" type="NavigationAgent3D" parent="Bad"]

[node name="Env" type="WorldEnvironment" parent="."]

[node name="Wheel" type="VehicleWheel3D" parent="."]

[node name="Hinge" type="HingeJoint3D" parent="."]

[node name="Mesh" type="MeshInstance3D" parent="."]

[node name="Grid" type="GridMap" parent="."]

[node name="P3" type="GPUParticles3D" parent="."]

[node name="C3" type="CPUParticles3D" parent="."]
"""

NODE_CONFIG_LOG = """[INFO] Operation: check_project
WARNING: [node_config:body_without_shape] res://scenes/level.tscn::root/Player: This node has no shape, so it can't collide or interact with other objects. Consider adding a CollisionShape2D or CollisionPolygon2D as a child to define its shape.
   fix: add_node '{"scene_path":"res://scenes/level.tscn","parent_node_path":"root/Player","node_type":"CollisionShape2D","node_name":"CollisionShape2D"}'
WARNING: [node_config:path_follow_wrong_parent] res://scenes/level.tscn::root/Follow: PathFollow2D only works when set as a child of a Path2D node.
   fix: reparent_node '{"scene_path":"res://scenes/level.tscn","node_path":"root/Follow","new_parent_node_path":"root/Path2D"}'
{"checked":1}
"""


def main() -> None:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    suffix = "" if godot_available() else " (godot-dependent tests skipped)"
    print(f"All {len(tests)} node-config tests passed{suffix}.")


# --- log parser (no Godot needed) -------------------------------------------

def test_log_parser_files_node_config_warnings() -> None:
    report = parse_log(NODE_CONFIG_LOG)
    diagnostics = [d for d in report["diagnostics"] if d["category"] == "node_config"]
    assert len(diagnostics) == 2, report
    first = diagnostics[0]
    assert first["severity"] == "warning", first
    assert first["rule"] == "body_without_shape", first
    assert first["file"] == "res://scenes/level.tscn", first
    assert first["line"] is None, first
    assert first["node_path"] == "root/Player", first
    assert first["message"].startswith("This node has no shape"), first
    assert first["suggested_fix"].startswith("add_node '{"), first
    assert "res://scenes/level.tscn" in first["suggested_fix"], first
    second = diagnostics[1]
    assert second["rule"] == "path_follow_wrong_parent", second
    assert second["node_path"] == "root/Follow", second
    assert second["suggested_fix"].startswith("reparent_node '{"), second
    # The res:// paths inside the fix JSON must never be mined for a location.
    assert second["stack"] == [] and second["line"] is None, second
    assert report["counts"]["warnings"] == 2 and report["counts"]["errors"] == 0, report


def test_log_parser_leaves_ordinary_warnings_alone() -> None:
    log = (
        "WARNING: The local variable \"unused\" is declared but never used in the block.\n"
        "     at: GDScript::reload (res://scripts/main.gd:6)\n"
    )
    diag = parse_log(log)["diagnostics"][0]
    assert diag["category"] != "node_config", diag
    assert "rule" not in diag and "node_path" not in diag, diag
    assert diag["file"] == "res://scripts/main.gd" and diag["line"] == 6, diag


# --- rules ------------------------------------------------------------------

def test_every_broken_node_is_reported_once_with_the_editor_wording() -> None:
    if skip("test_every_broken_node_is_reported_once_with_the_editor_wording"):
        return
    with fixture_project() as project:
        write(project / "scenes/broken_2d.tscn", BROKEN_2D)
        write(project / "scenes/broken_3d.tscn", BROKEN_3D)
        result = dispatch_raw(project, "check_project", {})
        payload = last_json(result)

        by_key = {}
        for entry in payload["config_warnings"]:
            key = (entry["rule"], entry["node_path"])
            assert key not in by_key, f"reported twice: {key}"
            by_key[key] = entry

        expected = {
            ("body_without_shape", "root/Player"):
                "This node has no shape, so it can't collide or interact with other objects.\n"
                "Consider adding a CollisionShape2D or CollisionPolygon2D as a child to define its shape.",
            ("shape_without_resource", "root/Enemy/CollisionShape2D"):
                "A shape must be provided for CollisionShape2D to function. Please create a shape resource for it!",
            ("shape_wrong_parent", "root/Loose"):
                "CollisionShape2D only serves to provide a collision shape to a CollisionObject2D derived node.\n"
                "Please only use it as a child of Area2D, StaticBody2D, RigidBody2D, CharacterBody2D, etc. to give them a shape.",
            ("animated_sprite_without_frames", "root/Anim"):
                "A SpriteFrames resource must be created or set in the \"Sprite Frames\" property "
                "in order for AnimatedSprite2D to display frames.",
            ("particles_without_material", "root/FX"):
                "A material to process the particles is not assigned, so no behavior is imprinted.",
            ("path_follow_wrong_parent", "root/Follow"):
                "PathFollow2D only works when set as a child of a Path2D node.",
        }
        for key, message in expected.items():
            assert key in by_key, (key, sorted(by_key))
            entry = by_key[key]
            assert entry["message"] == message, entry
            assert entry["severity"] == "warning", entry
            assert entry["scene"] == "res://scenes/broken_2d.tscn", entry
            assert entry["node_type"], entry
            assert entry["fix"], entry

        scroll = by_key[("scroll_container_child_count", "root/Scroll")]
        assert scroll["message"].startswith("ScrollContainer is intended to work with a single child control."), scroll

        # Whole-scene hints: 3D content with nothing to look at it or light it.
        hints = {(e["rule"], e["scene"]) for e in payload["config_warnings"] if e["severity"] == "hint"}
        assert ("scene_3d_without_camera", "res://scenes/broken_3d.tscn") in hints, hints
        assert ("scene_3d_without_light", "res://scenes/broken_3d.tscn") in hints, hints

        assert payload["config_warning_count"] == 8, payload["config_warning_count"]
        assert payload["config_hint_count"] == 2, payload["config_hint_count"]

        # One WARNING line per warning, with the fix on an indented continuation.
        lines = [line for line in result.stdout.splitlines() if line.startswith("WARNING: [node_config:")]
        assert len(lines) == 8, lines
        assert all("::root/" in line or "::root:" in line for line in lines), lines
        parsed = parse_log(result.stdout)
        node_config = [d for d in parsed["diagnostics"] if d["category"] == "node_config"]
        assert len(node_config) == 8, node_config
        assert {d["file"] for d in node_config} == {"res://scenes/broken_2d.tscn"}, node_config
        assert all(d["suggested_fix"] for d in node_config), node_config


def test_each_fix_is_a_runnable_op_that_clears_its_warning() -> None:
    if skip("test_each_fix_is_a_runnable_op_that_clears_its_warning"):
        return
    with fixture_project() as project:
        write(project / "scenes/broken_2d.tscn", BROKEN_2D)
        before = dispatch(project, "check_project", {})
        fixable = {
            "body_without_shape", "shape_without_resource",
            "particles_without_material", "subviewport_container_without_viewport",
        }
        applied = 0
        for entry in before["config_warnings"]:
            if entry["rule"] not in fixable:
                continue
            operation, _, raw = entry["fix"].partition(" ")
            params = json.loads(raw.strip().strip("'"))
            dispatch_raw(project, operation, params)
            applied += 1
        assert applied >= 3, before["config_warnings"]

        after = dispatch(project, "check_project", {})
        still = {e["rule"] for e in after["config_warnings"]}
        assert not (fixable & still), sorted(still)


def test_the_whole_rule_table_fires() -> None:
    """Every remaining rule id, in one pass, with its severity."""
    if skip("test_the_whole_rule_table_fires"):
        return
    with fixture_project() as project:
        write(project / "scenes/sink_2d.tscn", KITCHEN_SINK_2D)
        write(project / "scenes/sink_3d.tscn", KITCHEN_SINK_3D)
        payload = dispatch(project, "check_project", {})
        seen = {(entry["rule"], entry["severity"]) for entry in payload["config_warnings"]}
        rules = {rule for rule, _ in seen}

        expected_warnings = {
            "collision_polygon_empty", "shape_wrong_parent", "shapecast_without_shape",
            "parallax_layer_wrong_parent", "navigation_region_without_mesh",
            "navigation_agent_wrong_parent", "animation_tree_without_root",
            "canvas_modulate_duplicate", "remote_transform_bad_path",
            "light_occluder_without_polygon", "point_light_without_texture",
            "subviewport_container_without_viewport", "joint_without_nodes",
            "multiplayer_synchronizer_without_config", "multiplayer_spawner_bad_path",
            "physics_body_scaled", "shape_without_resource", "animated_sprite_without_frames",
            "world_environment_without_environment", "vehicle_wheel_wrong_parent",
            "particles_without_material", "particles_without_draw_pass",
        }
        expected_hints = {
            "sprite_without_texture", "tilemap_layer_without_tileset",
            "gridmap_without_mesh_library", "audio_player_without_stream",
            "mesh_instance_without_mesh", "label_without_text",
            "animation_tree_without_player", "scene_3d_without_camera", "scene_3d_without_light",
        }
        assert expected_warnings <= rules, sorted(expected_warnings - rules)
        assert expected_hints <= rules, sorted(expected_hints - rules)
        for rule in expected_warnings:
            assert (rule, "warning") in seen, rule
        for rule in expected_hints:
            assert (rule, "hint") in seen, rule

        by_rule = {entry["rule"]: entry for entry in payload["config_warnings"]}
        # An AnimatedSprite2D whose `animation` names an animation the
        # SpriteFrames does not hold draws nothing; the message lists what exists.
        wrong = [e for e in payload["config_warnings"]
                 if e["rule"] == "animated_sprite_without_frames" and e["node_path"] == "root/WrongAnim"]
        assert wrong and "\"walk\"" in wrong[0]["message"] and "idle" in wrong[0]["message"], wrong
        assert by_rule["joint_without_nodes"]["message"].startswith("Joint is not connected to"), by_rule
        assert by_rule["physics_body_scaled"]["message"].startswith(
            ("Size changes to RigidBody2D", "With a non-uniform scale")), by_rule


def test_instanced_subscene_shapes_follow_the_engine() -> None:
    """The engine only counts a CollisionShape that is a *direct* child of the
    body, so an instanced shape scene counts and a shape buried one level deeper
    inside an instanced scene does not."""
    if skip("test_instanced_subscene_shapes_follow_the_engine"):
        return
    with fixture_project() as project:
        write(project / "scenes/shape_part.tscn", SHAPE_PART)
        write(project / "scenes/hitbox.tscn", HITBOX)
        write(project / "scenes/body_direct.tscn", BODY_DIRECT)
        write(project / "scenes/body_nested.tscn", BODY_NESTED)
        payload = dispatch(project, "check_project", {})
        reported = {(e["scene"], e["node_path"], e["rule"]) for e in payload["config_warnings"]}
        assert ("res://scenes/body_nested.tscn", "root", "body_without_shape") in reported, reported
        assert not any(scene == "res://scenes/body_direct.tscn" for scene, _, _ in reported), reported
        # A CollisionShape2D that *is* a scene root has no parent to be wrong about.
        assert not any(scene == "res://scenes/shape_part.tscn" for scene, _, _ in reported), reported
        assert not any(scene == "res://scenes/hitbox.tscn" for scene, _, _ in reported), reported


def test_inherited_and_instanced_scenes_do_not_double_report() -> None:
    if skip("test_inherited_and_instanced_scenes_do_not_double_report"):
        return
    with fixture_project() as project:
        write(project / "scenes/base_broken.tscn", BASE_BROKEN)
        write(project / "scenes/derived_broken.tscn", DERIVED_BROKEN)
        payload = dispatch(project, "check_project", {})
        bodies = [e for e in payload["config_warnings"] if e["rule"] == "body_without_shape"]
        assert len(bodies) == 1, bodies
        assert bodies[0]["scene"] == "res://scenes/base_broken.tscn", bodies


def test_clean_fixture_project_reports_nothing() -> None:
    if skip("test_clean_fixture_project_reports_nothing"):
        return
    with fixture_project() as project:
        payload = dispatch(project, "check_project", {})
        assert payload["config_warning_count"] == 0, payload["config_warnings"]
        assert payload["config_hint_count"] == 0, payload["config_warnings"]
        assert payload["config_warnings_enabled"] is True, payload
        assert payload["physics_layers"]["findings"] == [], payload["physics_layers"]


def test_config_warnings_and_instantiate_opt_out() -> None:
    if skip("test_config_warnings_and_instantiate_opt_out"):
        return
    with fixture_project() as project:
        write(project / "scenes/broken_2d.tscn", BROKEN_2D)

        off = dispatch(project, "check_project", {"config_warnings": False})
        assert off["config_warnings"] == [] and off["config_warnings_enabled"] is False, off
        assert "physics_layers" in off, off

        no_instantiate = dispatch(project, "check_project", {"instantiate": False})
        assert no_instantiate["config_warnings"] == [], no_instantiate
        assert no_instantiate["config_warnings_enabled"] is False, no_instantiate
        assert "physics_layers" not in no_instantiate, no_instantiate
        assert no_instantiate["failed_count"] == 0, no_instantiate

        no_layers = dispatch(project, "check_project", {"physics_layers": False})
        assert "physics_layers" not in no_layers, no_layers
        assert no_layers["config_warning_count"] > 0, no_layers


def test_inspect_scene_config_warnings() -> None:
    if skip("test_inspect_scene_config_warnings"):
        return
    with fixture_project() as project:
        write(project / "scenes/broken_2d.tscn", BROKEN_2D)

        quiet = dispatch(project, "inspect_scene", {"scene_path": "scenes/broken_2d.tscn"})
        assert "config_warnings" not in quiet, sorted(quiet)

        loud = dispatch(project, "inspect_scene", {
            "scene_path": "scenes/broken_2d.tscn", "include_properties": False, "config_warnings": True})
        rules = {e["rule"] for e in loud["config_warnings"]}
        assert "body_without_shape" in rules, rules
        assert loud["config_warning_count"] == 8, loud["config_warning_count"]
        assert loud["config_hint_count"] == 0, loud["config_warnings"]


# --- physics layers ---------------------------------------------------------

def test_physics_layer_survey_and_findings() -> None:
    if skip("test_physics_layer_survey_and_findings"):
        return
    with fixture_project() as project:
        append(project / "project.godot", LAYER_NAMES)
        write(project / "scenes/layers.tscn", LAYERS_LEVEL)
        report = dispatch(project, "check_project", {})["physics_layers"]

        layers = {entry["bit"]: entry for entry in report["2d"]["layers"]}
        assert layers[1]["name"] == "world", layers[1]
        assert layers[1]["occupied_by"] == ["res://scenes/layers.tscn::root/Floor"], layers[1]
        assert layers[1]["scanned_count"] == 1, layers[1]
        assert layers[2]["occupied_count"] == 2 and layers[2]["scanned_count"] == 0, layers[2]
        assert layers[4]["occupied_count"] == 0 and layers[4]["scanned_count"] == 1, layers[4]
        assert report["3d"]["layers"] == [], report["3d"]

        findings = {entry["rule"]: entry for entry in report["findings"]}
        assert set(findings) == {
            "mask_targets_empty_layer", "body_mask_zero", "body_layer_zero", "layer_never_scanned",
        }, sorted(findings)
        assert all(entry["severity"] == "hint" for entry in findings.values()), findings

        empty = findings["mask_targets_empty_layer"]
        assert empty["scene"] == "res://scenes/layers.tscn", empty
        assert empty["node_path"] == "root/Player", empty
        assert "4 (\"pickup\")" in empty["message"], empty["message"]
        # The fix drops only the dead bit and keeps the live one (1 | 8 -> 1).
        assert '"collision_mask":1}' in empty["fix"], empty["fix"]

        assert findings["body_mask_zero"]["node_path"] == "root/Blind", findings["body_mask_zero"]
        assert findings["body_layer_zero"]["node_path"] == "root/Ghost", findings["body_layer_zero"]
        assert findings["layer_never_scanned"]["scene"] == "res://scenes/layers.tscn", findings["layer_never_scanned"]
        assert "2 (\"player\")" in findings["layer_never_scanned"]["message"], findings["layer_never_scanned"]


def test_tileset_physics_layers_count_as_occupants() -> None:
    if skip("test_tileset_physics_layers_count_as_occupants"):
        return
    with fixture_project() as project:
        write(project / "scenes/tile_level.tscn", TILE_LEVEL)
        report = dispatch(project, "check_project", {})["physics_layers"]
        layers = {entry["bit"]: entry for entry in report["2d"]["layers"]}
        assert layers[1]["occupied_by"] == ["res://scenes/tile_level.tscn::root/Ground"], layers[1]
        rules = {entry["rule"] for entry in report["findings"]}
        assert "mask_targets_empty_layer" not in rules, report["findings"]


# --- validate_project -------------------------------------------------------

def test_validate_project_surfaces_and_gates_node_config() -> None:
    if skip("test_validate_project_surfaces_and_gates_node_config"):
        return
    with fixture_project() as project:
        clean = validate(project)
        assert clean["ok"] is True, clean["counts"]
        assert clean["node_config"]["ran"] is True, clean["node_config"]
        assert clean["node_config"]["counts"] == {"warnings": 0, "hints": 0}, clean["node_config"]

        write(project / "scenes/broken_2d.tscn", BROKEN_2D)
        write(project / "scenes/broken_3d.tscn", BROKEN_3D)
        report = validate(project)
        assert report["ok"] is True, report["counts"]
        assert report["counts"]["warnings"] >= 8, report["counts"]
        rules = {d["rule"] for d in report["diagnostics"] if d.get("category") == "node_config"}
        assert "body_without_shape" in rules and "path_follow_wrong_parent" in rules, sorted(rules)
        assert report["node_config"]["counts"]["warnings"] == 8, report["node_config"]
        hint_rules = {entry["rule"] for entry in report["node_config"]["hints"]}
        assert hint_rules == {"scene_3d_without_camera", "scene_3d_without_light"}, hint_rules

        strict = validate(project, "--warnings-as-errors", expected_returncode=1)
        assert strict["ok"] is False, strict["counts"]

        opted_out = validate(project, "--no-config-warnings")
        assert opted_out["ok"] is True, opted_out["counts"]
        assert opted_out["counts"]["warnings"] == 0, opted_out["counts"]
        assert opted_out["node_config"]["ran"] is False, opted_out["node_config"]
        # ... and opting out must not hide a real failure.
        strict_off = validate(project, "--no-config-warnings", "--warnings-as-errors")
        assert strict_off["ok"] is True, strict_off["counts"]


# --- helpers ----------------------------------------------------------------

def godot_available() -> bool:
    return shutil.which(GODOT_BIN) is not None


def skip(name: str) -> bool:
    if godot_available():
        return False
    print(f"SKIP {name} (no {GODOT_BIN} on PATH)")
    return True


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-nodecfg-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def last_json(result: subprocess.CompletedProcess[str]) -> dict:
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise AssertionError(f"No JSON payload.\n{result.stdout}\n{result.stderr}")


def dispatch(project: Path, operation: str, params: dict, expected_returncode: int = 0) -> dict:
    return last_json(dispatch_raw(project, operation, params, expected_returncode))


def dispatch_raw(project: Path, operation: str, params: dict,
                 expected_returncode: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [GODOT_BIN, "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params, separators=(",", ":"))],
        capture_output=True, text=True, check=False, timeout=180,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"{operation} returned {result.returncode}, expected {expected_returncode}."
            f"\n{result.stdout}\n{result.stderr}")
    return result


def validate(project: Path, *extra: str, expected_returncode: int = 0) -> dict:
    result = subprocess.run(
        ["python3", str(VALIDATE_PROJECT), str(project), *extra],
        capture_output=True, text=True, check=False, timeout=300,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"validate_project returned {result.returncode}, expected {expected_returncode}."
            f"\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}")
    return json.loads(result.stdout)


if __name__ == "__main__":
    main()
