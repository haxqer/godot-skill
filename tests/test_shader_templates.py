#!/usr/bin/env python3
"""Regression tests for the copy-me shader templates and references/shaders.md.

Three gates, in increasing order of what they prove:

1. COMPILE — every ``.gdshader`` under ``templates/shaders`` is loaded and handed
   to a ``ShaderMaterial`` by ``check_project``, which is what forces the engine
   to compile it. Zero diagnostics of any severity. A deliberately broken shader
   is pushed through the same gate in the same run, so a green result can never
   mean "the gate stopped looking".

2. HEADER — every template carries the documented header sections, every
   ``uniform`` it declares is described there, every JSON payload in that header
   parses, and every template is referenced from the cookbook.

3. EFFECT — the shaders are actually RUN and the pixels are measured. One 128x128
   frame holds sixteen sprites, each with a different template and a known
   parameter value; the PNG is read back with the stdlib and asserted on exactly:
   flash at 1.0 paints the flash colour, grayscale at 1.0 makes R == G == B (at
   the Rec.709 luminance of each source colour), the outline grows the content
   bbox by exactly its width, dissolve at 1.0 leaves nothing, palette_swap
   removes the source colour, pixelate produces constant blocks, scroll wraps at
   offset 1.0. Then a full-screen CRT pass, the screen-reading trio, and the 3D
   shaders on a lit sphere.

Why the effect gate matters more than it looks: a Godot 4.7 shader that fails to
compile is NOT reported at draw time — the item silently falls back to the
default material and keeps rendering. "It looks fine" therefore proves nothing,
and neither does a non-blank screenshot on its own. Every effect assertion below
is written so the default material would fail it.

Godot-dependent tests print SKIP when ``godot`` is missing; the effect gate
additionally prints SKIP when no framebuffer is available (headless CI).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
TEMPLATES_DIR = SKILL_ROOT / "templates/shaders"
COOKBOOK = SKILL_ROOT / "references/shaders.md"
DISPATCHER = SKILL_ROOT / "scripts/core/dispatcher.gd"
LOG_PARSER = SKILL_ROOT / "scripts/debug/godot_log_parser.py"
RUN_SCENARIO = SKILL_ROOT / "scripts/debug/run_scenario.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# Sections every header must carry, in this order. They are what a caller needs
# before they can use the file: what it attaches to, where it runs, what the
# knobs are, the literal commands, how to animate it, and the sharing trap.
HEADER_SECTIONS = ["Goes on:", "Renderers:", "Uniforms:", "Attach", "Drive it:", "Sharing:"]

# A shader that cannot compile, used as the compile gate's negative control.
BROKEN_SHADER = """shader_type canvas_item;

uniform vec4 tint : hint_color = vec4(1.0);

void fragment() {
	COLOR = texture(SCREEN_TEXTURE, SCREEN_UV) * tint;
}
"""

TRANSPARENT = (0, 0, 0, 0)
BLACK = (0, 0, 0, 255)
RED = (255, 0, 0, 255)
GREEN = (0, 255, 0, 255)
BLUE = (0, 0, 255, 255)
YELLOW = (255, 255, 0, 255)
CELL = 32
BLOCK_ORIGIN = 8
BLOCK_SIZE = 16


def godot_available() -> bool:
    return shutil.which(GODOT_BIN) is not None


def template_files() -> list[Path]:
    return sorted(TEMPLATES_DIR.glob("*.gdshader"))


# --- 1. compile gate -------------------------------------------------------

def test_templates_directory_holds_only_gdshader_files() -> None:
    stray = [p.name for p in TEMPLATES_DIR.iterdir() if p.suffix != ".gdshader"]
    assert not stray, f"templates/shaders must contain only .gdshader files, found {stray}"
    assert len(template_files()) >= 24, [p.name for p in template_files()]


def test_every_template_compiles_with_zero_errors_and_zero_warnings() -> None:
    if not godot_available():
        print("SKIP test_every_template_compiles_with_zero_errors_and_zero_warnings (no godot)")
        return

    templates = template_files()
    with shader_project() as project:
        report, summary = check_shaders(project)
        assert summary["counts"]["shaders"] == len(templates), (summary["counts"], len(templates))
        assert summary["failed_count"] == 0, summary["failed"]

        offenders = [d for d in report["diagnostics"] if d["severity"] != "info"]
        for diagnostic in offenders:
            print("OFFENDING SHADER: {file}:{line} [{severity}] {message}".format(
                file=diagnostic.get("file") or "?",
                line=diagnostic.get("line") or "?",
                severity=diagnostic["severity"],
                message=diagnostic["message"]))
        assert not offenders, f"{len(offenders)} diagnostic(s) from the shader templates"
        assert report["counts"]["errors"] == 0, report["counts"]
        assert report["counts"]["warnings"] == 0, report["counts"]


def test_the_compile_gate_catches_a_broken_shader() -> None:
    """The negative control for the test above.

    Godot 4.7 emits no *warnings* for shaders outside the editor (the warning
    checker is editor-only), so "zero diagnostics" could just mean the gate is
    blind. Prove it is not: the same pass over a Godot 3 shader must report a
    shader_error, attributed to the right file and line.
    """
    if not godot_available():
        print("SKIP test_the_compile_gate_catches_a_broken_shader (no godot)")
        return

    with shader_project(extra={"broken.gdshader": BROKEN_SHADER}) as project:
        report, _ = check_shaders(project)
        shader_errors = [d for d in report["diagnostics"] if d["severity"] == "shader_error"]
        assert shader_errors, report["diagnostics"]
        assert all(d["file"] == "res://shaders/broken.gdshader" for d in shader_errors), shader_errors
        # `hint_color` is on line 3 of BROKEN_SHADER.
        assert shader_errors[0]["line"] == 3, shader_errors[0]


# --- 2. header gate --------------------------------------------------------

def test_every_template_has_the_documented_header_sections() -> None:
    failures = []
    for path in template_files():
        header = header_text(path)
        if not header.startswith(f"// {path.name} —"):
            failures.append(f"{path.name}: first line must be `// {path.name} — <summary>`")
        missing = [section for section in HEADER_SECTIONS if section not in header]
        if missing:
            failures.append(f"{path.name}: header is missing {missing}")
    assert not failures, "\n".join(failures)


def test_every_uniform_is_documented_in_the_header() -> None:
    failures = []
    for path in template_files():
        header = header_text(path)
        for name in declared_uniforms(path):
            if not re.search(rf"^//\s+{re.escape(name)}\b", header, re.M):
                failures.append(f"{path.name}: uniform `{name}` is not documented in the header")
    assert not failures, "\n".join(failures)


def test_every_header_declares_its_shader_type_and_renderers() -> None:
    for path in template_files():
        body = path.read_text(encoding="utf-8")
        match = re.search(r"^shader_type (\w+);", body, re.M)
        assert match, f"{path.name}: no shader_type"
        kind = match.group(1)
        assert kind in ("canvas_item", "spatial"), (path.name, kind)
        renderers = re.search(r"^// Renderers:\s*(.+)$", body, re.M)
        assert renderers, path.name
        assert "Forward+" in renderers.group(1), (path.name, renderers.group(1))


def test_every_json_payload_in_a_header_parses() -> None:
    """Headers hand the reader literal dispatcher calls. A payload that does not
    parse is worse than no payload: the model pastes it and gets a JSON error."""
    failures = []
    count = 0
    for path in template_files():
        for index, payload in enumerate(quoted_json(header_text(path))):
            count += 1
            try:
                json.loads(payload)
            except json.JSONDecodeError as error:
                failures.append(f"{path.name} payload {index}: {error}\n{payload[:200]}")
    assert not failures, "\n\n".join(failures)
    assert count >= len(template_files()), count


def test_header_commands_have_balanced_quotes() -> None:
    """Dispatcher JSON is one single-quoted shell argument, and each call is one
    line, so an apostrophe on a command line splits the argument and the op
    receives truncated JSON. Prose lines may have apostrophes; command lines
    may not."""
    failures = []
    for path in template_files():
        for number, line in enumerate(header_text(path).splitlines(), 1):
            if "dispatch " not in line and "dispatcher.gd" not in line:
                continue
            if line.count("'") % 2 != 0:
                failures.append(f"{path.name}:{number}: unbalanced quote\n  {line.strip()[:160]}")
    assert not failures, "\n".join(failures)


def test_every_template_is_referenced_from_the_cookbook() -> None:
    text = COOKBOOK.read_text(encoding="utf-8")
    missing = [p.name for p in template_files() if f"templates/shaders/{p.name}" not in text]
    assert not missing, f"templates not referenced from references/shaders.md: {missing}"


def test_cookbook_json_blocks_parse_and_quote_cleanly() -> None:
    text = COOKBOOK.read_text(encoding="utf-8")
    failures = []
    payloads = 0
    for index, block in enumerate(re.findall(r"^```json\n(.*?)^```", text, re.S | re.M)):
        payloads += 1
        try:
            json.loads(block)
        except json.JSONDecodeError as error:
            failures.append(f"json block {index}: {error}")
    for index, block in enumerate(re.findall(r"^```bash\n(.*?)^```", text, re.S | re.M)):
        assert block.count("'") % 2 == 0, f"bash block {index} has an unbalanced quote"
        for position, candidate in enumerate(quoted_json(block)):
            payloads += 1
            try:
                json.loads(candidate)
            except json.JSONDecodeError as error:
                failures.append(f"bash block {index} argument {position}: {error}\n{candidate[:200]}")
    assert not failures, "\n\n".join(failures)
    assert payloads >= 8, payloads


def test_cookbook_links_to_the_linter_category_and_the_modulate_fact() -> None:
    text = COOKBOOK.read_text(encoding="utf-8")
    for needle in ("godot3_shader", "hint_screen_texture", "source_color",
                   "set_instance_shader_parameter", "resource_local_to_scene"):
        assert needle in text, f"references/shaders.md never mentions {needle}"


# --- 3. effect gate --------------------------------------------------------

def test_two_dimensional_effects_are_what_they_claim() -> None:
    if not godot_available():
        print("SKIP test_two_dimensional_effects_are_what_they_claim (no godot)")
        return
    with effect_project() as project:
        if not can_render(project):
            print("SKIP test_two_dimensional_effects_are_what_they_claim (no framebuffer)")
            return
        pixels = capture(project, "scenes/grid.tscn", (128, 128), "grid")

        plain = cell(pixels, 0, 0)
        opaque = [(x, y) for y in range(CELL) for x in range(CELL) if plain[y][x] != BLACK]
        assert len(opaque) == BLOCK_SIZE * BLOCK_SIZE, len(opaque)
        # The reference cell is the art itself: four flat quadrants, exact colours.
        assert plain[10][10] == RED and plain[10][20] == GREEN, (plain[10][10], plain[10][20])
        assert plain[20][10] == BLUE and plain[20][20] == YELLOW, (plain[20][10], plain[20][20])

        # flash at 1.0: every opaque pixel becomes the flash colour, the silhouette is unchanged.
        flash = cell(pixels, 1, 0)
        assert {flash[y][x] for x, y in opaque} == {RED}, sorted({flash[y][x] for x, y in opaque})
        assert silhouette_of(flash) == set(opaque), "flash changed the sprite's silhouette"

        # grayscale at 1.0: R == G == B everywhere, at each colour's Rec.709 luminance.
        grey = cell(pixels, 2, 0)
        greys = {grey[y][x] for x, y in opaque}
        assert all(r == g == b for r, g, b, _ in greys), sorted(greys)
        expected = {round(255 * 0.2126), round(255 * 0.7152), round(255 * 0.0722),
                    round(255 * (0.2126 + 0.7152))}
        assert {r for r, _, _, _ in greys} == expected, (sorted(r for r, _, _, _ in greys), expected)

        # palette_swap: the source colour is gone, the target is there, the rest is untouched.
        swapped = cell(pixels, 3, 0)
        colours = {swapped[y][x] for x, y in opaque}
        assert RED not in colours, colours
        assert (255, 0, 255, 255) in colours, colours
        assert {GREEN, BLUE, YELLOW} <= colours, colours

        # outline_2d: width 0 leaves the bbox alone, width 2 grows it by exactly 2 on every side
        # and the new ring is the outline colour.
        no_outline = content_bbox(cell(pixels, 0, 1))
        outlined_cell = cell(pixels, 1, 1)
        outlined = content_bbox(outlined_cell)
        assert no_outline == (BLOCK_ORIGIN, BLOCK_ORIGIN, BLOCK_SIZE, BLOCK_SIZE), no_outline
        assert outlined == (BLOCK_ORIGIN - 2, BLOCK_ORIGIN - 2, BLOCK_SIZE + 4, BLOCK_SIZE + 4), outlined
        ring = {outlined_cell[y][x]
                for y in range(outlined[1], outlined[1] + outlined[3])
                for x in range(outlined[0], outlined[0] + outlined[2])
                if not (BLOCK_ORIGIN <= x < BLOCK_ORIGIN + BLOCK_SIZE
                        and BLOCK_ORIGIN <= y < BLOCK_ORIGIN + BLOCK_SIZE)}
        assert ring == {(255, 255, 255, 255)}, sorted(ring)

        # dissolve_2d: 0 is a no-op, 1 leaves nothing at all.
        assert cell(pixels, 2, 1) == plain, "dissolve at progress 0 changed the sprite"
        assert silhouette_of(cell(pixels, 3, 1)) == set(), "dissolve at progress 1 left pixels behind"

        # silhouette: one flat colour, same shape.
        flat = cell(pixels, 0, 2)
        assert {flat[y][x] for x, y in opaque} == {(0, 255, 255, 255)}, sorted({flat[y][x] for x, y in opaque})
        assert silhouette_of(flat) == set(opaque)

        # hsv_shift by a third of a turn: the red quadrant is now green-dominant.
        shifted = cell(pixels, 1, 2)
        r, g, b, _ = shifted[10][10]
        assert g > r and g > b, shifted[10][10]

        # progress_radial cut_out at 0.25: a quarter wedge around the centre survives.
        wedge = silhouette_of(cell(pixels, 2, 2))
        fraction = len(wedge) / len(opaque)
        assert 0.2 <= fraction <= 0.3, fraction

        # wave: the sprite is displaced, so the frame differs from the reference.
        assert cell(pixels, 3, 2) != plain, "wave did not move anything"

        # pixelate: 8x8 texel blocks are constant, and the palette collapses.
        noisy = cell(pixels, 0, 3)
        pixelated = cell(pixels, 1, 3)
        assert len(unique_colours(noisy)) > 200, len(unique_colours(noisy))
        assert len(unique_colours(pixelated)) <= 16, len(unique_colours(pixelated))
        for block_y in range(0, CELL, 8):
            for block_x in range(0, CELL, 8):
                block = {pixelated[y][x] for y in range(block_y, block_y + 8)
                         for x in range(block_x, block_x + 8)}
                assert len(block) == 1, (block_x, block_y, sorted(block))

        # scroll: offset 1.0 wraps back onto the original, offset 0.5 is the same image
        # shifted by exactly half the texture.
        wrapped = cell(pixels, 3, 3)
        half = cell(pixels, 2, 3)
        assert wrapped == noisy, "scroll_offset 1.0 did not wrap back to the original"
        assert half != noisy
        for y in range(CELL):
            for x in range(CELL):
                assert half[y][x] == noisy[y][(x + CELL // 2) % CELL], (x, y)


def test_vignette_darkens_the_corners_and_spares_the_centre() -> None:
    if not godot_available():
        print("SKIP test_vignette_darkens_the_corners_and_spares_the_centre (no godot)")
        return
    with effect_project() as project:
        if not can_render(project):
            print("SKIP test_vignette_darkens_the_corners_and_spares_the_centre (no framebuffer)")
            return
        pixels = capture(project, "scenes/vignette.tscn", (96, 96), "vignette")
        centre = luminance(pixels[48][48])
        corners = [luminance(pixels[y][x]) for x, y in ((2, 2), (93, 2), (2, 93), (93, 93))]
        assert centre > 240, centre
        assert all(corner < centre - 60 for corner in corners), (centre, corners)
        # The ramp is radial, not a hard edge: a mid-radius sample sits between the two.
        middle = luminance(pixels[48][86])
        assert max(corners) < middle < centre, (max(corners), middle, centre)


def test_screen_reading_shaders_change_what_is_behind_them() -> None:
    """crt / blur / shockwave / water_2d read the framebuffer.

    Each one is asserted against the SAME scene rendered without it, so a shader
    that silently failed to compile (and fell back to the default material) would
    leave the region identical and fail here.
    """
    if not godot_available():
        print("SKIP test_screen_reading_shaders_change_what_is_behind_them (no godot)")
        return
    with effect_project() as project:
        if not can_render(project):
            print("SKIP test_screen_reading_shaders_change_what_is_behind_them (no framebuffer)")
            return
        plain = capture(project, "scenes/noise_field.tscn", (128, 128), "noise_field")

        crt = capture(project, "scenes/crt.tscn", (128, 128), "crt")
        assert len(unique_colours(crt)) > 8, "the CRT frame is blank"
        assert changed_ratio(crt, plain) > 0.2, changed_ratio(crt, plain)
        # The scene is still visible through it: the CRT must not just paint black.
        assert sum(luminance(p) for row in crt for p in row) > 0.25 * sum(
            luminance(p) for row in plain for p in row)

        readers = capture(project, "scenes/screen_readers.tscn", (128, 128), "screen_readers")
        regions = {"blur": (0, 0, 64, 64), "shockwave": (64, 0, 64, 64), "water_2d": (0, 64, 128, 64)}
        for name, (x, y, w, h) in regions.items():
            before = region(plain, x, y, w, h)
            after = region(readers, x, y, w, h)
            assert changed_ratio(after, before) > 0.1, f"{name} left its region untouched"


def test_three_dimensional_shaders_render_and_band() -> None:
    if not godot_available():
        print("SKIP test_three_dimensional_shaders_render_and_band (no godot)")
        return
    with effect_project() as project:
        if not can_render(project):
            print("SKIP test_three_dimensional_shaders_render_and_band (no framebuffer)")
            return
        grid = capture(project, "scenes/spheres.tscn", (192, 64), "spheres")
        # Six 32 px columns: standard, toon, rim, hologram, triplanar, dissolve at progress 1.
        filled = [len(silhouette_of(region(grid, index * 32, 0, 32, 64))) for index in range(6)]
        for index in range(5):
            assert filled[index] > 200, (index, filled)
        assert filled[5] == 0, f"dissolve_3d at progress 1 still drew {filled[5]} pixels"

        # toon: a banded sphere has a handful of luminance plateaus where a lambert
        # sphere has dozens.
        standard_row = [luminance(p) for p in region(grid, 0, 0, 32, 64)[32]]
        toon_row = [luminance(p) for p in region(grid, 32, 0, 32, 64)[32]]
        assert len(set(standard_row)) >= 12, len(set(standard_row))
        assert 2 <= len(set(toon_row)) <= 6, sorted(set(toon_row))

        outlined = capture(project, "scenes/outline_3d.tscn", (128, 64), "outline_3d")
        bare_box = content_bbox(region(outlined, 0, 0, 64, 64))
        hull_box = content_bbox(region(outlined, 64, 0, 64, 64))
        assert bare_box is not None and hull_box is not None, (bare_box, hull_box)
        assert hull_box[2] > bare_box[2] and hull_box[3] > bare_box[3], (bare_box, hull_box)
        # The grown ring is the outline colour (pure red here), not the toon shading.
        edge = region(outlined, 64, 0, 64, 64)[hull_box[1] + hull_box[3] // 2][hull_box[0]]
        assert edge[0] > 150 and edge[1] < 80 and edge[2] < 80, edge


def test_water_3d_reads_the_depth_buffer() -> None:
    """A slanted water plane over a wall gets darker as the gap grows.

    The negative control is the same scene with compatibility_depth set the wrong
    way for this renderer: the reconstruction collapses and the gradient
    disappears, which is exactly the failure mode the header warns about.

    Which spelling is the right one depends on the renderer that actually ran,
    not on the one the project asked for: a machine with no Vulkan driver (a
    GPU-less Linux box, a container, a CI runner) drops Forward+ to OpenGL 3,
    and `compatibility_depth` then has to be true. Measured both ways on 4.7 —
    Forward+ on macOS and OpenGL 3 under Xvfb produce the same gradient from
    opposite settings — so the test asks which renderer it got and asserts the
    same thing either way. That makes this the check that the header's claim is
    true on both renderers, instead of on whichever one the developer has.
    """
    if not godot_available():
        print("SKIP test_water_3d_reads_the_depth_buffer (no godot)")
        return
    with effect_project() as project:
        if not can_render(project):
            print("SKIP test_water_3d_reads_the_depth_buffer (no framebuffer)")
            return
        compatibility = renderer_is_compatibility(project)
        works, collapses = (("compat_on", "compat_off") if compatibility
                            else ("compat_off", "compat_on"))
        correct = capture(project, f"scenes/water_depth_{works}.tscn", (96, 96),
                          f"water_depth_{works}")
        wrong = capture(project, f"scenes/water_depth_{collapses}.tscn", (96, 96),
                        f"water_depth_{collapses}")
        # y 32..64 is the part of the slanted plane that has the wall behind it.
        correct_band = [luminance(correct[y][48]) for y in range(32, 65)]
        wrong_band = [luminance(wrong[y][48]) for y in range(32, 65)]

        # A working depth read is a smooth ramp: shallow (bright) at the top of the
        # plane, deep (dark) where the gap to the wall has grown.
        assert len(set(round(value) for value in correct_band)) >= 15, (
            works, sorted(set(correct_band)))
        assert correct_band[0] - correct_band[-1] > 60, (works, correct_band[0], correct_band[-1])
        # The wrong reconstruction saturates: one flat colour, no depth information at all.
        assert len(set(round(value) for value in wrong_band)) <= 4, (
            collapses, sorted(set(wrong_band)))


def test_setting_a_shader_colour_accepts_typed_json_and_hex() -> None:
    """A hex string into a shader parameter used to be accepted and stored as
    `null` (ShaderMaterial keeps whatever it is handed). The codec now reads the
    parameter's declared type: a colour string is converted, anything else is
    refused, and nothing is ever written as null."""
    if not godot_available():
        print("SKIP test_setting_a_shader_colour_accepts_typed_json_and_hex (no godot)")
        return
    with shader_project() as project:
        common = {"resource_path": "materials/probe.tres", "create_if_missing": True,
                  "resource_type": "ShaderMaterial"}
        dispatch(project, "resource_batch", dict(common, actions=[
            {"type": "set_properties",
             "properties": {"shader": {"__resource": "res://shaders/flash.gdshader"}}},
            {"type": "set_indexed_properties",
             "properties": {"shader_parameter/flash_color": {"__type": "Color", "r": 1, "g": 0, "b": 0, "a": 1}}},
        ]))
        typed = (project / "materials/probe.tres").read_text(encoding="utf-8")
        assert "shader_parameter/flash_color = Color(1, 0, 0, 1)" in typed, typed

        dispatch(project, "resource_batch", dict(common, actions=[
            {"type": "set_indexed_properties", "properties": {"shader_parameter/flash_color": "#ff0000"}},
        ]))
        hexed = (project / "materials/probe.tres").read_text(encoding="utf-8")
        assert "shader_parameter/flash_color = Color(1, 0, 0, 1)" in hexed, hexed

        refused = dispatch(project, "resource_batch", dict(common, actions=[
            {"type": "set_indexed_properties", "properties": {"shader_parameter/flash_color": "reddish"}},
        ]))
        assert refused.returncode == 1 and "is not a colour" in refused.stderr, refused.stderr
        kept = (project / "materials/probe.tres").read_text(encoding="utf-8")
        assert "shader_parameter/flash_color = Color(1, 0, 0, 1)" in kept, kept


# --- helpers: documents ----------------------------------------------------

def header_text(path: Path) -> str:
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("//"):
            break
        lines.append(line)
    return "\n".join(lines)


def declared_uniforms(path: Path) -> list[str]:
    body = path.read_text(encoding="utf-8")
    return re.findall(r"^(?:instance )?uniform\s+\w+\s+(\w+)", body, re.M)


def quoted_json(text: str) -> list[str]:
    """Every '{...}' single-quoted shell argument that looks like JSON."""
    parts = text.split("'")
    return [parts[i].strip() for i in range(1, len(parts), 2)
            if parts[i].strip().startswith(("{", "["))]


# --- helpers: Godot --------------------------------------------------------

class shader_project:
    """A bare project holding every template under res://shaders/."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.extra = extra or {}

    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-shaders-"))
        project = self.root / "project"
        (project / "shaders").mkdir(parents=True)
        (project / "materials").mkdir()
        (project / "project.godot").write_text(
            'config_version=5\n\n[application]\nconfig/name="ShaderTemplates"\n', encoding="utf-8")
        for template in template_files():
            shutil.copy(template, project / "shaders" / template.name)
        for name, source in self.extra.items():
            (project / "shaders" / name).write_text(source, encoding="utf-8")
        return project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class SceneBuilder:
    """Writes a .tscn by hand: ext_resources, sub_resources, then nodes.

    Building the fixtures as text keeps the whole effect gate in one file and
    makes every parameter visible next to the assertion that depends on it.
    """

    def __init__(self) -> None:
        self.ext: list[str] = []
        self.ext_ids: dict[tuple[str, str], str] = {}
        self.sub: list[str] = []
        self.nodes: list[str] = []

    def ext_resource(self, kind: str, path: str) -> str:
        key = (kind, path)
        if key not in self.ext_ids:
            identifier = f"e{len(self.ext_ids)}"
            self.ext_ids[key] = identifier
            self.ext.append(f'[ext_resource type="{kind}" path="{path}" id="{identifier}"]')
        return f'ExtResource("{self.ext_ids[key]}")'

    def sub_resource(self, kind: str, identifier: str, lines: list[str]) -> str:
        self.sub.append(f'[sub_resource type="{kind}" id="{identifier}"]\n' + "\n".join(lines))
        return f'SubResource("{identifier}")'

    def shader_material(self, identifier: str, shader: str, params: dict, extra: list[str] | None = None) -> str:
        lines = [f'shader = {self.ext_resource("Shader", f"res://shaders/{shader}")}']
        lines.extend(extra or [])
        lines.extend(f"shader_parameter/{name} = {value}" for name, value in params.items())
        return self.sub_resource("ShaderMaterial", identifier, lines)

    def node(self, name: str, kind: str, parent: str, lines: list[str], instance: str = "") -> None:
        header = f'[node name="{name}" type="{kind}" parent="{parent}"]'
        if instance:
            header = f'[node name="{name}" parent="{parent}" instance={instance}]'
        self.nodes.append(header + "\n" + "\n".join(lines))

    def root(self, name: str, kind: str, lines: list[str] | None = None) -> None:
        self.nodes.insert(0, f'[node name="{name}" type="{kind}"]\n' + "\n".join(lines or []))

    def text(self) -> str:
        steps = len(self.ext) + len(self.sub) + 1
        parts = [f"[gd_scene load_steps={steps} format=3]", ""]
        parts.extend(self.ext + [""] if self.ext else [])
        parts.extend(self.sub + [""] if self.sub else [])
        parts.extend(self.nodes)
        return "\n\n".join(part for part in parts if part != "") + "\n"


def sprite(builder: SceneBuilder, name: str, column: int, row: int, texture: str,
           material: str = "") -> None:
    lines = [f"position = Vector2({column * CELL}, {row * CELL})",
             f'texture = {builder.ext_resource("Texture2D", texture)}',
             "centered = false"]
    if material:
        lines.insert(0, f"material = {material}")
    builder.node(name, "Sprite2D", ".", lines)


def grid_scene() -> str:
    """Sixteen cells, one shader each, every parameter chosen so the result is
    a number this file can assert on. No TIME anywhere: `use_time` is off and
    every speed is 0, so the frame is identical on every run."""
    builder = SceneBuilder()
    builder.root("Grid", "Node2D")
    block = "res://art/block.png"
    noisy = "res://art/noisy.png"

    sprite(builder, "Plain", 0, 0, block)
    sprite(builder, "Flash", 1, 0, block, builder.shader_material("flash", "flash.gdshader", {
        "flash_color": "Color(1, 0, 0, 1)", "flash_amount": "1.0"}))
    sprite(builder, "Grayscale", 2, 0, block, builder.shader_material("grey", "grayscale.gdshader", {
        "amount": "1.0", "tint": "Color(1, 1, 1, 1)"}))
    sprite(builder, "PaletteSwap", 3, 0, block, builder.shader_material("palette", "palette_swap.gdshader", {
        "color_count": "1", "tolerance": "0.02",
        "source_colors": "PackedColorArray(1, 0, 0, 1)",
        "target_colors": "PackedColorArray(1, 0, 1, 1)"}))

    sprite(builder, "OutlineOff", 0, 1, block, builder.shader_material("outline0", "outline_2d.gdshader", {
        "outline_color": "Color(1, 1, 1, 1)", "outline_width": "0.0"}))
    sprite(builder, "OutlineOn", 1, 1, block, builder.shader_material("outline2", "outline_2d.gdshader", {
        "outline_color": "Color(1, 1, 1, 1)", "outline_width": "2.0", "diagonal": "true"}))
    sprite(builder, "DissolveOff", 2, 1, block, builder.shader_material("dissolve0", "dissolve_2d.gdshader", {
        "noise": builder.ext_resource("Texture2D", "res://art/noise.png"), "progress": "0.0"}))
    sprite(builder, "DissolveFull", 3, 1, block, builder.shader_material("dissolve1", "dissolve_2d.gdshader", {
        "noise": builder.ext_resource("Texture2D", "res://art/noise.png"), "progress": "1.0"}))

    sprite(builder, "Silhouette", 0, 2, block, builder.shader_material("silhouette", "silhouette.gdshader", {
        "silhouette_color": "Color(0, 1, 1, 1)", "amount": "1.0"}))
    sprite(builder, "HsvShift", 1, 2, block, builder.shader_material("hsv", "hsv_shift.gdshader", {
        "hue_shift": "0.3333", "saturation": "1.0", "value": "1.0", "preserve_grey": "0.0"}))
    sprite(builder, "Radial", 2, 2, block, builder.shader_material("radial", "progress_radial.gdshader", {
        "progress": "0.25", "cut_out": "true", "edge_softness": "0.0"}))
    sprite(builder, "Wave", 3, 2, block, builder.shader_material("wave", "wave.gdshader", {
        "amplitude": "4.0", "frequency": "1.0", "speed": "0.0", "phase": "1.5708", "anchor": "1.0"}))

    sprite(builder, "PlainNoisy", 0, 3, noisy)
    sprite(builder, "Pixelate", 1, 3, noisy, builder.shader_material("pixelate", "pixelate.gdshader", {
        "block_size": "8.0", "grid_lines": "0.0", "snap_uv": "true"}))
    sprite(builder, "ScrollHalf", 2, 3, noisy, builder.shader_material("scroll_half", "scroll.gdshader", {
        "use_time": "false", "scroll_offset": "Vector2(0.5, 0)", "tiling": "Vector2(1, 1)"}))
    sprite(builder, "ScrollWrap", 3, 3, noisy, builder.shader_material("scroll_wrap", "scroll.gdshader", {
        "use_time": "false", "scroll_offset": "Vector2(1, 0)", "tiling": "Vector2(1, 1)"}))
    return builder.text()


def noise_field_scene() -> str:
    """A fully covered 128x128 of per-pixel noise: dense content, so a screen
    reader that does anything at all moves a measurable number of pixels."""
    builder = SceneBuilder()
    builder.root("Field", "Node2D")
    for row in range(4):
        for column in range(4):
            sprite(builder, f"Tile{column}{row}", column, row, "res://art/noisy.png")
    return builder.text()


def vignette_scene() -> str:
    builder = SceneBuilder()
    builder.root("Screen", "Control")
    builder.node("White", "ColorRect", ".",
                 ["offset_right = 96.0", "offset_bottom = 96.0", "color = Color(1, 1, 1, 1)"])
    material = builder.shader_material("vignette", "vignette.gdshader", {
        "vignette_color": "Color(0, 0, 0, 1)", "inner_radius": "0.2", "outer_radius": "0.75",
        "strength": "1.0", "center": "Vector2(0.5, 0.5)", "aspect": "1.0"})
    builder.node("Vignette", "ColorRect", ".",
                 [f"material = {material}", "offset_right = 96.0", "offset_bottom = 96.0",
                  "mouse_filter = 2"])
    return builder.text()


def crt_scene() -> str:
    builder = SceneBuilder()
    builder.root("Main", "Node2D")
    builder.node("Field", "", ".", [], instance=builder.ext_resource("PackedScene", "res://scenes/noise_field.tscn"))
    builder.node("Post", "CanvasLayer", ".", ["layer = 100"])
    material = builder.shader_material("crt", "crt.gdshader", {
        "curvature": "0.08", "scanline_strength": "0.25", "scanline_count": "128.0",
        "aberration": "1.5", "grille_strength": "0.0", "vignette_strength": "0.2",
        "brightness": "1.1", "border_color": "Color(0, 0, 0, 1)"})
    builder.node("CRT", "ColorRect", "Post",
                 [f"material = {material}", "offset_right = 128.0", "offset_bottom = 128.0",
                  "mouse_filter = 2"])
    return builder.text()


def screen_readers_scene() -> str:
    builder = SceneBuilder()
    builder.root("Main", "Node2D")
    builder.node("Field", "", ".", [], instance=builder.ext_resource("PackedScene", "res://scenes/noise_field.tscn"))
    builder.node("Post", "CanvasLayer", ".", ["layer = 50"])
    blur = builder.shader_material("blur", "blur.gdshader", {
        "blur_radius": "6.0", "samples": "2", "tint": "Color(1, 1, 1, 1)", "mix_amount": "1.0"})
    builder.node("Blur", "ColorRect", "Post",
                 [f"material = {blur}", "offset_right = 64.0", "offset_bottom = 64.0", "mouse_filter = 2"])
    shock = builder.shader_material("shock", "shockwave.gdshader", {
        "center": "Vector2(0.75, 0.25)", "radius": "0.15", "thickness": "0.08", "strength": "0.05",
        "aspect": "1.0", "ring_color": "Color(1, 1, 1, 0)", "fade_with_radius": "false"})
    builder.node("Shockwave", "ColorRect", "Post",
                 [f"material = {shock}", "offset_left = 64.0", "offset_right = 128.0",
                  "offset_bottom = 64.0", "mouse_filter = 2"])
    water = builder.shader_material("water2d", "water_2d.gdshader", {
        "water_color": "Color(0.15, 0.45, 0.75, 0.45)", "distortion": "8.0",
        "wave_frequency": "12.0", "wave_speed": "0.0", "foam_height": "0.06",
        "foam_color": "Color(1, 1, 1, 0.75)", "reflection": "0.0", "reflection_span": "0.0"})
    builder.node("Water", "ColorRect", "Post",
                 [f"material = {water}", "offset_top = 64.0", "offset_right = 128.0",
                  "offset_bottom = 128.0", "mouse_filter = 2"])
    return builder.text()


# An orthogonal camera makes the 3D fixtures addressable in pixels: `size` is the
# world height of the viewport, so 64 px / 4 units = 16 px per unit exactly.
ORTHO_CAMERA = ["projection = 1", "size = 4.0",
                "transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 10)"]
KEY_LIGHT = ["transform = Transform3D(0.7, -0.4, 0.55, 0, 0.81, 0.58, -0.7, -0.4, 0.55, 2, 3, 2)",
             "light_energy = 1.2"]


def spheres_scene() -> str:
    """Six spheres in six 32 px columns: standard, toon, rim, hologram,
    triplanar, and dissolve at progress 1 (which must draw nothing)."""
    builder = SceneBuilder()
    builder.root("World", "Node3D")
    builder.node("Camera3D", "Camera3D", ".", ORTHO_CAMERA)
    builder.node("Light", "DirectionalLight3D", ".", KEY_LIGHT)
    mesh = builder.sub_resource("SphereMesh", "ball", ["radius = 0.8", "height = 1.6"])

    materials = [
        builder.sub_resource("StandardMaterial3D", "standard", ["albedo_color = Color(0.8, 0.8, 0.8, 1)"]),
        builder.shader_material("toon", "toon.gdshader", {
            "albedo": "Color(1, 1, 1, 1)", "bands": "3", "band_softness": "0.0",
            "specular_size": "0.0", "rim_amount": "0.0", "ambient": "0.05"}),
        builder.shader_material("rim", "rim_fresnel.gdshader", {
            "albedo": "Color(0.2, 0.2, 0.25, 1)", "rim_color": "Color(0.4, 0.8, 1, 1)",
            "rim_power": "2.0", "rim_strength": "2.0"}),
        builder.shader_material("holo", "hologram.gdshader", {
            "hologram_color": "Color(0.3, 0.8, 1, 1)", "base_alpha": "0.5",
            "scanline_speed": "0.0", "flicker_amount": "0.0", "glitch_amount": "0.0"}),
        builder.shader_material("triplanar", "triplanar.gdshader", {
            "albedo": "Color(1, 1, 1, 1)",
            "albedo_texture": builder.ext_resource("Texture2D", "res://art/noisy.png"),
            "texture_scale": "2.0", "blend_sharpness": "4.0", "world_space": "true"}),
        builder.shader_material("dissolve3d", "dissolve_3d.gdshader", {
            "albedo": "Color(1, 1, 1, 1)",
            "noise": builder.ext_resource("Texture2D", "res://art/noise.png"),
            "progress": "1.0"}),
    ]
    for index, material in enumerate(materials):
        builder.node(f"Ball{index}", "MeshInstance3D", ".", [
            f"transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {index * 2 - 5}, 0, 0)",
            f"mesh = {mesh}", f"material_override = {material}"])
    return builder.text()


def outline_3d_scene() -> str:
    """The same toon sphere twice; the right one carries the inverted hull as a
    next_pass, so its silhouette must be strictly bigger."""
    builder = SceneBuilder()
    builder.root("World", "Node3D")
    builder.node("Camera3D", "Camera3D", ".", ORTHO_CAMERA)
    builder.node("Light", "DirectionalLight3D", ".", KEY_LIGHT)
    mesh = builder.sub_resource("SphereMesh", "ball", ["radius = 1.0", "height = 2.0"])
    hull = builder.shader_material("hull", "outline_3d.gdshader", {
        "outline_color": "Color(1, 0, 0, 1)", "outline_width": "0.15",
        "screen_constant": "false", "max_distance": "0.0"})
    toon_params = {"albedo": "Color(1, 1, 1, 1)", "bands": "3", "band_softness": "0.0",
                   "specular_size": "0.0", "ambient": "0.2"}
    bare = builder.shader_material("toon_bare", "toon.gdshader", toon_params)
    outlined = builder.shader_material("toon_outlined", "toon.gdshader", toon_params,
                                       extra=[f"next_pass = {hull}"])
    for index, (name, material) in enumerate((("Bare", bare), ("Outlined", outlined))):
        builder.node(name, "MeshInstance3D", ".", [
            f"transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {index * 4 - 2}, 0, 0)",
            f"mesh = {mesh}", f"material_override = {material}"])
    return builder.text()


def water_depth_scene(compatibility: bool) -> str:
    """A slanted water plane in front of a wall. The gap between the two grows
    down the screen, so a working depth read produces a vertical gradient."""
    builder = SceneBuilder()
    builder.root("World", "Node3D")
    builder.node("Camera3D", "Camera3D", ".",
                 ["transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 4)"])
    builder.node("Light", "DirectionalLight3D", ".",
                 ["transform = Transform3D(1, 0, 0, 0, 0.7, 0.7, 0, -0.7, 0.7, 0, 3, 2)"])
    plane = builder.sub_resource("PlaneMesh", "plane", ["size = Vector2(4, 4)"])
    builder.node("Wall", "MeshInstance3D", ".", [
        "transform = Transform3D(1, 0, 0, 0, 0, -1, 0, 1, 0, 0, 0, -3)", f"mesh = {plane}"])
    water = builder.shader_material("water", "water_3d.gdshader", {
        "shallow_color": "Color(1, 1, 1, 1)", "deep_color": "Color(0, 0, 0, 1)",
        "depth_fade_distance": "4.0", "foam_distance": "0.0", "wave_strength": "0.0",
        "water_roughness": "1.0",
        "compatibility_depth": "true" if compatibility else "false"})
    builder.node("Water", "MeshInstance3D", ".", [
        "transform = Transform3D(1, 0, 0, 0, 0.6, -0.8, 0, 0.8, 0.6, 0, 0, 0)",
        f"mesh = {plane}", f"material_override = {water}"])
    return builder.text()


def block_art() -> list[list[tuple[int, int, int, int]]]:
    """32x32, transparent except a centred 16x16 block of four flat quadrants.

    The 8 px transparent margin is what lets the outline grow outwards: a
    sprite's quad is exactly its texture rect, so art that touches the edge has
    nowhere to put a ring.
    """
    rows = []
    for y in range(32):
        row = []
        for x in range(32):
            inside = (BLOCK_ORIGIN <= x < BLOCK_ORIGIN + BLOCK_SIZE
                      and BLOCK_ORIGIN <= y < BLOCK_ORIGIN + BLOCK_SIZE)
            if not inside:
                row.append(TRANSPARENT)
            elif y < 16:
                row.append(RED if x < 16 else GREEN)
            else:
                row.append(BLUE if x < 16 else YELLOW)
        rows.append(row)
    return rows


def noisy_art(seed: int = 12345) -> list[list[tuple[int, int, int, int]]]:
    """Opaque per-pixel noise from a fixed LCG: hundreds of unique colours, so
    "the palette collapsed" and "the image shifted" are measurable."""
    state = seed
    rows = []
    for _ in range(32):
        row = []
        for _ in range(32):
            values = []
            for _ in range(3):
                state = (state * 1103515245 + 12345) & 0x7FFFFFFF
                values.append(32 + (state >> 16) % 224)
            row.append((values[0], values[1], values[2], 255))
        rows.append(row)
    return rows


def grey_noise_art(seed: int = 777) -> list[list[tuple[int, int, int, int]]]:
    state = seed
    rows = []
    for _ in range(32):
        row = []
        for _ in range(32):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            level = 16 + (state >> 16) % 224
            row.append((level, level, level, 255))
        rows.append(row)
    return rows


class effect_project:
    """A project with the templates, three generated PNGs and the fixture scenes.

    default_texture_filter = 0 (nearest) and a pure black clear colour are what
    make exact pixel equality a legitimate assertion: no filtering invents
    in-between colours and no background colour collides with the art.
    """

    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-shader-effects-"))
        project = self.root / "project"
        for folder in ("shaders", "scenes", "art"):
            (project / folder).mkdir(parents=True)
        (project / "project.godot").write_text(
            'config_version=5\n\n[application]\nconfig/name="ShaderEffects"\n\n'
            '[rendering]\n'
            'textures/canvas_textures/default_texture_filter=0\n'
            'environment/defaults/default_clear_color=Color(0, 0, 0, 1)\n', encoding="utf-8")
        for template in template_files():
            shutil.copy(template, project / "shaders" / template.name)
        write_png(project / "art/block.png", block_art())
        write_png(project / "art/noisy.png", noisy_art())
        write_png(project / "art/noise.png", grey_noise_art())
        scenes = {
            "grid.tscn": grid_scene(),
            "noise_field.tscn": noise_field_scene(),
            "vignette.tscn": vignette_scene(),
            "crt.tscn": crt_scene(),
            "screen_readers.tscn": screen_readers_scene(),
            "spheres.tscn": spheres_scene(),
            "outline_3d.tscn": outline_3d_scene(),
            # Both spellings of the depth reconstruction. Which one is right
            # depends on the renderer the run actually gets, so the test picks
            # at capture time rather than here.
            "water_depth_compat_off.tscn": water_depth_scene(False),
            "water_depth_compat_on.tscn": water_depth_scene(True),
        }
        for name, text in scenes.items():
            (project / "scenes" / name).write_text(text, encoding="utf-8")
        # A PNG written straight to disk has no .import sidecar, so a .tscn that
        # references it cannot load until this runs once.
        subprocess.run([GODOT_BIN, "--headless", "--path", str(project), "--import"],
                       capture_output=True, text=True, check=False, timeout=300)
        return project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def dispatch(project: Path, operation: str, params: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [GODOT_BIN, "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params, separators=(",", ":"))],
        capture_output=True, text=True, check=False, timeout=180, stdin=subprocess.DEVNULL)


def check_shaders(project: Path) -> tuple[dict, dict]:
    """check_project with the debugger attached, stderr merged into stdout.

    Merging matters: the "Compiling shader: <path>" markers go to stdout and the
    SHADER ERROR blocks to stderr, and godot_log_parser.py attributes a pathless
    shader error to the most recent marker. Captured separately and concatenated,
    every error would be blamed on the last shader in the run.
    """
    completed = subprocess.run(
        [GODOT_BIN, "--headless", "--debug", "--ignore-error-breaks", "--path", str(project),
         "--script", str(DISPATCHER), "check_project", json.dumps({"project_path": "shaders"})],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False,
        timeout=300, stdin=subprocess.DEVNULL)
    parsed = subprocess.run(["python3", str(LOG_PARSER), "-"], input=completed.stdout,
                            capture_output=True, text=True, check=False)
    report = json.loads(parsed.stdout)

    summary = {}
    for line in reversed(completed.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            summary = json.loads(line)
            break
    assert summary, f"check_project printed no JSON summary:\n{completed.stdout[-2000:]}"
    return report, summary


def capture(project: Path, scene: str, size: tuple[int, int], label: str) -> list[list[tuple]]:
    """Render one scene and read the PNG back as exact pixels."""
    output = project.parent / f"{label}.png"
    scenario = project.parent / f"{label}.json"
    scenario.write_text(json.dumps({
        "scene_path": scene,
        "viewport_size": {"width": size[0], "height": size[1]},
        "steps": [{"type": "wait_frames", "frames": 4},
                  {"type": "screenshot", "path": str(output), "expect": {"not_blank": True}}],
        "assertions": [],
    }), encoding="utf-8")
    result = subprocess.run(
        ["python3", str(RUN_SCENARIO), str(project), str(scenario)],
        capture_output=True, text=True, check=False, timeout=300)
    assert result.returncode == 0, f"{label}: {result.stdout[-1500:]}{result.stderr[-1500:]}"
    _, _, rows = read_png(output)
    return rows


def can_render(project: Path) -> bool:
    """Screenshots need a real framebuffer; headless CI without one cannot."""
    scenario = project.parent / "probe.json"
    scenario.write_text(json.dumps({
        "scene_path": "scenes/vignette.tscn",
        "viewport_size": {"width": 32, "height": 32},
        "steps": [{"type": "screenshot", "path": str(project.parent / "probe.png")}],
        "assertions": [],
    }), encoding="utf-8")
    result = subprocess.run(["python3", str(RUN_SCENARIO), str(project), str(scenario)],
                            capture_output=True, text=True, check=False, timeout=300)
    if result.returncode != 0:
        return False
    payload = json.loads(result.stdout) if result.stdout.strip().startswith("{") else {}
    return bool(payload.get("screenshots"))


# The engine's own announcement that it could not get the renderer the project
# asked for. Verified on 4.7 under Xvfb with no GPU:
#   WARNING: Your video card drivers seem not to support the required Vulkan
#            version, switching to OpenGL 3.
# (and, with no DRI driver either, a second "switching to OpenGLES").
_COMPATIBILITY_FALLBACK = re.compile(r"switching to (?:OpenGL 3|OpenGLES)", re.IGNORECASE)


def renderer_is_compatibility(project: Path) -> bool:
    """Whether the windowed runs land on the Compatibility renderer.

    The effect project does not pin `rendering/renderer/rendering_method`, so it
    asks for the 4.x default, Forward+. A host with no Vulkan driver cannot give
    it one and the engine drops to OpenGL 3 — which is the Compatibility
    renderer, with a different depth-buffer convention. Read off the engine's own
    fallback warning rather than guessed from the platform, because the same
    machine renders Forward+ with a GPU and Compatibility without one."""
    scenario = project.parent / "renderer_probe.json"
    scenario.write_text(json.dumps({
        "scene_path": "scenes/vignette.tscn",
        "viewport_size": {"width": 32, "height": 32},
        "steps": [{"type": "screenshot", "path": str(project.parent / "renderer_probe.png")}],
        "assertions": [],
    }), encoding="utf-8")
    result = subprocess.run(["python3", str(RUN_SCENARIO), str(project), str(scenario)],
                            capture_output=True, text=True, check=False, timeout=300)
    payload = json.loads(result.stdout) if result.stdout.strip().startswith("{") else {}
    notices = " ".join(str(d.get("message", "")) for d in payload.get("diagnostics", []))
    return bool(_COMPATIBILITY_FALLBACK.search(notices))


# --- helpers: pixels -------------------------------------------------------

def cell(pixels: list[list[tuple]], column: int, row: int) -> list[list[tuple]]:
    return region(pixels, column * CELL, row * CELL, CELL, CELL)


def region(pixels: list[list[tuple]], x: int, y: int, width: int, height: int) -> list[list[tuple]]:
    return [row[x:x + width] for row in pixels[y:y + height]]


def silhouette_of(block: list[list[tuple]]) -> set[tuple[int, int]]:
    return {(x, y) for y, row in enumerate(block) for x, pixel in enumerate(row) if pixel != BLACK}


def unique_colours(block: list[list[tuple]]) -> set[tuple]:
    return {pixel for row in block for pixel in row}


def content_bbox(block: list[list[tuple]]):
    points = silhouette_of(block)
    if not points:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return (min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


def luminance(pixel: tuple) -> float:
    return 0.2126 * pixel[0] + 0.7152 * pixel[1] + 0.0722 * pixel[2]


def changed_ratio(a: list[list[tuple]], b: list[list[tuple]]) -> float:
    total = 0
    changed = 0
    for row_a, row_b in zip(a, b):
        for pixel_a, pixel_b in zip(row_a, row_b):
            total += 1
            if max(abs(pixel_a[i] - pixel_b[i]) for i in range(3)) > 8:
                changed += 1
    return changed / max(total, 1)


# --- helpers: PNG (stdlib only, same approach as tests/test_inspect_image.py)

def write_png(path: Path, rows: list[list[tuple[int, int, int, int]]]) -> None:
    height = len(rows)
    width = len(rows[0])
    raw = bytearray()
    for row in rows:
        raw.append(0)
        for pixel in row:
            raw += bytes(pixel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b""))


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def read_png(path: Path) -> tuple[int, int, list[list[tuple[int, int, int, int]]]]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    position = 8
    width = height = depth = colour_type = 0
    compressed = bytearray()
    while position < len(data):
        length, tag = struct.unpack(">I4s", data[position:position + 8])
        body = data[position + 8:position + 8 + length]
        position += 12 + length
        if tag == b"IHDR":
            width, height, depth, colour_type = struct.unpack(">IIBB", body[:10])
        elif tag == b"IDAT":
            compressed += body
        elif tag == b"IEND":
            break
    assert depth == 8, f"{path}: only 8-bit PNGs are supported, got {depth}"
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[colour_type]
    raw = zlib.decompress(bytes(compressed))
    stride = width * channels
    rows: list[list[tuple[int, int, int, int]]] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        line = bytearray(raw[offset:offset + stride])
        offset += stride
        for index in range(stride):
            left = line[index - channels] if index >= channels else 0
            up = previous[index]
            up_left = previous[index - channels] if index >= channels else 0
            value = line[index]
            if filter_type == 1:
                value += left
            elif filter_type == 2:
                value += up
            elif filter_type == 3:
                value += (left + up) // 2
            elif filter_type == 4:
                estimate = left + up - up_left
                da, db, dc = abs(estimate - left), abs(estimate - up), abs(estimate - up_left)
                value += left if (da <= db and da <= dc) else (up if db <= dc else up_left)
            line[index] = value & 0xFF
        row = []
        for x in range(width):
            chunk = line[x * channels:(x + 1) * channels]
            if channels == 4:
                row.append((chunk[0], chunk[1], chunk[2], chunk[3]))
            elif channels == 3:
                row.append((chunk[0], chunk[1], chunk[2], 255))
            elif channels == 2:
                row.append((chunk[0], chunk[0], chunk[0], chunk[1]))
            else:
                row.append((chunk[0], chunk[0], chunk[0], 255))
        rows.append(row)
        previous = line
    return width, height, rows


def main() -> None:
    tests = [value for key, value in sorted(globals().items())
             if key.startswith("test_") and callable(value)]
    for test in tests:
        test()
    suffix = "" if godot_available() else " (godot-dependent tests skipped)"
    print(f"All {len(tests)} shader template tests passed{suffix}.")


if __name__ == "__main__":
    main()
