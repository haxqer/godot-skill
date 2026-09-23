#!/usr/bin/env python3
"""Every `help` example is executed, not just key-checked.

`help '{"op":"X"}'` prints a `command` that SKILL.md promises "runs as-is", and
`help '{"check_examples":true}'` only proves that each key in the schema and the
example is a key the operation reads. It never ran one. That gap shipped a
`configure_control` example whose `theme_overrides` used a spelling the
implementation rejected, and it left 31 of 46 examples pointing at files that
exist in no project on earth — so nothing had ever proved their parameter
*shapes*.

This suite closes that loop:

- it builds one throw-away "example world" holding exactly what the catalog's
  examples name (`scenes/main.tscn` with `root/Player`, `scenes/menu.tscn` with
  `root/Panel/StartButton`, `art/player.png`, `audio/jump.wav`, a 3D kit, a
  TileSet, a MeshLibrary, ...). The layout is documented for readers in the
  catalog's own `_example_world` note, and this file is what keeps that note true;
- it asks `help` for every operation, asserts the printed example is byte-for-byte
  the catalog's, and runs the printed `command` itself (shlex-split, no shell) in
  a dependency-respecting order declared in PLAN below;
- every step asserts a postcondition — the node exists with that property, the
  file was written, the payload says so. Exit 0 is never accepted as proof;
- it runs one action of every documented `action_types` entry of scene_batch,
  resource_batch, project_batch, `draw_image.shapes` and
  `process_image.operations`, built from that schema's own documented keys;
- it runs `--help` for every `_tools` entry and the three cheap real commands;
- it runs the dispatcher commands in SKILL.md's "## Examples" section against the
  same world.

Set GODOT_SKILL_SCRIPTS to a copy of `skill/godot/scripts` to exercise a patched
catalog (breaking one example there must fail this suite with that op's name).
Needs a local `godot` CLI (GODOT_BIN or `godot` on PATH); skipped otherwise.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
SCRIPTS_ROOT = Path(os.environ.get("GODOT_SKILL_SCRIPTS", SKILL_ROOT / "scripts")).resolve()
DISPATCHER = SCRIPTS_ROOT / "core/dispatcher.gd"
CATALOG_PATH = SCRIPTS_ROOT / "core/op_examples.json"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
SKILL_MD = SKILL_ROOT / "SKILL.md"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# 0.25 s of 440 Hz stereo Vorbis. Godot writes no .import sidecar for an audio
# file it cannot decode, and set_import_options patches that sidecar — so the
# example needs a real stream, and stdlib cannot encode one. Same fixture as
# tests/test_audio.py.
def ogg_fixture() -> bytes:
    source = (REPO_ROOT / "tests/test_audio.py").read_text(encoding="utf-8")
    match = re.search(r"OGG_SINE_B64 = \((.*?)\n\)\n", source, re.S)
    assert match, ("tests/test_audio.py no longer defines OGG_SINE_B64; the set_import_options "
                   "example needs a decodable .ogg, so inline one here instead.")
    return base64.b64decode("".join(re.findall(r'"([^"]*)"', match.group(1))))


def godot_available() -> bool:
    return shutil.which(GODOT_BIN) is not None


def catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


class World:
    """The example-world project plus the dispatcher calls made against it."""

    def __init__(self, project: Path) -> None:
        self.project = project

    # -- running ------------------------------------------------------------
    def run(self, argv: list[str], expect: int = 0, label: str = "") -> subprocess.CompletedProcess[str]:
        result = subprocess.run(argv, capture_output=True, text=True, check=False,
                                timeout=300, stdin=subprocess.DEVNULL)
        if result.returncode != expect:
            raise AssertionError(
                f"{label or argv[0]} exited {result.returncode}, expected {expect}.\n"
                f"$ {' '.join(shlex.quote(part) for part in argv)}\n"
                f"{result.stdout[-3000:]}\n{result.stderr[-3000:]}")
        return result

    def dispatch(self, operation: str, params: dict, expect: int = 0) -> subprocess.CompletedProcess[str]:
        return self.run([GODOT_BIN, "--headless", "--path", str(self.project), "--script",
                         str(DISPATCHER), operation, json.dumps(params, separators=(",", ":"))],
                        expect=expect, label=operation)

    def payload(self, operation: str, params: dict, expect: int = 0) -> dict:
        return last_json(self.dispatch(operation, params, expect))

    def do_import(self) -> None:
        self.run([GODOT_BIN, "--headless", "--path", str(self.project), "--import"],
                 label="--import")

    # -- reading ------------------------------------------------------------
    def text(self, relative: str) -> str:
        path = self.project / relative
        assert path.is_file(), f"{relative} was not written into the example world"
        return path.read_text(encoding="utf-8", errors="replace")

    def exists(self, relative: str) -> bool:
        return (self.project / relative).exists()

    def size(self, relative: str) -> int:
        return (self.project / relative).stat().st_size


def last_json(result: subprocess.CompletedProcess[str]) -> dict:
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise AssertionError(f"no JSON payload.\n{result.stdout[-3000:]}\n{result.stderr[-2000:]}")


def node_block(scene_text: str, name: str) -> str:
    """The `[node name="X" ...]` header plus its property lines."""
    # `.*` rather than `[^\]]*`: a node line can carry groups=["actors"].
    match = re.search(rf'^\[node name="{re.escape(name)}".*\]$', scene_text, re.M)
    assert match, f'no node named "{name}" in:\n{scene_text}'
    rest = scene_text[match.end():]
    end = rest.find("\n[")
    return match.group(0) + (rest if end < 0 else rest[:end])


# --- writing the example world ---------------------------------------------

def png(path: Path, width: int, height: int, rows: list[bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + row for row in rows)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def flat(width: int, height: int, color: tuple[int, int, int, int]) -> list[bytes]:
    return [bytes(color) * width for _ in range(height)]


def write_assets(project: Path) -> None:
    """The files the examples read but no example creates."""
    (project / "scripts/main.gd").write_text(
        "extends Node2D\n\n@export var speed := 120.0\n", encoding="utf-8")
    (project / "autoload").mkdir(exist_ok=True)
    (project / "autoload/game_state.gd").write_text(
        "extends Node\n\nvar score := 0\n", encoding="utf-8")

    # art/player.png: a 10x12 two-tone figure at (3, 2) on a transparent canvas —
    # a flat fill would read back as "blank", which is not what a sprite looks like.
    player = []
    for y in range(16):
        row = bytearray()
        for x in range(16):
            if 3 <= x < 13 and 2 <= y < 14:
                row += bytes((255, 204, 170, 255) if y < 7 else (80, 160, 240, 255))
            else:
                row += bytes((0, 0, 0, 0))
        player.append(bytes(row))
    png(project / "art/player.png", 16, 16, player)
    # art/enemy.png: one opaque island, so collision_from_sprite traces a polygon.
    blob = []
    for y in range(16):
        row = bytearray()
        for x in range(16):
            inside = 3 <= x < 13 and 3 <= y < 13
            row += bytes((220, 60, 60, 255) if inside else (0, 0, 0, 0))
        blob.append(bytes(row))
    png(project / "art/enemy.png", 16, 16, blob)
    # art/sheet.png: five 16x16 cells, so the example's row 0 cols 0-3 and index 4 exist.
    sheet = []
    for y in range(16):
        row = bytearray()
        for cell in range(5):
            for x in range(16):
                opaque = 2 <= x < 14 and 2 <= y < 14
                row += bytes((40 + cell * 40, 200 - cell * 30, 120, 255) if opaque else (0, 0, 0, 0))
        sheet.append(bytes(row))
    png(project / "art/sheet.png", 80, 16, sheet)
    # art/tiles.png: two 16x16 tiles, so build_tileset exposes atlas (0,0) and (1,0).
    tiles = []
    for y in range(16):
        row = bytearray()
        for x in range(32):
            row += bytes((60, 140, 70, 255) if x < 16 else (120, 90, 60, 255))
        tiles.append(bytes(row))
    png(project / "art/tiles.png", 32, 16, tiles)
    # art/raw_hero.png: soft art on a flat background — the process_image cleanup input.
    raw = []
    for y in range(64):
        row = bytearray()
        for x in range(64):
            dx, dy = x - 32, y - 34
            row += bytes((200 - y // 3, 120 + x // 4, 90, 255) if dx * dx + dy * dy < 400
                         else (0, 255, 0, 255))
        raw.append(bytes(row))
    png(project / "art/raw_hero.png", 64, 64, raw)
    for index, tint in ((1, (80, 160, 240, 255)), (2, (100, 180, 255, 255))):
        png(project / f"art/player_idle/frame_{index}.png", 16, 16, flat(16, 16, tint))

    (project / "audio").mkdir(exist_ok=True)
    (project / "audio/bgm.ogg").write_bytes(ogg_fixture())
    subprocess.run([sys.executable, str(SKILL_ROOT / "scripts/assets/make_sfx.py"),
                    "--preset", "jump", "--out", str(project / "audio") + "/"],
                   capture_output=True, text=True, check=True, timeout=120)


def build_scenes(world: World) -> None:
    """The scenes the examples edit. Kept to what an example names: everything
    else is created by the examples themselves, in PLAN order."""
    # scenes/main.tscn — add_node adds root/Player, reparent_node moves it under
    # root/World, remove_node deletes root/Placeholder.
    world.dispatch("scene_batch", {
        "scene_path": "scenes/main.tscn", "create_if_missing": True,
        "root_node_type": "Node2D", "root_node_name": "Main",
        "actions": [
            {"type": "add_node", "node_type": "Node2D", "node_name": "World"},
            {"type": "add_node", "node_type": "Node2D", "node_name": "Placeholder"},
        ]})
    # scenes/player.tscn — build_animation registers "blink" on root/AnimationPlayer
    # and keys root/Sprite2D; SKILL.md's frames_dir example fills root/AnimatedSprite2D.
    world.dispatch("scene_batch", {
        "scene_path": "scenes/player.tscn", "create_if_missing": True,
        "root_node_type": "CharacterBody2D", "root_node_name": "Player",
        "actions": [
            {"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite2D"},
            {"type": "add_node", "node_type": "AnimatedSprite2D", "node_name": "AnimatedSprite2D"},
            {"type": "add_node", "node_type": "AnimationPlayer", "node_name": "AnimationPlayer"},
        ]})
    # scenes/enemy.tscn — build_animation_tree needs "idle"/"run" to already exist.
    world.dispatch("scene_batch", {
        "scene_path": "scenes/enemy.tscn", "create_if_missing": True,
        "root_node_type": "CharacterBody2D", "root_node_name": "Enemy",
        "actions": [
            {"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite2D"},
            {"type": "add_node", "node_type": "AnimationPlayer", "node_name": "AnimationPlayer"},
        ]})
    for clip in ("idle", "run"):
        world.dispatch("build_animation", {
            "animation_name": clip, "length": 0.4, "loop_mode": "linear",
            "scene_path": "scenes/enemy.tscn", "player_node_path": "root/AnimationPlayer",
            "tracks": [{"type": "value", "path": "Sprite2D:position", "keys": [
                {"time": 0.0, "value": {"__type": "Vector2", "x": 0, "y": 0}},
                {"time": 0.2, "value": {"__type": "Vector2", "x": 0, "y": -2}}]}]})
    world.dispatch("scene_batch", {
        "scene_path": "scenes/mob.tscn", "create_if_missing": True,
        "root_node_type": "Node2D", "root_node_name": "Mob",
        "actions": [{"type": "add_node", "node_type": "AnimatedSprite2D",
                     "node_name": "AnimatedSprite2D"}]})
    # scenes/kit.tscn — export_mesh_library takes Floor and Wall (ids 0 and 1);
    # gltf_export exports the whole kit.
    world.dispatch("scene_batch", {
        "scene_path": "scenes/kit.tscn", "create_if_missing": True,
        "root_node_type": "Node3D", "root_node_name": "Kit",
        "actions": [
            {"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Floor",
             "properties": {"mesh": {"__resource_type": "BoxMesh", "properties": {
                 "size": {"__type": "Vector3", "x": 2, "y": 0.2, "z": 2}}}}},
            {"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Wall",
             "properties": {"mesh": {"__resource_type": "BoxMesh", "properties": {
                 "size": {"__type": "Vector3", "x": 2, "y": 2, "z": 0.2}}},
                 "position": {"__type": "Vector3", "x": 0, "y": 1, "z": 0}}},
            {"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Ramp",
             "properties": {"mesh": {"__resource_type": "PrismMesh", "properties": {
                 "size": {"__type": "Vector3", "x": 2, "y": 1, "z": 2}}},
                 "position": {"__type": "Vector3", "x": 4, "y": 0, "z": 0}}},
        ]})
    # scenes/dungeon.tscn — paint_gridmap's GridMap (3D: a GridMap under a Node2D
    # level would be nonsense, which is why the example names its own scene).
    world.dispatch("scene_batch", {
        "scene_path": "scenes/dungeon.tscn", "create_if_missing": True,
        "root_node_type": "Node3D", "root_node_name": "Dungeon",
        "actions": [
            {"type": "add_node", "node_type": "GridMap", "node_name": "GridMap"},
            {"type": "add_node", "node_type": "Camera3D", "node_name": "Camera3D",
             "properties": {"position": {"__type": "Vector3", "x": 8, "y": 10, "z": 16}}},
            {"type": "add_node", "node_type": "DirectionalLight3D", "node_name": "Sun"},
        ]})
    # actors/enemy.tscn — collision_from_sprite traces root/Sprite2D;
    # instantiate_scene drops it into scenes/level.tscn.
    world.dispatch("scene_batch", {
        "scene_path": "actors/enemy.tscn", "create_if_missing": True,
        "root_node_type": "CharacterBody2D", "root_node_name": "Enemy",
        "actions": [{"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite2D",
                     "properties": {"texture": {"__resource": "res://art/enemy.png"}}}]})
    # props/crate.tscn — bake_collision's MeshInstance3D.
    world.dispatch("scene_batch", {
        "scene_path": "props/crate.tscn", "create_if_missing": True,
        "root_node_type": "Node3D", "root_node_name": "Crate",
        "actions": [{"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Mesh",
                     "properties": {"mesh": {"__resource_type": "BoxMesh", "properties": {
                         "size": {"__type": "Vector3", "x": 1, "y": 1, "z": 1}}}}}]})
    # proto/level.tscn — bake_csg's CSG root (is_root_shape) with real geometry.
    world.dispatch("scene_batch", {
        "scene_path": "proto/level.tscn", "create_if_missing": True,
        "root_node_type": "Node3D", "root_node_name": "Prototype",
        "actions": [
            {"type": "add_node", "node_type": "CSGCombiner3D", "node_name": "CSGCombiner3D"},
            {"type": "add_node", "parent_node_path": "root/CSGCombiner3D",
             "node_type": "CSGBox3D", "node_name": "Ground",
             "properties": {"size": {"__type": "Vector3", "x": 8, "y": 1, "z": 8}}},
            {"type": "add_node", "parent_node_path": "root/CSGCombiner3D",
             "node_type": "CSGBox3D", "node_name": "Pillar",
             "properties": {"size": {"__type": "Vector3", "x": 1, "y": 3, "z": 1},
                            "position": {"__type": "Vector3", "x": 2, "y": 2, "z": 0}}},
        ]})


def build_world(project: Path) -> World:
    shutil.copytree(FIXTURE_ROOT, project)
    world = World(project)
    write_assets(project)
    # Textures and audio must be imported before a .tscn/.tres may reference them
    # (load() of an unimported file fails in a fresh process).
    world.do_import()
    build_scenes(world)
    return world


# --- the run order ----------------------------------------------------------
# Examples share one project, so they have to run in an order that satisfies
# their dependencies: create_scene makes scenes/level.tscn before paint_tilemap
# paints it, build_theme writes theme/main.tres before inspect_resource reads it.
# Entries are ("op", name) for a catalog example and ("setup", name) for the few
# nodes an example needs but no example creates. Every catalog entry must appear
# here; test_plan_covers_every_catalog_entry fails when one does not.
PLAN: list[tuple[str, str]] = [
    ("op", "help"),                    # no project state at all
    ("op", "inspect_project"),         # read-only
    ("op", "audit_imports"),           # read-only, before any example writes an unimported file
    ("op", "inspect_image"),           # art/player.png
    ("op", "inspect_audio"),           # audio/jump.wav
    ("op", "draw_image"),              # writes art/hero.png
    ("op", "process_image"),           # art/raw_hero.png -> art/hero.png

    ("op", "create_scene"),            # writes scenes/level.tscn (must not exist yet)
    ("setup", "level_ground"),         # + root/Ground, the TileMapLayer paint_tilemap needs
    ("op", "build_tileset"),           # writes tilesets/world.tres
    ("op", "paint_tilemap"),           # needs the TileSet and root/Ground
    ("op", "inspect_tilemap"),         # reads back what paint_tilemap painted
    ("op", "instantiate_scene"),       # adds actors/enemy.tscn to the level
    ("op", "export_mesh_library"),     # scenes/kit.tscn -> meshlib/tiles.meshlib
    ("op", "paint_gridmap"),           # needs that MeshLibrary
    ("op", "gltf_export"),             # scenes/kit.tscn -> export/kit.glb

    ("op", "build_theme"),             # writes theme/main.tres
    ("op", "inspect_resource"),        # reads it back
    ("op", "build_animation"),         # writes anims/blink.tres + scenes/player.tscn
    ("op", "build_sprite_frames"),     # scenes/mob.tscn from art/sheet.png
    ("op", "build_animation_tree"),    # scenes/enemy.tscn, needs its idle/run clips
    ("op", "build_replication_config"),
    ("op", "bake_collision"),          # props/crate.tscn
    ("op", "bake_csg"),                # proto/level.tscn -> meshes/level.res
    ("op", "collision_from_sprite"),   # actors/enemy.tscn

    ("op", "scene_batch"),             # creates scenes/menu.tscn with root/Panel/StartButton
    ("op", "configure_control"),       # that button
    ("setup", "menu_quit_button"),     # a second button, so reorder_node has something to reorder
    ("op", "reorder_node"),            # StartButton to index 0
    ("op", "connect_signal"),          # pressed -> root._on_start_pressed
    ("op", "disconnect_signal"),       # and off again

    ("op", "add_node"),                # scenes/main.tscn root/Player
    ("op", "attach_script"),           # scripts/main.gd on the root
    ("op", "load_sprite"),             # first thing to give Player a texture
    ("op", "configure_node"),          # then z_index/groups/metadata/unique name
    ("op", "reparent_node"),           # root/Player -> root/World/Player
    ("op", "remove_node"),             # root/Placeholder
    ("op", "save_scene"),              # -> scenes/main_copy.tscn
    ("op", "get_uid"),
    ("op", "inspect_scene"),           # reads the finished scenes/main.tscn

    ("op", "resource_batch"),          # writes paths/patrol.tres
    ("op", "project_batch"),           # project.godot: setting, input action, autoload
    ("op", "setup_audio_buses"),
    ("op", "set_import_options"),      # audio/bgm.ogg.import
    ("op", "add_export_preset"),       # export_presets.cfg (not idempotent: runs once)
    ("op", "resave_resources"),
    ("op", "run_gdscript"),
    ("op", "check_project"),           # last: loads and instantiates the whole world
]


def setup_level_ground(world: World) -> None:
    world.dispatch("scene_batch", {"scene_path": "scenes/level.tscn", "actions": [
        {"type": "add_node", "node_type": "TileMapLayer", "node_name": "Ground"}]})


def setup_menu_quit_button(world: World) -> None:
    # Inserted before StartButton so reorder_node's "index": 0 actually moves it.
    world.dispatch("scene_batch", {"scene_path": "scenes/menu.tscn", "actions": [
        {"type": "add_node", "parent_node_path": "root/Panel", "node_type": "Button",
         "node_name": "QuitButton", "index": 0, "properties": {"text": "Quit"}}]})


SETUPS = {"level_ground": setup_level_ground, "menu_quit_button": setup_menu_quit_button}


# --- postconditions ----------------------------------------------------------
# One per catalog entry. Exit 0 proves nothing on its own: each of these reads
# back the thing the example claims to do — the node with that property, the file
# with that content, the payload with that count.

def after_help(world: World, payload: dict, result) -> None:
    assert payload["op"] == "add_node", payload
    assert payload["params"]["scene_path"].startswith("(required)"), payload["params"]
    assert payload["example"]["node_type"] == "Sprite2D", payload["example"]


def after_inspect_project(world: World, payload: dict, result) -> None:
    assert payload["engine"]["version"]["major"] == 4, payload["engine"]["version"]
    assert payload["settings"]["application/config/name"] == "GodotSkillFixture", payload["settings"]
    assert payload["files"]["total"] > 10, payload["files"]
    assert payload["files"]["paths"] == [], "include_files false must not list paths"


def after_audit_imports(world: World, payload: dict, result) -> None:
    # Everything the world ships has been imported, so a clean audit is the proof
    # that the op is reading real sidecars rather than reporting an empty walk.
    assert payload["ok"] is True, payload
    assert payload["issue_count"] == 0, payload["entries"]
    statuses = {entry["status"] for entry in payload["entries"]}
    assert statuses == {"ok"}, statuses
    assert len(payload["entries"]) >= 7, payload["counts"]


def after_inspect_image(world: World, payload: dict, result) -> None:
    assert payload["image_path"] == "res://art/player.png", payload
    assert (payload["width"], payload["height"]) == (16, 16), payload
    assert payload["blank"] is False and payload["unique_colors"] == 2, payload
    assert payload["content_bbox"] == {"x": 3, "y": 2, "w": 10, "h": 12}, payload
    # ascii_width 64 over a square image, aspect-corrected to half as many rows.
    assert len(payload["ascii"]) == 32, payload["ascii"]
    assert all(len(row) == 64 for row in payload["ascii"]), payload["ascii"]


def after_inspect_audio(world: World, payload: dict, result) -> None:
    assert payload["expect_passed"] is True and payload["expect_failures"] == [], payload
    assert {check["check"] for check in payload["expect_results"]} == {
        "not_silent", "no_clipping", "max_duration", "pitch_direction"}, payload["expect_results"]
    assert all(check["passed"] for check in payload["expect_results"]), payload["expect_results"]
    assert payload["duration_s"] < 0.4 and payload["pitch_direction"] == "rising", payload
    assert payload["envelope"], "envelope: true must produce the ASCII ramp"


def after_draw_image(world: World, payload: dict, result) -> None:
    assert payload["written"] is True and payload["output_path"] == "res://art/hero.png", payload
    # 8 authored columns, mirror_x doubles them.
    assert (payload["width"], payload["height"]) == (16, 16), payload
    assert payload["unique_colors"] >= 4, payload
    assert payload["needs_import"] is True, payload
    assert world.size("art/hero.png") > 0


def after_process_image(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["output_path"] == "res://art/hero.png", payload
    assert [step["type"] for step in payload["steps"]] == [
        "remove_background", "trim", "pixelate"], payload["steps"]
    assert payload["steps"][0]["detail"]["cleared_pixels"] > 1000, payload["steps"][0]
    assert payload["steps"][-1]["width"] == 32, payload["steps"][-1]
    assert payload["summary"]["width"] == 32, payload["summary"]


def after_create_scene(world: World, payload: dict, result) -> None:
    assert '[node name="Level" type="Node2D"' in world.text("scenes/level.tscn"), \
        world.text("scenes/level.tscn")


def after_build_tileset(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True, payload
    assert payload["source_count"] == 1 and payload["tiles_exposed"] == 2, payload
    assert payload["physics_layer_count"] == 1 and payload["custom_data_layer_count"] == 1, payload
    tileset = world.text("tilesets/world.tres")
    assert "TileSetAtlasSource" in tileset and "art/tiles.png" in tileset, tileset


def after_paint_tilemap(world: World, payload: dict, result) -> None:
    ground = node_block(world.text("scenes/level.tscn"), "Ground")
    assert "tile_map_data = PackedByteArray(" in ground, ground
    assert "tile_set = ExtResource(" in ground, ground


def after_inspect_tilemap(world: World, payload: dict, result) -> None:
    # 1 explicit cell + the 10-cell fill; the erase targets an unpainted cell.
    assert payload["cell_count"] == 11, payload
    assert payload["rows"] and any(char != "." for char in "".join(payload["rows"])), payload
    assert payload["legend"], payload


def after_instantiate_scene(world: World, payload: dict, result) -> None:
    level = world.text("scenes/level.tscn")
    assert "actors/enemy.tscn" in level, level
    block = node_block(level, "Enemy1")
    assert "instance=ExtResource(" in block, block
    assert "position = Vector2(320, 180)" in block, block


def after_export_mesh_library(world: World, payload: dict, result) -> None:
    assert "with 2 items" in result.stdout, result.stdout
    assert world.size("meshlib/tiles.meshlib") > 0


def after_paint_gridmap(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True, payload
    grid = node_block(world.text("scenes/dungeon.tscn"), "GridMap")
    assert "mesh_library = ExtResource(" in grid, grid
    assert "meshlib/tiles.meshlib" in world.text("scenes/dungeon.tscn")
    # cell_size is not asserted here: Vector3(2, 2, 2) is GridMap's engine default,
    # so ProjectSettings-style default stripping keeps it out of the .tscn.
    # 8x8 floor slab plus the single wall cell.
    counted = world.payload("inspect_tilemap", {
        "scene_path": "scenes/dungeon.tscn", "node_path": "root/GridMap"})
    assert counted["cell_count"] == 65, counted


def after_gltf_export(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["out"].endswith("export/kit.glb"), payload
    blob = (world.project / "export/kit.glb").read_bytes()
    assert blob[:4] == b"glTF", blob[:16]
    length = struct.unpack("<I", blob[12:16])[0]
    document = json.loads(blob[20:20 + length].decode("utf-8"))
    # The whole point of the op: real geometry, not an empty node graph.
    assert len(document.get("meshes", [])) == 3, document.get("meshes")
    assert document["buffers"][0]["byteLength"] > 0, document["buffers"]


def after_build_theme(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["type_list"] == ["Button", "HeaderLabel"], payload
    theme = world.text("theme/main.tres")
    assert "StyleBoxFlat" in theme and "default_font_size = 16" in theme, theme
    assert "Button/font_sizes/font_size = 16" in theme, theme
    assert "HeaderLabel/base_type" in theme, theme


def after_inspect_resource(world: World, payload: dict, result) -> None:
    assert payload["resource_type"] == "Theme", payload
    assert payload["resource_path"] == "res://theme/main.tres", payload
    assert payload["properties"]["Button/font_sizes/font_size"] == 16, payload["properties"]
    assert payload["properties"]["HeaderLabel/base_type"]["value"] == "Label", payload["properties"]
    assert payload["properties"]["default_font_size"] == 16, payload["properties"]
    assert payload["property_schema"] == [], "include_schema false must stay quiet"


def after_build_animation(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["track_count"] == 1, payload
    assert payload["attached_to_scene"] is True and payload["length"] == 0.8, payload
    clip = world.text("anims/blink.tres")
    assert 'tracks/0/path = NodePath("Sprite2D:modulate")' in clip, clip
    assert "loop_mode = 1" in clip, clip
    # The clip is embedded in the player's AnimationLibrary, not linked to the
    # standalone .tres: resource_save_path and scene_path are two separate outputs.
    player = world.text("scenes/player.tscn")
    assert '&"blink": SubResource(' in player, player
    assert "libraries/ = SubResource(" in node_block(player, "AnimationPlayer"), player


def after_build_sprite_frames(world: World, payload: dict, result) -> None:
    frames = world.text("anims/mob_frames.tres")
    assert '"name": &"idle"' in frames and '"name": &"attack"' in frames, frames
    assert frames.count("AtlasTexture") >= 5, frames
    assert "sprite_frames = ExtResource(" in node_block(
        world.text("scenes/mob.tscn"), "AnimatedSprite2D")


def after_build_animation_tree(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["state_count"] == 2, payload
    assert payload["transition_count"] >= 2, payload
    tree = node_block(world.text("scenes/enemy.tscn"), "AnimationTree")
    assert 'anim_player = NodePath("../AnimationPlayer")' in tree, tree
    scene = world.text("scenes/enemy.tscn")
    assert "AnimationNodeStateMachine" in scene and "AnimationNodeAnimation" in scene, scene


def after_build_replication_config(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["property_count"] == 2, payload
    config = world.text("net/player_repl.tres")
    assert "SceneReplicationConfig" in config, config
    assert ".:position" in config and ".:velocity" in config, config


def after_bake_collision(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["mode"] == "trimesh", payload
    crate = world.text("props/crate.tscn")
    assert 'type="StaticBody3D"' in crate and 'type="CollisionShape3D"' in crate, crate
    assert "ConcavePolygonShape3D" in crate, crate


def after_bake_csg(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["replaced"] is True, payload
    assert world.size("meshes/level.res") > 0
    baked = world.text("proto/level_baked.tscn")
    # The CSG node keeps its name but is now a MeshInstance3D carrying the baked
    # ArrayMesh inline (out_mesh is the separate standalone copy).
    assert '[node name="CSGCombiner3D" type="MeshInstance3D" parent="."' in baked, baked
    assert 'type="CSG' not in baked, "no CSG node may survive the bake"
    assert "mesh = SubResource(" in baked and "ArrayMesh" in baked, baked
    assert 'type="StaticBody3D"' in baked and 'type="CollisionShape3D"' in baked, baked
    assert 'type="CSGCombiner3D"' in world.text("proto/level.tscn"), \
        "save_path must leave the source scene alone"


def after_collision_from_sprite(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True, payload
    enemy = world.text("actors/enemy.tscn")
    assert 'type="CollisionPolygon2D"' in enemy, enemy
    assert "polygon = PackedVector2Array(" in enemy, enemy


def after_scene_batch(world: World, payload: dict, result) -> None:
    menu = world.text("scenes/menu.tscn")
    assert '[node name="Menu" type="Control"' in menu, menu
    assert '[node name="Panel" type="PanelContainer" parent="."' in menu, menu
    assert '[node name="StartButton" type="Button" parent="Panel"' in menu, menu
    assert 'text = "Start"' in menu, menu
    assert "scripts/menu_controller.gd" in menu, menu
    assert 'method="_on_start_pressed"' in menu, menu


def after_configure_control(world: World, payload: dict, result) -> None:
    button = node_block(world.text("scenes/menu.tscn"), "StartButton")
    assert "custom_minimum_size = Vector2(240, 64)" in button, button
    assert "size_flags_horizontal = 3" in button, button          # EXPAND_FILL
    assert "theme_override_font_sizes/font_size = 20" in button, button


def after_reorder_node(world: World, payload: dict, result) -> None:
    menu = world.text("scenes/menu.tscn")
    assert menu.index('name="StartButton"') < menu.index('name="QuitButton"'), \
        "index 0 must move StartButton in front of the button inserted before it"


def after_connect_signal(world: World, payload: dict, result) -> None:
    menu = world.text("scenes/menu.tscn")
    assert ('[connection signal="pressed" from="Panel/StartButton" to="." '
            'method="_on_start_pressed" binds= ["clicked"]]') in menu, menu


def after_disconnect_signal(world: World, payload: dict, result) -> None:
    assert "[connection " not in world.text("scenes/menu.tscn"), world.text("scenes/menu.tscn")


def after_add_node(world: World, payload: dict, result) -> None:
    block = node_block(world.text("scenes/main.tscn"), "Player")
    assert 'type="Sprite2D" parent="."' in block, block
    assert "position = Vector2(160, 96)" in block, block
    assert "texture = " not in block, "load_sprite is what gives Player its texture"


def after_attach_script(world: World, payload: dict, result) -> None:
    block = node_block(world.text("scenes/main.tscn"), "Main")
    assert "script = ExtResource(" in block and "speed = 220.0" in block, block
    assert "scripts/main.gd" in world.text("scenes/main.tscn")


def after_load_sprite(world: World, payload: dict, result) -> None:
    main = world.text("scenes/main.tscn")
    assert "art/player.png" in main, main
    assert "texture = ExtResource(" in node_block(main, "Player")


def after_configure_node(world: World, payload: dict, result) -> None:
    block = node_block(world.text("scenes/main.tscn"), "Player")
    assert 'groups=["actors"]' in block, block
    assert "z_index = 1" in block, block
    assert "metadata/spawn_id = 3" in block, block
    assert "unique_name_in_owner = true" in block, block


def after_reparent_node(world: World, payload: dict, result) -> None:
    assert '[node name="Player" type="Sprite2D" parent="World"' in world.text("scenes/main.tscn"), \
        world.text("scenes/main.tscn")


def after_remove_node(world: World, payload: dict, result) -> None:
    assert 'name="Placeholder"' not in world.text("scenes/main.tscn"), world.text("scenes/main.tscn")


def after_save_scene(world: World, payload: dict, result) -> None:
    copy = world.text("scenes/main_copy.tscn")
    assert '[node name="Main" type="Node2D"' in copy, copy
    assert '[node name="Player" type="Sprite2D" parent="World"' in copy, copy


def after_get_uid(world: World, payload: dict, result) -> None:
    assert payload["file"] == "res://scenes/main.tscn", payload
    assert payload["uidPath"] == "res://scenes/main.tscn.uid", payload
    assert payload["exists"] is False and "resave_resources" in payload["message"], payload


def after_inspect_scene(world: World, payload: dict, result) -> None:
    # inspect_scene spells the root "." (the node_path resolver takes both that
    # and the "root/..." form the editing ops document).
    paths = [node["path"] for node in payload["nodes"]]
    assert paths == [".", "./World", "./World/Player"], paths
    assert payload["node_count"] == 3, payload
    player = next(node for node in payload["nodes"] if node["path"] == "./World/Player")
    assert player["type"] == "Sprite2D", player
    assert player["properties"]["z_index"] == 1, player["properties"]
    assert payload["connection_count"] == 0, payload
    # "config_warnings": true is what adds those keys — the default run has none.
    assert isinstance(payload["config_warnings"], list), payload
    assert "config_hint_count" in payload, sorted(payload)
    default = world.payload("inspect_scene", {"scene_path": "scenes/main.tscn"})
    assert "config_warnings" not in default, sorted(default)


def after_resource_batch(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["actions_applied"] == 3, payload
    assert payload["resource_type"] == "Curve2D", payload
    curve = world.text("paths/patrol.tres")
    assert "point_count = 2" in curve, curve
    # Curve2D stores in/out handles beside each point; the second point is (200, 0).
    assert '"points": PackedVector2Array(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 200, 0)' in curve, curve
    # bake_interval 5.0 is Curve2D's engine default, so it never reaches the file:
    # read the stored value back the way the notes tell a caller to.
    stored = world.payload("inspect_resource", {"resource_path": "paths/patrol.tres"})
    assert stored["properties"]["bake_interval"] == 5.0, stored["properties"]


def after_project_batch(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["actions_applied"] == 4, payload
    assert world.exists("project.godot.bak")
    settings = world.text("project.godot")
    assert "viewport_width=640" in settings, settings
    assert 'jump=' in settings and "GameState=" in settings, settings
    fresh = world.payload("inspect_project", {})
    assert "jump" in fresh["input_actions"], fresh["input_actions"]
    jump = fresh["input_actions"]["jump"]
    assert abs(jump["deadzone"] - 0.2) < 1e-6, jump
    assert len(jump["events"]) == 1, jump
    assert jump["events"][0]["properties"]["physical_keycode"] == 32, jump["events"]
    assert fresh["autoloads"]["GameState"].endswith("autoload/game_state.gd"), fresh["autoloads"]


def after_setup_audio_buses(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["bus_count"] == 3, payload
    assert payload["buses"] == ["Master", "Music", "SFX"], payload["buses"]
    assert payload["project_setting_updated"] is True, payload
    layout = world.text("default_bus_layout.tres")
    assert "AudioEffectLowPassFilter" in layout and 'bus/2/name = &"SFX"' in layout, layout


def after_set_import_options(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["reimport_required"] is True, payload
    assert sorted(payload["options_applied"]) == ["loop", "loop_offset"], payload
    sidecar = world.text("audio/bgm.ogg.import")
    assert "loop=true" in sidecar, sidecar


def after_add_export_preset(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["verified"] is True, payload
    assert payload["platform"] == "Web" and payload["presets"] == ["Web"], payload
    assert payload["next"] and "export_project.py" in payload["next"][0], payload["next"]
    presets = world.text("export_presets.cfg")
    assert 'name="Web"' in presets and 'platform="Web"' in presets, presets
    assert 'export_path="../build/web/index.html"' in presets, presets


def after_resave_resources(world: World, payload: dict, result) -> None:
    assert payload["scene_errors"] == 0, payload
    assert payload["scenes_resaved"] > 10, payload
    assert payload["project_path"] == "res://", payload


def after_run_gdscript(world: World, payload: dict, result) -> None:
    assert payload["ok"] is True and payload["completed"] is True, payload
    assert payload["mode"] == "code" and payload["result_type"] == "Dictionary", payload
    assert payload["result"] == {"speed": 120.0, "on_floor": False}, payload


def after_check_project(world: World, payload: dict, result) -> None:
    assert payload["failed_count"] == 0, payload["failed"]
    assert payload["instantiate"] is True and payload["scenes_instantiated"] > 10, payload
    assert payload["counts"]["scripts"] >= 3 and payload["counts"]["resources"] >= 5, payload["counts"]
    assert payload["config_warnings_enabled"] is True, payload
    assert isinstance(payload["physics_layers"], dict) and "2d" in payload["physics_layers"], payload


POSTCONDITIONS = {name[len("after_"):]: function
                  for name, function in sorted(globals().items()) if name.startswith("after_")}


# --- tests -------------------------------------------------------------------

def test_plan_covers_every_catalog_entry() -> None:
    """Pure python: a new operation must be given a place in the run order and a
    postcondition, or it ships unproven."""
    documented = {name for name in catalog() if not name.startswith("_")}
    planned = [name for kind, name in PLAN if kind == "op"]
    assert len(planned) == len(set(planned)), "an operation is listed twice in PLAN"
    missing = sorted(documented - set(planned))
    assert not missing, (
        f"no place in PLAN for {missing}. Add ('op', '<name>') where its dependencies "
        f"are already satisfied, plus an after_<name>() postcondition.")
    stale = sorted(set(planned) - documented)
    assert not stale, f"PLAN runs {stale}, which op_examples.json no longer documents"
    unchecked = sorted(documented - set(POSTCONDITIONS))
    assert not unchecked, f"no after_<op>() postcondition for {unchecked}: exit 0 is not proof"
    extra = sorted(set(POSTCONDITIONS) - documented)
    assert not extra, f"after_{extra} has no catalog entry"
    for kind, name in PLAN:
        assert kind in ("op", "setup"), (kind, name)
        if kind == "setup":
            assert name in SETUPS, f"PLAN names setup {name}, which does not exist"


def test_example_world_note_is_documented() -> None:
    """Readers have to know what layout the examples assume, or they cannot copy
    them. The note lives beside the examples it describes."""
    note = catalog().get("_example_world")
    assert isinstance(note, str) and len(note) > 200, "op_examples.json needs an _example_world note"
    for path in ("scenes/main.tscn", "scenes/menu.tscn", "scenes/level.tscn", "art/player.png",
                 "audio/jump.wav", "scenes/kit.tscn", "scenes/dungeon.tscn"):
        assert path in note, f"_example_world does not mention {path}"
    assert "tests/test_help_examples.py" in note, "the note must point at what keeps it true"


def run_every_example(world: World) -> None:
    """The whole point: ask help for each operation and run what it printed."""
    entries = catalog()
    for kind, name in PLAN:
        if kind == "setup":
            SETUPS[name](world)
            continue
        try:
            printed = last_json(world.dispatch("help", {"op": name}))
            # help's example and the catalog's must never drift apart.
            assert printed["example"] == entries[name]["example"], (
                f"help prints a different example than op_examples.json holds:\n"
                f"{printed['example']}\n{entries[name]['example']}")
            command = printed["command"]
            marker = f" {name} '"
            assert command.startswith("godot --headless --path ") and marker in command, command
            inlined = json.loads(command[command.index(marker) + len(marker):-1])
            assert inlined == printed["example"], (inlined, printed["example"])

            argv = shlex.split(command)
            assert argv[0] == "godot", argv
            argv[0] = GODOT_BIN
            result = world.run(argv, label=f"{name} (the command help prints)")
            payload = None
            for line in reversed(result.stdout.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    payload = json.loads(line)
                    break
            POSTCONDITIONS[name](world, payload, result)
        except AssertionError as failure:
            raise AssertionError(f"{name}: {failure}") from failure


def test_every_catalog_example_runs_against_the_example_world(world: World) -> None:
    run_every_example(world)


# --- every documented action type, built from its own documented keys ---------
# check_examples proves an action_types key is a key the implementation *reads*.
# It cannot prove the implementation accepts the documented *shape*, so each type
# below is run for real, with as many of its documented keys as can coexist.

SHAPE_ACTIONS = [
    {"type": "rect", "x": 0, "y": 0, "width": 32, "height": 8, "color": "#1a1c2c"},
    {"type": "rect_outline", "x": 0, "y": 0, "width": 32, "height": 32,
     "color": "#f4f4f4", "thickness": 1},
    {"type": "circle", "x": 8, "y": 20, "radius": 5, "color": "#ef7d57", "filled": True},
    {"type": "circle", "x": 24, "y": 20, "radius": 5, "color": "#ef7d57",
     "filled": False, "thickness": 2},
    {"type": "ellipse", "x": 4, "y": 10, "width": 10, "height": 6,
     "color": "#38b764", "filled": True},
    {"type": "ellipse", "x": 18, "y": 10, "width": 10, "height": 6,
     "color": "#38b764", "filled": False, "thickness": 1},
    {"type": "line", "from": [0, 31], "to": [31, 31], "color": "#333c57", "thickness": 1},
    {"type": "polygon", "points": [[2, 2], [10, 2], [6, 8]], "color": "#a7f070",
     "filled": True},
    {"type": "polygon", "points": [[20, 2], [28, 2], [24, 8]], "color": "#a7f070",
     "filled": False, "thickness": 1},
    {"type": "pixel", "x": 16, "y": 16, "color": "#ffcd75"},
    {"type": "pixels", "points": [[1, 16], [2, 16], [3, 16]], "color": "#ffcd75"},
    {"type": "gradient_rect", "x": 0, "y": 24, "width": 32, "height": 4,
     "colors": ["#1a1c2c", "#41a6f6"], "direction": "horizontal", "steps": 4},
    {"type": "checker", "x": 0, "y": 28, "width": 32, "height": 3,
     "colors": ["#8b9bb4", "#5a6988"], "cell": 2},
    {"type": "noise", "x": 0, "y": 8, "width": 32, "height": 2,
     "colors": ["#63c74d", "#265c42"], "seed": 7, "density": 0.5},
    {"type": "text", "x": 1, "y": 1, "text": "OK", "color": "#ffffff",
     "scale": 1, "spacing": 1},
]

# Two pipelines: remove_background refuses to run on art another step already
# made transparent, so the colour-keying and the geometry types are kept apart.
CLEANUP_OPERATIONS = [
    {"type": "crop", "x": 0, "y": 0, "width": 48, "height": 48},
    {"type": "remove_background", "tolerance": 0.08, "color": "#00ff00"},
    {"type": "trim", "padding": 1, "color": "#00ff00", "tolerance": 0.05},
    {"type": "resize", "width": 32, "filter": "nearest"},
    {"type": "quantize", "max_colors": 8},
    {"type": "pixelate", "target_width": 16, "mode": "mode", "palette_name": "pico8",
     "alpha_threshold": 0.5, "scale": 1},
    {"type": "alpha_threshold", "threshold": 0.5},
    {"type": "outline", "color": "#000000", "corners": True, "threshold": 0.5},
]

GEOMETRY_OPERATIONS = [
    {"type": "replace_color", "from": "#00ff00", "to": None, "tolerance": 0.1},
    {"type": "flip_h"},
    {"type": "flip_v"},
    {"type": "rotate90", "turns": 1},
    {"type": "pad", "multiple": 16, "anchor": "center", "color": None},
    {"type": "tile", "columns": 2, "rows": 2},
    {"type": "nine_patch_margins", "min_band": 2},
]


def coverage_draw_image(world: World) -> set[str]:
    payload = world.payload("draw_image", {
        "output_path": "coverage/shapes.png", "width": 32, "height": 32,
        "background": "#181425", "shapes": SHAPE_ACTIONS, "overwrite": True,
        "describe": True, "ascii": False})
    assert payload["written"] is True and (payload["width"], payload["height"]) == (32, 32), payload
    assert payload["unique_colors"] >= 8, payload
    return {shape["type"] for shape in SHAPE_ACTIONS}


def coverage_process_image(world: World) -> set[str]:
    cleanup = world.payload("process_image", {
        "input_path": "art/raw_hero.png", "output_path": "coverage/pipeline.png",
        "operations": CLEANUP_OPERATIONS, "describe": True, "ascii": False})
    assert cleanup["ok"] is True and len(cleanup["steps"]) == len(CLEANUP_OPERATIONS), cleanup["steps"]
    assert cleanup["steps"][-1]["type"] == "outline", cleanup["steps"][-1]
    geometry = world.payload("process_image", {
        "input_path": "art/raw_hero.png", "output_path": "coverage/geometry.png",
        "operations": GEOMETRY_OPERATIONS, "describe": True, "ascii": False})
    assert geometry["ok"] is True and len(geometry["steps"]) == len(GEOMETRY_OPERATIONS), geometry["steps"]
    assert geometry["steps"][-1]["type"] == "nine_patch_margins", geometry["steps"][-1]
    packed = world.payload("process_image", {
        "input_paths": ["art/player_idle"], "output_dir": "coverage/packed",
        "operations": [{"type": "pack_frames", "layout": "horizontal", "columns": 2,
                        "separation": 0, "name": "sheet"}], "ascii": False})
    assert packed["ok"] is True and packed["output_count"] == 1, packed
    assert packed["grid"]["cell_width"] == 16, packed["grid"]
    split = world.payload("process_image", {
        "input_path": "art/sheet.png", "output_dir": "coverage/frames",
        "operations": [{"type": "split_sheet", "cell_width": 16, "cell_height": 16,
                        "margin_x": 0, "margin_y": 0, "separation_x": 0, "separation_y": 0,
                        "prefix": "cell_", "start_index": 1, "digits": 2,
                        "skip_empty": False}], "ascii": False})
    assert split["output_count"] == 5, split
    assert world.exists("coverage/frames/cell_01.png"), sorted(
        path.name for path in (world.project / "coverage/frames").iterdir())
    return ({operation["type"] for operation in CLEANUP_OPERATIONS}
            | {operation["type"] for operation in GEOMETRY_OPERATIONS}
            | {"pack_frames", "split_sheet"})


def coverage_resource_batch(world: World) -> set[str]:
    style = world.payload("resource_batch", {
        "resource_path": "coverage/panel.tres", "create_if_missing": True,
        "resource_type": "StyleBoxFlat", "actions": [
            {"type": "set_properties", "properties": {"bg_color": "#2a2a2a"}},
            {"type": "set_indexed_properties", "properties": {"shadow_offset:x": 4.0}},
            {"type": "set_metadata", "metadata": {"obsolete": 1, "author": "coverage"}},
            {"type": "remove_metadata", "names": ["obsolete"]},
            {"type": "set_resource_name", "resource_name": "CoveragePanel"},
            {"type": "call_method", "method": "set_corner_radius_all", "args": [6],
             "expect_ok": False},
        ]})
    assert style["actions_applied"] == 6, style
    written = world.text("coverage/panel.tres")
    assert "shadow_offset = Vector2(4, 0)" in written, written
    assert "corner_radius_top_left = 6" in written, written
    assert 'resource_name = "CoveragePanel"' in written and "obsolete" not in written, written
    assert 'metadata/author = "coverage"' in written, written

    navigation_2d = world.payload("resource_batch", {
        "resource_path": "coverage/nav_2d.tres", "create_if_missing": True,
        "resource_type": "NavigationPolygon", "actions": [
            {"type": "bake_navmesh",
             "traversable_outlines": [[[0, 0], [256, 0], [256, 256], [0, 256]]],
             "obstruction_outlines": [[[64, 64], [128, 64], [128, 128], [64, 128]]]}]})
    assert navigation_2d["ok"] is True, navigation_2d
    baked_2d = world.text("coverage/nav_2d.tres")
    # Four polygons: the square minus the obstruction hole.
    assert "polygons = Array[PackedInt32Array](" in baked_2d, baked_2d
    assert baked_2d.count("PackedInt32Array(") == 4, baked_2d

    navigation_3d = world.payload("resource_batch", {
        "resource_path": "coverage/nav_3d.tres", "create_if_missing": True,
        "resource_type": "NavigationMesh", "actions": [
            {"type": "bake_navmesh",
             "faces": [[0, 0, 0], [4, 0, 0], [4, 0, 4], [0, 0, 0], [4, 0, 4], [0, 0, 4]],
             "source_meshes": [{"mesh": "res://meshes/level.res"}]}]})
    assert navigation_3d["ok"] is True, navigation_3d
    assert "vertices" in world.text("coverage/nav_3d.tres"), world.text("coverage/nav_3d.tres")
    return {"set_properties", "set_indexed_properties", "set_metadata", "remove_metadata",
            "set_resource_name", "call_method", "bake_navmesh"}


def coverage_project_batch(world: World) -> set[str]:
    actions = [
        {"type": "set_setting", "name": "display/window/size/viewport_height", "value": 360},
        {"type": "clear_setting", "name": "display/window/size/viewport_height"},
        {"type": "add_input_action", "action_name": "coverage", "deadzone": 0.4, "replace": True},
        {"type": "add_input_event", "action_name": "coverage",
         "event": {"__resource_type": "InputEventKey", "properties": {"physical_keycode": 65}}},
        {"type": "remove_input_event", "action_name": "coverage", "event_index": 0},
        {"type": "remove_input_action", "action_name": "coverage"},
        {"type": "add_autoload", "autoload_name": "CoverageState",
         "path": "autoload/game_state.gd", "singleton": True},
        {"type": "remove_autoload", "autoload_name": "CoverageState"},
        {"type": "set_layer_name", "layer_type": "2d_physics", "layer": 3, "layer_name": "enemies"},
        {"type": "set_main_scene", "scene_path": "scenes/main.tscn"},
        {"type": "add_translation", "path": "i18n/game.en.translation"},
        {"type": "remove_translation", "path": "i18n/game.en.translation"},
        {"type": "set_shader_global", "name": "wind_dir", "global_type": "color",
         "value": "#ff0000"},
        {"type": "clear_shader_global", "name": "wind_dir"},
    ]
    payload = world.payload("project_batch", {
        "actions": actions, "backup_path": "coverage/project.godot.bak"})
    assert payload["ok"] is True and payload["actions_applied"] == len(actions), payload
    settings = world.text("project.godot")
    assert "2d_physics/layer_3=\"enemies\"" in settings, settings
    assert "main_scene=\"res://scenes/main.tscn\"" in settings, settings
    assert "coverage=" not in settings and "CoverageState=" not in settings, settings
    assert "wind_dir" not in settings, settings
    assert world.exists("coverage/project.godot.bak")
    return {action["type"] for action in actions}


def coverage_scene_batch(world: World) -> set[str]:
    two_d = [
        {"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite2D"},
        {"type": "load_sprite", "node_path": "root/Sprite2D", "texture_path": "art/enemy.png"},
        {"type": "collision_from_sprite", "node_path": "root/Sprite2D",
         "texture": "art/enemy.png", "alpha_threshold": 0.1, "epsilon": 2.0,
         "one_way": False, "centered": True, "offset": {"x": 0, "y": 0},
         "collision_name": "CollisionPolygon2D"},
        {"type": "add_node", "node_type": "AnimatedSprite2D", "node_name": "AnimatedSprite2D"},
        {"type": "build_sprite_frames", "node_path": "root/AnimatedSprite2D",
         "spritesheet": "art/sheet.png", "grid": {"cell_width": 16, "cell_height": 16},
         "animations": [{"name": "idle", "fps": 6, "loop": True,
                         "frames": [{"row": 0, "cols": [0, 1]}]}]},
        {"type": "add_node", "node_type": "TileMapLayer", "node_name": "Ground"},
        {"type": "paint_tilemap", "node_path": "root/Ground",
         "tile_set": "tilesets/world.tres", "clear": True,
         "cells": [{"coords": {"x": 0, "y": 0}, "source_id": 0,
                    "atlas_coords": {"x": 0, "y": 0}, "alternative": 0}],
         "fills": [{"from": {"x": 0, "y": 1}, "to": {"x": 3, "y": 1}, "source_id": 0,
                    "atlas_coords": {"x": 1, "y": 0}}],
         "erase": [{"x": 3, "y": 1}],
         "ascii_map": {"legend": {"#": {"source_id": 0, "atlas_coords": {"x": 0, "y": 0}},
                                  ".": None},
                       "rows": ["##", "#."], "origin": {"x": 0, "y": 4},
                       "erase_unlisted": False}},
        {"type": "add_node", "node_type": "Control", "node_name": "Hud"},
        {"type": "configure_control", "node_path": "root/Hud", "layout_preset": "FULL_RECT",
         "size_flags_horizontal": "EXPAND_FILL",
         "theme_overrides": {"colors": {"font_color": "#ffffff"}}},
        {"type": "configure_node", "node_path": "root/Hud", "properties": {"visible": True},
         "groups_add": ["hud"], "metadata": {"layer": 2}, "unique_name_in_owner": True},
        {"type": "attach_script", "node_path": "root/Hud",
         "script_path": "scripts/menu_controller.gd",
         "script_properties": {"menu_title": "Coverage"}},
        {"type": "add_node", "parent_node_path": "root/Hud", "node_type": "Button",
         "node_name": "StartButton", "properties": {"text": "Start"}},
        {"type": "connect_signal", "node_path": "root/Hud/StartButton", "signal_name": "pressed",
         "target_node_path": "root/Hud", "method_name": "_on_start_pressed"},
        {"type": "disconnect_signal", "node_path": "root/Hud/StartButton",
         "signal_name": "pressed", "target_node_path": "root/Hud",
         "method_name": "_on_start_pressed"},
        {"type": "instantiate_scene", "instance_scene_path": "actors/enemy.tscn",
         "node_name": "Enemy1"},
        {"type": "reorder_node", "node_path": "root/Hud", "index": 0},
        {"type": "reparent_node", "node_path": "root/Sprite2D",
         "new_parent_node_path": "root/Hud", "keep_global_transform": True, "index": 0},
        {"type": "remove_node", "node_path": "root/Enemy1"},
    ]
    world.dispatch("scene_batch", {
        "scene_path": "coverage/scene_2d.tscn", "create_if_missing": True,
        "root_node_type": "Node2D", "root_node_name": "Coverage2D", "actions": two_d})
    scene = world.text("coverage/scene_2d.tscn")
    assert '[node name="Sprite2D" type="Sprite2D" parent="Hud"' in scene, scene
    assert 'type="CollisionPolygon2D"' in scene and "tile_map_data" in scene, scene
    assert "sprite_frames = SubResource" in scene or "sprite_frames = ExtResource" in scene, scene
    assert 'menu_title = "Coverage"' in scene and 'groups=["hud"]' in scene, scene
    assert "[connection " not in scene and 'name="Enemy1"' not in scene, scene

    three_d = [
        {"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Mesh",
         "properties": {"mesh": {"__resource_type": "BoxMesh", "properties": {
             "size": {"__type": "Vector3", "x": 1, "y": 1, "z": 1}}}}},
        {"type": "bake_collision", "node_path": "root/Mesh", "mode": "convex",
         "clean": True, "simplify": False},
        {"type": "add_node", "node_type": "GridMap", "node_name": "GridMap"},
        {"type": "paint_gridmap", "node_path": "root/GridMap",
         "mesh_library": "meshlib/tiles.meshlib",
         "cell_size": {"__type": "Vector3", "x": 2, "y": 2, "z": 2}, "clear": True,
         "fills": [{"from": [0, 0, 0], "to": [2, 0, 2], "item": 0, "orient": 0}],
         "cells": [{"pos": [1, 1, 1], "item": 1, "orient": 0}],
         "erase": [[2, 0, 2]],
         "ascii_layers": [{"y": 2, "rows": ["##", "#."]}],
         "legend": {"#": {"item": 0}, ".": None}, "erase_unlisted": False},
    ]
    world.dispatch("scene_batch", {
        "scene_path": "coverage/scene_3d.tscn", "create_if_missing": True,
        "root_node_type": "Node3D", "root_node_name": "Coverage3D", "actions": three_d})
    scene_3d = world.text("coverage/scene_3d.tscn")
    assert "ConvexPolygonShape3D" in scene_3d, scene_3d
    assert "mesh_library = ExtResource(" in scene_3d, scene_3d
    # 9 filled + 1 explicit cell + 3 from ascii_layers; the erase runs before the
    # fill (documented order), so it takes nothing away.
    counted = world.payload("inspect_tilemap", {
        "scene_path": "coverage/scene_3d.tscn", "node_path": "root/GridMap"})
    assert counted["cell_count"] == 13, counted
    assert counted["counts"] == {"#": 12, "@": 1}, counted["counts"]
    return {action["type"] for action in two_d} | {action["type"] for action in three_d}


def test_every_documented_action_type_runs(world: World) -> None:
    covered = {
        "draw_image": coverage_draw_image(world),
        "process_image": coverage_process_image(world),
        "resource_batch": coverage_resource_batch(world),
        "project_batch": coverage_project_batch(world),
        "scene_batch": coverage_scene_batch(world),
    }
    entries = catalog()
    for operation, ran in covered.items():
        documented = set(entries[operation]["action_types"])
        assert ran >= documented, (
            f"{operation}: no action of type {sorted(documented - ran)} was ever run. "
            f"Add one built from that schema's documented keys.")
        assert ran <= documented, f"{operation}: ran undocumented types {sorted(ran - documented)}"
    with_action_types = {name for name, entry in entries.items()
                         if not name.startswith("_") and "action_types" in entry}
    assert with_action_types == set(covered), (
        f"action_types coverage is missing for {sorted(with_action_types - set(covered))}")


# --- the python half of the skill --------------------------------------------

def test_tools_commands_are_runnable(world: World) -> None:
    """`help` advertises every python entry point with a ready command. At the
    very least each one has to start up and print its flags; the three cheap,
    side-effect-free ones are run exactly as printed."""
    listed = last_json(world.dispatch("help", {}))["tools"]
    assert len(listed) == len(catalog()["_tools"]), listed
    for tool in listed:
        script = SKILL_ROOT / tool["script"]
        assert script.is_file(), tool
        assert str(script) in tool["command"], tool
        assert "<skill>" not in tool["command"] and "<project>" not in tool["command"], tool
        helped = subprocess.run([sys.executable, str(script), "--help"],
                                capture_output=True, text=True, timeout=120)
        if tool["script"].endswith("chroma_key_cutout.py"):
            # The one tool allowed to refuse: it is the only one with a dependency.
            assert helped.returncode != 0, "chroma_key_cutout suddenly has its dependencies"
            assert "Missing dependency" in helped.stdout + helped.stderr, helped.stdout + helped.stderr
            assert "Pillow and NumPy" in helped.stdout + helped.stderr, helped.stdout
            continue
        assert helped.returncode == 0, f"{tool['script']} --help exited {helped.returncode}: {helped.stderr}"
        assert "usage:" in helped.stdout, helped.stdout

    by_script = {tool["script"]: tool["command"] for tool in listed}

    api = world.run(shlex.split(by_script["scripts/docs/api_lookup.py"]), label="api_lookup.py")
    assert "move_and_slide" in api.stdout, api.stdout

    probe = world.run(shlex.split(by_script["scripts/debug/probe_environment.py"]),
                      label="probe_environment.py")
    environment = json.loads(probe.stdout)
    assert environment["ok"] is True, probe.stdout
    assert environment["engine"]["version"].startswith("4."), environment["engine"]

    # lint_project.py is another work package's file and may legitimately report
    # findings, so only its contract is asserted here, not a clean bill of health.
    lint = subprocess.run(shlex.split(by_script["scripts/debug/lint_project.py"]),
                          capture_output=True, text=True, timeout=180)
    assert lint.returncode in (0, 1), lint.stdout + lint.stderr
    report = json.loads(lint.stdout)
    assert set(report) >= {"ok", "counts", "diagnostics"}, sorted(report)


# --- SKILL.md's own examples --------------------------------------------------

def skill_md_dispatcher_commands() -> list[tuple[str, str]]:
    """Every ```bash block that calls the dispatcher, from the two sections that
    promise runnable commands."""
    text = SKILL_MD.read_text(encoding="utf-8")
    sections = []
    for heading in ("### Scene Operations Through The Dispatcher", "## Examples"):
        start = text.index(heading)
        end = text.find("\n## ", start + len(heading))
        sections.append(text[start:end if end > 0 else len(text)])
    found = []
    for section in sections:
        for block in re.findall(r"```bash\n(.*?)```", section, re.S):
            if block.lstrip().startswith("godot "):
                found.append((section.splitlines()[0], block))
    assert len(found) >= 4, found
    return found


def test_skill_md_dispatcher_examples_run(world: World) -> None:
    for heading, block in skill_md_dispatcher_commands():
        # shlex keeps a backslash-newline as a literal newline; the shell does not.
        command = (block.replace("\\\n", " ")
                   .replace("/absolute/path/to/godot/scripts/core/dispatcher.gd", str(DISPATCHER))
                   .replace("/absolute/path/to/project", str(world.project)))
        argv = shlex.split(command)
        assert argv[0] == "godot", argv
        argv[0] = GODOT_BIN
        world.run(argv, label=f"SKILL.md {heading} -> {argv[4]}")
    # The three edits those blocks claim to make, read back off disk.
    main_scene = world.text("scenes/main.tscn")
    assert '[node name="Camera" type="Camera2D" parent="."' in main_scene, main_scene
    menu = world.text("scenes/menu.tscn")
    assert '[node name="StartButton" type="Button" parent="Panel"' in menu, menu
    assert "custom_minimum_size = Vector2(240, 64)" in menu, menu
    assert 'method="_on_start_pressed"' in menu and 'binds= ["clicked"]' in menu, menu
    frames = world.text("animations/player_idle_frames.tres")
    assert '"name": &"idle"' in frames and '"speed": 12.0' in frames, frames


# --- runner -------------------------------------------------------------------

def main() -> None:
    offline = [test_plan_covers_every_catalog_entry, test_example_world_note_is_documented]
    for test in offline:
        test()
    if not godot_available():
        print(f"SKIP: {GODOT_BIN} is not on PATH; ran {len(offline)} catalog-shape checks only.")
        return
    root = Path(tempfile.mkdtemp(prefix="godot-skill-help-examples-"))
    try:
        world = build_world(root / "example_world")
        # SKILL.md's blocks build their own menu, so they get the same world as it
        # was before any catalog example touched it.
        shutil.copytree(world.project, root / "skill_md_world")
        test_every_catalog_example_runs_against_the_example_world(world)
        test_every_documented_action_type_runs(world)
        test_tools_commands_are_runnable(world)
        test_skill_md_dispatcher_examples_run(World(root / "skill_md_world"))
        print(f"All {len(offline) + 4} help-example tests passed "
              f"({len([1 for kind, _ in PLAN if kind == 'op'])} catalog examples executed).")
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
