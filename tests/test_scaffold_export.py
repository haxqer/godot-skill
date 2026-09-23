#!/usr/bin/env python3
"""Integration tests for the project lifecycle: scaffold_project.py,
add_export_preset, export_project.py's error paths and serve_web.py.

Three groups:

- Godot-free (always run): serve_web.py's --check server, export_project.py's
  preflight messages, and scaffold_project.py's refusals.
- Godot-dependent (SKIP without `godot` on PATH): scaffolding every preset and
  proving it validates/boots, and the add_export_preset file surgery.
- Real exports (additionally SKIP without export templates for this exact
  engine build — CI has none): a web and a linux --export-release that must
  produce non-trivial artifacts.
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
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
SKILL_ROOT = REPO_ROOT / "skill/godot"
DISPATCHER = SKILL_ROOT / "scripts/core/dispatcher.gd"
SCAFFOLD = SKILL_ROOT / "scripts/project/scaffold_project.py"
EXPORT_WRAPPER = SKILL_ROOT / "scripts/export/export_project.py"
SERVE_WEB = SKILL_ROOT / "scripts/export/serve_web.py"
RUN_PROJECT = SKILL_ROOT / "scripts/debug/run_project.py"
RUN_SCENARIO = SKILL_ROOT / "scripts/debug/run_scenario.py"

TEMP_ROOTS: list[Path] = []

# An export_presets.cfg in exactly the shape the Godot editor writes, including
# a multi-line dictionary value and keys this skill knows nothing about.
EDITOR_WRITTEN_CFG = '''[preset.0]

name="Android Store"
platform="Android"
runnable=true
advanced_options=true
dedicated_server=false
custom_features="store,promo"
export_filter="exclude"
export_files=PackedStringArray("res://secret.tscn")
include_filter=""
exclude_filter="*.bak"
export_path="/Users/someone/builds/store.aab"
patches=PackedStringArray("res://base.pck")
future_key_godot_4_9_will_add=42
encryption_include_filters=""
encryption_exclude_filters=""
seed=777
encrypt_pck=true
encrypt_directory=true
script_export_mode=1

[preset.0.options]

custom_template/debug=""
gradle_build/use_gradle_build=true
package/unique_name="com.acme.game"
permissions/access_network_state=true
some_future_option/nobody_knows={
"a": 1,
"b": [1, 2]
}
'''


def main() -> None:
    try:
        # --- no Godot needed -------------------------------------------------
        test_serve_web_check_passes_on_a_web_export()
        test_serve_web_check_without_isolation()
        test_serve_web_detects_a_threaded_build()
        test_serve_web_refuses_a_directory_that_is_not_an_export()
        test_export_wrapper_missing_preset_names_the_fix()
        test_export_wrapper_without_a_preset_file_names_the_fix()
        test_export_wrapper_reads_multiline_godot_values()
        test_export_wrapper_flags_missing_etc2_for_macos()
        test_scaffold_refuses_bad_arguments()
        test_scaffold_refuses_an_existing_project_without_touching_it()

        if shutil.which("godot") is None:
            print("SKIP: godot is not on PATH; skipping the scaffold and export-preset tests.")
            print("All Godot-free scaffold/export tests passed.")
            return

        # --- Godot needed ----------------------------------------------------
        test_add_export_preset_writes_the_verified_default_block()
        test_add_export_preset_platform_defaults_and_unverified_platforms()
        test_add_export_preset_refuses_a_duplicate_and_overwrites_on_request()
        test_add_export_preset_preserves_an_editor_written_file_byte_for_byte()
        test_add_export_preset_rejects_a_bad_platform_with_the_nearest_name()
        test_add_export_preset_dedicated_server_is_linux_only()
        test_scaffold_every_preset_validates_boots_and_passes_its_scenario()

        # --- export templates additionally needed ----------------------------
        test_real_web_and_linux_exports()
        print("All scaffold/export tests passed.")
    finally:
        cleanup_temp_roots()


# --- serve_web.py -----------------------------------------------------------

def test_serve_web_check_passes_on_a_web_export() -> None:
    directory = fake_web_export()
    payload = run_json([sys.executable, str(SERVE_WEB), str(directory), "--check", "--port", "0"])
    assert payload["ok"] is True, payload["failed"]
    assert payload["isolation"] is True
    assert payload["url"].endswith("/index.html"), payload["url"]
    assert payload["files"]["wasm"] == ["index.wasm"], payload["files"]
    checks = {item["check"]: item for item in payload["checks"]}
    assert checks["Cross-Origin-Opener-Policy"]["detail"] == "same-origin"
    assert checks["Cross-Origin-Embedder-Policy"]["detail"] == "require-corp"
    assert checks["Cross-Origin-Resource-Policy"]["detail"] == "cross-origin"
    # The MIME type the browser insists on for a streaming WebAssembly compile.
    assert checks["wasm content-type"]["detail"] == "application/wasm"
    assert checks["pck content-type"]["detail"] == "application/octet-stream"
    assert "no-store" in checks["cache-control"]["detail"]
    assert checks["missing file is 404"]["ok"] is True


def test_serve_web_check_without_isolation() -> None:
    directory = fake_web_export()
    payload = run_json([sys.executable, str(SERVE_WEB), str(directory), "--check",
                        "--port", "0", "--no-isolation"])
    assert payload["ok"] is True, payload["failed"]
    assert payload["isolation"] is False
    checks = {item["check"]: item for item in payload["checks"]}
    assert checks["Cross-Origin-Opener-Policy"]["detail"] == "<absent, as requested>"


def test_serve_web_detects_a_threaded_build() -> None:
    """4.7 writes the same file names either way; Emscripten's PThread runtime
    in the loader is the only outside tell, and a threaded build is the one
    that actually needs the isolation headers."""
    single = fake_web_export()
    assert run_json([sys.executable, str(SERVE_WEB), str(single), "--check",
                     "--port", "0"])["threaded_build"] is False

    threaded = fake_web_export()
    (threaded / "index.js").write_text("var PThread = {};\n", encoding="utf-8")
    assert run_json([sys.executable, str(SERVE_WEB), str(threaded), "--check",
                     "--port", "0"])["threaded_build"] is True


def test_serve_web_refuses_a_directory_that_is_not_an_export() -> None:
    directory = temp_dir("godot-skill-serve-empty-")
    result = run_raw([sys.executable, str(SERVE_WEB), str(directory), "--check"],
                     expected_returncode=2)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    # Never a bare "not found": the two commands that make one.
    assert "add_export_preset" in payload["error"], payload["error"]
    assert "export_project.py" in payload["error"], payload["error"]


# --- export_project.py error paths -----------------------------------------

def test_export_wrapper_missing_preset_names_the_fix() -> None:
    project = copy_fixture()
    write_cfg(project, EDITOR_WRITTEN_CFG)
    result = run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Web Build",
                      str(project.parent / "out/index.html"), "--preflight-only"],
                     expected_returncode=1)
    payload = json.loads(result.stdout)
    errors = payload["preflight"]["errors"]
    assert any('Export preset does not exist: "Web Build"' in item for item in errors), errors
    # The presets that do exist, and the command that creates the missing one
    # for the platform the name points at.
    assert any("Android Store" in item for item in errors), errors
    assert any('"platform": "web"' in item for item in errors), errors
    assert payload["preflight"]["fixes"], payload["preflight"]
    assert "export preflight fix:" in result.stderr, result.stderr


def test_export_wrapper_without_a_preset_file_names_the_fix() -> None:
    project = copy_fixture()
    result = run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Linux",
                      str(project.parent / "out/game.x86_64"), "--preflight-only"],
                     expected_returncode=1)
    payload = json.loads(result.stdout)
    errors = payload["preflight"]["errors"]
    assert any("export_presets.cfg is missing" in item for item in errors), errors
    assert any("no export presets at all" in item for item in errors), errors
    assert any('"platform": "linux"' in item for item in errors), errors


def test_export_wrapper_reads_multiline_godot_values() -> None:
    """Regression: configparser rejects Godot's multi-line dictionary values,
    and a rejected file used to read as "no export presets at all"."""
    project = copy_fixture()
    write_cfg(project, EDITOR_WRITTEN_CFG)
    result = run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Android Store",
                      str(project.parent / "out/store.apk"), "--preflight-only"],
                     expected_returncode=(0, 1))
    preflight = json.loads(result.stdout)["preflight"]
    assert preflight["available_presets"] == ["Android Store"], preflight["available_presets"]
    assert preflight["platform"] == "Android", preflight
    assert preflight["preset"]["seed"] == "777", preflight["preset"]
    # The options section is read too, and the multi-line value did not swallow
    # the keys after it.
    assert preflight["preset"]["options"]["package/unique_name"] == "com.acme.game", preflight


def test_export_wrapper_flags_missing_etc2_for_macos() -> None:
    project = copy_fixture()
    write_cfg(project, '[preset.0]\n\nname="macOS"\nplatform="macOS"\nrunnable=true\n'
                       'export_filter="all_resources"\ninclude_filter=""\nexclude_filter=""\n'
                       'export_path=""\n\n[preset.0.options]\n\n'
                       'binary_format/architecture="universal"\n'
                       'application/bundle_identifier="com.example.fixture"\n')
    result = run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "macOS",
                      str(project.parent / "out/Game.app"), "--preflight-only"],
                     expected_returncode=1)
    errors = json.loads(result.stdout)["preflight"]["errors"]
    assert any("import_etc2_astc" in item for item in errors), errors
    fixes = json.loads(result.stdout)["preflight"]["fixes"]
    assert any("project_batch" in item for item in fixes), fixes


# --- scaffold_project.py refusals ------------------------------------------

def test_scaffold_refuses_bad_arguments() -> None:
    root = temp_dir("godot-skill-scaffold-refuse-")
    bad_size = run_raw([sys.executable, str(SCAFFOLD), str(root / "a"), "--preset", "pixel2d",
                        "--size", "320"], expected_returncode=2)
    assert "--size must look like WxH" in bad_size.stdout, bad_size.stdout
    assert not (root / "a").exists(), "a refused run must not create the destination"

    bad_autoload = run_raw([sys.executable, str(SCAFFOLD), str(root / "b"), "--preset", "pixel2d",
                            "--autoloads", "not_a_template"], expected_returncode=2)
    payload = json.loads(bad_autoload.stdout)
    assert "Unknown autoload template(s): not_a_template" in payload["error"], payload
    # The message lists what is actually available, read out of the templates.
    assert "game_manager" in payload["available_autoloads"], payload
    assert not (root / "b").exists()

    bad_preset = run_raw([sys.executable, str(SCAFFOLD), str(root / "c"), "--preset", "isometric"],
                         expected_returncode=2)
    assert "invalid choice" in bad_preset.stderr, bad_preset.stderr


def test_scaffold_refuses_an_existing_project_without_touching_it() -> None:
    root = temp_dir("godot-skill-scaffold-existing-")
    project = root / "already"
    project.mkdir()
    (project / "project.godot").write_text('config_version=5\n\n[application]\n\n'
                                           'config/name="Keep Me"\n', encoding="utf-8")
    before = (project / "project.godot").read_bytes()
    listing_before = sorted(item.name for item in project.iterdir())

    result = run_raw([sys.executable, str(SCAFFOLD), str(project), "--preset", "hd2d"],
                     expected_returncode=2)
    payload = json.loads(result.stdout)
    assert "already exists" in payload["error"], payload
    assert "project_batch" in payload["error"], payload
    assert (project / "project.godot").read_bytes() == before
    assert sorted(item.name for item in project.iterdir()) == listing_before


# --- add_export_preset ------------------------------------------------------

def test_add_export_preset_writes_the_verified_default_block() -> None:
    project = copy_fixture()
    payload = dispatch(project, "add_export_preset", {"platform": "linux"})
    assert payload["ok"] is True
    assert payload["preset_index"] == 0
    assert payload["name"] == "Linux"
    assert payload["platform"] == "Linux", "Linux/X11 is the Godot 3 name"
    assert payload["created"] is True and payload["updated"] is False
    assert payload["verified"] is True
    assert payload["export_path"] == "../build/linux/godotskillfixture.x86_64", payload
    assert payload["options"] == {"binary_format/architecture": "x86_64",
                                  "binary_format/embed_pck": False}, payload
    assert any("export_project.py" in item for item in payload["next"]), payload["next"]

    text = (project / "export_presets.cfg").read_text(encoding="utf-8")
    # The three keys Godot reads with no fallback: leaving any of them out makes
    # every export print `Couldn't find the given section ... and key ...`.
    for key in ("export_filter", "include_filter", "exclude_filter"):
        assert f"\n{key}=" in text, key
    assert "[preset.0]\n\nname=" in text
    # An options section with no keys reads as absent to ConfigFile.
    assert text.split("[preset.0.options]\n")[1].strip(), text

    # The export directory is created, because Godot fails an export into a
    # missing one instead of creating it.
    assert (project.parent / "build/linux").is_dir()


def test_add_export_preset_platform_defaults_and_unverified_platforms() -> None:
    project = copy_fixture()
    expected = {
        "web": ("Web", "Web", "../build/web/index.html", True),
        "windows": ("Windows Desktop", "Windows Desktop", "../build/windows/GodotSkillFixture.exe", True),
        "macos": ("macOS", "macOS", "../build/macos/GodotSkillFixture.app", True),
        "android": ("Android", "Android", "../build/android/godotskillfixture.apk", False),
        "ios": ("iOS", "iOS", "../build/ios/GodotSkillFixture.ipa", False),
    }
    for index, (key, (name, platform, path, verified)) in enumerate(expected.items()):
        payload = dispatch(project, "add_export_preset", {"platform": key})
        assert payload["name"] == name, payload
        assert payload["platform"] == platform, payload
        assert payload["export_path"] == path, payload
        assert payload["verified"] is verified, payload
        assert payload["preset_index"] == index, payload
        if verified:
            assert payload["prerequisites"] == [] or platform == "macOS", payload
        else:
            assert payload["prerequisites"], "an unverified platform must say what is missing"
            assert any("NOT proven" in note for note in payload["notes"]), payload["notes"]

    # thread_support is off on purpose: a threaded build needs SharedArrayBuffer.
    text = (project / "export_presets.cfg").read_text(encoding="utf-8")
    assert "variant/thread_support=false" in text
    # The 4.7 macOS template archive only ships a universal binary.
    assert 'binary_format/architecture="universal"' in text
    assert 'application/bundle_identifier="com.example.godotskillfixture"' in text
    # macOS/Android/iOS refuse to export while ETC2 ASTC import is off.
    project_text = (project / "project.godot").read_text(encoding="utf-8")
    assert "textures/vram_compression/import_etc2_astc=true" in project_text, project_text


def test_add_export_preset_refuses_a_duplicate_and_overwrites_on_request() -> None:
    project = copy_fixture()
    dispatch(project, "add_export_preset", {"platform": "linux"})
    dispatch(project, "add_export_preset", {"platform": "web"})

    duplicate = dispatch_raw(project, "add_export_preset", {"platform": "linux"},
                             expected_returncode=1)
    assert "Export preset already exists" in duplicate.stderr, duplicate.stderr
    assert '"overwrite": true' in duplicate.stderr, duplicate.stderr
    assert "Existing presets: Linux, Web" in duplicate.stderr, duplicate.stderr

    before = (project / "export_presets.cfg").read_text(encoding="utf-8")
    payload = dispatch(project, "add_export_preset",
                       {"platform": "linux", "overwrite": True,
                        "options": {"binary_format/embed_pck": True}})
    assert payload["created"] is False and payload["updated"] is True
    assert payload["preset_index"] == 0, "an overwrite keeps the index and the position"
    after = (project / "export_presets.cfg").read_text(encoding="utf-8")
    assert "binary_format/embed_pck=true" in after
    assert after.count("[preset.") == before.count("[preset."), "no preset was added or lost"
    assert 'name="Web"' in after

    # Running it twice more must be stable, not append a third Linux.
    dispatch(project, "add_export_preset", {"platform": "linux", "overwrite": True,
                                            "options": {"binary_format/embed_pck": True}})
    assert (project / "export_presets.cfg").read_text(encoding="utf-8") == after


def test_add_export_preset_preserves_an_editor_written_file_byte_for_byte() -> None:
    project = copy_fixture()
    write_cfg(project, EDITOR_WRITTEN_CFG)
    before = (project / "export_presets.cfg").read_bytes()

    payload = dispatch(project, "add_export_preset", {"platform": "web"})
    assert payload["preset_index"] == 1, payload
    after = (project / "export_presets.cfg").read_bytes()
    assert after.startswith(before), "the foreign preset must be untouched, byte for byte"

    # An overwrite of that same foreign preset keeps every key it does not own.
    dispatch(project, "add_export_preset",
             {"platform": "android", "name": "Android Store", "overwrite": True,
              "options": {"version/code": 7}})
    text = (project / "export_presets.cfg").read_text(encoding="utf-8")
    for survivor in ('export_files=PackedStringArray("res://secret.tscn")',
                     "future_key_godot_4_9_will_add=42",
                     "permissions/access_network_state=true",
                     "some_future_option/nobody_knows={",
                     'custom_features="store,promo"',
                     "seed=777",
                     'export_path="/Users/someone/builds/store.aab"'):
        assert survivor in text, survivor
    assert "version/code=7" in text, text
    assert "version/code=7.0" not in text, "JSON floats must be written back as ints"


def test_add_export_preset_rejects_a_bad_platform_with_the_nearest_name() -> None:
    project = copy_fixture()
    result = dispatch_raw(project, "add_export_preset", {"platform": "mac"},
                          expected_returncode=1)
    assert "Unknown platform: mac" in result.stderr, result.stderr
    assert "did you mean macos" in result.stderr, result.stderr
    assert not (project / "export_presets.cfg").exists(), "nothing is written on a bad platform"

    missing = dispatch_raw(project, "add_export_preset", {}, expected_returncode=1)
    assert "requires platform" in missing.stderr, missing.stderr

    misspelled = dispatch_raw(project, "add_export_preset", {"platfrom": "web"},
                              expected_returncode=1)
    assert "Unknown parameter for add_export_preset: platfrom" in misspelled.stderr


def test_add_export_preset_dedicated_server_is_linux_only() -> None:
    project = copy_fixture()
    rejected = dispatch_raw(project, "add_export_preset",
                            {"platform": "web", "dedicated_server": True},
                            expected_returncode=1)
    assert "only supported for platform \"linux\"" in rejected.stderr, rejected.stderr

    (project / "art").mkdir(exist_ok=True)
    (project / "art/tile.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    payload = dispatch(project, "add_export_preset",
                       {"platform": "linux", "name": "Linux Server", "dedicated_server": True})
    assert payload["dedicated_server"] is True
    assert payload["stripped_files"] >= 1, payload
    # A custom name gets its own directory so it cannot clobber "Linux".
    assert payload["export_path"] == "../build/linux-server/godotskillfixture.x86_64", payload
    text = (project / "export_presets.cfg").read_text(encoding="utf-8")
    assert "dedicated_server=true" in text
    # The feature tag alone strips nothing; the per-file map is what does it.
    assert 'export_filter="customized"' in text, text
    assert '"res://art/tile.png": "strip"' in text, text


# --- scaffold_project.py, end to end ---------------------------------------

def test_scaffold_every_preset_validates_boots_and_passes_its_scenario() -> None:
    root = temp_dir("godot-skill-scaffold-presets-")
    for preset in ("pixel2d", "hd2d", "3d", "ui"):
        dest = root / preset
        payload = run_json([sys.executable, str(SCAFFOLD), str(dest), "--preset", preset,
                            "--name", f"Test {preset}"])
        assert payload["ok"] is True, payload.get("failed", payload)
        assert payload["preset"] == preset
        assert payload["main_scene"] == "res://scenes/main.tscn"
        counts = payload["validate"]["counts"]
        assert counts["errors"] == 0, payload["validate"]
        # Zero *warnings* too: a scaffold that starts with yellow triangles
        # teaches the agent to ignore them.
        assert counts["warnings"] == 0, payload["validate"]
        assert (dest / ".gitignore").is_file()
        assert (dest / ".gitattributes").is_file()
        assert (dest / "icon.svg").is_file()
        assert (dest / "scenes/main.tscn").is_file()
        assert (dest / "scenarios/boot_check.json").is_file()

        project_text = (dest / "project.godot").read_text(encoding="utf-8")
        assert 'run/main_scene="res://scenes/main.tscn"' in project_text
        assert 'config/icon="res://icon.svg"' in project_text
        # JSON has one number type; the file must still say 320, not 320.0.
        assert "window/size/viewport_width=" in project_text
        for line in project_text.splitlines():
            if line.startswith("window/size/viewport_width="):
                assert line.endswith(("0", "1", "2", "3", "4", "5", "6", "7", "8", "9"))
                assert "." not in line.split("=", 1)[1], line

        if preset == "ui":
            assert payload["autoloads"] == [], payload["autoloads"]
            assert payload["input_actions"] == ["interact", "pause"], payload["input_actions"]
        else:
            assert payload["autoloads"] == ["GameManager", "SaveManager",
                                            "SceneTransition"], payload["autoloads"]
            assert payload["autoload_scripts"]["GameManager"] == "res://scripts/game_manager.gd"
            assert "jump" in payload["input_actions"] and "attack" in payload["input_actions"]
            assert '\nGameManager="*res://scripts/game_manager.gd"' in project_text
            layers = "2d_physics" if preset != "3d" else "3d_physics"
            assert f'{layers}/layer_2="player"' in project_text, project_text

        boot = run_json([sys.executable, str(RUN_PROJECT), str(dest),
                         "--quit-after", "60", "--timeout", "90"])
        assert boot["ok"] is True, boot
        assert boot["counts"]["errors"] == 0 and boot["counts"]["warnings"] == 0, boot

        # The 3d scenario gates on no_camera_3d / no_light_3d and the ui one on
        # every ui_report finding, so a passing run is a real check.
        scenario = run_json([sys.executable, str(RUN_SCENARIO), str(dest),
                             str(dest / "scenarios/boot_check.json")])
        assert scenario["ok"] is True, scenario

    # pixel2d's distinguishing settings, spelled out once.
    pixel_text = (root / "pixel2d/project.godot").read_text(encoding="utf-8")
    assert "window/size/viewport_width=320" in pixel_text
    assert 'window/stretch/mode="viewport"' in pixel_text
    assert 'window/stretch/scale_mode="integer"' in pixel_text
    assert "textures/canvas_textures/default_texture_filter=0" in pixel_text
    assert "2d/snap/snap_2d_transforms_to_pixel=true" in pixel_text
    # A web build runs Compatibility whatever the project says (4.7 defaults
    # rendering_method.web to gl_compatibility), so the 2D presets pick it for
    # the desktop build as well and both render through the same backend.
    assert 'renderer/rendering_method="gl_compatibility"' in pixel_text

    three_d = (root / "3d/scenes/main.tscn").read_text(encoding="utf-8")
    for required in ("Camera3D", "DirectionalLight3D", "WorldEnvironment", "Environment"):
        assert required in three_d, required


# --- real exports -----------------------------------------------------------

def test_real_web_and_linux_exports() -> None:
    project = copy_fixture(main_scene=True)
    dispatch(project, "add_export_preset", {"platform": "web"})
    dispatch(project, "add_export_preset", {"platform": "linux"})

    out = project.parent / "artifacts"
    probe = run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Web",
                     str(out / "index.html"), "--preflight-only"],
                    expected_returncode=(0, 1))
    preflight = json.loads(probe.stdout)["preflight"]
    if not preflight["export_templates"]:
        # CI has no templates; the preflight error is the whole point of the run.
        assert preflight["ok"] is False, preflight
        assert any("export templates" in item for item in preflight["errors"]), preflight
        assert any("Manage Export Templates" in item for item in preflight["fixes"]), preflight
        print("SKIP: no Godot export templates installed; skipping the real export test.")
        return

    run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Web", str(out / "index.html")])
    for name, minimum in (("index.html", 1000), ("index.js", 100_000),
                          ("index.wasm", 1_000_000), ("index.pck", 1)):
        artifact = out / name
        assert artifact.is_file(), f"{name} was not written"
        assert artifact.stat().st_size >= minimum, f"{name} is {artifact.stat().st_size} bytes"

    web_check = run_json([sys.executable, str(SERVE_WEB), str(out), "--check", "--port", "0"])
    assert web_check["ok"] is True, web_check["failed"]
    assert web_check["threaded_build"] is False, "the default web preset is single-threaded"

    run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "Linux",
             str(out / "game.x86_64")])
    binary = out / "game.x86_64"
    assert binary.is_file() and binary.stat().st_size > 10_000_000, binary
    assert binary.read_bytes()[:4] == b"\x7fELF", "the Linux artifact is not an ELF binary"
    assert (out / "game.pck").is_file()

    # A macOS export is only meaningful on a macOS host, and it is the one
    # artifact this suite can actually boot.
    if sys.platform == "darwin":
        dispatch(project, "add_export_preset", {"platform": "macos"})
        run_raw([sys.executable, str(EXPORT_WRAPPER), str(project), "macOS",
                 str(out / "Game.app")])
        app = out / "Game.app"
        assert app.is_dir(), "the macOS artifact is an .app bundle directory"
        binaries = sorted((app / "Contents/MacOS").iterdir())
        assert binaries, "the .app has no executable"
        try:
            booted = subprocess.run([str(binaries[0]), "--headless", "--quit-after", "20"],
                                    capture_output=True, text=True, check=False, timeout=90)
        except subprocess.TimeoutExpired as expired:
            raise AssertionError(
                "the exported app hung instead of quitting. A build with no run/main_scene "
                f"does exactly that on 4.7: {expired.cmd}") from expired
        assert booted.returncode == 0, f"the exported app did not boot:\n{booted.stderr}"
        assert "Godot Engine" in booted.stdout, booted.stdout


# --- helpers ---------------------------------------------------------------

def temp_dir(prefix: str) -> Path:
    root = Path(tempfile.mkdtemp(prefix=prefix))
    TEMP_ROOTS.append(root)
    return root


def copy_fixture(main_scene: bool = False) -> Path:
    root = temp_dir("godot-skill-lifecycle-")
    project = root / "project"
    shutil.copytree(FIXTURE_ROOT, project)
    if main_scene:
        # Verified on 4.7: an exported build with no run/main_scene prints
        # "Can't run project: no main scene defined in the project." and then
        # HANGS forever — --headless --quit-after does not save it. Anything
        # that boots an artifact needs a main scene first.
        (project / "main.tscn").write_text(
            '[gd_scene format=3]\n\n[node name="Main" type="Node2D"]\n', encoding="utf-8")
        project_file = project / "project.godot"
        project_file.write_text(
            project_file.read_text(encoding="utf-8").rstrip("\n")
            + '\nrun/main_scene="res://main.tscn"\n', encoding="utf-8")
    return project


def write_cfg(project: Path, text: str) -> None:
    (project / "export_presets.cfg").write_text(text, encoding="utf-8")


def fake_web_export() -> Path:
    """The file set a real Godot web export writes, with placeholder bytes."""
    directory = temp_dir("godot-skill-web-export-") / "web"
    directory.mkdir(parents=True)
    (directory / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>Fake</title></head>"
        "<body><canvas id='canvas'></canvas><script src='index.js'></script></body></html>",
        encoding="utf-8")
    (directory / "index.js").write_text("// engine loader\n", encoding="utf-8")
    (directory / "index.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00" + b"\x00" * 4096)
    (directory / "index.pck").write_bytes(b"GDPC" + b"\x00" * 256)
    (directory / "index.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return directory


def cleanup_temp_roots() -> None:
    while TEMP_ROOTS:
        shutil.rmtree(TEMP_ROOTS.pop(), ignore_errors=True)


def run_raw(command: list[str], expected_returncode: int | tuple[int, ...] = 0,
            timeout: float = 900.0) -> subprocess.CompletedProcess[str]:
    allowed = expected_returncode if isinstance(expected_returncode, tuple) else (expected_returncode,)
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    if result.returncode not in allowed:
        raise AssertionError(
            f"{' '.join(command)}\nreturned {result.returncode}, expected {allowed}."
            f"\nSTDOUT:\n{result.stdout[-4000:]}\nSTDERR:\n{result.stderr[-4000:]}")
    return result


def run_json(command: list[str], expected_returncode: int | tuple[int, ...] = 0) -> dict:
    result = run_raw(command, expected_returncode)
    payload = last_json(result.stdout)
    if payload is None:
        raise AssertionError(f"No JSON payload from {' '.join(command)}\n{result.stdout}\n{result.stderr}")
    return payload


def last_json(stdout: str) -> dict | None:
    stripped = stdout.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def dispatch(project: Path, operation: str, params: dict, expected_returncode: int = 0) -> dict:
    result = dispatch_raw(project, operation, params, expected_returncode)
    payload = last_json(result.stdout)
    if payload is None:
        raise AssertionError(f"No JSON payload.\n{result.stdout}\n{result.stderr}")
    return payload


def dispatch_raw(project: Path, operation: str, params: dict,
                 expected_returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return run_raw(["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
                    operation, json.dumps(params, separators=(",", ":"))],
                   expected_returncode, timeout=300.0)


if __name__ == "__main__":
    main()
