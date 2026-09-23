#!/usr/bin/env python3
"""Integration tests for the run_gdscript operation.

The point of this op is that it cannot lie: a GDScript runtime error aborts only
the function it happens in and hands the caller a plain `null` (verified on
4.7), so most of what is asserted here is about *failing loudly* — a parse error
numbered against the caller's own snippet, a runtime error reported as "did not
complete" with exit 1, and a timeout that fires even while the snippet is
suspended on an `await`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
DISPATCHER = REPO_ROOT / "skill/godot/scripts/core/dispatcher.gd"

AUTOLOAD_SCRIPT = """extends Node

var score: int = 7

func bump(by: int) -> int:
\tscore += by
\treturn score
"""

INVENTORY_SCRIPT = """extends RefCounted

var items: Array[String] = []

func add(item: String, count: int) -> int:
\tfor _index in range(count):
\t\titems.append(item)
\treturn items.size()

static func stack_label(item: String, count: int) -> String:
\treturn "%s x%d" % [item, count]

static func offset_by(base: Vector2, delta: Vector2) -> Vector2:
\treturn base + delta
"""


def main() -> None:
    if shutil.which("godot") is None:
        print("SKIP: godot is not on PATH; skipping run_gdscript tests.")
        return
    test_code_returns_typed_values()
    test_code_captures_prints_and_awaits()
    test_autoloads_are_available()
    test_parse_error_maps_line_numbers()
    test_runtime_error_is_not_success()
    test_timeout()
    test_expression_mode()
    test_script_path_and_method()
    test_scene_path()
    test_input_errors()
    print("All run_gdscript tests passed.")


def test_code_returns_typed_values() -> None:
    with fixture_project() as project:
        result = dispatch(project, "run_gdscript", {"code": "return 6 * 7"})
        assert result["ok"] is True, result
        assert result["mode"] == "code", result
        assert result["result"] == 42 and result["result_type"] == "int", result
        assert result["completed"] is True, result
        assert "prints" not in result, result

        # Everything goes back through variant_codec.encode, so a Vector2 comes
        # out as the same typed JSON the other ops accept as input.
        vector = dispatch(project, "run_gdscript", {
            "code": "var body := CharacterBody2D.new()\n"
                    "body.velocity = Vector2(120, 0)\n"
                    "var speed := body.velocity.length()\n"
                    "body.free()\n"
                    "return {\"velocity\": Vector2(120, 0), \"speed\": speed}"})
        assert vector["result"]["velocity"] == {"__type": "Vector2", "x": 120.0, "y": 0.0}, vector
        assert vector["result"]["speed"] == 120.0, vector
        assert vector["result_type"] == "Dictionary", vector

        # Space-indented and tab-indented snippets both have to compile: GDScript
        # refuses a file that mixes the two, so the wrapper copies the snippet's
        # own indentation character.
        for indent in ("\t", "    "):
            nested = dispatch(project, "run_gdscript", {
                "code": "var total := 0\nfor n in range(4):\n%stotal += n\nreturn total" % indent})
            assert nested["result"] == 6, (indent, nested)

        # Already-indented (pasted) code is dedented before wrapping.
        pasted = dispatch(project, "run_gdscript", {
            "code": "    var a := 2\n    var b := 3\n    return a * b"})
        assert pasted["result"] == 6, pasted

        # Dedent/indent handling must not rewrite anything inside a literal.
        literal = dispatch(project, "run_gdscript", {
            "code": "return \"tab\\t space\\tend\""})
        assert literal["result"] == "tab\t space\tend", literal

        deep = dispatch(project, "run_gdscript", {
            "code": "return {\"a\": {\"b\": {\"c\": {\"d\": 1}}}}", "max_depth": 1})
        assert "__truncated" in json.dumps(deep["result"]), deep


def test_code_captures_prints_and_awaits() -> None:
    with fixture_project() as project:
        printed = dispatch(project, "run_gdscript", {
            "code": "print(\"first\")\nprint(\"second\")\nreturn true"})
        assert printed["prints"] == ["first", "second"], printed
        assert printed["result"] is True, printed

        awaited = dispatch(project, "run_gdscript", {
            "code": "var frames := 0\n"
                    "for _i in range(3):\n"
                    "\tawait tree.process_frame\n"
                    "\tframes += 1\n"
                    "return frames"})
        assert awaited["result"] == 3, awaited
        assert awaited["completed"] is True, awaited

        timer = dispatch(project, "run_gdscript", {
            "code": "await tree.create_timer(0.05).timeout\nreturn \"timer fired\""})
        assert timer["result"] == "timer fired", timer

        warned = dispatch(project, "run_gdscript", {
            "code": "push_warning(\"careful\")\nreturn 1"})
        assert warned["ok"] is True, warned
        assert any(entry["message"] == "careful" for entry in warned["warnings"]), warned


def test_autoloads_are_available() -> None:
    with fixture_project() as project:
        add_autoload(project)
        from_code = dispatch(project, "run_gdscript", {"code": "return GameState.bump(5)"})
        assert from_code["result"] == 12, from_code

        from_expression = dispatch(project, "run_gdscript", {"expression": "GameState.score"})
        assert from_expression["result"] == 7, from_expression
        assert from_expression["mode"] == "expression", from_expression


def test_parse_error_maps_line_numbers() -> None:
    with fixture_project() as project:
        broken = dispatch_raw(project, "run_gdscript", {
            "code": "var x := 1\nthis is not gdscript\nreturn x"}, expected_returncode=1)
        assert "run_gdscript: code did not compile" in broken.stderr, broken.stderr
        # The wrapper adds a line; the reported number must be the caller's.
        assert "code:2:" in broken.stderr, broken.stderr
        assert "code:1:" not in broken.stderr and "code:3:" not in broken.stderr, broken.stderr
        assert "[this is not gdscript]" in broken.stderr, broken.stderr
        payload = last_json(broken)
        assert payload["ok"] is False and payload["completed"] is False, payload
        assert payload["errors"][0]["where"] == "code:2", payload
        # Our own diagnostics must not come back as the snippet's output.
        assert "prints" not in payload, payload

        deeper = dispatch_raw(project, "run_gdscript", {
            "code": "var a := 1\nvar b := 2\nvar c := 3\nreturn a + b + nope_function()"},
            expected_returncode=1)
        assert "code:4:" in deeper.stderr, deeper.stderr


def test_runtime_error_is_not_success() -> None:
    """The whole reason this op exists: a crashed snippet returns null, and a
    naive runner would report {"ok": true, "result": null}."""
    with fixture_project() as project:
        crashed = dispatch_raw(project, "run_gdscript", {
            "code": "var n = null\nn.explode()\nreturn 1"}, expected_returncode=1)
        assert "did not complete" in crashed.stderr, crashed.stderr
        assert "code:2:" in crashed.stderr, crashed.stderr
        assert "Nonexistent function 'explode'" in crashed.stderr, crashed.stderr
        payload = last_json(crashed)
        assert payload["ok"] is False, payload
        assert payload["result"] is None, payload
        assert len(payload["errors"]) == 1, payload

        # An error raised after an await must be caught the same way. (The value
        # has to be dynamically typed: a statically typed mistake is caught at
        # compile time instead, which is the other branch above.)
        late = dispatch_raw(project, "run_gdscript", {
            "code": "await tree.process_frame\nvar broken = null\nbroken.explode()\nreturn 1"},
            expected_returncode=1)
        assert "did not complete" in late.stderr, late.stderr
        assert "code:3:" in late.stderr, late.stderr
        assert last_json(late)["ok"] is False, late.stdout


def test_timeout() -> None:
    with fixture_project() as project:
        stuck = dispatch_raw(project, "run_gdscript", {
            "code": "await tree.create_timer(30.0).timeout\nreturn 1",
            "timeout_seconds": 1.0}, expected_returncode=1)
        assert "still running after 1.0s" in stuck.stderr, stuck.stderr
        payload = last_json(stuck)
        assert payload["timed_out"] is True and payload["completed"] is False, payload
        assert payload["ok"] is False, payload

        bad = dispatch_raw(project, "run_gdscript", {
            "code": "return 1", "timeout_seconds": 0}, expected_returncode=1)
        assert "timeout_seconds must be greater than 0" in bad.stderr, bad.stderr


def test_expression_mode() -> None:
    with fixture_project() as project:
        value = dispatch(project, "run_gdscript", {"expression": "Vector2(3, 4).length()"})
        assert value["result"] == 5.0 and value["result_type"] == "float", value

        typed = dispatch(project, "run_gdscript", {"expression": "Vector2(1, 2) * 3"})
        assert typed["result"] == {"__type": "Vector2", "x": 3.0, "y": 6.0}, typed

        # An Expression has no scope, so singletons are handed in as inputs.
        setting = dispatch(project, "run_gdscript", {
            "expression": "ProjectSettings.get_setting(\"physics/2d/default_gravity\")"})
        assert setting["result"] == 980.0, setting
        assert dispatch(project, "run_gdscript", {"expression": "OS.has_feature(\"editor\")"})[
            "result_type"] == "bool"

        broken = dispatch_raw(project, "run_gdscript", {
            "expression": "1 +* 2"}, expected_returncode=1)
        assert "expression did not parse" in broken.stderr, broken.stderr
        assert "use `code` for those" in broken.stderr, broken.stderr

        failing = dispatch_raw(project, "run_gdscript", {
            "expression": "Vector2(1, 2).no_such_method()"}, expected_returncode=1)
        assert "expression failed at runtime" in failing.stderr, failing.stderr

        unknown = dispatch_raw(project, "run_gdscript", {
            "expression": "NoSuchSingleton.frobnicate()"}, expected_returncode=1)
        assert "Named values it can see:" in unknown.stderr, unknown.stderr
        assert "ProjectSettings" in unknown.stderr and "tree" in unknown.stderr, unknown.stderr


def test_script_path_and_method() -> None:
    with fixture_project() as project:
        (project / "scripts/inventory.gd").write_text(INVENTORY_SCRIPT, encoding="utf-8")

        # `static func` is detected, so no instance is built.
        static_call = dispatch(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd", "method": "stack_label",
            "args": ["potion", 3]})
        assert static_call["result"] == "potion x3", static_call
        assert static_call["mode"] == "script_path", static_call

        # args go through variant_codec.decode, so typed JSON works.
        typed = dispatch(project, "run_gdscript", {
            "script_path": "res://scripts/inventory.gd", "method": "offset_by",
            "args": [{"__type": "Vector2", "x": 10, "y": 4},
                     {"__type": "Vector2", "x": 1, "y": -4}]})
        assert typed["result"] == {"__type": "Vector2", "x": 11.0, "y": 0.0}, typed

        # A non-static method is called on script.new() without being asked.
        instance_call = dispatch(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd", "method": "add", "args": ["rock", 4]})
        assert instance_call["result"] == 4, instance_call

        forced = dispatch(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd", "method": "stack_label",
            "args": ["gem", 2], "instantiate": True})
        assert forced["result"] == "gem x2", forced

        refused = dispatch_raw(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd", "method": "add", "args": ["rock", 1],
            "instantiate": False}, expected_returncode=1)
        assert "is not static" in refused.stderr, refused.stderr

        missing = dispatch_raw(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd", "method": "ad"}, expected_returncode=1)
        assert "has no function ad" in missing.stderr, missing.stderr
        assert "did you mean add" in missing.stderr, missing.stderr
        assert "It declares:" in missing.stderr, missing.stderr

        absent = dispatch_raw(project, "run_gdscript", {
            "script_path": "scripts/nope.gd", "method": "add"}, expected_returncode=1)
        assert "script not found: res://scripts/nope.gd" in absent.stderr, absent.stderr

        no_method = dispatch_raw(project, "run_gdscript", {
            "script_path": "scripts/inventory.gd"}, expected_returncode=1)
        assert "script_path needs method" in no_method.stderr, no_method.stderr


def test_scene_path() -> None:
    with fixture_project() as project:
        result = dispatch(project, "run_gdscript", {
            "scene_path": "scenes/existing_ui.tscn",
            "code": "return [scene.get_class(), scene.get_child_count()]"})
        assert result["result"][0] == "Control", result
        assert result["result"][1] == 2, result

        as_input = dispatch(project, "run_gdscript", {
            "scene_path": "scenes/existing_ui.tscn", "expression": "scene.get_class()"})
        assert as_input["result"] == "Control", as_input

        missing = dispatch_raw(project, "run_gdscript", {
            "scene_path": "scenes/nope.tscn", "code": "return 1"}, expected_returncode=1)
        assert "scene_path not found" in missing.stderr, missing.stderr


def test_input_errors() -> None:
    with fixture_project() as project:
        nothing = dispatch_raw(project, "run_gdscript", {}, expected_returncode=1)
        assert "exactly one of code, expression or script_path" in nothing.stderr, nothing.stderr

        both = dispatch_raw(project, "run_gdscript", {
            "code": "return 1", "expression": "2"}, expected_returncode=1)
        assert "got code and expression" in both.stderr, both.stderr

        empty = dispatch_raw(project, "run_gdscript", {"code": "   "}, expected_returncode=1)
        assert "code is empty" in empty.stderr, empty.stderr

        depth = dispatch_raw(project, "run_gdscript", {
            "code": "return 1", "max_depth": -1}, expected_returncode=1)
        assert "max_depth must be 0 or more" in depth.stderr, depth.stderr

        unknown = dispatch_raw(project, "run_gdscript", {
            "code": "return 1", "result": 3}, expected_returncode=1)
        assert "Unknown parameter for run_gdscript: result" in unknown.stderr, unknown.stderr


# --- helpers ---------------------------------------------------------------

class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-run-gdscript-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def add_autoload(project: Path) -> None:
    (project / "scripts/game_state.gd").write_text(AUTOLOAD_SCRIPT, encoding="utf-8")
    with (project / "project.godot").open("a", encoding="utf-8") as handle:
        handle.write('\n[autoload]\n\nGameState="*res://scripts/game_state.gd"\n')


def last_json(result: subprocess.CompletedProcess) -> dict:
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise AssertionError("No JSON payload.\n%s\n%s" % (result.stdout, result.stderr))


def dispatch(project: Path, operation: str, params: dict, expected_returncode: int = 0) -> dict:
    return last_json(dispatch_raw(project, operation, params, expected_returncode))


def dispatch_raw(project: Path, operation: str, params: dict,
                 expected_returncode: int = 0) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params, separators=(",", ":"))],
        capture_output=True, text=True, check=False, timeout=120,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            "%s returned %d, expected %d.\n%s\n%s"
            % (operation, result.returncode, expected_returncode, result.stdout, result.stderr))
    return result


if __name__ == "__main__":
    main()
