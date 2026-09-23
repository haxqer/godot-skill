#!/usr/bin/env python3
"""Integration tests for scripts/project/move_resource.py: moving and renaming
files the way the FileSystem dock does, with every reference rewritten.

The sample project is built **with the dispatcher**, so the `.tscn`/`.tres`
files under test are real Godot output rather than hand-written text that only
looks like it. Building it costs a handful of Godot invocations, so it is built
once and copied per test.

Every move is followed by the two checks an agent would run afterwards:
``check_project`` (``failed_count == 0``, no missing-dependency errors) and
``run_project.py`` (boots clean)."""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from typing import Optional


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
DISPATCHER = REPO_ROOT / "skill/godot/scripts/core/dispatcher.gd"
MOVE_SCRIPT = REPO_ROOT / "skill/godot/scripts/project/move_resource.py"
RUN_PROJECT = REPO_ROOT / "skill/godot/scripts/debug/run_project.py"

GAME_STATE_GD = '''extends Node
## Autoloaded singleton for the move tests.

const LEVEL_PATH := "res://scenes/level.tscn"

var hero_texture: Texture2D = preload("res://art/hero.png")
var hero_name := &"Hero"


func restart() -> void:
	# The level still lives at res://scenes/level.tscn today.
	get_tree().change_scene_to_file("res://scenes/level.tscn")


func banner() -> String:
	return """
	level: res://scenes/level.tscn
	"""
'''

HERO_GD = """extends Sprite2D

@export var speed: float = 90.0


func _process(delta: float) -> void:
	position.x += speed * delta
"""

_TEMPLATE: Optional[Path] = None


def main() -> None:
    if shutil.which("godot") is None:
        print("SKIP: godot is not on PATH; skipping move_resource tests.")
        return
    test_texture_used_by_a_scene_and_a_preload()
    test_script_in_two_scenes_and_an_autoload()
    test_main_scene_instanced_elsewhere_and_named_in_a_literal()
    test_whole_directory()
    test_map_with_three_moves()
    test_map_folder_and_file_into_the_same_new_folder()
    test_dry_run_changes_nothing()
    test_case_only_rename()
    test_sidecars_travel()
    test_comment_mentions_are_reported_but_not_rewritten()
    test_refusals()
    test_export_presets_and_override_cfg()
    test_unscannable_files_are_reported()
    test_io_failure_rolls_everything_back()
    test_verify_reports_a_broken_reference()
    print("All move_resource tests passed.")


# --- the moves --------------------------------------------------------------

def test_texture_used_by_a_scene_and_a_preload() -> None:
    """One texture, two very different reference sites: an `[ext_resource]` in
    a scene and a `preload()` in a script."""
    with sample_project() as project:
        report = move(project, "art/hero.png", "art/sprites/hero.png")
        assert report["ok"] is True, report
        assert report["moved"][0]["from"] == "res://art/hero.png", report["moved"]
        assert report["moved"][0]["to"] == "res://art/sprites/hero.png", report["moved"]
        assert report["counts"]["files_moved"] == 2, report["counts"]  # png + .import

        edited = {entry["file"] for entry in report["edits"]}
        assert "res://scenes/level.tscn" in edited, report["edits"]
        assert "res://scripts/game_state.gd" in edited, report["edits"]
        assert "res://art/sprites/hero.png.import" in edited, report["edits"]

        level = (project / "scenes/level.tscn").read_text(encoding="utf-8")
        assert 'path="res://art/sprites/hero.png"' in level, level
        assert "res://art/hero.png" not in level, level
        state = (project / "scripts/game_state.gd").read_text(encoding="utf-8")
        assert 'preload("res://art/sprites/hero.png")' in state, state
        # The moved .import now points at the new source file.
        assert 'source_file="res://art/sprites/hero.png"' in (
            project / "art/sprites/hero.png.import").read_text(encoding="utf-8")

        assert report["import"] == {"ran": True, "returncode": 0}, report["import"]
        assert report["verify"]["new_missing"] == [], report["verify"]
        assert_project_healthy(project)


def test_script_in_two_scenes_and_an_autoload() -> None:
    """`[autoload]` values carry a `*` singleton prefix in front of the path —
    the rewrite has to survive it."""
    with sample_project() as project:
        report = move(project, "scripts/game_state.gd", "autoload/game_state.gd")
        assert report["ok"] is True, report
        assert report["moved"][0]["sidecars"] == ["res://scripts/game_state.gd.uid"], report["moved"]

        settings = (project / "project.godot").read_text(encoding="utf-8")
        assert 'GameState="*res://autoload/game_state.gd"' in settings, settings

        # hero.gd is attached to a node in two different scenes.
        hero = move(project, "scripts/hero.gd", "actors/hero.gd")
        assert hero["ok"] is True, hero
        for scene in ("scenes/level.tscn", "scenes/menu.tscn"):
            text = (project / scene).read_text(encoding="utf-8")
            assert 'path="res://actors/hero.gd"' in text, (scene, text)
            assert "res://scripts/hero.gd" not in text, (scene, text)
        assert hero["verify"]["new_missing"] == [], hero["verify"]
        assert_project_healthy(project)


def test_main_scene_instanced_elsewhere_and_named_in_a_literal() -> None:
    """`run/main_scene`, an `[ext_resource]` PackedScene in another scene, a
    `const` string and a `change_scene_to_file()` argument — all one path."""
    with sample_project() as project:
        report = move(project, "scenes/level.tscn", "levels/level.tscn")
        assert report["ok"] is True, report

        settings = (project / "project.godot").read_text(encoding="utf-8")
        assert 'run/main_scene="res://levels/level.tscn"' in settings, settings
        hub = (project / "scenes/hub.tscn").read_text(encoding="utf-8")
        assert 'path="res://levels/level.tscn"' in hub, hub
        state = (project / "scripts/game_state.gd").read_text(encoding="utf-8")
        assert 'const LEVEL_PATH := "res://levels/level.tscn"' in state, state
        assert 'change_scene_to_file("res://levels/level.tscn")' in state, state
        # A triple-quoted string is a string literal too.
        assert "\tlevel: res://levels/level.tscn" in state, state
        # ... and the `#` comment on the line above it is not.
        assert "# The level still lives at res://scenes/level.tscn today." in state, state

        assert report["verify"]["new_missing"] == [], report["verify"]
        assert_project_healthy(project)


def test_whole_directory() -> None:
    with sample_project() as project:
        report = move(project, "art", "assets/art")
        assert report["ok"] is True, report
        assert report["moved"][0]["kind"] == "dir", report["moved"]
        assert report["moved"][0]["files"] == 4, report["moved"]  # 2 png + 2 .import

        assert (project / "assets/art/hero.png").is_file()
        assert (project / "assets/art/hero.png.import").is_file()
        assert (project / "assets/art/tiles.png").is_file()
        assert not (project / "art").exists(), "the emptied source folder should be gone"

        level = (project / "scenes/level.tscn").read_text(encoding="utf-8")
        assert 'path="res://assets/art/hero.png"' in level, level
        tileset = (project / "tilesets/world.tres").read_text(encoding="utf-8")
        assert 'path="res://assets/art/tiles.png"' in tileset, tileset
        assert report["verify"]["new_missing"] == [], report["verify"]
        assert_project_healthy(project)


def test_map_with_three_moves() -> None:
    """The "organise everything into folders" case: one atomic plan."""
    with sample_project() as project:
        plan = [
            {"from": "scripts/hero.gd", "to": "actors/hero.gd"},
            {"from": "scenes/level.tscn", "to": "levels/level.tscn"},
            {"from": "art", "to": "assets/art"},
        ]
        report = move_map(project, plan)
        assert report["ok"] is True, report
        assert len(report["moved"]) == 3, report["moved"]
        assert report["counts"]["files_moved"] == 2 + 1 + 4, report["counts"]

        level = (project / "levels/level.tscn").read_text(encoding="utf-8")
        assert 'path="res://actors/hero.gd"' in level, level
        assert 'path="res://assets/art/hero.png"' in level, level
        settings = (project / "project.godot").read_text(encoding="utf-8")
        assert 'run/main_scene="res://levels/level.tscn"' in settings, settings
        state = (project / "scripts/game_state.gd").read_text(encoding="utf-8")
        assert 'preload("res://assets/art/hero.png")' in state, state
        assert 'change_scene_to_file("res://levels/level.tscn")' in state, state

        assert report["verify"]["missing_before"] == 0, report["verify"]
        assert report["verify"]["missing_after"] == 0, report["verify"]
        assert_project_healthy(project)

        # Running the same plan again refuses: the sources are gone.
        again = move_map(project, plan, expected_returncode=2)
        assert "SRC does not exist: res://scripts/hero.gd" in again["error"], again


def test_map_folder_and_file_into_the_same_new_folder() -> None:
    """Regression: a folder move whose destination another move in the same plan
    also creates. Applied in the wrong order, `shutil.move` nests the folder
    inside itself (`assets/art/art/…`) and every texture silently disappears."""
    with sample_project() as project:
        report = move_map(project, [
            {"from": "art", "to": "assets/art"},
            {"from": "tilesets/world.tres", "to": "assets/art/world.tres"},
        ])
        assert report["ok"] is True, report
        assert (project / "assets/art/hero.png").is_file(), sorted(
            path.as_posix() for path in project.rglob("*.png"))
        assert (project / "assets/art/world.tres").is_file()
        assert not (project / "assets/art/art").exists(), "the folder was nested inside itself"
        assert 'path="res://assets/art/tiles.png"' in (
            project / "assets/art/world.tres").read_text(encoding="utf-8")
        assert report["verify"]["new_missing"] == [], report["verify"]
        assert_project_healthy(project)


def test_dry_run_changes_nothing() -> None:
    with sample_project() as project:
        before = tree_hashes(project)
        dry = move(project, "art/hero.png", "art/sprites/hero.png", "--dry-run")
        assert dry["dry_run"] is True, dry
        assert tree_hashes(project) == before, "dry run touched the project"

        wet = move(project, "art/hero.png", "art/sprites/hero.png")
        assert wet["dry_run"] is False, wet
        # The plan itself is identical; only what was executed afterwards differs.
        for key in ("moved", "edits", "mentions", "warnings", "counts"):
            assert dry[key] == wet[key], (key, dry[key], wet[key])
        assert dry["import"]["ran"] is False and dry["import"]["reason"] == "dry run", dry["import"]


def test_case_only_rename() -> None:
    """`hero.png` -> `Hero.png`, on both kinds of filesystem.

    macOS and Windows fold case, so the destination "already exists", the rename
    has to go through a temporary name, and the spelling check has to be strict
    enough to refuse the same call a second time. Linux does not fold case, so
    the same call is an ordinary rename and the second one fails simply because
    the source is gone. The project left behind must be identical either way, so
    only the two platform-specific details are branched on."""
    with sample_project() as project:
        folding = folds_case(project)
        report = move(project, "art/hero.png", "art/Hero.png")
        assert report["ok"] is True, report
        # True only where the destination path resolves to the source file and
        # the two-step rename is needed.
        assert report["moved"][0]["case_only_rename"] is folding, (folding, report["moved"])
        names = sorted(path.name for path in (project / "art").iterdir())
        assert "Hero.png" in names and "hero.png" not in names, names
        assert "Hero.png.import" in names and "hero.png.import" not in names, names
        level = (project / "scenes/level.tscn").read_text(encoding="utf-8")
        assert 'path="res://art/Hero.png"' in level, level
        assert "res://art/hero.png" not in level, level
        assert_project_healthy(project)

        # The old spelling no longer names anything, and the tool says so rather
        # than renaming the file onto itself.
        repeat = move(project, "art/hero.png", "art/Hero.png", expected_returncode=2)
        assert "SRC does not exist: res://art/hero.png" in repeat["error"], repeat
        if folding:
            # The filesystem claims the old spelling still exists, so the error
            # has to name the real one.
            assert "The file on disk is res://art/Hero.png" in repeat["error"], repeat
        else:
            # Nothing is there at all; the "did you mean" hint has to find the
            # new spelling.
            assert "Did you mean" in repeat["error"], repeat
            assert "res://art/Hero.png" in repeat["error"], repeat


def test_sidecars_travel() -> None:
    with sample_project() as project:
        assert (project / "scripts/hero.gd.uid").is_file(), "fixture should have a .uid sidecar"
        uid = (project / "scripts/hero.gd.uid").read_text(encoding="utf-8").strip()
        report = move(project, "scripts/hero.gd", "actors/hero.gd")
        assert report["moved"][0]["sidecars"] == ["res://scripts/hero.gd.uid"], report["moved"]
        assert report["counts"]["files_moved"] == 2, report["counts"]
        assert not (project / "scripts/hero.gd.uid").exists()
        assert (project / "actors/hero.gd.uid").read_text(encoding="utf-8").strip() == uid

        texture = move(project, "art/tiles.png", "art/tilesheets/tiles.png")
        assert texture["moved"][0]["sidecars"] == ["res://art/tiles.png.import"], texture["moved"]
        assert (project / "art/tilesheets/tiles.png.import").is_file()
        assert not (project / "art/tiles.png.import").exists()


def test_comment_mentions_are_reported_but_not_rewritten() -> None:
    with sample_project() as project:
        original = (project / "scripts/game_state.gd").read_text(encoding="utf-8")
        report = move(project, "scenes/level.tscn", "levels/level.tscn", "--no-import")
        mentions = [entry for entry in report["mentions"]
                    if entry["file"] == "res://scripts/game_state.gd"]
        assert len(mentions) == 1, report["mentions"]
        assert mentions[0]["text"] == "# The level still lives at res://scenes/level.tscn today.", mentions
        assert mentions[0]["line"] == original.split("\n").index(
            "\t# The level still lives at res://scenes/level.tscn today.") + 1, mentions

        updated = (project / "scripts/game_state.gd").read_text(encoding="utf-8")
        assert "# The level still lives at res://scenes/level.tscn today." in updated, updated
        # ... while the code around it did change.
        assert 'change_scene_to_file("res://levels/level.tscn")' in updated, updated
        # --no-import says out loud that the uid cache is now stale.
        assert report["import"]["ran"] is False, report["import"]
        assert "--import" in report["import"]["note"], report["import"]


def test_refusals() -> None:
    """Every refusal exits 2 and leaves the project byte-for-byte unchanged."""
    with sample_project() as project:
        before = tree_hashes(project)

        cases = [
            (["art/nope.png", "art/x.png"], "SRC does not exist: res://art/nope.png"),
            (["art/hero.png", "art/tiles.png"], "DST already exists: res://art/tiles.png"),
            (["art/hero.png", "../escaped.png"], "outside the project"),
            (["art/hero.png", "/etc/passwd"], "outside the project"),
            (["project.godot", "config/project.godot"], "Refusing to move project.godot"),
            ([".godot/uid_cache.bin", "cache.bin"], "Refusing to touch .godot/"),
            (["art/hero.png", "art/hero.png"], "SRC and DST are the same path"),
            (["art", "art/nested"], "cannot be moved into itself"),
            (["art/hero.png", "art/tiles.png/inner.png"], "parent of DST is a file"),
        ]
        for argv, needle in cases:
            payload = move(project, *argv, expected_returncode=2)
            assert payload["ok"] is False, (argv, payload)
            assert needle in payload["error"], (argv, payload["error"])

        # "Did you mean" points at the real file.
        typo = move(project, "art/heroo.png", "art/x.png", expected_returncode=2)
        assert "res://art/hero.png" in typo["error"], typo

        maps = [
            ([{"from": "art", "to": "assets/art"}, {"from": "art/hero.png", "to": "s/hero.png"}],
             "is inside res://art"),
            ([{"from": "art/hero.png", "to": "a/x.png"}, {"from": "art/tiles.png", "to": "a/x.png"}],
             "Two moves target the same destination"),
            ([{"from": "art/hero.png", "to": "a/x.png"}, {"from": "art/hero.png", "to": "b/x.png"}],
             "listed twice"),
        ]
        for plan, needle in maps:
            payload = move_map(project, plan, expected_returncode=2)
            assert needle in payload["error"], (plan, payload["error"])

        bad_json = project.parent / "broken.json"
        bad_json.write_text("{ not json", encoding="utf-8")
        payload = run_move(project, ["--map", str(bad_json)], expected_returncode=2)
        assert "not valid JSON" in payload["error"], payload
        bad_json.write_text('[{"from": "a"}]', encoding="utf-8")
        payload = run_move(project, ["--map", str(bad_json)], expected_returncode=2)
        assert '"from" and "to"' in payload["error"], payload

        payload = run_move(project, ["art/hero.png"], expected_returncode=2)
        assert "SRC and DST are required" in payload["error"], payload
        payload = run_move(project, ["a", "b", "--map", str(bad_json)], expected_returncode=2)
        assert "not both" in payload["error"], payload

        outside = subprocess.run(
            ["python3", str(MOVE_SCRIPT), str(project / "art"), "hero.png", "x.png"],
            capture_output=True, text=True, check=False)
        assert outside.returncode == 2, outside
        assert "no project.godot" in outside.stdout, outside.stdout

        assert tree_hashes(project) == before, "a refusal modified the project"


def test_export_presets_and_override_cfg() -> None:
    """Two config files nothing else in the skill touches: the export preset's
    comma-separated `include_filter` (project-relative, no `res://`) and
    `override.cfg`."""
    with sample_project() as project:
        (project / "export_presets.cfg").write_text(
            '[preset.0]\n\n'
            'name="Web"\n'
            'platform="Web"\n'
            'include_filter="art/hero.png,data/*.json"\n'
            'exclude_filter="art/tiles.png"\n'
            'export_path="builds/web/index.html"\n',
            encoding="utf-8")
        (project / "override.cfg").write_text(
            '[application]\n\nconfig/icon="res://art/hero.png"\n', encoding="utf-8")

        report = move(project, "art/hero.png", "art/sprites/hero.png", "--no-import")
        presets = (project / "export_presets.cfg").read_text(encoding="utf-8")
        assert 'include_filter="art/sprites/hero.png,data/*.json"' in presets, presets
        assert 'exclude_filter="art/tiles.png"' in presets, presets
        assert 'export_path="builds/web/index.html"' in presets, presets
        override = (project / "override.cfg").read_text(encoding="utf-8")
        assert 'config/icon="res://art/sprites/hero.png"' in override, override
        edited = {entry["file"] for entry in report["edits"]}
        assert {"res://export_presets.cfg", "res://override.cfg"} <= edited, edited


def test_unscannable_files_are_reported() -> None:
    """Two blind spots the tool cannot rewrite: a binary `.scn`/`.res` and a
    file that is not UTF-8. Both are named in `warnings[]` rather than missed."""
    with sample_project() as project:
        (project / "scenes/binary.scn").write_bytes(b"RSCC\x00\x01binary")
        (project / "scripts/latin.gd").write_bytes(b"# caf\xe9 res://art/hero.png\n")
        addon = project / "addons/demo"
        addon.mkdir(parents=True)
        (addon / "plugin.cfg").write_text('sprite="res://art/hero.png"\n', encoding="utf-8")

        report = move(project, "art/hero.png", "art/sprites/hero.png", "--no-import")
        joined = " ".join(report["warnings"])
        assert "res://scripts/latin.gd is not readable as UTF-8" in joined, report["warnings"]
        assert "res://scenes/binary.scn" in joined, report["warnings"]
        # addons/ is left alone by default ...
        assert 'res://art/hero.png' in (addon / "plugin.cfg").read_text(encoding="utf-8")

    with sample_project() as project:
        addon = project / "addons/demo"
        addon.mkdir(parents=True)
        (addon / "plugin.cfg").write_text('sprite="res://art/hero.png"\n', encoding="utf-8")
        report = move(project, "art/hero.png", "art/sprites/hero.png",
                      "--no-import", "--include-addons")
        # ... and opted back in on request.
        assert 'res://art/sprites/hero.png' in (addon / "plugin.cfg").read_text(encoding="utf-8")
        assert "res://addons/demo/plugin.cfg" in {entry["file"] for entry in report["edits"]}


def test_io_failure_rolls_everything_back() -> None:
    """A write that fails halfway must not leave a half-moved project: the
    backups go back, the moves are reversed and the new folders are removed."""
    with sample_project() as project:
        scene = project / "scenes/level.tscn"
        before = tree_hashes(project)
        scene.chmod(0o444)
        try:
            payload = move(project, "art/hero.png", "art/sprites/hero.png", "--no-import",
                           expected_returncode=2)
        finally:
            scene.chmod(0o644)
        assert payload["ok"] is False, payload
        assert "rolled back" in payload["error"], payload
        assert tree_hashes(project) == before, "rollback left the project changed"
        assert not (project / "art/sprites").exists(), "the created folder was not removed"


def test_verify_reports_a_broken_reference() -> None:
    """The safety net itself. The rewriter matches `res://` tokens literally, so
    a reference spelled `res://./art/hero.png` — same file, extra `./` — is
    invisible to it, and the before/after `missing_resource` lint turns that
    blind spot into a loud exit 1 instead of a silent success.

    (This used to use a `.gdignore` folder. `lint_project.py` now honours
    `.gdignore` the way Godot does — a folder holding one is never scanned — so
    a dangling reference in there is no longer a finding for either tool, which
    is correct: Godot never loads that scene. A non-normalised path is the
    blind spot that remains.)"""
    with sample_project() as project:
        (project / "legacy").mkdir()
        (project / "legacy/old.tscn").write_text(
            '[gd_scene format=4]\n\n'
            '[ext_resource type="Texture2D" path="res://./art/hero.png" id="1_old"]\n\n'
            '[node name="Old" type="Sprite2D"]\n'
            'texture = ExtResource("1_old")\n',
            encoding="utf-8")

        broke = run_move(project, ["art/hero.png", "art/sprites/hero.png", "--no-import"],
                         expected_returncode=1)
        assert broke["ok"] is False, broke
        assert broke["verify"]["missing_before"] == 0, broke["verify"]
        assert broke["verify"]["missing_after"] == 1, broke["verify"]
        assert broke["verify"]["new_missing"][0]["file"] == "res://legacy/old.tscn", broke["verify"]
        assert "reference(s) broke" in broke["error"], broke
        # The move itself still happened, and the references it *can* see are right.
        assert (project / "art/sprites/hero.png").is_file()
        assert 'path="res://art/sprites/hero.png"' in (
            project / "scenes/level.tscn").read_text(encoding="utf-8")
        assert 'path="res://./art/hero.png"' in (
            project / "legacy/old.tscn").read_text(encoding="utf-8"), \
            "the rewriter must not touch a token it did not match"

        # A second move does not get blamed for the breakage that already existed.
        again = run_move(project, ["art/tiles.png", "art/sprites/tiles.png", "--no-import"])
        assert again["ok"] is True, again
        assert again["verify"] == {"ran": True, "missing_before": 1, "missing_after": 1,
                                   "new_missing": []}, again["verify"]


# --- helpers ----------------------------------------------------------------

def move(project: Path, *argv: str, expected_returncode: int = 0) -> dict:
    return run_move(project, list(argv), expected_returncode)


def move_map(project: Path, plan: list[dict], expected_returncode: int = 0) -> dict:
    map_file = project.parent / "moves.json"
    map_file.write_text(json.dumps(plan), encoding="utf-8")
    return run_move(project, ["--map", str(map_file)], expected_returncode)


def run_move(project: Path, argv: list[str], expected_returncode: int = 0) -> dict:
    result = subprocess.run(
        ["python3", str(MOVE_SCRIPT), str(project), *argv],
        capture_output=True, text=True, check=False, timeout=300)
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"move_resource.py {argv} returned {result.returncode}, expected "
            f"{expected_returncode}.\n{result.stdout}\n{result.stderr}")
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise AssertionError(f"no JSON payload: {error}\n{result.stdout}\n{result.stderr}") from None


def assert_project_healthy(project: Path) -> None:
    """What an agent checks after a move: nothing fails to load, and the game
    still boots."""
    check = subprocess.run(
        ["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
         "check_project", "{}"],
        capture_output=True, text=True, check=False, timeout=180)
    assert check.returncode == 0, f"check_project failed:\n{check.stdout}\n{check.stderr}"
    payload = last_json(check.stdout)
    assert payload["failed_count"] == 0, payload
    combined = check.stdout + check.stderr
    for needle in ("non-existent resource", "Resource file not found", "Failed loading resource"):
        assert needle not in combined, f"{needle} in check_project output:\n{combined}"

    run = subprocess.run(
        ["python3", str(RUN_PROJECT), str(project), "--quit-after", "30"],
        capture_output=True, text=True, check=False, timeout=180)
    report = last_json(run.stdout)
    assert report["ok"] is True, f"run_project.py reported errors: {report['diagnostics']}"


def last_json(text: str) -> dict:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise AssertionError(f"No JSON payload in:\n{text}")


def folds_case(directory: Path) -> bool:
    """Whether this filesystem treats `a` and `A` as the same name. Probed on the
    directory under test rather than guessed from `sys.platform`: a case-sensitive
    volume on macOS and a case-insensitive mount on Linux both exist."""
    probe = directory / "godot-skill-case-probe"
    probe.write_text("", encoding="utf-8")
    try:
        return (directory / "GODOT-SKILL-CASE-PROBE").exists()
    finally:
        probe.unlink()


def tree_hashes(project: Path) -> dict[str, str]:
    """Every file except the engine's regenerated cache."""
    digest: dict[str, str] = {}
    for root, dirs, files in os.walk(project):
        dirs[:] = [name for name in dirs if name != ".godot"]
        for name in files:
            path = Path(root) / name
            digest[path.relative_to(project).as_posix()] = hashlib.sha256(
                path.read_bytes()).hexdigest()
    return digest


class sample_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-move-"))
        self.project = self.root / "project"
        shutil.copytree(build_template(), self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def build_template() -> Path:
    """A small but realistic project, assembled once with the dispatcher."""
    global _TEMPLATE
    if _TEMPLATE is not None:
        return _TEMPLATE

    holder = Path(tempfile.mkdtemp(prefix="godot-skill-move-template-"))
    atexit.register(shutil.rmtree, holder, True)
    project = holder / "project"
    shutil.copytree(FIXTURE_ROOT, project)

    write_png(project / "art/hero.png", 16, 16, (220, 60, 60, 255))
    write_png(project / "art/tiles.png", 32, 16, (40, 120, 200, 255))
    (project / "scripts/hero.gd").write_text(HERO_GD, encoding="utf-8")
    (project / "scripts/game_state.gd").write_text(GAME_STATE_GD, encoding="utf-8")
    godot_import(project)

    dispatch(project, "scene_batch", {
        "scene_path": "scenes/level.tscn",
        "create_if_missing": True,
        "root_node_type": "Node2D",
        "root_node_name": "Level",
        "actions": [
            {"type": "add_node", "parent_node_path": "root", "node_type": "Sprite2D",
             "node_name": "Hero",
             "properties": {"texture": {"__resource": "res://art/hero.png"},
                            "position": {"__type": "Vector2", "x": 64, "y": 48}}},
            {"type": "attach_script", "node_path": "root/Hero", "script_path": "scripts/hero.gd"},
            {"type": "add_node", "parent_node_path": "root", "node_type": "Sprite2D",
             "node_name": "Backdrop",
             "properties": {"texture": {"__resource": "res://art/tiles.png"}}},
        ],
    })
    dispatch(project, "scene_batch", {
        "scene_path": "scenes/menu.tscn",
        "create_if_missing": True,
        "root_node_type": "Node2D",
        "root_node_name": "Menu",
        "actions": [
            {"type": "add_node", "parent_node_path": "root", "node_type": "Sprite2D",
             "node_name": "Hero"},
            {"type": "attach_script", "node_path": "root/Hero", "script_path": "scripts/hero.gd"},
        ],
    })
    dispatch(project, "scene_batch", {
        "scene_path": "scenes/hub.tscn",
        "create_if_missing": True,
        "root_node_type": "Node2D",
        "root_node_name": "Hub",
        "actions": [
            {"type": "instantiate_scene", "parent_node_path": "root",
             "instance_scene_path": "scenes/level.tscn", "node_name": "LevelInstance"},
        ],
    })
    dispatch(project, "resource_batch", {
        "resource_path": "tilesets/world.tres",
        "create_if_missing": True,
        "resource_type": "TileSet",
        "actions": [
            {"type": "set_properties", "properties": {"tile_size": {"__type": "Vector2i", "x": 16, "y": 16}}},
            {"type": "call_method", "method": "add_source",
             "args": [{"__resource_type": "TileSetAtlasSource",
                       "properties": {"texture": {"__resource": "res://art/tiles.png"}}}]},
        ],
    })
    dispatch(project, "project_batch", {
        "actions": [
            {"type": "set_main_scene", "scene_path": "scenes/level.tscn"},
            {"type": "add_autoload", "autoload_name": "GameState",
             "path": "scripts/game_state.gd", "singleton": True},
        ],
    })
    godot_import(project)
    _TEMPLATE = project
    return project


def dispatch(project: Path, operation: str, params: dict) -> dict:
    result = subprocess.run(
        ["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params, separators=(",", ":"))],
        capture_output=True, text=True, check=False, timeout=180)
    if result.returncode != 0:
        raise AssertionError(f"{operation} failed:\n{result.stdout}\n{result.stderr}")
    # The editing ops report through [INFO] lines rather than a JSON payload.
    try:
        return last_json(result.stdout)
    except AssertionError:
        return {}


def godot_import(project: Path) -> None:
    subprocess.run(["godot", "--headless", "--path", str(project), "--import"],
                   capture_output=True, text=True, check=False, timeout=300)


def write_png(path: Path, width: int, height: int, color: tuple[int, int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    row = b"\x00" + bytes(color) * width
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    main()
