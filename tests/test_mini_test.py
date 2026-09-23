#!/usr/bin/env python3
"""Tests for the bundled zero-install unit-test framework (mini).

The framework exists to close one specific hole: a GDScript runtime error does
not raise. It aborts the function it happens in and returns to the caller with
no exception, so a test that dereferences null on its first line looks exactly
like a passing test to any runner that only checks the call's return value.
Most assertions here are therefore about *not lying*: a dead test is an
``error``, a test with no assertion is ``risky``, an empty suite is not a pass,
a script that will not parse is reported instead of silently skipped.

Godot-dependent tests print SKIP and return when no ``godot`` CLI is available.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
RUNNER = SKILL_ROOT / "scripts/test/run_tests.py"
MINI_RUNNER_GD = SKILL_ROOT / "scripts/test/mini_test_runner.gd"
TEMPLATES = SKILL_ROOT / "templates/tests"
DISPATCHER = SKILL_ROOT / "scripts/core/dispatcher.gd"
LOG_PARSER = SKILL_ROOT / "scripts/debug/godot_log_parser.py"
REFERENCE = SKILL_ROOT / "references/testing.md"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")


# A suite that hits every status the framework can report, plus the traps.
MIXED_SUITE = '''extends "res://tests/test_case.gd"

var events: Array[String] = []

func before_all() -> void:
	events.append("before_all")

func before_each() -> void:
	events.append("before_each")

func after_each() -> void:
	events.append("after_each")

func after_all() -> void:
	events.append("after_all")
	var file := FileAccess.open("res://lifecycle.txt", FileAccess.WRITE)
	file.store_string(",".join(events))

func test_a_passes() -> void:
	assert_eq(2 + 2, 4)
	assert_true(true)

func test_b_fails_with_both_values_and_types() -> void:
	assert_eq("3", 3, "string vs int")

func test_c_runtime_error_before_any_assert() -> void:
	var node: Node = null
	print("deref: " + node.name)
	assert_true(true)

func test_d_expected_error_is_allowed() -> void:
	allow_errors()
	push_error("on purpose")
	assert_true(true)

func test_e_no_assertions() -> void:
	var value := 1 + 1
	print("computed %d" % value)

func test_f_skipped() -> void:
	skip("needs a GPU")
	return

func test_g_pending() -> void:
	pending("not written yet")
	return

func test_h_awaits_and_passes() -> void:
	await wait_frames(2)
	await wait_physics_frames(1)
	assert_true(await wait_until(func(): return true, 1.0))

func test_i_times_out() -> void:
	await wait_seconds(30.0)
	assert_true(true)

func test_j_signals_with_arguments() -> void:
	var emitter := add_child_autofree(Emitter.new())
	watch_signals(emitter)
	emitter.fire_all()
	assert_signal_emitted(emitter, "nothing")
	assert_signal_emit_count(emitter, "one", 2)
	assert_eq(get_signal_args(emitter, "one"), [7])
	assert_eq(get_signal_args(emitter, "one", 0), [5])
	assert_eq(get_signal_args(emitter, "three"), [1, "two", Vector2(3, 4)])
	assert_signal_emitted_with(emitter, "three", [1, "two", Vector2(3, 4)])
	assert_signal_not_emitted(emitter, "never")

func test_k_scene_and_physics() -> void:
	var world := add_scene("res://scenes/physics_world.tscn")
	assert_not_null(world)
	var body: CharacterBody2D = world.get_node("Body")
	var gravity := float(ProjectSettings.get_setting("physics/2d/default_gravity", 980.0))
	var steps := 0
	while steps < 120 and not body.is_on_floor():
		body.velocity.y += gravity / 60.0
		body.move_and_slide()
		await wait_physics_frames(1)
		steps += 1
	assert_true(body.is_on_floor(), "the body should land on the StaticBody2D")
	assert_between(body.position.y, 60.0, 100.0)

func test_l_input_is_released_between_tests() -> void:
	assert_false(Input.is_action_pressed(&"ui_accept"), "a previous test must not leak a held action")
	press_action(&"ui_accept")
	assert_true(Input.is_action_pressed(&"ui_accept"))

func test_m_the_previous_test_left_nothing_held() -> void:
	assert_false(Input.is_action_pressed(&"ui_accept"))
	assert_eq(events[events.size() - 1], "before_each", "before_each runs immediately before the test")


class Emitter extends Node:
	signal nothing()
	signal one(value: int)
	signal three(a: int, b: String, c: Vector2)
	signal never()

	func fire_all() -> void:
		nothing.emit()
		one.emit(5)
		one.emit(7)
		three.emit(1, "two", Vector2(3, 4))
'''

PHYSICS_SCENE = """[gd_scene format=3]

[sub_resource type="RectangleShape2D" id="1"]
size = Vector2(200, 20)

[sub_resource type="RectangleShape2D" id="2"]
size = Vector2(16, 16)

[node name="World" type="Node2D"]

[node name="Floor" type="StaticBody2D" parent="."]
position = Vector2(0, 100)

[node name="FloorShape" type="CollisionShape2D" parent="Floor"]
shape = SubResource("1")

[node name="Body" type="CharacterBody2D" parent="."]
position = Vector2(0, 0)

[node name="BodyShape" type="CollisionShape2D" parent="Body"]
shape = SubResource("2")
"""

ALL_PASS_SUITE = '''extends "res://tests/test_case.gd"

func test_one() -> void:
	assert_eq(1, 1)

func test_two() -> void:
	assert_almost_eq(0.1 + 0.2, 0.3, 0.0001)

func test_three_has_no_assertion() -> void:
	pending("deliberately unwritten")
	return
'''


# Every remaining public assertion, in one pass, plus fail().
ASSERT_SUITE = '''extends "res://tests/test_case.gd"

class Widget extends RefCounted:
	var label := "widget"

func test_every_other_assertion() -> void:
	assert_ne("3", 3, "different types are never equal")
	assert_ne(1, 2)
	assert_null(null)
	assert_not_null(self)
	assert_gt(3, 2)
	assert_gt("b", "a")
	assert_lt(2.5, 3)
	assert_between(5, 1, 5)
	assert_has([1, 2, 3], 2)
	assert_has({"a": 1}, "a")
	assert_has("hello world", "lo w")
	assert_has(PackedStringArray(["x"]), "x")
	assert_does_not_have([1, 2], 9)
	assert_string_contains("res://scenes/main.tscn", ".tscn")
	assert_is(autofree(Node2D.new()), Node2D)
	assert_is(autofree(Node2D.new()), "CanvasItem")
	assert_is(autofree(Widget.new()), Widget)
	assert_almost_eq(Vector2(1, 2), Vector2(1.0001, 2.0), 0.001)
	assert_almost_eq(Color(1, 0, 0), Color(0.999, 0, 0), 0.01)
	send_key(KEY_SPACE, true)
	assert_true(Input.is_key_pressed(KEY_SPACE))
	send_key(KEY_SPACE, false)
	assert_false(Input.is_key_pressed(KEY_SPACE))
	await wait_seconds(0.01)
	assert_false(await wait_until(func(): return false, 0.05), "wait_until reports the timeout")

func test_fail_is_a_failure() -> void:
	fail("explicitly failed")
'''


def main() -> None:
    test_templates_directory_is_self_contained()
    test_reference_documents_the_shipped_api()
    test_no_framework_error_points_at_init_mini()
    test_init_mini_creates_and_refuses_to_overwrite()
    test_init_mini_honours_tests_dir()
    test_detection_precedence_and_dry_run()
    test_a_wrong_tests_dir_says_so_instead_of_blaming_the_framework()
    test_empty_tests_dir_is_not_a_pass()
    test_mixed_suite_reports_every_status_exactly()
    test_select_filters_and_all_pass_suite_exits_zero()
    test_strict_makes_a_risky_test_fail()
    test_every_remaining_assertion_behaves()
    test_broken_and_foreign_scripts_are_reported_not_skipped()
    test_autoloads_work_and_class_name_gets_a_hint()
    test_framework_files_compile_without_warnings()
    print("All mini test-framework tests passed." if godot_available()
          else "All mini test-framework tests passed (godot-dependent tests skipped).")


# --- static checks ---------------------------------------------------------

def test_templates_directory_is_self_contained() -> None:
    names = sorted(p.name for p in TEMPLATES.iterdir())
    assert names == [
        "test_case.gd",
        "test_example.gd",
        "test_health_signals.gd",
        "test_inventory_logic.gd",
        "test_scene_physics.gd",
    ], names
    base = (TEMPLATES / "test_case.gd").read_text(encoding="utf-8")
    # A class_name in the base would collide with whatever the project already
    # declares and would need an --import pass to resolve. Path-extends only.
    assert "\nclass_name " not in base, "the base class must not declare a class_name"
    assert base.startswith("#"), "the base class must lead with its usage comment"
    for name in ("test_example.gd", "test_health_signals.gd", "test_inventory_logic.gd", "test_scene_physics.gd"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert 'extends "res://tests/test_case.gd"' in text, name


def test_reference_documents_the_shipped_api() -> None:
    """Every public API name in the base class must appear in references/testing.md."""
    base = (TEMPLATES / "test_case.gd").read_text(encoding="utf-8")
    documented = REFERENCE.read_text(encoding="utf-8")
    public = [
        line.split("(")[0].removeprefix("func ").strip()
        for line in base.splitlines()
        if line.startswith("func ") and not line.startswith("func _")
    ]
    assert len(public) >= 30, public
    missing = [name for name in public if name not in documented]
    assert not missing, f"undocumented public API in references/testing.md: {missing}"
    for flag in ("--init-mini", "--select", "--test-timeout", "--strict", "--allow-empty", "--framework"):
        assert flag in documented, flag


# --- CLI behaviour that needs no Godot -------------------------------------

def test_no_framework_error_points_at_init_mini() -> None:
    with fixture_project() as project:
        payload = run_wrapper(project, expected_returncode=1)
        assert payload["ok"] is False
        assert payload["framework"] == "none"
        assert "--init-mini" in payload["errors"][0]


def test_init_mini_creates_and_refuses_to_overwrite() -> None:
    with fixture_project() as project:
        created = run_wrapper(project, "--init-mini")
        assert created["ok"] is True
        assert created["created"] == ["res://tests/test_case.gd", "res://tests/test_example.gd"]
        assert (project / "tests/test_case.gd").is_file()
        marker = "# do not clobber me\n"
        (project / "tests/test_case.gd").write_text(marker, encoding="utf-8")

        refused = run_wrapper(project, "--init-mini", expected_returncode=1)
        assert refused["ok"] is False
        assert "Refusing to overwrite" in refused["errors"][0]
        assert (project / "tests/test_case.gd").read_text(encoding="utf-8") == marker


def test_init_mini_honours_tests_dir() -> None:
    with fixture_project() as project:
        created = run_wrapper(project, "--init-mini", "--tests-dir", "spec")
        assert created["tests_dir"] == "res://spec"
        example = (project / "spec/test_example.gd").read_text(encoding="utf-8")
        assert 'extends "res://spec/test_case.gd"' in example


def test_detection_precedence_and_dry_run() -> None:
    with fixture_project() as project:
        run_wrapper(project, "--init-mini")
        detected = run_wrapper(project, "--dry-run")
        assert detected["framework"] == "mini"
        assert str(MINI_RUNNER_GD) in detected["command"]
        # -d is mandatory: without it Godot emits no warnings and get_stack()
        # (which gives a failure its line number) returns nothing.
        assert "--debug" in detected["command"] and "--ignore-error-breaks" in detected["command"]
        config = json.loads(detected["command"][-1])
        assert config == {"tests_dir": "tests", "select": "", "test_timeout_seconds": 10.0, "strict": False}

        # An installed GUT still wins over the bundled framework.
        (project / "addons/gut").mkdir(parents=True)
        (project / "addons/gut/gut_cmdln.gd").write_text("extends SceneTree\n", encoding="utf-8")
        assert run_wrapper(project, "--dry-run")["framework"] == "gut"
        # ...and --framework mini overrides the detection.
        assert run_wrapper(project, "--dry-run", "--framework", "mini")["framework"] == "mini"


def test_a_wrong_tests_dir_says_so_instead_of_blaming_the_framework() -> None:
    with fixture_project() as project:
        run_wrapper(project, "--init-mini")
        payload = run_wrapper(project, "--tests-dir", "nope", expected_returncode=1)
        assert "--tests-dir res://nope does not exist" in payload["errors"][0]
        assert "res://tests" in payload["errors"][0], "it must point at the directory that does hold tests"


def test_empty_tests_dir_is_not_a_pass() -> None:
    """The base class alone is not a suite: nothing to run must not exit 0."""
    with fixture_project() as project:
        run_wrapper(project, "--init-mini")
        (project / "tests/test_example.gd").unlink()

        payload = run_wrapper(project, expected_returncode=1)
        assert payload["ok"] is False
        assert payload["test_script_count"] == 0
        assert "No test scripts found" in payload["errors"][0]
        assert "test_case.gd does not count" in payload["errors"][0]

        allowed = run_wrapper(project, "--allow-empty")
        assert allowed["ok"] is True
        assert allowed["counts"]["tests"] == 0


# --- the real runs ---------------------------------------------------------

def test_mixed_suite_reports_every_status_exactly() -> None:
    if not godot_available():
        print("SKIP test_mixed_suite_reports_every_status_exactly (no godot)")
        return
    with mini_project(MIXED_SUITE) as project:
        (project / "scenes").mkdir(exist_ok=True)
        (project / "scenes/physics_world.tscn").write_text(PHYSICS_SCENE, encoding="utf-8")
        payload = run_wrapper(project, "--test-timeout", "2", expected_returncode=1)

        assert payload["ok"] is False
        assert payload["framework"] == "mini"
        counts = payload["counts"]
        assert counts == {
            "scripts": 1, "tests": 13, "passed": 7, "failed": 1, "errors": 1,
            "skipped": 1, "pending": 1, "risky": 1, "timed_out": 1, "non_test_failures": 0,
        }, counts
        # Every test lands in exactly one bucket.
        buckets = ["passed", "failed", "errors", "skipped", "pending", "risky", "timed_out"]
        assert sum(counts[key] for key in buckets) == counts["tests"]

        by_test = {entry["test"]: entry for entry in payload["results"]}

        # 1. A failing assert names both values, both types, and its own line.
        failed = by_test["test_b_fails_with_both_values_and_types"]
        assert failed["status"] == "failed"
        assert 'expected 3 (int) but got "3" (String)' in failed["message"]
        assert failed["message"].startswith("string vs int"), failed["message"]
        assert failed["line"] == source_line(project, "test_b", 'assert_eq("3", 3'), failed["line"]

        # 2. THE headline: a runtime error aborts the function with no exception
        #    and zero assertions, which a naive runner reports as a pass.
        dead = by_test["test_c_runtime_error_before_any_assert"]
        assert dead["status"] == "error", dead
        assert "Nil" in dead["message"] or "null" in dead["message"].lower()
        assert dead["source"].endswith("test_mixed.gd")
        assert dead["line"] == source_line(project, "test_c", "print(\"deref: \" + node.name)")

        # 3. ...unless the test says the error is expected.
        assert by_test["test_d_expected_error_is_allowed"]["status"] == "passed"

        # 4. A test with no assertion is risky, never a silent pass.
        risky = by_test["test_e_no_assertions"]
        assert risky["status"] == "risky" and risky["asserts"] == 0
        assert "no assertion" in risky["message"]

        assert by_test["test_f_skipped"]["status"] == "skipped"
        assert by_test["test_f_skipped"]["message"] == "needs a GPU"
        assert by_test["test_g_pending"]["status"] == "pending"
        assert by_test["test_h_awaits_and_passes"]["status"] == "passed"

        # 5. A hung coroutine fails its own test and the run continues.
        timed_out = by_test["test_i_times_out"]
        assert timed_out["status"] == "timeout"
        assert timed_out["duration_ms"] >= 1900, timed_out["duration_ms"]
        assert by_test["test_j_signals_with_arguments"]["status"] == "passed", by_test["test_j_signals_with_arguments"]
        assert by_test["test_k_scene_and_physics"]["status"] == "passed", by_test["test_k_scene_and_physics"]
        assert by_test["test_m_the_previous_test_left_nothing_held"]["status"] == "passed"

        # 6. failures[] is the actionable list: script, test, line, message.
        failures = {item["test"]: item for item in payload["failures"]}
        assert set(failures) == {
            "test_b_fails_with_both_values_and_types",
            "test_c_runtime_error_before_any_assert",
            "test_i_times_out",
        }, sorted(failures)
        for item in failures.values():
            assert item["script"].endswith("test_mixed.gd")
            assert item["message"]
            assert set(item) >= {"script", "test", "line", "message"}

        # 7. Lifecycle hooks ran in order, after_all included.
        order = (project / "lifecycle.txt").read_text(encoding="utf-8").split(",")
        assert order[0] == "before_all"
        assert order[1:4] == ["before_each", "after_each", "before_each"]
        assert order[-1] == "after_all"
        assert order.count("before_each") == 13
        assert order.count("after_each") == 12, "the timed-out test never reaches after_each"

        # 8. Nothing leaked.
        assert payload["scripts"][0]["orphans"] == 0, payload["scripts"]
        assert payload["notes"] == [], payload["notes"]


def test_select_filters_and_all_pass_suite_exits_zero() -> None:
    if not godot_available():
        print("SKIP test_select_filters_and_all_pass_suite_exits_zero (no godot)")
        return
    with mini_project(ALL_PASS_SUITE) as project:
        payload = run_wrapper(project)
        assert payload["ok"] is True
        assert payload["counts"]["tests"] == 3
        assert payload["counts"]["passed"] == 2
        assert payload["counts"]["pending"] == 1
        assert payload["failures"] == []

        filtered = run_wrapper(project, "--select", "test_two")
        assert filtered["counts"]["tests"] == 1
        assert filtered["results"][0]["test"] == "test_two"

        # --select also matches the script path, so a whole file can be run.
        by_path = run_wrapper(project, "--select", "test_mixed.gd")
        assert by_path["counts"]["tests"] == 3, by_path["counts"]

        # A --select that matches nothing is a typo, not a green run.
        nothing = run_wrapper(project, "--select", "no_such_name", expected_returncode=1)
        assert nothing["counts"]["tests"] == 0
        assert nothing["ok"] is False
        assert "matched no test" in nothing["errors"][0]
        assert "test_one" in nothing["errors"][0], nothing["errors"]
        assert run_wrapper(project, "--select", "no_such_name", "--allow-empty")["ok"] is True


def test_strict_makes_a_risky_test_fail() -> None:
    if not godot_available():
        print("SKIP test_strict_makes_a_risky_test_fail (no godot)")
        return
    suite = 'extends "res://tests/test_case.gd"\n\nfunc test_proves_nothing() -> void:\n\tvar _x := 1\n'
    with mini_project(suite) as project:
        lenient = run_wrapper(project)
        assert lenient["ok"] is True and lenient["counts"]["risky"] == 1

        strict = run_wrapper(project, "--strict", expected_returncode=1)
        assert strict["ok"] is False and strict["counts"]["risky"] == 1


def test_every_remaining_assertion_behaves() -> None:
    """Exercise every public assertion the mixed suite does not reach."""
    if not godot_available():
        print("SKIP test_every_remaining_assertion_behaves (no godot)")
        return
    with mini_project(ASSERT_SUITE) as project:
        payload = run_wrapper(project, expected_returncode=1)
        by_test = {entry["test"]: entry for entry in payload["results"]}
        everything = by_test["test_every_other_assertion"]
        assert everything["status"] == "passed", everything
        assert everything["asserts"] == 22, everything["asserts"]
        failed = by_test["test_fail_is_a_failure"]
        assert failed["status"] == "failed"
        assert failed["message"] == "explicitly failed"
        assert failed["asserts"] == 1
        assert payload["scripts"][0]["orphans"] == 0, "autofree()d nodes must not leak"

        # A node nobody frees is reported, so a leaking suite is visible.
        (project / "tests/test_leaky.gd").write_text(
            'extends "res://tests/test_case.gd"\n\n'
            "func test_leaks_on_purpose() -> void:\n"
            "\tvar orphan := Node.new()\n"
            "\tassert_not_null(orphan)\n", encoding="utf-8")
        leaky = run_wrapper(project, expected_returncode=1)
        report = next(item for item in leaky["scripts"] if item["script"].endswith("test_leaky.gd"))
        assert report["orphans"] >= 1, leaky["scripts"]
        assert any("orphan" in note for note in leaky["notes"]), leaky["notes"]


def test_broken_and_foreign_scripts_are_reported_not_skipped() -> None:
    if not godot_available():
        print("SKIP test_broken_and_foreign_scripts_are_reported_not_skipped (no godot)")
        return
    with mini_project('extends "res://tests/test_case.gd"\n\nfunc test_fine() -> void:\n\tassert_true(true)\n') as project:
        # A script with a parse error still `load()`s as a GDScript object, so
        # without an explicit check it would be written off as "not a test".
        (project / "tests/test_broken.gd").write_text(
            'extends "res://tests/test_case.gd"\n\nfunc test_x() -> void:\n\tthis is not gdscript !!\n',
            encoding="utf-8")
        (project / "tests/test_foreign.gd").write_text(
            "extends RefCounted\n\nfunc test_orphan() -> void:\n\tpass\n", encoding="utf-8")

        payload = run_wrapper(project, expected_returncode=1)
        assert payload["ok"] is False
        broken = [item for item in payload["failures"] if item["script"].endswith("test_broken.gd")]
        assert len(broken) == 1, payload["failures"]
        assert broken[0]["test"] == "<script>"
        assert "failed to load" in broken[0]["message"]
        assert "does not exist" in broken[0]["message"] or "Parse" in broken[0]["message"]
        assert payload["counts"]["non_test_failures"] == 1
        assert payload["counts"]["tests"] == 1, "only the healthy script contributes tests"
        assert any("test_foreign.gd" in note for note in payload["notes"]), payload["notes"]


def test_autoloads_work_and_class_name_gets_a_hint() -> None:
    """Autoloads resolve (the run is deferred past the first frame); a project
    class_name does not until `godot --import` has built the class cache, and
    the wrapper must say so instead of leaving a bare "not declared"."""
    if not godot_available():
        print("SKIP test_autoloads_work_and_class_name_gets_a_hint (no godot)")
        return
    suite = (
        'extends "res://tests/test_case.gd"\n\n'
        "func test_autoload_is_registered() -> void:\n"
        "\tassert_not_null(GameState)\n"
        "\tGameState.add_score(7)\n"
        "\tassert_eq(GameState.score, 7)\n"
    )
    with mini_project(suite) as project:
        (project / "scripts/game_state.gd").write_text(
            "extends Node\n\nvar score: int = 0\n\nfunc add_score(amount: int) -> void:\n\tscore += amount\n",
            encoding="utf-8")
        settings = project / "project.godot"
        settings.write_text(settings.read_text(encoding="utf-8")
                            + '\n[autoload]\n\nGameState="*res://scripts/game_state.gd"\n', encoding="utf-8")
        payload = run_wrapper(project)
        assert payload["ok"] is True, payload.get("failures")
        assert payload["counts"]["passed"] == 1

        # Now reference a class_name without a built cache.
        (project / "scripts/weapon.gd").write_text(
            "class_name Weapon\nextends RefCounted\n\nvar damage: int = 5\n", encoding="utf-8")
        (project / "tests/test_global_class.gd").write_text(
            'extends "res://tests/test_case.gd"\n\n'
            "func test_uses_a_global_class() -> void:\n"
            "\tassert_eq(Weapon.new().damage, 5)\n", encoding="utf-8")
        shutil.rmtree(project / ".godot", ignore_errors=True)
        broken = run_wrapper(project, expected_returncode=1)
        assert any("Weapon" in hint and "--import" in hint for hint in broken.get("hints", [])), broken.get("hints")

        subprocess.run([GODOT_BIN, "--headless", "--path", str(project), "--import"],
                       capture_output=True, text=True, check=False, timeout=180)
        fixed = run_wrapper(project)
        assert fixed["counts"]["passed"] == 2, fixed["counts"]


def test_framework_files_compile_without_warnings() -> None:
    """The base class, the runner and every sample must be warning-free.

    --debug --ignore-error-breaks is the point: without -d the engine emits no
    GDScript warnings at all, so a file full of them reads clean.
    """
    if not godot_available():
        print("SKIP test_framework_files_compile_without_warnings (no godot)")
        return
    with fixture_project() as project:
        check_dir = project / "framework_check"
        check_dir.mkdir()
        for template in sorted(TEMPLATES.glob("*.gd")):
            shutil.copy(template, check_dir / template.name)
        shutil.copy(MINI_RUNNER_GD, check_dir / "mini_test_runner.gd")
        # The samples path-extend res://tests/test_case.gd; point them at the copy.
        for path in check_dir.glob("*.gd"):
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("res://tests/test_case.gd", "res://framework_check/test_case.gd"), encoding="utf-8")

        completed = subprocess.run(
            [GODOT_BIN, "--headless", "--debug", "--ignore-error-breaks", "--path", str(project),
             "--script", str(DISPATCHER), "check_project", json.dumps({"project_path": "res://framework_check"})],
            capture_output=True, text=True, check=False, timeout=300, stdin=subprocess.DEVNULL)
        combined = completed.stdout + "\n" + completed.stderr
        parsed = subprocess.run(["python3", str(LOG_PARSER), "-"], input=combined,
                                capture_output=True, text=True, check=False)
        report = json.loads(parsed.stdout)
        for diagnostic in report["diagnostics"]:
            print("OFFENDING FRAMEWORK FILE: {file}:{line} [{severity}] {message}".format(
                file=diagnostic.get("file") or "?", line=diagnostic.get("line") or "?",
                severity=diagnostic["severity"], message=diagnostic["message"]))
        assert report["counts"] == {"total": 0, "errors": 0, "parse_errors": 0, "warnings": 0, "info": 0}, report["counts"]

        summary = last_json(completed.stdout)
        assert summary["failed_count"] == 0, summary["failed"]
        assert summary["checked"] == len(list(check_dir.glob("*.gd"))), summary


# --- helpers ---------------------------------------------------------------

def godot_available() -> bool:
    return shutil.which(GODOT_BIN) is not None


class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-mini-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class mini_project(fixture_project):
    """A fixture copy with the base class installed and one suite written."""

    def __init__(self, suite: str, name: str = "test_mixed.gd") -> None:
        self.suite = suite
        self.name = name

    def __enter__(self) -> Path:
        project = super().__enter__()
        tests = project / "tests"
        tests.mkdir()
        shutil.copy(TEMPLATES / "test_case.gd", tests / "test_case.gd")
        (tests / self.name).write_text(self.suite, encoding="utf-8")
        return project


def source_line(project: Path, test_prefix: str, needle: str) -> int:
    """1-based line of `needle` inside the suite, to check reported line numbers."""
    text = (project / "tests/test_mixed.gd").read_text(encoding="utf-8").splitlines()
    inside = False
    for index, line in enumerate(text, start=1):
        if line.startswith(f"func {test_prefix}"):
            inside = True
        elif inside and needle in line:
            return index
    raise AssertionError(f"{needle!r} not found after func {test_prefix}")


def last_json(stdout: str) -> dict:
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            return json.loads(stripped)
    raise AssertionError("no JSON payload on stdout")


def run_wrapper(project: Path, *extra_args: str, expected_returncode: int = 0) -> dict:
    result = subprocess.run(
        ["python3", str(RUNNER), str(project), *extra_args],
        capture_output=True, text=True, check=False, timeout=300,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"run_tests returned {result.returncode}, expected {expected_returncode}.\n"
            f"ARGS: {extra_args}\nSTDOUT:\n{result.stdout[-4000:]}\nSTDERR:\n{result.stderr[-2000:]}"
        )
    return json.loads(result.stdout)


if __name__ == "__main__":
    main()
