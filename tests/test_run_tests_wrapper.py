#!/usr/bin/env python3
"""Tests for the run_tests.py wrapper: detection, command shape, exit codes.

Covers all three frameworks the wrapper knows — the bundled `mini` one and the
two addons (GUT, GdUnit4) — at the CLI level only. The behaviour of the mini
runner itself lives in tests/test_mini_test.py.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
RUNNER = REPO_ROOT / "skill/godot/scripts/test/run_tests.py"
MINI_RUNNER_GD = REPO_ROOT / "skill/godot/scripts/test/mini_test_runner.gd"


def main() -> None:
    test_no_framework_detected()
    test_gut_detection_and_command()
    test_gdunit4_detection_and_command()
    test_gut_real_execution_path()
    test_empty_tests_dir_is_not_a_pass()
    test_mini_detection_and_command()
    test_addons_win_over_the_bundled_framework()
    print("All run_tests wrapper tests passed.")


def test_no_framework_detected() -> None:
    with fixture_project() as project:
        payload = run_wrapper(project, expected_returncode=1)
        assert payload["ok"] is False
        assert payload["framework"] == "none"
        # The bundled framework needs no download, so "none" must name the fix.
        assert "--init-mini" in payload["errors"][0]


def test_mini_detection_and_command() -> None:
    """--init-mini installs the bundled framework, and auto-detect picks it up."""
    with fixture_project() as project:
        created = run_wrapper(project, "--init-mini")
        assert created["ok"] is True
        assert created["framework"] == "mini"
        assert (project / "tests/test_case.gd").is_file()

        payload = run_wrapper(project, "--dry-run")
        assert payload["ok"] is True
        assert payload["framework"] == "mini"
        assert payload["tests_dir"] == "res://tests"
        assert payload["test_script_count"] == 1, "the base class is not a test script"
        command = payload["command"]
        assert str(MINI_RUNNER_GD) in command, command
        # Absolute --script path (a relative one would resolve under res://),
        # and the debugger pair that makes warnings and get_stack() work.
        assert command[command.index("--script") + 1] == str(MINI_RUNNER_GD)
        assert "--debug" in command and "--ignore-error-breaks" in command
        assert json.loads(command[-1])["tests_dir"] == "tests"


def test_addons_win_over_the_bundled_framework() -> None:
    """Detection order is gut -> gdunit4 -> mini, and --framework overrides it."""
    with fixture_project() as project:
        run_wrapper(project, "--init-mini")
        (project / "addons/gdUnit4/bin").mkdir(parents=True)
        (project / "addons/gdUnit4/bin/GdUnitCmdTool.gd").write_text("extends SceneTree\n", encoding="utf-8")
        assert run_wrapper(project, "--dry-run")["framework"] == "gdunit4"

        (project / "addons/gut").mkdir(parents=True)
        (project / "addons/gut/gut_cmdln.gd").write_text("extends SceneTree\n", encoding="utf-8")
        assert run_wrapper(project, "--dry-run")["framework"] == "gut"

        assert run_wrapper(project, "--dry-run", "--framework", "mini")["framework"] == "mini"


def test_gut_detection_and_command() -> None:
    with fixture_project() as project:
        (project / "addons/gut").mkdir(parents=True)
        (project / "addons/gut/gut_cmdln.gd").write_text("extends SceneTree\n", encoding="utf-8")
        (project / "test").mkdir()
        (project / "test/test_stub.gd").write_text("extends RefCounted\n", encoding="utf-8")
        payload = run_wrapper(project, "--dry-run")
        assert payload["ok"] is True
        assert payload["framework"] == "gut"
        assert payload["tests_dir"] == "res://test"
        assert "res://addons/gut/gut_cmdln.gd" in payload["command"]
        assert "-gexit" in payload["command"]


def test_gdunit4_detection_and_command() -> None:
    with fixture_project() as project:
        (project / "addons/gdUnit4/bin").mkdir(parents=True)
        (project / "addons/gdUnit4/bin/GdUnitCmdTool.gd").write_text("extends SceneTree\n", encoding="utf-8")
        (project / "tests").mkdir()
        (project / "tests/test_stub.gd").write_text("extends RefCounted\n", encoding="utf-8")
        payload = run_wrapper(project, "--dry-run")
        assert payload["ok"] is True
        assert payload["framework"] == "gdunit4"
        assert payload["tests_dir"] == "res://tests"
        assert "res://addons/gdUnit4/bin/GdUnitCmdTool.gd" in payload["command"]
        assert "--continue" in payload["command"]


def test_empty_tests_dir_is_not_a_pass() -> None:
    """A framework with nothing to run exits 0; that must not read as success."""
    with fixture_project() as project:
        (project / "addons/gut").mkdir(parents=True)
        (project / "addons/gut/gut_cmdln.gd").write_text("extends SceneTree\n", encoding="utf-8")
        (project / "test").mkdir()
        payload = run_wrapper(project, "--dry-run", expected_returncode=1)
        assert payload["ok"] is False
        assert payload["test_script_count"] == 0
        assert "No test scripts found" in payload["errors"][0]

        # ...and the escape hatch still allows it deliberately.
        allowed = run_wrapper(project, "--dry-run", "--allow-empty")
        assert allowed["ok"] is True
        assert allowed["test_script_count"] == 0


def test_gut_real_execution_path() -> None:
    """Exercise the non-dry-run path with a stub gut_cmdln.gd so the wrapper's
    actual invocation, exit-code mapping, and output-tail capture are covered
    without installing the real GUT addon."""
    with fixture_project() as project:
        (project / "addons/gut").mkdir(parents=True)
        (project / "addons/gut/gut_cmdln.gd").write_text(
            "extends SceneTree\n"
            "func _init() -> void:\n"
            "    print(\"STUB GUT: 3 passed / 0 failed\")\n"
            "    quit(0)\n",
            encoding="utf-8",
        )
        (project / "test").mkdir()
        # A real suite file: the wrapper refuses to call an empty directory a pass.
        (project / "test/test_stub.gd").write_text("extends RefCounted\n", encoding="utf-8")
        payload = run_wrapper(project)
        assert payload["ok"] is True
        assert payload["status"] == "passed"
        assert "STUB GUT" in payload["output_tail"]

        (project / "addons/gut/gut_cmdln.gd").write_text(
            "extends SceneTree\n"
            "func _init() -> void:\n"
            "    print(\"STUB GUT: 1 failed\")\n"
            "    quit(1)\n",
            encoding="utf-8",
        )
        failed = run_wrapper(project, expected_returncode=1)
        assert failed["ok"] is False
        assert failed["status"] == "failed"


class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-tests-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def run_wrapper(project: Path, *extra_args: str, expected_returncode: int = 0) -> dict:
    result = subprocess.run(
        ["python3", str(RUNNER), str(project), *extra_args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"run_tests returned {result.returncode}, expected {expected_returncode}.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    return json.loads(result.stdout)


if __name__ == "__main__":
    main()
