#!/usr/bin/env python3
"""The scenario step that reads 2D/3D world placement back as text.

`ui_report` answers "where are the Controls"; `spatial_report` answers the
questions that used to need a screenshot of the game world: is the player inside
the camera view, is it standing on the floor or buried in it, does the 3D scene
have a camera and a light at all, is the mesh behind the camera. Every assertion
here stands in for something a sighted caller would have read off that frame.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
RUNNER = REPO_ROOT / "skill/godot/scripts/debug/run_scenario.py"
DISPATCHER = REPO_ROOT / "skill/godot/scripts/core/dispatcher.gd"
TEMP_ROOTS: list[Path] = []

# Written into the throwaway copy of the fixture project, never into
# tests/fixtures — other modules assert on that project's file counts.
#
# The player's 24x40 collision box sits at y 156..196 and the floor's top edge
# is at y 196: touching exactly, which must NOT read as embedded.
WORLD_2D_SCENE = """[gd_scene load_steps=5 format=3]

[sub_resource type="PlaceholderTexture2D" id="Tex1"]
size = Vector2(32, 48)

[sub_resource type="RectangleShape2D" id="Shape1"]
size = Vector2(24, 40)

[sub_resource type="RectangleShape2D" id="Shape2"]
size = Vector2(400, 24)

[sub_resource type="PlaceholderTexture2D" id="Tex2"]
size = Vector2(64, 16)

[node name="World" type="Node2D"]

[node name="Player" type="CharacterBody2D" parent="."]
position = Vector2(200, 176)

[node name="Sprite2D" type="Sprite2D" parent="Player"]
texture = SubResource("Tex1")

[node name="CollisionShape2D" type="CollisionShape2D" parent="Player"]
shape = SubResource("Shape1")

[node name="Floor" type="StaticBody2D" parent="."]
position = Vector2(200, 208)

[node name="CollisionShape2D" type="CollisionShape2D" parent="Floor"]
shape = SubResource("Shape2")

[node name="Camera2D" type="Camera2D" parent="."]
position = Vector2(200, 150)
zoom = Vector2(2, 2)
offset = Vector2(0, -20)

[node name="HUD" type="CanvasLayer" parent="."]

[node name="Banner" type="Sprite2D" parent="HUD"]
position = Vector2(60, 24)
texture = SubResource("Tex2")

[node name="Hidden" type="Sprite2D" parent="."]
visible = false
position = Vector2(40, 40)
texture = SubResource("Tex2")
"""

# No camera, and the content runs well past a 640x360 viewport.
NO_CAMERA_2D_SCENE = """[gd_scene load_steps=2 format=3]

[sub_resource type="PlaceholderTexture2D" id="Tex1"]
size = Vector2(64, 64)

[node name="Wide" type="Node2D"]

[node name="Near" type="Sprite2D" parent="."]
position = Vector2(100, 100)
texture = SubResource("Tex1")

[node name="Far" type="Sprite2D" parent="."]
position = Vector2(2000, 100)
texture = SubResource("Tex1")
"""

LEVEL_2D_SCENE = """[gd_scene load_steps=3 format=3]

[sub_resource type="PlaceholderTexture2D" id="Tex1"]
size = Vector2(12, 20)

[sub_resource type="RectangleShape2D" id="Shape1"]
size = Vector2(10, 18)

[node name="Level" type="Node2D"]

[node name="Ground" type="TileMapLayer" parent="."]

[node name="Hero" type="CharacterBody2D" parent="."]
position = Vector2(56, 71)

[node name="CollisionShape2D" type="CollisionShape2D" parent="Hero"]
shape = SubResource("Shape1")

[node name="Sprite2D" type="Sprite2D" parent="Hero"]
texture = SubResource("Tex1")

[node name="Camera2D" type="Camera2D" parent="."]
position = Vector2(80, 48)
"""

BARE_3D_SCENE = """[gd_scene load_steps=2 format=3]

[sub_resource type="BoxMesh" id="Box1"]
size = Vector3(1, 2, 1)

[node name="Bare" type="Node3D"]

[node name="Crate" type="MeshInstance3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0)
mesh = SubResource("Box1")
"""

# Camera at (0, 2, 6) looking down -Z, so the crate at the origin is in view.
# The hero capsule's bottom is exactly on the ground's top face.
LEVEL_3D_SCENE = """[gd_scene load_steps=4 format=3]

[sub_resource type="BoxMesh" id="Box1"]
size = Vector3(1, 2, 1)

[sub_resource type="BoxShape3D" id="Shape1"]
size = Vector3(10, 1, 10)

[sub_resource type="CapsuleShape3D" id="Shape2"]
radius = 0.4
height = 1.8

[node name="Level3D" type="Node3D"]

[node name="Crate" type="MeshInstance3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0)
mesh = SubResource("Box1")

[node name="Ground" type="StaticBody3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -0.5, 0)

[node name="CollisionShape3D" type="CollisionShape3D" parent="Ground"]
shape = SubResource("Shape1")

[node name="Hero" type="CharacterBody3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 3, 0.9, 0)

[node name="CollisionShape3D" type="CollisionShape3D" parent="Hero"]
shape = SubResource("Shape2")

[node name="Camera3D" type="Camera3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 2, 6)
"""

OCCLUDED_3D_SCENE = """[gd_scene load_steps=4 format=3]

[sub_resource type="BoxMesh" id="Box1"]
size = Vector3(1, 2, 1)

[sub_resource type="BoxShape3D" id="Wall1"]
size = Vector3(6, 6, 0.5)

[sub_resource type="BoxMesh" id="Box2"]
size = Vector3(6, 6, 0.5)

[node name="Occluded" type="Node3D"]

[node name="Crate" type="MeshInstance3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0)
mesh = SubResource("Box1")

[node name="Wall" type="StaticBody3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1.5, 3)

[node name="Mesh" type="MeshInstance3D" parent="Wall"]
mesh = SubResource("Box2")

[node name="CollisionShape3D" type="CollisionShape3D" parent="Wall"]
shape = SubResource("Wall1")

[node name="Camera3D" type="Camera3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 2, 8)

[node name="Sun" type="DirectionalLight3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 0.7, 0.7, 0, -0.7, 0.7, 0, 5, 0)
"""

LIT_3D_SCENE = """[gd_scene load_steps=2 format=3]

[sub_resource type="BoxMesh" id="Box1"]
size = Vector3(1, 2, 1)

[node name="Lit" type="Node3D"]

[node name="Crate" type="MeshInstance3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0)
mesh = SubResource("Box1")

[node name="Camera3D" type="Camera3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 2, 6)

[node name="Sun" type="DirectionalLight3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 0.7, 0.7, 0, -0.7, 0.7, 0, 5, 0)
"""

AMBIENT_3D_SCENE = """[gd_scene load_steps=3 format=3]

[sub_resource type="BoxMesh" id="Box1"]
size = Vector3(1, 2, 1)

[sub_resource type="Environment" id="Env1"]
background_mode = 1
ambient_light_source = 2
ambient_light_color = Color(0.6, 0.6, 0.7, 1)
ambient_light_energy = 1.0

[node name="Ambient" type="Node3D"]

[node name="Crate" type="MeshInstance3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 0)
mesh = SubResource("Box1")

[node name="Camera3D" type="Camera3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 2, 6)

[node name="WorldEnvironment" type="WorldEnvironment" parent="."]
environment = SubResource("Env1")
"""


def has_godot() -> bool:
    return shutil.which("godot") is not None


def write_tile_atlas(path: Path) -> None:
    """A 32x16 RGBA PNG: a grey 16x16 tile beside a blue one."""
    import struct
    import zlib

    width, height = 32, 16
    rows = []
    for _y in range(height):
        row = bytearray()
        for x in range(width):
            row += bytes((120, 120, 120, 255) if x < 16 else (40, 90, 200, 255))
        rows.append(bytes(row))
    raw = b"".join(b"\x00" + row for row in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def workspace() -> Path:
    root = Path(tempfile.mkdtemp(prefix="godot-spatial-test-"))
    TEMP_ROOTS.append(root)
    project = root / "project"
    shutil.copytree(FIXTURE_ROOT, project)
    (project / "scenes/world2d.tscn").write_text(WORLD_2D_SCENE, encoding="utf-8")
    (project / "scenes/no_camera2d.tscn").write_text(NO_CAMERA_2D_SCENE, encoding="utf-8")
    (project / "scenes/level2d.tscn").write_text(LEVEL_2D_SCENE, encoding="utf-8")
    (project / "scenes/bare3d.tscn").write_text(BARE_3D_SCENE, encoding="utf-8")
    (project / "scenes/level3d.tscn").write_text(LEVEL_3D_SCENE, encoding="utf-8")
    (project / "scenes/occluded3d.tscn").write_text(OCCLUDED_3D_SCENE, encoding="utf-8")
    (project / "scenes/lit3d.tscn").write_text(LIT_3D_SCENE, encoding="utf-8")
    (project / "scenes/ambient3d.tscn").write_text(AMBIENT_3D_SCENE, encoding="utf-8")
    return root


def dispatch(project: Path, op: str, params: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER), op, json.dumps(params)],
        capture_output=True,
        text=True,
        check=False,
    )


def run_case(root: Path, scenario: dict, name: str = "scenario") -> tuple[subprocess.CompletedProcess[str], dict]:
    scenario_path = root / f"{name}.json"
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    result = subprocess.run(
        [
            "python3", str(RUNNER), str(root / "project"), str(scenario_path),
            "--pretty", "--log-file", str(root / f"{name}.log"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return result, json.loads(result.stdout)


def engine_log(root: Path, name: str = "scenario") -> str:
    return (root / f"{name}.log").read_text(encoding="utf-8")


def nodes_by_path(report: dict) -> dict[str, dict]:
    return {entry["path"]: entry for entry in report["nodes"]}


def findings_of(report: dict, finding_type: str) -> list[dict]:
    return [finding for finding in report["findings"] if finding["type"] == finding_type]


def paint_tile_level(root: Path) -> None:
    """Build a real TileSet with collision and paint an ASCII level with it."""
    project = root / "project"
    write_tile_atlas(project / "art/tiles.png")
    imported = subprocess.run(
        ["godot", "--headless", "--path", str(project), "--import"],
        capture_output=True, text=True, check=False,
    )
    assert imported.returncode == 0, imported.stdout + imported.stderr
    built = dispatch(project, "build_tileset", {
        "resource_path": "tilesets/world.tres",
        "tile_size": {"x": 16, "y": 16},
        "physics_layers": [{"collision_layer": 1, "collision_mask": 1}],
        "sources": [{"source_id": 0, "texture": "art/tiles.png", "tiles": "all",
                     "tile_defaults": {"collision": "full_cell"}}],
    })
    assert built.returncode == 0, built.stdout + built.stderr
    painted = dispatch(project, "paint_tilemap", {
        "scene_path": "scenes/level2d.tscn",
        "node_path": "root/Ground",
        "tile_set": "tilesets/world.tres",
        "ascii_map": {
            "legend": {"#": {"source_id": 0, "atlas_coords": {"x": 0, "y": 0}},
                       "~": {"source_id": 0, "atlas_coords": {"x": 1, "y": 0}},
                       ".": None},
            "rows": ["##########", "#........#", "#..~~~...#", "#........#", "#........#", "##########"],
            "origin": {"x": 0, "y": 0},
        },
    })
    assert painted.returncode == 0, painted.stdout + painted.stderr


def test_2d_report_measures_every_placeable_node() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "boot"}],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload["ok"] is True
    # No screenshot step, so the run stayed headless and captured no image.
    assert payload["screenshots"] == []

    report = payload["spatial_reports"][0]
    assert report["label"] == "boot"
    assert report["node_path"] == "."
    assert report["dimension"] == "2d"
    assert report["passed"] is True
    assert report["rect_format"] == "[x, y, width, height]"
    assert report["viewport"] == {"width": 640, "height": 360}
    assert report["truncated"] is False
    assert "ascii" not in report

    nodes = nodes_by_path(report)
    # A hidden node is left out by default, and so is a node with nothing to measure.
    assert set(nodes) == {
        "Player", "Player/Sprite2D", "Player/CollisionShape2D",
        "Floor", "Floor/CollisionShape2D", "Camera2D", "HUD/Banner",
    }
    # World rects come from the real metadata: texture size, shape size.
    assert nodes["Player/Sprite2D"]["rect"] == [184, 152, 32, 48]
    assert nodes["Player/CollisionShape2D"]["rect"] == [188, 156, 24, 40]
    # A CollisionObject2D is measured as the union of its own shapes.
    assert nodes["Player"]["rect"] == [188, 156, 24, 40]
    assert nodes["Player"]["kind"] == "shapes"
    assert nodes["Floor"]["rect"] == [0, 196, 400, 24]

    # zoom 2 + offset (0, -20) => the camera sees a 320x180 window of the world.
    assert report["camera"]["path"] == "Camera2D"
    assert report["camera"]["zoom"] == [2, 2]
    assert report["camera"]["center"] == [200, 130]
    assert report["camera"]["view_rect"] == [40, 40, 320, 180]
    assert report["view_rect"] == [40, 40, 320, 180]
    # ...and the screen rect is the world rect through that same transform.
    assert nodes["Player/Sprite2D"]["screen_rect"] == [288, 224, 64, 96]
    assert nodes["Player/Sprite2D"]["on_screen"] is True

    # A CanvasLayer child is screen space: its rect is not compared with the world.
    assert nodes["HUD/Banner"]["space"] == "screen"
    assert nodes["HUD/Banner"]["rect"] == nodes["HUD/Banner"]["screen_rect"] == [28, 16, 64, 16]
    assert nodes["Player"]["space"] == "world"
    # The camera is located but never judged against its own view.
    assert "on_screen" not in nodes["Camera2D"]
    assert report["counts"] == {"nodes": 7, "on_screen": 6, "off_screen": 0, "screen_space": 1, "findings": 0}
    assert report["findings"] == []

    log = engine_log(root)
    assert "[SCENARIO] spatial_report boot dim=2d nodes=7 on_screen=6 off_screen=0 screen_space=1 findings=0 camera=Camera2D" in log


def test_include_hidden_and_class_filter_scope_the_walk() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "hidden", "include_hidden": True},
            {"type": "spatial_report", "label": "sprites", "classes": ["Sprite2D"]},
            {"type": "spatial_report", "label": "scoped", "node_path": "Player"},
        ],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    hidden, sprites, scoped = payload["spatial_reports"]
    assert nodes_by_path(hidden)["Hidden"]["visible"] is False
    assert sorted(nodes_by_path(sprites)) == ["HUD/Banner", "Player/Sprite2D"]
    # Paths stay relative to the scene root even when node_path scopes the walk.
    assert sorted(nodes_by_path(scoped)) == ["Player", "Player/CollisionShape2D", "Player/Sprite2D"]


def test_expect_on_screen_and_fail_on_gate_the_run() -> None:
    root = workspace()
    # In view: reported, no finding, exit 0.
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "in-view",
                   "expect_on_screen": ["Player"], "fail_on": ["not_on_screen"]}],
        "assertions": [],
    }, "inview")
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload["spatial_reports"][0]["findings"] == []

    # 5000 px away: the finding fires, the scenario fails, and the run continues.
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "set_property", "node_path": "Player", "property": "position",
             "value": {"__type": "Vector2", "x": 5200, "y": 176}},
            {"type": "spatial_report", "label": "far", "expect_on_screen": ["Player"],
             "fail_on": ["not_on_screen"]},
            {"type": "log_marker", "message": "still-running"},
        ],
        "assertions": [],
    }, "far")
    assert result.returncode == 1, result.stdout + result.stderr
    assert payload["ok"] is False
    report = payload["spatial_reports"][0]
    assert report["passed"] is False
    missing = findings_of(report, "not_on_screen")
    assert [finding["path"] for finding in missing] == ["Player"]
    # The message names every number a caller cannot see for themselves.
    assert "[10296, 232, 48, 80]" in missing[0]["message"], missing[0]["message"]
    assert "[0, 0, 640, 360] viewport" in missing[0]["message"], missing[0]["message"]
    assert "the camera sees [40, 40, 320, 180]" in missing[0]["message"], missing[0]["message"]
    assert any(error.startswith("Spatial finding (not_on_screen) in far:") for error in payload["errors"])
    assert "[SCENARIO] still-running" in engine_log(root, "far")

    # Ungated, the same finding is reported without failing the run.
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "set_property", "node_path": "Player", "property": "position",
             "value": {"__type": "Vector2", "x": 5200, "y": 176}},
            {"type": "spatial_report", "label": "ungated", "expect_on_screen": ["Player"]},
        ],
        "assertions": [],
    }, "ungated")
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload["spatial_reports"][0]["passed"] is True
    assert len(findings_of(payload["spatial_reports"][0], "not_on_screen")) == 1


def test_embedded_in_static_ignores_a_body_resting_on_the_floor() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "resting", "fail_on": ["embedded_in_static"]},
            {"type": "set_property", "node_path": "Player", "property": "position",
             "value": {"__type": "Vector2", "x": 200, "y": 196}},
            {"type": "spatial_report", "label": "sunk", "fail_on": ["embedded_in_static"]},
        ],
        "assertions": [],
    })
    assert result.returncode == 1, result.stdout + result.stderr
    resting, sunk = payload["spatial_reports"]
    # Touching the floor exactly is standing on it, not being inside it.
    assert resting["findings"] == []
    assert resting["passed"] is True
    embedded = findings_of(sunk, "embedded_in_static")
    assert [finding["path"] for finding in embedded] == ["Player"]
    assert "Floor (StaticBody2D)" in embedded[0]["message"], embedded[0]["message"]
    assert sunk["passed"] is False


def test_no_camera_2d_is_only_reported_when_content_leaves_the_viewport() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/no_camera2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "wide", "expect_on_screen": ["Far"]}],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    assert report["camera"] == {}
    # With no camera the view is the raw viewport, so the far sprite is off screen.
    assert report["view_rect"] == [0, 0, 640, 360]
    assert nodes_by_path(report)["Near"]["on_screen"] is True
    assert nodes_by_path(report)["Far"]["on_screen"] is False
    assert len(findings_of(report, "no_camera_2d")) == 1
    assert len(findings_of(report, "not_on_screen")) == 1

    # The same scene inside the viewport reports no missing camera at all.
    result, payload = run_case(root, {
        "scene_path": "scenes/no_camera2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "set_property", "node_path": "Far", "property": "position",
             "value": {"__type": "Vector2", "x": 300, "y": 100}},
            {"type": "spatial_report", "label": "narrow"},
        ],
        "assertions": [],
    }, "narrow")
    assert result.returncode == 0, result.stdout + result.stderr
    assert payload["spatial_reports"][0]["findings"] == []


def test_ascii_map_draws_the_painted_tile_level() -> None:
    root = workspace()
    paint_tile_level(root)
    result, payload = run_case(root, {
        "scene_path": "scenes/level2d.tscn",
        "viewport_size": {"width": 320, "height": 180},
        "steps": [{"type": "spatial_report", "label": "level", "ascii": True,
                   "ascii_size": {"cols": 40, "rows": 16},
                   "expect_on_screen": ["Hero"],
                   "fail_on": ["not_on_screen", "embedded_in_static"]}],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    nodes = nodes_by_path(report)
    # 10 cells x 6 cells of 16 px, painted from the origin.
    assert nodes["Ground"]["rect"] == [0, 0, 160, 96]
    assert nodes["Ground"]["kind"] == "tiles"
    # Standing on a TileMapLayer's collision is not being embedded in it.
    assert findings_of(report, "embedded_in_static") == []

    rows = report["ascii"]
    assert len(rows) == 16
    assert all(len(row) == 40 for row in rows), [len(row) for row in rows]
    legend = report["ascii_legend"]
    ground_char = next(char for char, label in legend.items() if label.startswith("Ground "))
    filled = [row for row in rows if ground_char in row]
    # The map has the shape of the level that was painted, not of its bounding
    # box: the solid wall rows are full, the hollow rows are not.
    assert filled[0].count(ground_char) > filled[len(filled) // 2].count(ground_char)
    assert any(row.strip().startswith(ground_char) and " " in row.strip() for row in filled)
    assert "@" in legend and legend["@"].startswith("Camera2D ")
    hero_char = next(char for char, label in legend.items() if label.startswith("Hero/CollisionShape2D "))
    assert any(hero_char in row for row in rows)
    # Every legend symbol really appears on the map.
    drawing = "".join(rows)
    assert all(symbol in drawing for symbol in legend), legend

    log = engine_log(root)
    assert "[SCENARIO] spatial_report level ascii 40x16 bounds=" in log
    for row in rows:
        assert row in log, row


def test_ascii_bounds_and_size_are_honoured() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "content", "ascii": True,
             "ascii_bounds": "content", "ascii_size": {"cols": 24, "rows": 8}},
            {"type": "spatial_report", "label": "camera", "ascii": True,
             "ascii_bounds": "camera", "ascii_size": {"cols": 24, "rows": 8}},
            {"type": "spatial_report", "label": "clamped", "ascii": True,
             "ascii_size": {"cols": 5000, "rows": 5000}},
        ],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    content, camera, clamped = payload["spatial_reports"]
    for report in (content, camera):
        assert len(report["ascii"]) == 8
        assert all(len(row) == 24 for row in report["ascii"])
    # "camera" frames the view rect; "content" frames what is actually there.
    assert camera["ascii_bounds_rect"] != content["ascii_bounds_rect"]
    assert camera["ascii_bounds_rect"][2] >= camera["view_rect"][2]
    # An absurd size is clamped rather than accepted.
    assert len(clamped["ascii"]) <= 100
    assert all(len(row) <= 200 for row in clamped["ascii"])


def test_max_nodes_truncation_says_so() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "capped", "max_nodes": 3}],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    assert report["truncated"] is True
    assert report["total_nodes"] == 7
    assert report["counts"]["nodes"] == 3 == len(report["nodes"])
    assert "max_nodes 3 of 7" in report["truncation_note"]
    assert "max_nodes 3 of 7" in engine_log(root)


def test_expect_visible_reports_who_hid_the_node() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "set_property", "node_path": "Player", "property": "visible", "value": False},
            {"type": "spatial_report", "label": "hidden-player",
             "expect_visible": ["Player/Sprite2D"], "fail_on": ["invisible_expected"]},
        ],
        "assertions": [],
    })
    assert result.returncode == 1, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    invisible = findings_of(report, "invisible_expected")
    assert [finding["path"] for finding in invisible] == ["Player/Sprite2D"]
    # It names the ancestor that actually carries the visible = false.
    assert "Player carries the visible = false" in invisible[0]["message"], invisible[0]["message"]


def test_3d_reports_a_missing_camera_and_a_missing_light() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/bare3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "bare", "expect_on_screen": ["Crate"],
                   "fail_on": ["any"]}],
        "assertions": [],
    })
    assert result.returncode == 1, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    assert report["dimension"] == "3d"
    assert report["aabb_format"] == "[x, y, z, size_x, size_y, size_z]"
    assert report["camera"] == {}
    assert report["lighting"]["lit"] is False
    assert len(findings_of(report, "no_camera_3d")) == 1
    assert len(findings_of(report, "no_light_3d")) == 1
    # Without a camera nothing can be in view, and the message says why.
    frustum = findings_of(report, "not_in_frustum")
    assert len(frustum) == 1
    assert "no active Camera3D" in frustum[0]["message"]
    assert nodes_by_path(report)["Crate"]["aabb"] == [-0.5, 0, -0.5, 1, 2, 1]


def test_3d_frustum_and_behind_camera() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/level3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "looking-at-it", "ascii": True,
             "expect_on_screen": ["Crate", "Hero"],
             "fail_on": ["not_in_frustum", "behind_camera", "embedded_in_static"]},
            {"type": "set_property", "node_path": "Camera3D", "property": "rotation_degrees",
             "value": {"__type": "Vector3", "x": 0, "y": 180, "z": 0}},
            {"type": "spatial_report", "label": "looking-away", "expect_on_screen": ["Crate"]},
        ],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    facing, away = payload["spatial_reports"]

    nodes = nodes_by_path(facing)
    assert nodes["Crate"]["in_frustum"] is True
    assert nodes["Crate"]["behind_camera"] is False
    # Camera at (0, 2, 6) looking down -Z: the crate projects to the middle of
    # a 640x360 viewport, a little below the centre line.
    screen_x, screen_y = nodes["Crate"]["screen_pos"]
    assert abs(screen_x - 320) < 1, nodes["Crate"]
    assert 180 < screen_y < 280, nodes["Crate"]
    assert nodes["Crate"]["distance_to_camera"] > 6
    # The hero stands to the right of the crate, so it projects further right.
    assert nodes["Hero"]["screen_pos"][0] > screen_x
    # The capsule's bottom touches the ground's top face: resting, not embedded.
    assert findings_of(facing, "embedded_in_static") == []
    assert facing["camera"]["forward"] == [0, 0, -1]
    assert facing["camera"]["projection"] == "perspective"
    assert facing["camera"]["fov"] == 75
    assert "on_screen" not in nodes["Camera3D"]

    # The XZ map marks the camera and its facing.
    legend = facing["ascii_legend"]
    assert legend["@"].startswith("Camera3D ")
    assert any(label == "camera facing" for label in legend.values())
    assert facing["ascii_axes"] == "x right, z down (top-down XZ)"

    # Turned around, everything is behind the camera.
    assert nodes_by_path(away)["Crate"]["in_frustum"] is False
    assert nodes_by_path(away)["Crate"]["behind_camera"] is True
    assert "screen_pos" not in nodes_by_path(away)["Crate"]
    behind = findings_of(away, "behind_camera")
    assert [finding["path"] for finding in behind] == ["Crate"]
    assert "behind the camera at [0, 2, 6]" in behind[0]["message"], behind[0]["message"]
    assert away["counts"]["on_screen"] == 0


def test_3d_light_or_ambient_environment_clears_the_finding() -> None:
    root = workspace()
    for scene, expected_lights in (("lit3d", ["DirectionalLight3D"]), ("ambient3d", [])):
        result, payload = run_case(root, {
            "scene_path": f"scenes/{scene}.tscn",
            "viewport_size": {"width": 640, "height": 360},
            "steps": [{"type": "spatial_report", "label": scene, "expect_on_screen": ["Crate"],
                       "fail_on": ["any"]}],
            "assertions": [],
        }, scene)
        assert result.returncode == 0, result.stdout + result.stderr
        report = payload["spatial_reports"][0]
        assert report["findings"] == [], report["findings"]
        assert report["lighting"]["lit"] is True
        assert report["lighting"]["lights"] == expected_lights
        assert report["lighting"]["environment_light"] is (scene == "ambient3d")


def test_3d_embedded_body_is_reported() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/level3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "set_property", "node_path": "Hero", "property": "position",
             "value": {"__type": "Vector3", "x": 3, "y": 0.2, "z": 0}},
            {"type": "spatial_report", "label": "sunk", "fail_on": ["embedded_in_static"]},
        ],
        "assertions": [],
    })
    assert result.returncode == 1, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    embedded = findings_of(report, "embedded_in_static")
    assert [finding["path"] for finding in embedded] == ["Hero"]
    assert "Ground (StaticBody3D)" in embedded[0]["message"], embedded[0]["message"]


def test_check_occlusion_is_opt_in() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/occluded3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "default", "expect_on_screen": ["Crate"]},
            {"type": "spatial_report", "label": "checked", "check_occlusion": True,
             "expect_on_screen": ["Crate"], "fail_on": ["occluded"]},
        ],
        "assertions": [],
    })
    assert result.returncode == 1, result.stdout + result.stderr
    default, checked = payload["spatial_reports"]
    # The crate is in the frustum either way; only the opt-in ray sees the wall.
    assert nodes_by_path(default)["Crate"]["in_frustum"] is True
    assert default["findings"] == []
    occluded = findings_of(checked, "occluded")
    assert [finding["path"] for finding in occluded] == ["Crate"]
    assert "Wall (StaticBody3D) blocks" in occluded[0]["message"], occluded[0]["message"]


def test_ascii_camera_bounds_without_a_camera_still_draws() -> None:
    root = workspace()
    result, payload = run_case(root, {
        "scene_path": "scenes/bare3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [{"type": "spatial_report", "label": "nocam", "ascii": True,
                   "ascii_bounds": "camera", "ascii_size": {"cols": 20, "rows": 8}}],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    report = payload["spatial_reports"][0]
    # No camera means no frustum to frame, so it falls back to the content.
    assert report["ascii_bounds_rect"][2] > 0 and report["ascii_bounds_rect"][3] > 0
    assert len(report["ascii"]) == 8
    assert any("a" in row for row in report["ascii"]), report["ascii"]


def test_dimension_override_and_written_report_file() -> None:
    root = workspace()
    report_path = root / "reports/spatial.json"
    result, payload = run_case(root, {
        "scene_path": "scenes/level3d.tscn",
        "viewport_size": {"width": 640, "height": 360},
        "steps": [
            {"type": "spatial_report", "label": "as-2d", "dimension": "2d"},
            {"type": "spatial_report", "label": "written", "path": str(report_path)},
        ],
        "assertions": [],
    })
    assert result.returncode == 0, result.stdout + result.stderr
    as_2d, written = payload["spatial_reports"]
    # Forcing 2d on a 3D scene reports no 2D nodes rather than guessing.
    assert as_2d["dimension"] == "2d"
    assert as_2d["nodes"] == []
    assert written["dimension"] == "3d"
    assert written["file"] == str(report_path)
    assert json.loads(report_path.read_text(encoding="utf-8")) == written


def test_bad_input_is_rejected_with_the_legal_values() -> None:
    root = workspace()
    cases = [
        ({"type": "spatial_report", "node_path": "Nope"}, "spatial_report node not found: Nope"),
        ({"type": "spatial_report", "dimension": "2.5d"}, "dimension must be one of auto, 2d, 3d"),
        ({"type": "spatial_report", "ascii_bounds": "viewport"}, "ascii_bounds must be one of content, camera"),
        ({"type": "spatial_report", "fail_on": ["offscreen"]}, "unknown finding id 'offscreen'"),
        ({"type": "spatial_report", "fail_on": "any"}, "fail_on must be an array"),
        ({"type": "spatial_report", "expect_on_screen": ["Ghost"]}, "expects a node at 'Ghost'"),
        ({"type": "spatial_report", "expect_visible": ["Ghost"]}, "expects a node at 'Ghost'"),
        ({"type": "spatial_report", "embed_margin": 2.0}, "embed_margin must be zero or negative"),
    ]
    for index, (step, expected) in enumerate(cases):
        result, payload = run_case(root, {
            "scene_path": "scenes/world2d.tscn",
            "steps": [step],
            "assertions": [],
        }, f"bad{index}")
        assert result.returncode == 1, f"{step} should fail:\n{result.stdout}"
        assert payload["ok"] is False
        assert any(expected in error for error in payload["errors"]), (step, payload["errors"])
    # The unknown-id message lists every id that would have worked.
    _, payload = run_case(root, {
        "scene_path": "scenes/world2d.tscn",
        "steps": [{"type": "spatial_report", "fail_on": ["offscreen"]}],
        "assertions": [],
    }, "badlist")
    joined = " ".join(payload["errors"])
    for finding_type in ("not_on_screen", "embedded_in_static", "no_light_3d", "behind_camera"):
        assert finding_type in joined, joined


def test_spatial_report_does_not_force_a_rendered_window() -> None:
    sys.path.insert(0, str(REPO_ROOT / "skill/godot/scripts/debug"))
    from run_scenario import needs_rendering  # noqa: E402

    assert needs_rendering({"steps": [{"type": "spatial_report"}]}) is False


def cleanup() -> None:
    while TEMP_ROOTS:
        shutil.rmtree(TEMP_ROOTS.pop(), ignore_errors=True)


def main() -> None:
    if not has_godot():
        print("SKIP spatial_report tests (godot binary not found on PATH)")
        return
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    try:
        for test in tests:
            test()
        print(f"All {len(tests)} spatial_report tests passed.")
    finally:
        cleanup()


if __name__ == "__main__":
    sys.exit(main())
