#!/usr/bin/env python3
"""Regression tests for tooling that reported success while something was wrong.

Each case here was a real defect: the command exited 0, or printed a clean JSON
summary, while the project was broken or the requested change had not been made.

- A misspelled parameter key was silently ignored, so the operation fell back to
  its default, saved the scene, and reported success.
- Reading a parameter with attribute access (``params.scene_path``) raised a
  GDScript runtime error on a missing key, which aborts ``execute()`` without
  recording an error — the dispatcher then exited 0.
- ``.gdshader`` files were only loaded, never compiled, so a shader full of
  syntax errors passed validation.
- Scenes were only loaded, never instantiated, so every broken node hierarchy
  passed: a root node carrying ``parent="."`` and a non-root node with no
  ``parent=`` both make ``instantiate()`` return null, and a ``parent=`` naming a
  node that does not exist is silently reparented to the root.
- ``run_tests.py`` reported a pass when the suite contained nothing to run.
- ``export_project.py`` trusted the exporter's exit code without checking that
  an artifact was actually produced.

The lint and pure-Python tests run everywhere. The rest need a local ``godot``
CLI (GODOT_BIN or ``godot`` on PATH) and are skipped with a notice.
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
SCRIPTS_ROOT = SKILL_ROOT / "scripts"
DISPATCHER = SCRIPTS_ROOT / "core/dispatcher.gd"
VALIDATE_PROJECT = SCRIPTS_ROOT / "debug/validate_project.py"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")
TEMP_ROOTS: list[Path] = []

sys.path.insert(0, str(SCRIPTS_ROOT / "export"))
from export_project import artifact_is_present  # noqa: E402

# Dictionary members that are method calls, not parameter reads.
DICTIONARY_METHODS = {
    "get", "has", "keys", "values", "size", "is_empty", "erase", "merge",
    "duplicate", "hash", "has_all", "find_key", "get_or_add", "clear", "sort",
    "make_read_only", "is_read_only", "merged", "recursive_equal", "assign",
}
ATTRIBUTE_ACCESS = re.compile(r"\bparams\.([a-z_][a-z_0-9]*)")


def godot_available() -> bool:
    return shutil.which(GODOT_BIN) is not None


def fixture_copy() -> Path:
    root = Path(tempfile.mkdtemp(prefix="godot-silent-test-"))
    TEMP_ROOTS.append(root)
    project = root / "project"
    shutil.copytree(FIXTURE_ROOT, project)
    return project


def dispatch(project: Path, operation: str, params: dict, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [GODOT_BIN, "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params), *extra],
        capture_output=True,
        text=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def test_no_attribute_style_parameter_access() -> None:
    """Keys must be read with get()/has().

    Two reasons, both of which produced silent failures: attribute access
    raises at runtime on a missing key (aborting execute() without recording an
    error, so the dispatcher exits 0), and the dispatcher's unknown-parameter
    check derives its allowlist from get()/has() literals, so an
    attribute-accessed key would be rejected as unknown.
    """
    offenders: list[str] = []
    for path in sorted(SCRIPTS_ROOT.rglob("*.gd")):
        source = path.read_text(encoding="utf-8")
        for line_number, line in enumerate(source.splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue
            for name in ATTRIBUTE_ACCESS.findall(line):
                if name not in DICTIONARY_METHODS:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{line_number}: params.{name}")
    assert not offenders, (
        "Use params.get(\"key\", default) / params.has(\"key\") instead of attribute access:\n"
        + "\n".join(offenders)
    )


def test_artifact_presence_check() -> None:
    root = Path(tempfile.mkdtemp(prefix="godot-artifact-test-"))
    TEMP_ROOTS.append(root)
    missing = root / "nothing.zip"
    assert artifact_is_present(missing) is False

    empty = root / "empty.zip"
    empty.write_bytes(b"")
    assert artifact_is_present(empty) is False

    real = root / "game.zip"
    real.write_bytes(b"PK\x03\x04")
    assert artifact_is_present(real) is True

    empty_dir = root / "bundle"
    empty_dir.mkdir()
    assert artifact_is_present(empty_dir) is False
    (empty_dir / "Info.plist").write_text("x", encoding="utf-8")
    assert artifact_is_present(empty_dir) is True


def test_unknown_parameter_is_rejected() -> None:
    if not godot_available():
        print("SKIP test_unknown_parameter_is_rejected (no godot)")
        return
    project = fixture_copy()
    before = (project / "scenes/card.tscn").read_text(encoding="utf-8")
    result = dispatch(project, "add_node", {
        "scene_path": "scenes/card.tscn",
        "parent_path": "root",            # real key is parent_node_path
        "node_type": "Node2D",
        "node_name": "Injected",
    })
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Unknown parameter for add_node: parent_path" in result.stderr, result.stderr
    assert "parent_node_path" in result.stderr, "the error should suggest the real key"
    # The scene must be untouched: the old behaviour parented to the root and saved.
    assert (project / "scenes/card.tscn").read_text(encoding="utf-8") == before


def test_correct_parameters_still_accepted() -> None:
    if not godot_available():
        print("SKIP test_correct_parameters_still_accepted (no godot)")
        return
    project = fixture_copy()
    result = dispatch(project, "add_node", {
        "scene_path": "scenes/card.tscn",
        "parent_node_path": "root",
        "node_type": "Node2D",
        "node_name": "Good",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'name="Good"' in (project / "scenes/card.tscn").read_text(encoding="utf-8")


def test_unknown_parameter_inside_a_batch_action_is_rejected() -> None:
    if not godot_available():
        print("SKIP test_unknown_parameter_inside_a_batch_action_is_rejected (no godot)")
        return
    project = fixture_copy()
    result = dispatch(project, "scene_batch", {
        "scene_path": "scenes/card.tscn",
        "actions": [{"type": "add_node", "parent_path": "root",
                     "node_type": "Node2D", "node_name": "N"}],
    })
    assert result.returncode != 0, result.stdout + result.stderr
    assert "actions[0].parent_path" in result.stderr, result.stderr


def test_free_form_value_dictionaries_are_not_treated_as_parameters() -> None:
    """`properties` holds user data; its keys must never be checked as params."""
    if not godot_available():
        print("SKIP test_free_form_value_dictionaries_are_not_treated_as_parameters (no godot)")
        return
    project = fixture_copy()
    result = dispatch(project, "configure_node", {
        "scene_path": "scenes/card.tscn",
        "node_path": "root",
        "properties": {"name": "Renamed", "process_mode": 1},
    })
    assert "Unknown parameter" not in result.stderr, result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


def test_skip_param_check_escape_hatch() -> None:
    if not godot_available():
        print("SKIP test_skip_param_check_escape_hatch (no godot)")
        return
    project = fixture_copy()
    result = dispatch(project, "add_node", {
        "scene_path": "scenes/card.tscn",
        "parent_path": "root",
        "node_type": "Node2D",
        "node_name": "Escaped",
    }, "--skip-param-check")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Unknown parameter" not in result.stderr


def test_missing_required_parameter_errors_instead_of_crashing() -> None:
    """export_mesh_library used to raise a runtime error here and still exit 0."""
    if not godot_available():
        print("SKIP test_missing_required_parameter_errors_instead_of_crashing (no godot)")
        return
    project = fixture_copy()
    result = dispatch(project, "export_mesh_library", {})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "SCRIPT ERROR" not in result.stderr, "should be a reported error, not a crash"
    assert "requires scene_path and output_path" in result.stderr, result.stderr


def shader_project(shader_source: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix="godot-shader-test-"))
    TEMP_ROOTS.append(root)
    (root / "shaders").mkdir()
    (root / "scenes").mkdir()
    (root / "project.godot").write_text(
        'config_version=5\n[application]\nconfig/name="ShaderTest"\n'
        'run/main_scene="res://scenes/main.tscn"\n',
        encoding="utf-8",
    )
    (root / "scenes/main.tscn").write_text(
        '[gd_scene format=3]\n[node name="Main" type="Node2D"]\n', encoding="utf-8"
    )
    (root / "shaders/effect.gdshader").write_text(shader_source, encoding="utf-8")
    return root


BROKEN_SHADER = """shader_type canvas_item;

void fragment() {
\tCOLOR = vec4(1.0, 0.0, 0.0);
}
"""

VALID_SHADER = """shader_type canvas_item;

void fragment() {
\tCOLOR = vec4(1.0, 0.0, 0.0, 1.0);
}
"""


def validate(project: Path, *flags: str) -> dict:
    result = subprocess.run(
        ["python3", str(VALIDATE_PROJECT), str(project), *flags],
        capture_output=True, text=True, check=False,
    )
    report = json.loads(result.stdout)
    report["_returncode"] = result.returncode
    return report


def test_broken_shader_fails_validation() -> None:
    """load() never compiles a shader, so this used to pass cleanly."""
    if not godot_available():
        print("SKIP test_broken_shader_fails_validation (no godot)")
        return
    report = validate(shader_project(BROKEN_SHADER))
    assert report["ok"] is False, report
    shader_errors = [d for d in report["diagnostics"] if d["severity"] == "shader_error"]
    assert shader_errors, report["diagnostics"]
    # The compile error carries no path of its own; check_project's marker is
    # what lets the parser attribute it back to the file.
    assert shader_errors[0]["file"] == "res://shaders/effect.gdshader", shader_errors[0]
    assert shader_errors[0]["line"] == 4, shader_errors[0]


def test_broken_shader_fails_check_project_itself() -> None:
    """The op used to count a shader that does not compile as ok and exit 0 —
    only a caller that parsed stderr afterwards ever found out. At draw time the
    engine silently falls back to the default material, so nothing else does."""
    if not godot_available():
        print("SKIP test_broken_shader_fails_check_project_itself (no godot)")
        return
    project = shader_project(BROKEN_SHADER)
    (project / "shaders/fine.gdshader").write_text(VALID_SHADER, encoding="utf-8")
    result = dispatch(project, "check_project", {})
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert result.returncode == 1, result.stdout + result.stderr
    assert payload["failed_count"] == 1, payload["failed"]
    failure = payload["failed"][0]
    # Two shaders, one broken: the failure names the right one (the in-process
    # capture does not depend on how the caller interleaves stdout and stderr).
    assert failure["path"] == "res://shaders/effect.gdshader" and failure["kind"] == "shader", failure
    assert "shader compile error at line 4" in failure["reason"], failure


def test_valid_shader_passes_validation() -> None:
    if not godot_available():
        print("SKIP test_valid_shader_passes_validation (no godot)")
        return
    report = validate(shader_project(VALID_SHADER))
    assert report["ok"] is True, report
    assert report["counts"]["errors"] == 0, report


# --- Broken node hierarchies -----------------------------------------------
# load() accepts every one of these; only PackedScene.instantiate() rejects them.
# The fixtures are written into throwaway projects rather than added under
# tests/fixtures/minimal_project, whose file count other tests assert on.

ROOT_WITH_PARENT = """[gd_scene format=3]

[node name="Root" type="Node2D" parent="."]

[node name="Child" type="Node2D" parent="."]
"""

MISSING_PARENT = """[gd_scene format=3]

[node name="Root" type="Node2D"]

[node name="Child" type="Node2D"]
"""

VANISHED_PARENT = """[gd_scene format=3]

[node name="Root" type="Node2D"]

[node name="Panel" type="Panel" parent="."]

[node name="Label" type="Label" parent="VBox"]
"""

# Every node under the root: a *valid* scene that instantiates silently. The
# instantiate pass deliberately does not report it — only inspect_scene does.
FLAT_TREE = """[gd_scene format=3]

[node name="Root" type="Control"]

[node name="A" type="Label" parent="."]

[node name="B" type="Label" parent="."]
"""


def scene_project(scenes: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="godot-scene-test-"))
    TEMP_ROOTS.append(root)
    (root / "scenes").mkdir()
    (root / "project.godot").write_text(
        'config_version=5\n[application]\nconfig/name="SceneTest"\n', encoding="utf-8"
    )
    for name, source in scenes.items():
        (root / "scenes" / name).write_text(source, encoding="utf-8")
    return root


def check_project(project: Path, params: dict | None = None) -> tuple[dict, subprocess.CompletedProcess[str]]:
    """Run the check_project op and return (parsed JSON summary, process)."""
    result = dispatch(project, "check_project", params if params is not None else {})
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line), result
    raise AssertionError("check_project printed no JSON:\n" + result.stdout + result.stderr)


def test_invalid_scene_hierarchies_fail_check_project() -> None:
    """Both null-instantiate shapes must be reported; load() alone passes them."""
    if not godot_available():
        print("SKIP test_invalid_scene_hierarchies_fail_check_project (no godot)")
        return
    project = scene_project({"root_with_parent.tscn": ROOT_WITH_PARENT,
                             "missing_parent.tscn": MISSING_PARENT})
    payload, result = check_project(project)
    assert payload["instantiate"] is True, payload
    assert payload["failed_count"] == 2, payload
    failed = {entry["path"]: entry["reason"] for entry in payload["failed"]}
    assert set(failed) == {"res://scenes/root_with_parent.tscn", "res://scenes/missing_parent.tscn"}, failed
    for reason in failed.values():
        assert "instantiate() returned null" in reason, reason
        assert "Invalid scene" in reason, reason
    # The engine's own errors must reach stderr for the documented
    # `2>&1 | godot_log_parser.py` pipe to pick them up.
    assert "Invalid scene: root node Root cannot specify a parent node" in result.stderr, result.stderr
    assert "Invalid scene: node Child does not specify its parent node" in result.stderr, result.stderr
    assert result.returncode != 0, "a failed file must make the dispatcher exit non-zero"


def test_invalid_scene_hierarchies_fail_validate_project() -> None:
    if not godot_available():
        print("SKIP test_invalid_scene_hierarchies_fail_validate_project (no godot)")
        return
    report = validate(scene_project({"root_with_parent.tscn": ROOT_WITH_PARENT,
                                     "missing_parent.tscn": MISSING_PARENT}))
    assert report["ok"] is False, report
    assert report["_returncode"] == 1, report["_returncode"]
    assert report["static"]["failed_count"] == 2, report["static"]
    hierarchy = [d for d in report["diagnostics"] if d["category"] == "scene_hierarchy"]
    assert len(hierarchy) == 2, report["diagnostics"]
    assert all(d["severity"] == "error" for d in hierarchy), hierarchy


def test_instantiate_can_be_turned_off() -> None:
    """The opt-out restores the old load-only behaviour, both op and wrapper."""
    if not godot_available():
        print("SKIP test_instantiate_can_be_turned_off (no godot)")
        return
    project = scene_project({"root_with_parent.tscn": ROOT_WITH_PARENT,
                             "missing_parent.tscn": MISSING_PARENT})
    payload, result = check_project(project, {"instantiate": False})
    assert payload["instantiate"] is False, payload
    assert payload["failed_count"] == 0, payload
    assert payload["scenes_instantiated"] == 0, payload
    assert "Invalid scene" not in result.stderr, result.stderr

    report = validate(project, "--no-instantiate")
    assert report["ok"] is True, report
    assert report["static"]["instantiate"] is False, report["static"]


def test_unknown_check_project_parameter_is_still_rejected() -> None:
    if not godot_available():
        print("SKIP test_unknown_check_project_parameter_is_still_rejected (no godot)")
        return
    result = dispatch(scene_project({"flat.tscn": FLAT_TREE}), "check_project", {"instantiat": True})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Unknown parameter for check_project: instantiat" in result.stderr, result.stderr
    assert "did you mean instantiate" in result.stderr, result.stderr


def test_vanished_parent_path_is_reported_as_a_warning() -> None:
    """The engine reparents the node and only warns, so this is not a failure —
    but the warning must reach stderr, carry the scene path, and fail a
    --warnings-as-errors run."""
    if not godot_available():
        print("SKIP test_vanished_parent_path_is_reported_as_a_warning (no godot)")
        return
    project = scene_project({"vanished_parent.tscn": VANISHED_PARENT})
    payload, result = check_project(project)
    assert payload["failed_count"] == 0, payload
    assert payload["scenes_instantiated"] == 1, payload
    assert "has vanished when instantiating" in result.stderr, result.stderr
    assert "res://scenes/vanished_parent.tscn" in result.stderr, result.stderr

    report = validate(project)
    warnings = [d for d in report["diagnostics"] if d["category"] == "scene_hierarchy"]
    assert len(warnings) == 1, report["diagnostics"]
    assert warnings[0]["severity"] == "warning", warnings[0]
    assert warnings[0]["file"] == "res://scenes/vanished_parent.tscn", warnings[0]
    assert report["ok"] is True, "a vanished parent path is a warning, not an error"
    strict = validate(project, "--warnings-as-errors")
    assert strict["ok"] is False, strict
    assert strict["_returncode"] == 1, strict["_returncode"]


def test_flat_tree_still_passes_the_instantiate_pass() -> None:
    """Documented non-catch: a fully flat tree is a valid scene. Only
    inspect_scene reveals it, and the docs must not claim otherwise."""
    if not godot_available():
        print("SKIP test_flat_tree_still_passes_the_instantiate_pass (no godot)")
        return
    report = validate(scene_project({"flat.tscn": FLAT_TREE}))
    assert report["ok"] is True, report
    assert report["counts"]["errors"] == 0 and report["counts"]["warnings"] == 0, report["counts"]


def test_healthy_project_passes_with_instantiate_on() -> None:
    if not godot_available():
        print("SKIP test_healthy_project_passes_with_instantiate_on (no godot)")
        return
    payload, result = check_project(fixture_copy())
    assert payload["failed_count"] == 0, payload
    assert payload["scenes_instantiated"] == payload["counts"]["scenes"] > 0, payload
    assert result.returncode == 0, result.stdout + result.stderr
    report = validate(FIXTURE_ROOT)
    assert report["ok"] is True, report
    assert report["static"]["scenes_instantiated"] > 0, report["static"]


def test_parameter_that_belongs_to_another_operation_is_rejected() -> None:
    """The derived key set is a union over everything an operation preloads, so
    configure_node accepted attach_script's "script_properties", ignored it, and
    reported the scene as saved. The curated catalog knows who owns a key."""
    if not godot_available():
        print("SKIP test_parameter_that_belongs_to_another_operation_is_rejected (no godot)")
        return
    project = fixture_copy()
    scene = project / "scenes/existing_ui.tscn"
    before = scene.read_bytes()

    in_action = dispatch(project, "scene_batch", {"scene_path": "scenes/existing_ui.tscn", "actions": [
        {"type": "configure_node", "node_path": "root", "script_properties": {"speed": 3}}]})
    assert in_action.returncode == 1, in_action.stdout + in_action.stderr
    assert 'Misplaced parameter for scene_batch action "configure_node": actions[0].script_properties' in in_action.stderr
    assert "attach_script" in in_action.stderr and "properties" in in_action.stderr, in_action.stderr

    standalone = dispatch(project, "configure_node", {
        "scene_path": "scenes/existing_ui.tscn", "node_path": "root", "script_properties": {"speed": 3}})
    assert standalone.returncode == 1 and "Misplaced parameter for configure_node" in standalone.stderr, standalone.stderr

    hoisted = dispatch(project, "scene_batch", {"scene_path": "scenes/existing_ui.tscn", "node_path": "root", "actions": []})
    assert hoisted.returncode == 1 and "Misplaced parameter for scene_batch: node_path" in hoisted.stderr, hoisted.stderr
    assert scene.read_bytes() == before, "a rejected call must not touch the scene"

    # The batch-owned keys repeated inside an action stay harmless, a key no
    # schema documents is left to the derived check, and the escape hatch works.
    tolerated = dispatch(project, "scene_batch", {"scene_path": "scenes/existing_ui.tscn", "actions": [
        {"type": "configure_node", "scene_path": "scenes/existing_ui.tscn", "node_path": "root", "metadata": {"probe": 1}}]})
    assert tolerated.returncode == 0, tolerated.stdout + tolerated.stderr
    skipped = dispatch(project, "configure_node", {
        "scene_path": "scenes/existing_ui.tscn", "node_path": "root", "script_properties": {}}, "--skip-param-check")
    assert skipped.returncode == 0, skipped.stdout + skipped.stderr


def test_indexed_edit_of_an_external_resource_is_saved() -> None:
    """"material:..." on a node whose material is its own .tres edits that file's
    resource. Saving only the scene used to drop the edit and report success; a
    path into an imported file can never be saved, so it is refused."""
    if not godot_available():
        print("SKIP test_indexed_edit_of_an_external_resource_is_saved (no godot)")
        return
    project = fixture_copy()
    made = dispatch(project, "resource_batch", {
        "resource_path": "materials/shared.tres", "create_if_missing": True, "resource_type": "CanvasItemMaterial",
        "actions": [{"type": "set_properties", "properties": {"blend_mode": 0}}]})
    assert made.returncode == 0, made.stdout + made.stderr
    built = dispatch(project, "scene_batch", {
        "scene_path": "scenes/shared_probe.tscn", "create_if_missing": True, "root_node_type": "Node2D",
        "actions": [{"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite",
                     "properties": {"material": {"__resource": "res://materials/shared.tres"}}}]})
    assert built.returncode == 0, built.stdout + built.stderr

    edited = dispatch(project, "configure_node", {
        "scene_path": "scenes/shared_probe.tscn", "node_path": "root/Sprite",
        "indexed_properties": {"material:blend_mode": 1}})
    assert edited.returncode == 0, edited.stdout + edited.stderr
    assert "Also saved res://materials/shared.tres" in edited.stdout, edited.stdout
    assert "blend_mode = 1" in (project / "materials/shared.tres").read_text(encoding="utf-8")

    # The fixture's theme texture is absent, so point at an imported-style file instead.
    (project / "art").mkdir(exist_ok=True)
    (project / "art/pixel.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="#f00"/></svg>',
        encoding="utf-8")
    imported = subprocess.run([GODOT_BIN, "--headless", "--path", str(project), "--import"],
                              capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
    assert imported.returncode == 0, imported.stdout + imported.stderr
    textured = dispatch(project, "configure_node", {
        "scene_path": "scenes/shared_probe.tscn", "node_path": "root/Sprite",
        "properties": {"texture": {"__resource": "res://art/pixel.svg"}}})
    assert textured.returncode == 0, textured.stdout + textured.stderr
    refused = dispatch(project, "configure_node", {
        "scene_path": "scenes/shared_probe.tscn", "node_path": "root/Sprite",
        "indexed_properties": {"texture:resource_name": "renamed"}})
    assert refused.returncode == 1 and "cannot be saved" in refused.stderr, refused.stdout + refused.stderr


def test_indexed_path_that_resolves_nowhere_is_rejected() -> None:
    """Object.set_indexed() says nothing when a path leads nowhere, so
    {"content_margin/left": 12} on a StyleBoxFlat and {"offset/x": 9} on a
    Sprite2D were accepted, changed nothing, and were reported as applied."""
    if not godot_available():
        print("SKIP test_indexed_path_that_resolves_nowhere_is_rejected (no godot)")
        return
    project = fixture_copy()

    def style(properties: dict) -> subprocess.CompletedProcess[str]:
        return dispatch(project, "resource_batch", {
            "resource_path": "theme/probe_style.tres", "create_if_missing": True, "resource_type": "StyleBoxFlat",
            "actions": [{"type": "set_indexed_properties", "properties": properties}]})

    slashed = style({"content_margin/left": 12.0})
    assert slashed.returncode == 1, slashed.stdout + slashed.stderr
    assert 'did you mean "content_margin_left"' in slashed.stderr, slashed.stderr
    assert not (project / "theme/probe_style.tres").exists(), "a rejected batch must not write the resource"

    member = style({"shadow_offset:w": 4.0})
    assert member.returncode == 1 and '"w" is not a member of Vector2' in member.stderr, member.stderr

    built = dispatch(project, "scene_batch", {
        "scene_path": "scenes/indexed_probe.tscn", "create_if_missing": True, "root_node_type": "Node2D",
        "actions": [{"type": "add_node", "node_type": "Sprite2D", "node_name": "Sprite"}]})
    assert built.returncode == 0, built.stdout + built.stderr
    wrong_separator = dispatch(project, "configure_node", {
        "scene_path": "scenes/indexed_probe.tscn", "node_path": "root/Sprite", "indexed_properties": {"offset/x": 9.0}})
    assert wrong_separator.returncode == 1 and 'did you mean "offset:x"' in wrong_separator.stderr, wrong_separator.stderr
    through_null = dispatch(project, "configure_node", {
        "scene_path": "scenes/indexed_probe.tscn", "node_path": "root/Sprite",
        "indexed_properties": {"material:blend_mode": 1}})
    assert through_null.returncode == 1 and "is null" in through_null.stderr, through_null.stderr

    good = style({"shadow_offset:x": 4.0})
    assert good.returncode == 0, good.stdout + good.stderr
    assert "shadow_offset = Vector2(4, 0)" in (project / "theme/probe_style.tres").read_text(encoding="utf-8")
    applied = dispatch(project, "configure_node", {
        "scene_path": "scenes/indexed_probe.tscn", "node_path": "root/Sprite", "indexed_properties": {"offset:x": 9.0}})
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "offset = Vector2(9, 0)" in (project / "scenes/indexed_probe.tscn").read_text(encoding="utf-8")


def test_create_scene_does_not_overwrite_silently() -> None:
    """Re-running create_scene on a scene that already held work replaced it with
    a bare root and logged "created successfully"."""
    if not godot_available():
        print("SKIP test_create_scene_does_not_overwrite_silently (no godot)")
        return
    project = fixture_copy()
    scene = project / "scenes/existing_ui.tscn"
    before = scene.read_bytes()
    refused = dispatch(project, "create_scene", {"scene_path": "scenes/existing_ui.tscn", "root_node_type": "Node2D"})
    assert refused.returncode == 1 and "already exists" in refused.stderr and "overwrite" in refused.stderr, refused.stderr
    assert scene.read_bytes() == before

    replaced = dispatch(project, "create_scene", {
        "scene_path": "scenes/existing_ui.tscn", "root_node_type": "Node2D", "overwrite": True})
    assert replaced.returncode == 0, replaced.stdout + replaced.stderr
    assert 'type="Node2D"' in scene.read_text(encoding="utf-8")

    fresh = dispatch(project, "create_scene", {"scene_path": "scenes/brand_new.tscn", "root_node_type": "Node3D"})
    assert fresh.returncode == 0 and (project / "scenes/brand_new.tscn").exists(), fresh.stdout + fresh.stderr


def test_gltf_export_of_a_scene_without_meshes_fails() -> None:
    """glTF carries 3D geometry only. Exporting a 2D scene exited 0 and wrote a
    mesh-less file with an empty buffer - which breaks every later --import when
    it lands inside res://."""
    if not godot_available():
        print("SKIP test_gltf_export_of_a_scene_without_meshes_fails (no godot)")
        return
    project = fixture_copy()
    empty = dispatch(project, "gltf_export", {"scene_path": "scenes/existing_ui.tscn", "out": "export/ui.glb"})
    assert empty.returncode == 1 and "no 3D meshes" in empty.stderr, empty.stdout + empty.stderr
    assert not (project / "export/ui.glb").exists(), "nothing may be written for an empty export"

    built = dispatch(project, "scene_batch", {
        "scene_path": "scenes/crate.tscn", "create_if_missing": True, "root_node_type": "Node3D",
        "actions": [{"type": "add_node", "node_type": "MeshInstance3D", "node_name": "Box",
                     "properties": {"mesh": {"__resource_type": "BoxMesh"}}}]})
    assert built.returncode == 0, built.stdout + built.stderr
    exported = dispatch(project, "gltf_export", {"scene_path": "scenes/crate.tscn", "out": "export/crate.glb"})
    assert exported.returncode == 0, exported.stdout + exported.stderr
    payload = json.loads(exported.stdout.strip().splitlines()[-1])
    assert payload["mesh_count"] == 1 and (project / "export/crate.glb").stat().st_size > 500, payload


def test_inline_resource_property_outside_properties_is_rejected() -> None:
    """{"__resource_type": "RectangleShape2D", "size": ...} used to build a
    default-sized shape, save the scene and report success."""
    if not godot_available():
        print("SKIP test_inline_resource_property_outside_properties_is_rejected (no godot)")
        return
    project = fixture_copy()
    size = {"__type": "Vector2", "x": 64, "y": 8}

    def batch(shape: dict) -> subprocess.CompletedProcess[str]:
        return dispatch(project, "scene_batch", {
            "scene_path": "scenes/codec_probe.tscn", "create_if_missing": True, "root_node_type": "StaticBody2D",
            "actions": [{"type": "add_node", "node_type": "CollisionShape2D", "node_name": "Shape",
                         "properties": {"shape": shape}}]})

    stray = batch({"__resource_type": "RectangleShape2D", "size": size})
    assert stray.returncode == 1, stray.stdout + stray.stderr
    assert "does not read: size" in stray.stderr and '"properties"' in stray.stderr, stray.stderr
    assert not (project / "scenes/codec_probe.tscn").exists(), "a rejected batch must not write the scene"

    nested = batch({"__resource_type": "RectangleShape2D", "properties": {"size": size}})
    assert nested.returncode == 0, nested.stdout + nested.stderr
    assert "Vector2(64, 8)" in (project / "scenes/codec_probe.tscn").read_text(encoding="utf-8")


def test_set_layer_name_without_layer_name_is_rejected() -> None:
    """A missing layer_name used to clear the layer and report success, which is
    what {"name": "world"} - the key other project_batch actions use - did."""
    if not godot_available():
        print("SKIP test_set_layer_name_without_layer_name_is_rejected (no godot)")
        return
    project = fixture_copy()
    action = {"type": "set_layer_name", "layer_type": "2d_physics", "layer": 3}

    # "name" is set_setting's key: the dispatcher's misplaced-key check names the right one.
    wrong_key = dispatch(project, "project_batch", {"actions": [{**action, "name": "pickups"}]})
    assert wrong_key.returncode == 1, wrong_key.stdout + wrong_key.stderr
    assert "did you mean layer_name" in wrong_key.stderr, wrong_key.stderr
    assert "pickups" not in (project / "project.godot").read_text(encoding="utf-8")

    # No name at all: the operation itself refuses rather than clearing the layer.
    missing = dispatch(project, "project_batch", {"actions": [action]})
    assert missing.returncode == 1 and "requires layer_name" in missing.stderr, missing.stderr

    wrong_type = dispatch(project, "project_batch", {"actions": [{**action, "layer_type": "physics2d", "layer_name": "pickups"}]})
    assert wrong_type.returncode == 1 and "2d_physics" in wrong_type.stderr, wrong_type.stderr

    named = dispatch(project, "project_batch", {"actions": [{**action, "layer_name": "pickups"}]})
    assert named.returncode == 0, named.stdout + named.stderr
    assert 'layer_3="pickups"' in (project / "project.godot").read_text(encoding="utf-8")

    cleared = dispatch(project, "project_batch", {"actions": [{**action, "layer_name": ""}]})
    assert cleared.returncode == 0, cleared.stdout + cleared.stderr
    assert "pickups" not in (project / "project.godot").read_text(encoding="utf-8")


def test_unknown_scenario_key_is_named() -> None:
    """{"scene": ...} instead of {"scene_path": ...} used to surface as a bare
    "Failed to load scene: " with no hint at the misspelled key."""
    if not godot_available():
        print("SKIP test_unknown_scenario_key_is_named (no godot)")
        return
    project = fixture_copy()

    def run(scenario: dict) -> dict:
        path = project.parent / "scenario.json"
        path.write_text(json.dumps(scenario), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPTS_ROOT / "debug/run_scenario.py"), str(project), str(path)],
            capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
        return json.loads(result.stdout)

    misspelled = run({"scene": "res://scenes/existing_ui.tscn", "steps": []})
    assert misspelled["ok"] is False, misspelled
    errors = " ".join(misspelled["errors"])
    assert "Unknown scenario key: scene" in errors and "scene_path is required" in errors, errors

    annotated = run({"name": "titled", "_note": "free-form", "scene_path": "res://scenes/existing_ui.tscn", "steps": []})
    assert annotated["ok"] is True, annotated


def import_project(project: Path) -> None:
    result = subprocess.run([GODOT_BIN, "--headless", "--path", str(project), "--import"],
                            capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL, timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]


def audit_entry(project: Path, source: str) -> tuple[dict, dict]:
    result = dispatch(project, "audit_imports", {})
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    entry = next(e for e in payload["entries"] if e["source_path"] == source)
    return payload, entry


def test_import_audit_judges_staleness_by_content_not_timestamps() -> None:
    """`audit_imports` (and so `import_project.py`, which exits 1 on its verdict)
    called an asset stale whenever the source file was newer than its `.import`
    sidecar. Regenerating a PNG with identical bytes — re-running a `draw_image`
    block, `cp` over a file, a fresh checkout — makes the source newer while a
    re-import rightly changes nothing, so the project stayed "broken" until someone
    touched the sidecar by hand. The editor decides by the recorded source md5;
    so does the audit now. A real change without a re-import must still be stale."""
    if not godot_available():
        print("SKIP test_import_audit_judges_staleness_by_content_not_timestamps (no godot)")
        return
    project = fixture_copy()
    art = project / "art"
    art.mkdir()
    png = art / "dot.png"
    dispatch(project, "draw_image", {"output_path": "art/dot.png", "palette": {"#": "#ff0000"},
                                     "rows": ["#.", ".#"]})
    assert png.is_file(), "draw_image did not write the fixture asset"
    import_project(project)
    payload, entry = audit_entry(project, "res://art/dot.png")
    assert entry["status"] == "ok", entry

    # 1. Identical bytes, newer timestamp: nothing to re-import, so not stale.
    sidecar = Path(str(png) + ".import")
    stale_time = sidecar.stat().st_mtime + 2
    os.utime(png, (stale_time, stale_time))
    assert png.stat().st_mtime > sidecar.stat().st_mtime
    payload, entry = audit_entry(project, "res://art/dot.png")
    assert entry["status"] == "ok" and payload["ok"] is True, (
        "an unchanged source that is merely newer than its sidecar was reported stale: "
        f"{entry}")

    # 2. Different bytes, no re-import: stale, and the message says what to run.
    dispatch(project, "draw_image", {"output_path": "art/dot.png", "palette": {"#": "#00ff00"},
                                     "rows": ["##", "##"]})
    payload, entry = audit_entry(project, "res://art/dot.png")
    assert entry["status"] == "stale" and payload["ok"] is False, entry
    assert "md5" in entry["issues"][0] and "--import" in entry["issues"][0], entry["issues"]

    # 3. Re-imported: current again, even though the sidecar's timestamp never moved.
    import_project(project)
    payload, entry = audit_entry(project, "res://art/dot.png")
    assert entry["status"] == "ok" and payload["ok"] is True, entry


def cleanup() -> None:
    while TEMP_ROOTS:
        shutil.rmtree(TEMP_ROOTS.pop(), ignore_errors=True)


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    try:
        for test in tests:
            test()
        suffix = "" if godot_available() else " (godot-dependent tests skipped)"
        print(f"All {len(tests)} silent-failure tests passed{suffix}.")
    finally:
        cleanup()


if __name__ == "__main__":
    main()
