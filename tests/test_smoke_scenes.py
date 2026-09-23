#!/usr/bin/env python3
"""Integration tests for scripts/debug/smoke_scenes.py + smoke_runner.gd.

The suite builds one temporary project whose scenes each fail in exactly one
interesting way — a null dereference in ``_ready``, an error that only fires
once an input action is pressed, a spawner that never frees what it spawns, a
leaked orphan, an infinite loop, a ``change_scene_to_file``, a ``quit()``, an
unusable node hierarchy — and asserts that the smoke runner finds each of them,
attributes it to the right scene, and gets the exit code right.

Usage errors are checked first and need no Godot; everything else skips with a
notice when the ``godot`` CLI is missing.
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
SMOKE = REPO_ROOT / "skill/godot/scripts/debug/smoke_scenes.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# The one project action the fuzzer can reach, so a seeded run always presses it.
FIRE_KEY = 70  # KEY_F

PROJECT_GODOT = """config_version=5

[application]
config/name="SmokeSuite"
run/main_scene="res://scenes/clean.tscn"

[autoload]
GameState="*res://scripts/game_state.gd"

[display]
window/size/viewport_width=480
window/size/viewport_height=270

[input]
fire={
"deadzone": 0.2,
"events": [Object(InputEventKey,"resource_local_to_scene":false,"resource_name":"","device":-1,"window_id":0,"alt_pressed":false,"shift_pressed":false,"ctrl_pressed":false,"meta_pressed":false,"pressed":false,"keycode":%d,"physical_keycode":0,"key_label":0,"unicode":0,"location":0,"echo":false,"script":null)
]
}
""" % FIRE_KEY

SCRIPTS = {
    "game_state.gd": """extends Node

var score: int = 7

func bump() -> void:
\tscore += 1
""",
    "clean.gd": """extends Node2D

func _ready() -> void:
\tprint("clean ready")
""",
    "null_deref.gd": """extends Node2D

func _ready() -> void:
\tvar missing: Node = get_node_or_null("Nope")
\tprint(missing.position)
""",
    "input_bomb.gd": """extends Node2D

var fired: bool = false

func _unhandled_input(event: InputEvent) -> void:
\tif event.is_action_pressed("fire") and not fired:
\t\tfired = true
\t\tvar target: Node = null
\t\tprint(target.name)
""",
    "leaky_spawner.gd": """extends Node2D

func _process(_delta: float) -> void:
\tfor i in range(3):
\t\tvar bullet := Node2D.new()
\t\tbullet.name = "Bullet%d_%d" % [Engine.get_process_frames(), i]
\t\tadd_child(bullet)
""",
    "orphan_maker.gd": """extends Node2D

var kept: Array[Node] = []

func _ready() -> void:
\tfor i in range(5):
\t\tvar stray := Node.new()
\t\tstray.name = "Stray%d" % i
\t\tkept.append(stray)
""",
    "hang.gd": """extends Node2D

func _process(_delta: float) -> void:
\tvar total: float = 0.0
\twhile true:
\t\ttotal += 1.0
\t\tif total < 0.0:
\t\t\tbreak
""",
    "changer.gd": """extends Node2D

func _ready() -> void:
\tawait get_tree().create_timer(0.2).timeout
\tget_tree().change_scene_to_file("res://scenes/clean.tscn")
""",
    "quitter.gd": """extends Node2D

func _ready() -> void:
\tawait get_tree().create_timer(0.2).timeout
\tget_tree().quit()
""",
    "autoload_user.gd": """extends Node2D

func _ready() -> void:
\tvar state: Node = get_node("/root/GameState")
\tstate.call("bump")
\tprint("autoload score=%d" % int(state.get("score")))
""",
    "warner.gd": """extends Node2D

func _ready() -> void:
\tpush_warning("smoke suite warning")
""",
}

# Scene name -> script name. Every one of these is a plain Node2D root.
SCRIPTED_SCENES = {
    "clean": "clean.gd",
    "null_deref": "null_deref.gd",
    "input_bomb": "input_bomb.gd",
    "leaky_spawner": "leaky_spawner.gd",
    "orphan_maker": "orphan_maker.gd",
    "hang": "hang.gd",
    "changer": "changer.gd",
    "quitter": "quitter.gd",
    "autoload_user": "autoload_user.gd",
    "warner": "warner.gd",
}

# A root [node] with a parent= key: load() succeeds, instantiate() returns null.
BROKEN_TREE = """[gd_scene format=3]
[node name="Root" type="Node2D" parent="."]
[node name="Child" type="Node2D"]
"""

TEMP_ROOTS: list[Path] = []


def build_project() -> Path:
    root = Path(tempfile.mkdtemp(prefix="godot-smoke-test-"))
    TEMP_ROOTS.append(root)
    (root / "scripts").mkdir()
    (root / "scenes").mkdir()
    (root / "project.godot").write_text(PROJECT_GODOT, encoding="utf-8")
    for name, body in SCRIPTS.items():
        (root / "scripts" / name).write_text(body, encoding="utf-8")
    for scene, script in SCRIPTED_SCENES.items():
        (root / "scenes" / f"{scene}.tscn").write_text(
            '[gd_scene load_steps=2 format=3]\n'
            f'[ext_resource type="Script" path="res://scripts/{script}" id="1"]\n'
            '[node name="Root" type="Node2D"]\n'
            'script = ExtResource("1")\n',
            encoding="utf-8",
        )
    (root / "scenes/broken_tree.tscn").write_text(BROKEN_TREE, encoding="utf-8")

    # Neither of these may ever be smoke-run.
    (root / "addons/plugin").mkdir(parents=True)
    (root / "addons/plugin/panel.tscn").write_text(
        '[gd_scene format=3]\n[node name="Panel" type="Control"]\n', encoding="utf-8")
    (root / "ignored").mkdir()
    (root / "ignored/.gdignore").write_text("", encoding="utf-8")
    (root / "ignored/skipped.tscn").write_text(
        '[gd_scene format=3]\n[node name="Skipped" type="Node2D"]\n', encoding="utf-8")
    return root


def smoke(project: Path, *extra: str, expected_returncode: int | None = None) -> tuple[dict, int]:
    command = ["python3", str(SMOKE), str(project), "--godot-bin", GODOT_BIN, *extra]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"smoke_scenes.py printed no JSON ({exc}).\nCOMMAND: {' '.join(command)}\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        ) from exc
    if expected_returncode is not None and result.returncode != expected_returncode:
        raise AssertionError(
            f"smoke_scenes.py returned {result.returncode}, expected {expected_returncode}.\n"
            f"COMMAND: {' '.join(command)}\nSTDOUT:\n{result.stdout}"
        )
    return payload, result.returncode


def by_scene(payload: dict) -> dict[str, dict]:
    return {item["scene"]: item for item in payload["scenes"]}


def finding_types(entry: dict) -> set[str]:
    return {item["type"] for item in entry["findings"]}


def categories(entry: dict) -> set[str]:
    return {item["category"] for item in entry["diagnostics"]}


# --------------------------------------------------------------- usage errors


def test_usage_errors(project: Path) -> None:
    payload, code = smoke(project, "--scenes", "res://scenes/nope.tscn", expected_returncode=2)
    assert payload["ok"] is False, payload
    assert "do not exist" in payload["error"], payload
    # The message has to name real scenes so the caller can fix the typo.
    assert "res://scenes/clean.tscn" in payload["error"], payload

    payload, _ = smoke(project, "--include", "levels/*", expected_returncode=2)
    assert "No scene matched" in payload["error"], payload

    payload, _ = smoke(project, "--seconds", "0", expected_returncode=2)
    assert "--seconds" in payload["error"], payload

    payload, _ = smoke(project, "--jobs", "0", expected_returncode=2)
    assert "--jobs" in payload["error"], payload

    missing = Path(tempfile.mkdtemp(prefix="godot-smoke-noproj-"))
    TEMP_ROOTS.append(missing)
    payload, _ = smoke(missing, expected_returncode=2)
    assert "project.godot" in payload["error"], payload

    payload, _ = smoke(project, "--godot-bin", "/nonexistent/godot-binary", expected_returncode=2)
    assert "not found" in payload["error"] and "GODOT_BIN" in payload["error"], payload
    print("  usage errors ok")


def test_scene_discovery(project: Path) -> None:
    payload, _ = smoke(project, "--dry-run", expected_returncode=0)
    scenes = payload["scenes"]
    assert "res://scenes/clean.tscn" in scenes, scenes
    assert not any("addons/" in scene for scene in scenes), scenes
    assert not any("ignored/" in scene for scene in scenes), scenes
    assert scenes == sorted(scenes), scenes

    payload, _ = smoke(project, "--dry-run", "--include", "res://scenes/c*", expected_returncode=0)
    assert set(payload["scenes"]) == {"res://scenes/changer.tscn", "res://scenes/clean.tscn"}, payload["scenes"]

    payload, _ = smoke(project, "--dry-run", "--exclude", "res://scenes/hang.tscn", expected_returncode=0)
    assert "res://scenes/hang.tscn" not in payload["scenes"], payload["scenes"]
    print("  scene discovery ok")


# ------------------------------------------------------------------ main pass


def test_findings_per_scene(project: Path) -> dict:
    payload, code = smoke(
        project, "--seconds", "2", "--timeout", "30", "--exclude", "res://scenes/hang.tscn",
    )
    assert code == 1, "the project contains failing scenes, so the exit code must be 1"
    assert payload["ok"] is False
    assert payload["godot_version"].startswith("4."), payload["godot_version"]
    assert payload["wall_seconds"] > 0.0, payload
    scenes = by_scene(payload)
    assert payload["counts"]["scenes"] == len(scenes) == 10, payload["counts"]

    clean = scenes["res://scenes/clean.tscn"]
    assert clean["ok"] is True, clean
    assert clean["findings"] == [], clean
    assert clean["diagnostics"] == [], clean
    assert clean["ended"] == "completed" and clean["frames"] == 120, clean

    null_deref = scenes["res://scenes/null_deref.tscn"]
    assert null_deref["ok"] is False, null_deref
    assert "null_reference" in categories(null_deref), null_deref
    assert any(d["file"] == "res://scripts/null_deref.gd" for d in null_deref["diagnostics"]), null_deref

    # Without --fuzz nothing presses "fire", so this scene looks healthy.
    bomb = scenes["res://scenes/input_bomb.tscn"]
    assert bomb["ok"] is True, bomb

    leaky = scenes["res://scenes/leaky_spawner.tscn"]
    assert "node_growth" in finding_types(leaky), leaky
    growth = next(f for f in leaky["findings"] if f["type"] == "node_growth")
    assert growth["node_count_end"] > growth["node_count_early"] > 0, growth
    assert "queue_free" in growth["message"], growth
    assert leaky["perf"]["node_count_end"] > leaky["perf"]["node_count_start"], leaky["perf"]

    orphan = scenes["res://scenes/orphan_maker.tscn"]
    assert "orphan_nodes" in finding_types(orphan), orphan
    assert next(f for f in orphan["findings"] if f["type"] == "orphan_nodes")["orphan_nodes"] == 5, orphan

    changer = scenes["res://scenes/changer.tscn"]
    assert changer["ended"] == "scene_changed", changer
    assert "scene_changed" in finding_types(changer), changer
    assert changer["destination"] == "res://scenes/clean.tscn", changer
    # Navigating away is information, not a failure.
    assert changer["ok"] is True, changer
    assert changer["frames"] < 120, changer

    quitter = scenes["res://scenes/quitter.tscn"]
    assert quitter["ended"] == "quit_called", quitter
    assert "quit_called" in finding_types(quitter), quitter
    assert quitter["ok"] is True, quitter

    autoload = scenes["res://scenes/autoload_user.tscn"]
    assert autoload["ok"] is True, autoload
    assert autoload["diagnostics"] == [], autoload

    broken = scenes["res://scenes/broken_tree.tscn"]
    assert broken["ok"] is False, broken
    assert "instantiate_failed" in finding_types(broken), broken
    assert "scene_hierarchy" in categories(broken), broken

    warner = scenes["res://scenes/warner.tscn"]
    assert warner["ok"] is True, warner
    assert any(d["severity"] == "warning" for d in warner["diagnostics"]), warner
    print("  per-scene findings ok")
    return payload


def test_warning_gates(project: Path) -> None:
    payload, code = smoke(
        project, "--seconds", "1", "--timeout", "30",
        "--scenes", "res://scenes/warner.tscn", "--warnings-as-errors",
    )
    assert code == 1, "a warning must fail the scene under --warnings-as-errors"
    assert by_scene(payload)["res://scenes/warner.tscn"]["ok"] is False, payload

    payload, code = smoke(
        project, "--seconds", "1", "--timeout", "30",
        "--scenes", "res://scenes/warner.tscn", "--no-warnings", "--warnings-as-errors",
    )
    assert code == 0, "--no-warnings drops the warning, so nothing is left to fail on"
    assert payload["counts"]["warnings"] == 0, payload
    print("  warning gates ok")


# ------------------------------------------------------------------ fuzzing


def test_fuzz_finds_input_only_error(project: Path) -> None:
    payload, code = smoke(
        project, "--seconds", "2", "--timeout", "30",
        "--scenes", "res://scenes/input_bomb.tscn", "--fuzz", "--fuzz-seed", "7",
    )
    assert code == 1, "the fuzzed action must reach _unhandled_input and blow up"
    entry = by_scene(payload)["res://scenes/input_bomb.tscn"]
    assert entry["ok"] is False, entry
    assert any(d["file"] == "res://scripts/input_bomb.gd" for d in entry["diagnostics"]), entry
    events = entry["fuzz"]["events"]
    assert entry["fuzz"]["seed"] == 7, entry["fuzz"]
    assert any(event.endswith("+fire") for event in events), events
    # Nothing may stay held: every press has a matching release.
    assert sum(1 for e in events if e.endswith("+fire")) == sum(1 for e in events if e.endswith("-fire")), events

    again, _ = smoke(
        project, "--seconds", "2", "--timeout", "30",
        "--scenes", "res://scenes/input_bomb.tscn", "--fuzz", "--fuzz-seed", "7",
    )
    assert by_scene(again)["res://scenes/input_bomb.tscn"]["fuzz"]["events"] == events, \
        "the same --fuzz-seed must replay the same events"
    print("  fuzz reproducibility ok")


def test_fuzz_mouse_runs(project: Path) -> None:
    payload, code = smoke(
        project, "--seconds", "1", "--timeout", "30",
        "--scenes", "res://scenes/clean.tscn", "--fuzz-mouse", "--fuzz-seed", "3",
    )
    assert code == 0, payload
    events = by_scene(payload)["res://scenes/clean.tscn"]["fuzz"]["events"]
    assert any(event.split(" ", 1)[1].startswith(("click", "move")) for event in events), events
    print("  fuzz mouse ok")


# ------------------------------------------------------------------ the rest


def test_timeout(project: Path) -> None:
    payload, code = smoke(
        project, "--seconds", "2", "--timeout", "10", "--jobs", "2",
        "--scenes", "res://scenes/hang.tscn", "res://scenes/clean.tscn",
    )
    assert code == 1, payload
    entry = by_scene(payload)["res://scenes/hang.tscn"]
    assert entry["timed_out"] is True, entry
    assert "timed_out" in finding_types(entry), entry
    assert entry["ended"] == "timed_out", entry
    assert entry["returncode"] < 0, entry
    # The point of per-scene isolation: the hung scene is killed and every other
    # scene still runs and still reports.
    assert payload["counts"]["scenes"] == 2, payload["counts"]
    assert by_scene(payload)["res://scenes/clean.tscn"]["ok"] is True, payload
    assert payload["wall_seconds"] >= 10.0, payload
    print("  timeout ok")


def test_jobs_match_serial(project: Path) -> None:
    common = ("--seconds", "1", "--timeout", "30", "--exclude", "res://scenes/hang.tscn")
    serial, serial_code = smoke(project, *common, "--jobs", "1")
    parallel, parallel_code = smoke(project, *common, "--jobs", "3")
    assert serial_code == parallel_code, (serial_code, parallel_code)
    assert [item["scene"] for item in parallel["scenes"]] == sorted(item["scene"] for item in parallel["scenes"])
    assert serial["counts"] == parallel["counts"], (serial["counts"], parallel["counts"])
    for left, right in zip(serial["scenes"], parallel["scenes"]):
        assert left["scene"] == right["scene"], (left["scene"], right["scene"])
        assert left["ok"] == right["ok"], left["scene"]
        assert finding_types(left) == finding_types(right), left["scene"]
        assert categories(left) == categories(right), left["scene"]
    print("  --jobs parity ok")


def test_profile_and_log_dir(project: Path) -> None:
    log_dir = Path(tempfile.mkdtemp(prefix="godot-smoke-logs-"))
    TEMP_ROOTS.append(log_dir)
    payload, code = smoke(
        project, "--seconds", "2", "--timeout", "30", "--profile", "--log-dir", str(log_dir),
        "--scenes", "res://scenes/clean.tscn", "res://scenes/leaky_spawner.tscn",
    )
    assert code == 0, payload
    entry = by_scene(payload)["res://scenes/leaky_spawner.tscn"]
    perf = entry["perf"]
    assert perf["mode"] == "fixed_fps", perf
    for key in ("node_count_start", "node_count_end", "orphan_nodes", "static_memory_mb", "samples",
                "frame_ms", "monitors", "fps_avg", "process_ms_p95", "physics_ms_p95"):
        assert key in perf, (key, sorted(perf))
    for key in ("fps", "process_ms", "physics_process_ms", "object_count", "node_count",
                "orphan_node_count", "static_memory_mb", "physics_2d_active_objects",
                "physics_2d_collision_pairs", "physics_3d_active_objects", "physics_3d_collision_pairs"):
        assert key in perf["monitors"], (key, sorted(perf["monitors"]))
    for key in ("avg", "p95", "max", "min", "start", "end", "samples"):
        assert key in perf["frame_ms"], (key, perf["frame_ms"])
    assert perf["frame_ms"]["samples"] >= 100, perf["frame_ms"]
    assert perf["static_memory_mb"] > 0.0, perf

    written = sorted(path.name for path in log_dir.iterdir())
    assert written == ["scenes__clean.tscn.log", "scenes__leaky_spawner.tscn.log"], written
    assert "[SMOKE_RESULT]" in (log_dir / "scenes__clean.tscn.log").read_text(encoding="utf-8")
    print("  profile + log dir ok")


def test_real_time_mode_reports_engine_timings(project: Path) -> None:
    payload, code = smoke(
        project, "--seconds", "1.5", "--timeout", "40", "--profile", "--real-time",
        "--scenes", "res://scenes/leaky_spawner.tscn",
    )
    assert code == 0, payload
    perf = by_scene(payload)["res://scenes/leaky_spawner.tscn"]["perf"]
    assert perf["mode"] == "real_time", perf
    assert perf["fps_avg"] is not None and perf["fps_avg"] > 1.0, perf
    print("  real-time mode ok")


def main() -> None:
    project = build_project()
    try:
        test_usage_errors(project)
        if shutil.which(GODOT_BIN) is None:
            print("SKIP: godot is not on PATH; skipping the Godot-dependent smoke tests.")
            return
        test_scene_discovery(project)
        test_findings_per_scene(project)
        test_warning_gates(project)
        test_fuzz_finds_input_only_error(project)
        test_fuzz_mouse_runs(project)
        test_timeout(project)
        test_jobs_match_serial(project)
        test_profile_and_log_dir(project)
        test_real_time_mode_reports_engine_timings(project)
        print("All smoke_scenes tests passed.")
    finally:
        for path in TEMP_ROOTS:
            shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except AssertionError as exc:
        print(f"FAIL: {exc}")
        sys.exit(1)
