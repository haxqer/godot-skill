#!/usr/bin/env python3
"""Integration tests for the process_image operation: an ordered pixel pipeline
over one image, a list, or a directory.

Two things are being proven. First, that the cleanup path actually works — a
soft, off-grid, many-coloured image becomes a real pixel grid with a limited
palette and hard alpha. Second, that a failure anywhere writes nothing: the
pipeline is in-memory until every operation of every image has succeeded.

The format probes use real files of each format: the JPEG/WebP/EXR are embedded
as base64 (written by Godot's own encoders), the BMP/TGA/HDR/SVG are built here
from their file formats. Claiming to read a format is worth nothing until a real
file of that format has gone through the operation.
"""
from __future__ import annotations

import base64
import json
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
DISPATCHER = REPO_ROOT / "skill/godot/scripts/core/dispatcher.gd"

# 8x8 images written by Godot 4.7's own Image.save_* encoders: a blue field with
# an orange 4x4 square at (2, 2).
JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMU"
    "FRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU"
    "FBQUFBQUFBT/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUF"
    "BAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
    "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi"
    "4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAEC"
    "AxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm"
    "Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
    "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDwT/ik/wDhXn/U0/8Abb/nt/3x/q/85ooor+3Mqyr+y/rH+0VKvtakqn7yXNyc1v3dPRct"
    "ONvdjra71Pisdjvrvsv3UKfs4Rh7keXm5b+9LV3m7+9Lrpof/9k="
)
WEBP_B64 = "UklGRiIAAABXRUJQVlA4TBYAAAAvB8ABAA/QmWeYf6N8/sPB8ET0P3gA"
EXR_B64 = (
    "di8xAQIAAABjaGFubmVscwBjaGxpc3QASQAAAEEAAgAAAAAAAAABAAAAAQAAAEIAAgAAAAAAAAABAAAAAQAAAEcAAgAAAAAAAAAB"
    "AAAAAQAAAFIAAgAAAAAAAAABAAAAAQAAAABjb21wcmVzc2lvbgBjb21wcmVzc2lvbgABAAAABGRhdGFXaW5kb3cAYm94MmkAEAAA"
    "AAAAAAAAAAAABwAAAAcAAABkaXNwbGF5V2luZG93AGJveDJpABAAAAAAAAAAAAAAAAcAAAAHAAAAbGluZU9yZGVyAGxpbmVPcmRl"
    "cgABAAAAAHBpeGVsQXNwZWN0UmF0aW8AZmxvYXQABAAAAAAAgD9zY3JlZW5XaW5kb3dDZW50ZXIAdjJmAAgAAAAAAAAAAAAAAHNj"
    "cmVlbldpbmRvd1dpZHRoAGZsb2F0AAQAAAAAAIA/AFMBAAAAAAAAAAAAAEoAAADQB/AHAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAA"
    "AQAAAAAAAAABIQAAAAAAAAAFAAAABQAAAD8AAAAAAAAABEDEDDCrfht+C342+g=="
)


def main() -> None:
    if shutil.which("godot") is None:
        print("SKIP: godot is not on PATH; skipping process_image tests.")
        return
    test_trim_and_pad()
    test_geometry_operations()
    test_alpha_and_colors()
    test_remove_background()
    test_quantize()
    test_pixelate_turns_soft_art_into_pixel_art()
    test_pack_and_split_round_trip()
    test_nine_patch_margins()
    test_batch_over_a_directory()
    test_every_input_format()
    test_errors_write_nothing()
    print("All process_image tests passed.")


def test_trim_and_pad() -> None:
    with fixture_project() as project:
        draw(project, {
            "output_path": "art/sprite.png",
            "palette": {"#": "#ff0000"},
            "rows": ["......", "..##..", "..##..", "......"],
        })
        trimmed = dispatch(project, "process_image", {
            "input_path": "art/sprite.png",
            "output_path": "art/trimmed.png",
            "operations": [{"type": "trim"}],
        })
        assert trimmed["outputs"][0]["width"] == 2, trimmed
        assert trimmed["outputs"][0]["height"] == 2, trimmed
        assert trimmed["steps"][0]["detail"]["content_rect"] == {"x": 2, "y": 1, "w": 2, "h": 2}, trimmed
        assert trimmed["needs_import"] is True, trimmed

        padded = dispatch(project, "process_image", {
            "input_path": "art/sprite.png",
            "output_path": "art/padded.png",
            "operations": [{"type": "trim"}, {"type": "pad", "multiple": 16}],
        })
        assert (padded["outputs"][0]["width"], padded["outputs"][0]["height"]) == (16, 16), padded

        anchored = dispatch(project, "process_image", {
            "input_path": "art/sprite.png",
            "output_path": "art/anchored.png",
            "operations": [{"type": "trim"}, {"type": "pad", "width": 4, "height": 4, "anchor": "bottom_right"}],
        })
        described = dispatch(project, "inspect_image", {"image_path": "art/anchored.png"})
        assert described["content_bbox"] == {"x": 2, "y": 2, "w": 2, "h": 2}, described

        # A flat background colour can be trimmed too, not just transparency.
        draw(project, {"output_path": "art/flat.png", "width": 8, "height": 8, "background": "#00ff00",
                       "shapes": [{"type": "rect", "x": 3, "y": 3, "width": 2, "height": 2, "color": "#ff0000"}]})
        flat = dispatch(project, "process_image", {
            "input_path": "art/flat.png", "output_path": "art/flat_trim.png",
            "operations": [{"type": "trim", "color": "#00ff00"}]})
        assert (flat["outputs"][0]["width"], flat["outputs"][0]["height"]) == (2, 2), flat


def test_geometry_operations() -> None:
    RG = {"#ff0000": "a", "#00ff00": "b"}
    with fixture_project() as project:
        draw(project, {"output_path": "art/tiny.png", "palette": {"a": "#ff0000", "b": "#00ff00"},
                       "rows": ["ab", "bb"]})

        flipped = dispatch(project, "process_image", {
            "input_path": "art/tiny.png", "output_path": "art/flip.png",
            "operations": [{"type": "flip_h"}], "describe": False})
        assert flipped["outputs"][0]["width"] == 2, flipped
        assert pixel_rows(project, "art/flip.png", RG) == ["ba", "bb"], pixel_rows(project, "art/flip.png", RG)

        rotated = dispatch(project, "process_image", {
            "input_path": "art/tiny.png", "output_path": "art/rot.png",
            "operations": [{"type": "rotate90", "turns": 1}], "describe": False})
        assert rotated["outputs"][0]["width"] == 2, rotated
        # Clockwise: the left column becomes the top row, bottom-to-top.
        assert pixel_rows(project, "art/rot.png", RG) == ["ba", "bb"], pixel_rows(project, "art/rot.png", RG)

        zoomed = dispatch(project, "process_image", {
            "input_path": "art/tiny.png", "output_path": "art/zoom.png",
            "operations": [{"type": "resize", "scale": 4, "filter": "nearest"}], "describe": False})
        assert (zoomed["outputs"][0]["width"], zoomed["outputs"][0]["height"]) == (8, 8), zoomed
        assert zoomed["outputs"][0]["unique_colors"] == 2, zoomed

        # Only one side given: the other follows the aspect ratio.
        draw(project, {"output_path": "art/wide.png", "width": 8, "height": 4,
                       "shapes": [{"type": "rect", "color": "#ffffff"}]})
        aspect = dispatch(project, "process_image", {
            "input_path": "art/wide.png", "output_path": "art/aspect.png",
            "operations": [{"type": "resize", "width": 16}], "describe": False})
        assert (aspect["outputs"][0]["width"], aspect["outputs"][0]["height"]) == (16, 8), aspect

        cropped = dispatch(project, "process_image", {
            "input_path": "art/wide.png", "output_path": "art/crop.png",
            "operations": [{"type": "crop", "x": 1, "y": 1, "width": 3, "height": 2}], "describe": False})
        assert (cropped["outputs"][0]["width"], cropped["outputs"][0]["height"]) == (3, 2), cropped

        tiled = dispatch(project, "process_image", {
            "input_path": "art/tiny.png", "output_path": "art/tiled.png",
            "operations": [{"type": "tile", "columns": 3, "rows": 2}], "describe": False})
        assert (tiled["outputs"][0]["width"], tiled["outputs"][0]["height"]) == (6, 4), tiled
        assert pixel_rows(project, "art/tiled.png", RG) == ["ababab", "bbbbbb", "ababab", "bbbbbb"], \
            pixel_rows(project, "art/tiled.png", RG)


def test_alpha_and_colors() -> None:
    with fixture_project() as project:
        # A soft edge: half-transparent pixels next to opaque ones.
        draw(project, {"output_path": "art/soft.png",
                       "palette": {"#": "#ff0000", "h": "#ff000080"},
                       "rows": ["h#h", "###", "h#h"]})
        hardened = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/hard.png",
            "operations": [{"type": "alpha_threshold", "threshold": 0.6}], "describe": False})
        assert hardened["steps"][0]["detail"]["opaque_pixels"] == 5, hardened
        assert hardened["outputs"][0]["unique_colors"] == 1, hardened

        replaced = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/replaced.png",
            "operations": [{"type": "replace_color", "from": "#ff0000", "to": "#0000ff"}], "describe": False})
        assert replaced["steps"][0]["detail"]["replaced_pixels"] == 5, replaced

        # With tolerance the half-alpha variant matches as well.
        loose = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/loose.png",
            "operations": [{"type": "replace_color", "from": "#ff0000", "to": None, "tolerance": 0.6}],
            "describe": False})
        assert loose["steps"][0]["detail"]["replaced_pixels"] == 9, loose
        assert loose["outputs"][0]["unique_colors"] == 0, loose

        outlined = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/outlined.png",
            "operations": [{"type": "alpha_threshold", "threshold": 0.6},
                           {"type": "outline", "color": "#000000"}], "describe": False})
        assert outlined["outputs"][0]["unique_colors"] == 2, outlined

        # trim straight into outline always clips: the step report says so.
        clipped = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/clipped.png",
            "operations": [{"type": "trim"}, {"type": "outline"}], "describe": False})
        assert "clipped" in clipped["steps"][1]["detail"]["note"], clipped["steps"][1]
        padded = dispatch(project, "process_image", {
            "input_path": "art/soft.png", "output_path": "art/padded_outline.png",
            "operations": [{"type": "trim", "padding": 1}, {"type": "outline"}], "describe": False})
        assert padded["steps"][1]["detail"] == {}, padded["steps"][1]


def test_remove_background() -> None:
    """Flood fill from the corners, so the background colour survives where it is
    enclosed by the subject."""
    with fixture_project() as project:
        draw(project, {"output_path": "art/greenbg.png", "width": 16, "height": 16,
                       "background": "#00ff00",
                       "shapes": [{"type": "circle", "x": 8, "y": 8, "radius": 5, "color": "#b13e53"},
                                  {"type": "pixel", "x": 8, "y": 6, "color": "#00ff00"}]})
        cut = dispatch(project, "process_image", {
            "input_path": "art/greenbg.png", "output_path": "art/cut.png",
            "operations": [{"type": "remove_background", "tolerance": 0.02}, {"type": "trim"}],
            "describe": False})
        assert cut["steps"][0]["detail"]["cleared_pixels"] > 100, cut
        # The subject plus the one green pixel it encloses: two colours, not one.
        assert cut["outputs"][0]["unique_colors"] == 2, cut

        explicit = dispatch(project, "process_image", {
            "input_path": "art/greenbg.png", "output_path": "art/cut2.png",
            "operations": [{"type": "remove_background", "color": "#00ff00", "tolerance": 0.02}],
            "describe": False})
        # Naming the colour clears every pixel of it, enclosed or not.
        assert explicit["outputs"][0]["unique_colors"] == 1, explicit

        already = dispatch_raw(project, "process_image", {
            "input_path": "art/cut.png", "output_path": "art/cut3.png",
            "operations": [{"type": "remove_background"}]}, expected_returncode=1)
        assert "already transparent" in already.stderr, already.stderr


def test_quantize() -> None:
    with fixture_project() as project:
        draw(project, {"output_path": "art/ramp.png", "width": 32, "height": 8,
                       "shapes": [{"type": "gradient_rect", "colors": ["#101020", "#ff4400", "#ffffff"],
                                   "direction": "horizontal"}]})
        before = dispatch(project, "inspect_image", {"image_path": "art/ramp.png"})
        assert before["unique_colors"] > 16, before

        named = dispatch(project, "process_image", {
            "input_path": "art/ramp.png", "output_path": "art/pico.png",
            "operations": [{"type": "quantize", "palette_name": "pico8"}], "describe": False})
        detail = named["steps"][0]["detail"]
        assert detail["palette_size"] == 16, detail
        pico8 = {"#000000", "#1d2b53", "#7e2553", "#008751", "#ab5236", "#5f574f", "#c2c3c7", "#fff1e8",
                 "#ff004d", "#ffa300", "#ffec27", "#00e436", "#29adff", "#83769c", "#ff77a8", "#ffccaa"}
        assert set(detail["colors_used"]) <= pico8, detail["colors_used"]
        assert detail["colors_after"] <= 16, detail

        listed = dispatch(project, "process_image", {
            "input_path": "art/ramp.png", "output_path": "art/two.png",
            "operations": [{"type": "quantize", "palette": ["#000000", "#ffffff"]}], "describe": False})
        assert set(listed["steps"][0]["detail"]["colors_used"]) == {"#000000", "#ffffff"}, listed["steps"][0]

        cut = dispatch(project, "process_image", {
            "input_path": "art/ramp.png", "output_path": "art/cut4.png",
            "operations": [{"type": "quantize", "max_colors": 4}], "describe": False})
        assert cut["steps"][0]["detail"]["colors_after"] <= 4, cut["steps"][0]
        payload = (project / "art/cut4.png").read_bytes()
        dispatch(project, "process_image", {
            "input_path": "art/ramp.png", "output_path": "art/cut5.png",
            "operations": [{"type": "quantize", "max_colors": 4}], "describe": False})
        assert (project / "art/cut5.png").read_bytes() == payload, "median cut is not deterministic"

        unknown = dispatch_raw(project, "process_image", {
            "input_path": "art/ramp.png", "output_path": "art/x.png",
            "operations": [{"type": "quantize", "palette_name": "picoeight"}]}, expected_returncode=1)
        assert "unknown palette" in unknown.stderr and "pico8 (16)" in unknown.stderr, unknown.stderr


def test_pixelate_turns_soft_art_into_pixel_art() -> None:
    """The headline cleanup: a 512x512 soft-edged blob becomes a true 32x32 grid
    with a handful of colours and hard alpha."""
    with fixture_project() as project:
        draw(project, {"output_path": "art/blob_small.png", "width": 32, "height": 32,
                       "shapes": [{"type": "circle", "x": 15, "y": 15, "radius": 13, "color": "#b13e53"},
                                  {"type": "circle", "x": 11, "y": 11, "radius": 5, "color": "#ef7d57"}]})
        soft = dispatch(project, "process_image", {
            "input_path": "art/blob_small.png", "output_path": "art/blob_soft.png",
            "operations": [{"type": "resize", "width": 512, "height": 512, "filter": "bilinear"}],
            "describe": False})
        assert (soft["outputs"][0]["width"], soft["outputs"][0]["height"]) == (512, 512), soft
        blurry = dispatch(project, "inspect_image", {"image_path": "art/blob_soft.png", "max_unique": 9999})
        assert blurry["unique_colors"] > 100, blurry["unique_colors"]

        cleaned = dispatch(project, "process_image", {
            "input_path": "art/blob_soft.png", "output_path": "art/blob_pixel.png",
            "operations": [{"type": "pixelate", "target_width": 32, "mode": "average",
                            "max_colors": 6, "alpha_threshold": 0.5}],
            "describe": False})
        assert (cleaned["outputs"][0]["width"], cleaned["outputs"][0]["height"]) == (32, 32), cleaned
        assert cleaned["outputs"][0]["unique_colors"] <= 6, cleaned
        assert cleaned["steps"][0]["detail"]["cell_width"] == 16.0, cleaned["steps"][0]
        # Hard alpha: every pixel is either fully transparent or fully opaque.
        gated = dispatch(project, "inspect_image", {
            "image_path": "art/blob_pixel.png",
            "expect": {"width": 32, "height": 32, "max_unique_colors": 6, "has_alpha": True, "not_blank": True}})
        assert gated["expect_passed"] is True, gated
        assert hard_alpha(project, "art/blob_pixel.png"), "pixelate left soft alpha behind"

        by_cell = dispatch(project, "process_image", {
            "input_path": "art/blob_soft.png", "output_path": "art/blob_cell.png",
            "operations": [{"type": "pixelate", "cell_size": 32, "mode": "mode"}], "describe": False})
        assert (by_cell["outputs"][0]["width"], by_cell["outputs"][0]["height"]) == (16, 16), by_cell

        scaled = dispatch(project, "process_image", {
            "input_path": "art/blob_soft.png", "output_path": "art/blob_scaled.png",
            "operations": [{"type": "pixelate", "target_width": 16, "scale": 4}], "describe": False})
        assert (scaled["outputs"][0]["width"], scaled["outputs"][0]["height"]) == (64, 64), scaled


def test_pack_and_split_round_trip() -> None:
    with fixture_project() as project:
        for index, rows in ((1, ["##", "o."]), (2, ["##", ".o"]), (10, ["##", "oo"])):
            draw(project, {"output_path": f"art/frames/w_{index}.png",
                           "palette": {"#": "#ffffff", "o": "#ff0000"}, "rows": rows})

        packed = dispatch(project, "process_image", {
            "input_paths": ["art/frames"],
            "output_path": "art/sheet.png",
            "operations": [{"type": "pack_frames", "layout": "horizontal"}],
            "describe": False,
        })
        # Natural order, not ASCII order: w_10 comes after w_2.
        assert [path.rsplit("/", 1)[-1] for path in packed["input_paths"]] == [
            "w_1.png", "w_2.png", "w_10.png"], packed["input_paths"]
        assert (packed["outputs"][0]["width"], packed["outputs"][0]["height"]) == (6, 2), packed
        assert packed["grid"] == {"cell_width": 2, "cell_height": 2, "separation_x": 0,
                                  "separation_y": 0, "margin_x": 0, "margin_y": 0}, packed
        assert packed["steps"][0]["detail"]["frames"][2]["x"] == 4, packed["steps"][0]

        split = dispatch(project, "process_image", {
            "input_path": "art/sheet.png",
            "output_dir": "art/split",
            "operations": [{"type": "split_sheet", "cell_width": 2, "cell_height": 2,
                            "prefix": "walk_", "start_index": 1}],
            "describe": False,
        })
        assert split["output_count"] == 3, split
        assert [entry["path"] for entry in split["outputs"]] == [
            "res://art/split/walk_1.png", "res://art/split/walk_2.png", "res://art/split/walk_3.png"], split
        # The round trip is exact: frame 1 out of the sheet is the file that went in.
        assert (project / "art/split/walk_1.png").read_bytes() == (project / "art/frames/w_1.png").read_bytes()

        # The grid the pack step reports is what build_sprite_frames takes.
        dispatch_raw(project, "create_scene", {
            "scene_path": "scenes/mob.tscn", "root_node_type": "Node2D", "root_node_name": "Mob"})
        dispatch_raw(project, "add_node", {
            "scene_path": "scenes/mob.tscn", "node_type": "AnimatedSprite2D", "node_name": "Sprite"})
        built = dispatch_raw(project, "build_sprite_frames", {
            "scene_path": "scenes/mob.tscn", "node_path": "root/Sprite",
            "spritesheet": "art/sheet.png", "grid": packed["grid"],
            "animations": [{"name": "walk", "fps": 6, "frames": [{"row": 0, "cols": [0, 1, 2]}]}],
            "resource_save_path": "art/sheet_frames.tres"})
        assert built.returncode == 0, built.stderr
        assert (project / "art/sheet_frames.tres").read_text().count("AtlasTexture") >= 3

        empty = dispatch(project, "process_image", {
            "input_path": "art/sheet.png", "output_dir": "art/split2",
            "operations": [{"type": "split_sheet", "columns": 3, "rows": 1, "skip_empty": True,
                            "digits": 2}], "describe": False})
        assert [entry["path"].rsplit("/", 1)[-1] for entry in empty["outputs"]] == [
            "sheet_00.png", "sheet_01.png", "sheet_02.png"], empty


def test_nine_patch_margins() -> None:
    with fixture_project() as project:
        draw(project, {"output_path": "art/panel.png", "width": 24, "height": 24, "read_back": False,
                       "shapes": [{"type": "rect", "color": "#262b44"},
                                  {"type": "rect_outline", "x": 0, "y": 0, "width": 24, "height": 24,
                                   "color": "#5a6988", "thickness": 2},
                                  {"type": "rect_outline", "x": 2, "y": 2, "width": 20, "height": 20,
                                   "color": "#3a4466", "thickness": 1}]})
        report = dispatch(project, "process_image", {
            "input_path": "art/panel.png", "output_path": "art/panel_copy.png",
            "operations": [{"type": "nine_patch_margins"}], "describe": False})
        detail = report["steps"][0]["detail"]
        assert detail["margins"] == {"left": 3, "top": 3, "right": 3, "bottom": 3}, detail
        assert detail["center"] == {"x": 3, "y": 3, "width": 18, "height": 18}, detail
        assert detail["stylebox_texture"]["texture_margin_left"] == 3, detail
        assert detail["nine_patch_rect"]["patch_margin_bottom"] == 3, detail
        assert "note" not in detail, detail

        # A blob is not a panel: the margins come with a warning in the payload.
        draw(project, {"output_path": "art/blob.png", "width": 24, "height": 24, "read_back": False,
                       "shapes": [{"type": "circle", "x": 11, "y": 11, "radius": 10, "color": "#b13e53"}]})
        blob = dispatch(project, "process_image", {
            "input_path": "art/blob.png", "output_path": "art/blob_copy.png",
            "operations": [{"type": "nine_patch_margins"}], "describe": False})
        assert "note" in blob["steps"][0]["detail"], blob["steps"][0]

        strict = dispatch_raw(project, "process_image", {
            "input_path": "art/blob.png", "output_path": "art/x.png",
            "operations": [{"type": "nine_patch_margins", "min_band": 8}]}, expected_returncode=1)
        assert "no stretchable middle" in strict.stderr, strict.stderr


def test_batch_over_a_directory() -> None:
    with fixture_project() as project:
        for index in (1, 2, 3):
            draw(project, {"output_path": f"art/raw/tile_{index}.png", "width": 4, "height": 4,
                           "shapes": [{"type": "rect", "color": "#ff0000"}]})
        batch = dispatch(project, "process_image", {
            "input_paths": ["art/raw"],
            "output_dir": "art/big",
            "suffix": "_x4",
            "operations": [{"type": "resize", "scale": 4, "filter": "nearest"}],
            "describe": False,
        })
        assert batch["input_count"] == 3 and batch["output_count"] == 3, batch
        assert sorted(path.name for path in (project / "art/big").glob("*.png")) == [
            "tile_1_x4.png", "tile_2_x4.png", "tile_3_x4.png"], list((project / "art/big").glob("*"))
        assert all(entry["width"] == 16 for entry in batch["outputs"]), batch

        # overwrite: false checks every target before writing any of them.
        shutil.rmtree(project / "art/big2", ignore_errors=True)
        dispatch(project, "process_image", {
            "input_paths": ["art/raw/tile_2.png"], "output_dir": "art/big2",
            "operations": [{"type": "resize", "scale": 2}], "describe": False})
        refused = dispatch_raw(project, "process_image", {
            "input_paths": ["art/raw"], "output_dir": "art/big2",
            "operations": [{"type": "resize", "scale": 2}], "overwrite": False}, expected_returncode=1)
        assert "overwrite is false" in refused.stderr, refused.stderr
        assert sorted(path.name for path in (project / "art/big2").glob("*.png")) == ["tile_2.png"], \
            "overwrite:false wrote part of the batch"


def test_every_input_format() -> None:
    """Each format this op claims to read, probed with a real file of that format."""
    with fixture_project() as project:
        folder = project / "art/formats"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "probe.jpg").write_bytes(base64.b64decode(JPEG_B64))
        (folder / "probe.webp").write_bytes(base64.b64decode(WEBP_B64))
        (folder / "probe.exr").write_bytes(base64.b64decode(EXR_B64))
        (folder / "probe.bmp").write_bytes(bmp_bytes())
        (folder / "probe.tga").write_bytes(tga_bytes())
        (folder / "probe.hdr").write_bytes(hdr_bytes())
        (folder / "probe.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
            '<rect width="8" height="8" fill="#e53319"/><rect x="2" y="2" width="4" height="4" fill="#0066ff"/></svg>')
        draw(project, {"output_path": "art/formats/probe.png", "width": 8, "height": 8,
                       "shapes": [{"type": "rect", "color": "#0066ff"}]})

        for extension in ("png", "jpg", "webp", "bmp", "tga", "svg", "exr", "hdr"):
            result = dispatch(project, "process_image", {
                "input_path": f"art/formats/probe.{extension}",
                "output_path": f"art/formats/out_{extension}.png",
                "operations": [{"type": "resize", "width": 4, "height": 4, "filter": "nearest"}],
                "describe": False,
            })
            assert result["outputs"][0]["width"] == 4, (extension, result)

        # WebP output as well as input.
        webp = dispatch(project, "process_image", {
            "input_path": "art/formats/probe.png", "output_path": "art/formats/out.webp",
            "operations": [{"type": "resize", "scale": 2}], "describe": False})
        assert webp["outputs"][0]["path"].endswith(".webp"), webp
        assert (project / "art/formats/out.webp").exists()

        unsupported = dispatch_raw(project, "process_image", {
            "input_path": "art/formats/probe.gif", "output_path": "art/x.png",
            "operations": [{"type": "trim"}]}, expected_returncode=1)
        assert "unsupported extension" in unsupported.stderr, unsupported.stderr


def test_errors_write_nothing() -> None:
    with fixture_project() as project:
        draw(project, {"output_path": "art/src.png", "width": 8, "height": 8,
                       "shapes": [{"type": "rect", "color": "#ff0000"}]})
        before = sorted(path.name for path in (project / "art").glob("*"))

        no_operations = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png"}, expected_returncode=1)
        assert "requires operations" in no_operations.stderr, no_operations.stderr

        unknown = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "trimm"}]}, expected_returncode=1)
        assert 'unknown type "trimm"' in unknown.stderr and "did you mean trim" in unknown.stderr, unknown.stderr

        missing = dispatch_raw(project, "process_image", {
            "input_path": "art/nope.png", "output_path": "art/x.png",
            "operations": [{"type": "trim"}]}, expected_returncode=1)
        assert "does not exist" in missing.stderr, missing.stderr

        no_output = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "operations": [{"type": "trim"}]}, expected_returncode=1)
        assert "requires output_path" in no_output.stderr, no_output.stderr

        # A failure in the middle of a pipeline must not leave the earlier steps on disk.
        mid_failure = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "resize", "scale": 2}, {"type": "crop", "x": 99, "y": 99, "width": 4, "height": 4}]},
            expected_returncode=1)
        assert "does not overlap" in mid_failure.stderr, mid_failure.stderr

        many = dispatch_raw(project, "process_image", {
            "input_paths": ["art/src.png", "art/src.png"], "output_path": "art/x.png",
            "operations": [{"type": "trim"}]}, expected_returncode=1)
        assert "pack_frames" in many.stderr, many.stderr

        no_cells = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_dir": "art/out",
            "operations": [{"type": "split_sheet"}]}, expected_returncode=1)
        assert "cell_width and cell_height" in no_cells.stderr, no_cells.stderr

        upscale = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "pixelate", "target_width": 64}]}, expected_returncode=1)
        assert "would upscale" in upscale.stderr, upscale.stderr

        shrinking_pad = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "pad", "width": 4, "height": 4}]}, expected_returncode=1)
        assert "padding only grows" in shrinking_pad.stderr, shrinking_pad.stderr

        bad_filter = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "resize", "scale": 2, "filter": "smooth"}]}, expected_returncode=1)
        assert "filter must be one of" in bad_filter.stderr, bad_filter.stderr

        mismatched = dispatch_raw(project, "process_image", {
            "input_paths": ["art/src.png", "art/formats/probe.png"], "output_path": "art/x.png",
            "operations": [{"type": "pack_frames"}]}, expected_returncode=1)
        assert "does not exist" in mismatched.stderr, mismatched.stderr

        diffing = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "trim"}], "compare_to": "art/src.png"}, expected_returncode=1)
        # The dispatcher's misplaced-key check answers first ("compare_to ... belongs to:
        # inspect_image"); the op keeps its own pointer for callers that skip that check.
        assert "compare_to" in diffing.stderr and "inspect_image" in diffing.stderr, diffing.stderr

        output_key = dispatch_raw(project, "process_image", {
            "input_path": "art/src.png", "output_path": "art/x.png",
            "operations": [{"type": "trim"}], "steps": []}, expected_returncode=1)
        assert "Unknown parameter for process_image: steps" in output_key.stderr, output_key.stderr

        after = sorted(path.name for path in (project / "art").glob("*"))
        assert after == before, f"a failing process_image wrote something: {set(after) - set(before)}"

        # Frames of different sizes cannot be packed, and the message says how to fix it.
        draw(project, {"output_path": "art/pair/a.png", "width": 4, "height": 4,
                       "shapes": [{"type": "rect", "color": "#ff0000"}]})
        draw(project, {"output_path": "art/pair/b.png", "width": 5, "height": 4,
                       "shapes": [{"type": "rect", "color": "#00ff00"}]})
        ragged = dispatch_raw(project, "process_image", {
            "input_paths": ["art/pair"], "output_path": "art/pair_sheet.png",
            "operations": [{"type": "pack_frames"}]}, expected_returncode=1)
        assert "A sheet needs one cell size" in ragged.stderr, ragged.stderr
        assert not (project / "art/pair_sheet.png").exists()


# --- helpers ---------------------------------------------------------------

class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-process-image-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def draw(project: Path, params: dict) -> dict:
    """draw_image is the cheapest way to make an exact input for these tests."""
    return dispatch(project, "draw_image", params)


def pixel_rows(project: Path, path: str, legend: dict | None = None) -> list:
    """One character per pixel, straight out of the PNG, using stdlib only.

    `legend` maps "#rrggbb" to the character to use, so assertions read like the
    art. Colours it does not name get letters in first-seen order."""
    import zlib
    raw = (project / path.replace("res://", "")).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", path
    offset = 8
    width = height = 0
    idat = b""
    while offset < len(raw):
        length = int.from_bytes(raw[offset:offset + 4], "big")
        tag = raw[offset + 4:offset + 8]
        data = raw[offset + 8:offset + 8 + length]
        if tag == b"IHDR":
            width, height, depth, color_type = struct.unpack(">IIBB", data[:10])
            assert depth == 8 and color_type == 6, (depth, color_type)
        elif tag == b"IDAT":
            idat += data
        offset += 12 + length
    pixels = zlib.decompress(idat)
    stride = width * 4
    rows = []
    previous = bytearray(stride)
    index = 0
    for _ in range(height):
        filter_type = pixels[index]
        line = bytearray(pixels[index + 1:index + 1 + stride])
        index += 1 + stride
        for position in range(stride):
            left = line[position - 4] if position >= 4 else 0
            up = previous[position]
            if filter_type == 1:
                line[position] = (line[position] + left) & 0xFF
            elif filter_type == 2:
                line[position] = (line[position] + up) & 0xFF
            elif filter_type == 3:
                line[position] = (line[position] + ((left + up) >> 1)) & 0xFF
            elif filter_type == 4:
                upper_left = previous[position - 4] if position >= 4 else 0
                estimate = left + up - upper_left
                distances = [(abs(estimate - left), left), (abs(estimate - up), up),
                             (abs(estimate - upper_left), upper_left)]
                line[position] = (line[position] + min(distances)[1]) & 0xFF
        previous = line
        rows.append(bytes(line))
    named = {}
    for hex_value, character in (legend or {}).items():
        red, green, blue = (int(hex_value[index:index + 2], 16) for index in (1, 3, 5))
        named[(red, green, blue, 255)] = character
    letters = "abcdefghijklmnopqrstuvwxyz"
    out = []
    for line in rows:
        text = ""
        for x in range(width):
            pixel = tuple(line[x * 4:x * 4 + 4])
            if pixel[3] == 0:
                text += "."
                continue
            if pixel not in named:
                named[pixel] = letters[len([key for key in named if named[key] in letters])]
            text += named[pixel]
        out.append(text)
    return out


def hard_alpha(project: Path, path: str) -> bool:
    return all(character in ".abcdefghijklmnopqrstuvwxyz" for row in pixel_rows(project, path) for character in row)


def bmp_bytes(width: int = 8, height: int = 8) -> bytes:
    padding = (-(width * 3)) % 4
    pixels = b""
    for y in range(height - 1, -1, -1):
        for x in range(width):
            pixels += bytes((255, 102, 0) if 2 <= x < 6 and 2 <= y < 6 else (25, 51, 229))
        pixels += b"\x00" * padding
    header = b"BM" + struct.pack("<IHHI", 14 + 40 + len(pixels), 0, 0, 14 + 40)
    info = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
    return header + info + pixels


def tga_bytes(width: int = 8, height: int = 8) -> bytes:
    header = bytes([0, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0]) + struct.pack("<HHBB", width, height, 24, 32)
    body = b""
    for y in range(height):
        for x in range(width):
            body += bytes((255, 102, 0) if 2 <= x < 6 and 2 <= y < 6 else (25, 51, 229))
    return header + body


def hdr_bytes(width: int = 8, height: int = 8) -> bytes:
    header = b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y %d +X %d\n" % (height, width)
    return header + bytes((128, 64, 192, 128)) * (width * height)


def last_json(result: subprocess.CompletedProcess[str]) -> dict:
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise AssertionError(f"No JSON payload.\n{result.stdout}\n{result.stderr}")


def dispatch(project: Path, operation: str, params: dict, expected_returncode: int = 0) -> dict:
    return last_json(dispatch_raw(project, operation, params, expected_returncode))


def dispatch_raw(project: Path, operation: str, params: dict,
                 expected_returncode: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
         operation, json.dumps(params, separators=(",", ":"))],
        capture_output=True, text=True, check=False, timeout=180, stdin=subprocess.DEVNULL,
    )
    if result.returncode != expected_returncode:
        raise AssertionError(
            f"{operation} returned {result.returncode}, expected {expected_returncode}.\n{result.stdout}\n{result.stderr}")
    return result


if __name__ == "__main__":
    main()
