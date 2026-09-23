#!/usr/bin/env python3
"""Integration tests for the draw_image operation: ASCII rows and drawing
primitives -> a real PNG, read back as the same characters.

The point of the feature is a round trip a model without vision (and without an
image generator) can verify: what goes in as `rows` comes back out of the written
file as `frame_reports[*].rows`. Every assertion here is on that round trip, on
the numbers in the payload, or on an error path that must write nothing at all.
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

# Half a 16x16 hero: mirror_x turns the 8 authored columns into 16.
HERO_HALF = [
    "........",
    "....hhhh",
    "..hhhhhh",
    ".hhhhhhh",
    ".hssssss",
    ".hsossss",
    "..ssssss",
    "...sssss",
    "..bbbbbb",
    ".bbbbbbb",
    ".bsbbbbb",
    "..bbbbbb",
    "...bbbbb",
    "...bb...",
    "..ooo...",
    "........",
]
HERO_PALETTE = {"o": "#000000", "s": "#ffccaa", "h": "#ab5236", "b": "#29adff"}


def main() -> None:
    if shutil.which("godot") is None:
        print("SKIP: godot is not on PATH; skipping draw_image tests.")
        return
    test_rows_round_trip()
    test_palette_name_and_explicit_override()
    test_mirror_modes()
    test_outline_shadow_scale()
    test_frames_make_a_sheet()
    test_shapes()
    test_tile_check()
    test_determinism_and_directory_creation()
    test_read_back_limits()
    test_errors_leave_nothing_behind()
    test_sheet_feeds_build_sprite_frames()
    print("All draw_image tests passed.")


def test_rows_round_trip() -> None:
    """One character is one pixel, and the PNG on disk reads back as the same
    characters - the whole contract of the operation."""
    with fixture_project() as project:
        result = dispatch(project, "draw_image", {
            "output_path": "art/blob.png",
            "palette": {"#": "#000000", "o": "#ff004d", "x": "#ffccaa"},
            "rows": ["..##..", ".#oo#.", ".#xx#.", "..##.."],
        })
        assert result["ok"] is True and result["written"] is True, result
        assert result["output_path"] == "res://art/blob.png", result
        assert result["needs_import"] is True, result
        assert (result["width"], result["height"]) == (6, 4), result
        assert result["frames"] == 1, result
        assert result["frame_size"] == {"width": 6, "height": 4}, result
        # Transparent pixels are not a colour: three inks, not four.
        assert result["unique_colors"] == 3, result
        assert [swatch["hex"] for swatch in result["colors"]] == ["#000000", "#ff004d", "#ffccaa"], result
        assert result["colors"][0]["pixels"] == 8, result

        report = result["frame_reports"][0]
        assert report["rows"] == ["..##..", ".#oo#.", ".#xx#.", "..##.."], report
        assert report["legend"] == {"#": "#000000", "o": "#ff004d", "x": "#ffccaa", ".": None}, report
        assert report["region"] == {"x": 0, "y": 0, "width": 6, "height": 4}, report
        assert (project / "art/blob.png").exists()

        # The file really is that image: inspect_image agrees, independently.
        described = dispatch(project, "inspect_image", {
            "image_path": "art/blob.png", "expect": {"width": 6, "height": 4, "max_unique_colors": 3, "has_alpha": True}})
        assert described["expect_passed"] is True, described
        assert described["content_bbox"] == {"x": 1, "y": 0, "w": 4, "h": 4}, described

        # A \n-separated string is the same input as a list of rows.
        as_text = dispatch(project, "draw_image", {
            "output_path": "art/blob2.png",
            "palette": {"#": "#000000", "o": "#ff004d", "x": "#ffccaa"},
            "rows": "..##..\n.#oo#.\n.#xx#.\n..##..",
        })
        assert as_text["frame_reports"][0]["rows"] == result["frame_reports"][0]["rows"], as_text
        assert (project / "art/blob.png").read_bytes() == (project / "art/blob2.png").read_bytes()


def test_palette_name_and_explicit_override() -> None:
    """A named palette fills 0-9a-v; an explicit palette wins, both for drawing
    and for the characters the read-back uses."""
    with fixture_project() as project:
        result = dispatch(project, "draw_image", {
            "output_path": "art/pico.png",
            "palette_name": "pico8",
            "rows": ["08", "9f"],
        })
        assert result["frame_reports"][0]["legend"]["0"] == "#000000", result
        assert result["frame_reports"][0]["legend"]["8"] == "#ff004d", result
        assert result["frame_reports"][0]["legend"]["9"] == "#ffa300", result
        assert result["frame_reports"][0]["legend"]["f"] == "#ffccaa", result
        assert result["frame_reports"][0]["rows"] == ["08", "9f"], result

        mixed = dispatch(project, "draw_image", {
            "output_path": "art/mixed.png",
            "palette_name": "pico8",
            "palette": {"x": "#ffccaa", "#": "#123456"},
            "rows": ["x#", "0x"],
        })
        legend = mixed["frame_reports"][0]["legend"]
        # 'f' is pico8's #ffccaa as well, but the caller named it 'x'.
        assert legend["x"] == "#ffccaa" and "f" not in legend, legend
        assert mixed["frame_reports"][0]["rows"] == ["x#", "0x"], mixed


def test_mirror_modes() -> None:
    with fixture_project() as project:
        rows = ["ab", "cd"]
        palette = {"a": "#ff0000", "b": "#00ff00", "c": "#0000ff", "d": "#ffffff"}

        append = dispatch(project, "draw_image", {
            "output_path": "art/m1.png", "palette": palette, "rows": rows, "mirror_x": True})
        assert (append["width"], append["height"]) == (4, 2), append
        assert append["frame_reports"][0]["rows"] == ["abba", "cddc"], append

        odd = dispatch(project, "draw_image", {
            "output_path": "art/m2.png", "palette": palette, "rows": rows, "mirror_x": "append_odd"})
        assert (odd["width"], odd["height"]) == (3, 2), odd
        assert odd["frame_reports"][0]["rows"] == ["aba", "cdc"], odd

        fold = dispatch(project, "draw_image", {
            "output_path": "art/m3.png", "palette": palette, "rows": ["abcd", "0123"],
            "palette_name": "pico8", "mirror_x": "fold"})
        assert (fold["width"], fold["height"]) == (4, 2), fold
        assert fold["frame_reports"][0]["rows"] == ["abba", "0110"], fold

        # Odd widths keep their centre column when folding.
        odd_fold = dispatch(project, "draw_image", {
            "output_path": "art/m3b.png", "palette_name": "pico8", "rows": ["01234"], "mirror_x": "fold"})
        assert odd_fold["frame_reports"][0]["rows"] == ["01210"], odd_fold

        vertical = dispatch(project, "draw_image", {
            "output_path": "art/m4.png", "palette": palette, "rows": rows, "mirror_y": True})
        assert (vertical["width"], vertical["height"]) == (2, 4), vertical
        assert vertical["frame_reports"][0]["rows"] == ["ab", "cd", "cd", "ab"], vertical

        bad = dispatch_raw(project, "draw_image", {
            "output_path": "art/m5.png", "palette": palette, "rows": rows, "mirror_x": "sideways"},
            expected_returncode=1)
        assert "append_odd" in bad.stderr and "fold" in bad.stderr, bad.stderr
        assert not (project / "art/m5.png").exists()


def test_outline_shadow_scale() -> None:
    with fixture_project() as project:
        outlined = dispatch(project, "draw_image", {
            "output_path": "art/o1.png",
            "palette": {"#": "#ffffff"},
            "rows": ["....", ".##.", ".##.", "...."],
            "outline": "#000000",
        })
        assert outlined["frame_reports"][0]["rows"] == ["AAAA", "A##A", "A##A", "AAAA"], outlined
        assert outlined["frame_reports"][0]["legend"]["A"] == "#000000", outlined

        # Without corners the diagonal neighbours stay transparent.
        straight = dispatch(project, "draw_image", {
            "output_path": "art/o2.png",
            "palette": {"#": "#ffffff"},
            "rows": ["....", ".##.", ".##.", "...."],
            "outline": "#000000", "outline_corners": False,
        })
        assert straight["frame_reports"][0]["rows"] == [".AA.", "A##A", "A##A", ".AA."], straight

        shadowed = dispatch(project, "draw_image", {
            "output_path": "art/o3.png",
            "palette": {"#": "#ffffff"},
            "rows": ["##..", "##..", "....", "...."],
            "shadow": {"color": "#000000", "x": 1, "y": 1},
        })
        # The silhouette is offset by (1, 1) and drawn underneath, so only the
        # part the sprite does not already cover is visible.
        assert shadowed["frame_reports"][0]["rows"] == ["##..", "##A.", ".AA.", "...."], shadowed

        # Art with no transparent margin loses that side of its outline, and the
        # payload says so instead of quietly returning a three-sided outline.
        assert "outline_clipped" not in outlined, outlined
        clipped = dispatch(project, "draw_image", {
            "output_path": "art/o3b.png", "palette": {"#": "#ffffff"}, "rows": ["##", "##"],
            "outline": "#000000"})
        assert clipped["outline_clipped"] is True, clipped
        assert "clipped" in clipped["outline_note"], clipped

        zoomed = dispatch(project, "draw_image", {
            "output_path": "art/o4.png", "palette": {"#": "#ffffff"}, "rows": ["#.", ".#"], "scale": 3})
        assert (zoomed["width"], zoomed["height"]) == (6, 6), zoomed
        assert zoomed["frame_reports"][0]["rows"] == [
            "###...", "###...", "###...", "...###", "...###", "...###"], zoomed


def test_frames_make_a_sheet() -> None:
    """Several frames become one sheet plus the grid build_sprite_frames wants."""
    with fixture_project() as project:
        sheet = dispatch(project, "draw_image", {
            "output_path": "art/walk.png",
            "palette": {"#": "#ffffff", "o": "#ff0000"},
            "frames": [
                {"name": "a", "rows": ["##", "o."]},
                {"name": "b", "rows": ["##", ".o"]},
                {"name": "c", "rows": ["##", "oo"]},
            ],
        })
        assert (sheet["width"], sheet["height"]) == (6, 2), sheet
        assert sheet["frames"] == 3 and sheet["frame_names"] == ["a", "b", "c"], sheet
        assert sheet["grid"] == {"cell_width": 2, "cell_height": 2, "separation_x": 0,
                                 "separation_y": 0, "margin_x": 0, "margin_y": 0}, sheet
        assert sheet["grid_columns"] == 3 and sheet["grid_rows"] == 1, sheet
        assert [report["region"]["x"] for report in sheet["frame_reports"]] == [0, 2, 4], sheet
        assert sheet["frame_reports"][1]["rows"] == ["##", ".o"], sheet

        grid = dispatch(project, "draw_image", {
            "output_path": "art/grid.png",
            "palette": {"#": "#ffffff"},
            "frames": [{"rows": ["#"]}, {"rows": ["#"]}, {"rows": ["#"]}, {"rows": ["#"]}],
            "layout": "grid", "columns": 2, "separation": 1,
        })
        assert (grid["width"], grid["height"]) == (3, 3), grid
        assert grid["grid"]["separation_x"] == 1, grid
        assert [report["region"] for report in grid["frame_reports"]][3] == {
            "x": 2, "y": 2, "width": 1, "height": 1}, grid

        vertical = dispatch(project, "draw_image", {
            "output_path": "art/vertical.png",
            "palette": {"#": "#ffffff"},
            "frames": [{"rows": ["##"]}, {"rows": ["#."]}],
            "layout": "vertical",
        })
        assert (vertical["width"], vertical["height"]) == (2, 2), vertical


def test_shapes() -> None:
    with fixture_project() as project:
        result = dispatch(project, "draw_image", {
            "output_path": "art/shapes.png",
            "width": 8, "height": 8, "background": "#000000",
            "shapes": [
                {"type": "rect", "x": 0, "y": 0, "width": 8, "height": 2, "color": "#ff0000"},
                {"type": "rect_outline", "x": 0, "y": 2, "width": 8, "height": 6, "color": "#00ff00"},
                {"type": "line", "from": [0, 7], "to": [7, 7], "color": "#0000ff"},
                {"type": "pixel", "x": 4, "y": 4, "color": "#ffffff"},
                {"type": "pixels", "points": [[1, 4], [2, 4]], "color": "#ffff00"},
            ],
        })
        rows = result["frame_reports"][0]["rows"]
        legend = result["frame_reports"][0]["legend"]
        red = [key for key, value in legend.items() if value == "#ff0000"][0]
        blue = [key for key, value in legend.items() if value == "#0000ff"][0]
        assert rows[0] == red * 8 and rows[1] == red * 8, rows
        assert rows[7] == blue * 8, rows
        assert result["unique_colors"] == 6, result

        circle = dispatch(project, "draw_image", {
            "output_path": "art/circle.png", "width": 7, "height": 7,
            "shapes": [{"type": "circle", "x": 3, "y": 3, "radius": 3, "color": "#ffffff"}],
        })
        assert circle["frame_reports"][0]["rows"] == [
            "..AAA..", ".AAAAA.", "AAAAAAA", "AAAAAAA", "AAAAAAA", ".AAAAA.", "..AAA.."], circle

        ring = dispatch(project, "draw_image", {
            "output_path": "art/ring.png", "width": 7, "height": 7,
            "shapes": [{"type": "circle", "x": 3, "y": 3, "radius": 3, "color": "#ffffff", "filled": False}],
        })
        assert ring["frame_reports"][0]["rows"][3] == "A.....A", ring

        gradient = dispatch(project, "draw_image", {
            "output_path": "art/gradient.png", "width": 8, "height": 1,
            "shapes": [{"type": "gradient_rect", "colors": ["#000000", "#ffffff"],
                        "direction": "horizontal", "steps": 4}],
        })
        assert gradient["unique_colors"] == 4, gradient

        # Noise is seeded: the same seed writes the same bytes, a different one does not.
        first = dispatch(project, "draw_image", {
            "output_path": "art/n1.png", "width": 16, "height": 16,
            "shapes": [{"type": "noise", "colors": ["#ff0000", "#00ff00"], "seed": 5, "density": 0.5}]})
        dispatch(project, "draw_image", {
            "output_path": "art/n2.png", "width": 16, "height": 16,
            "shapes": [{"type": "noise", "colors": ["#ff0000", "#00ff00"], "seed": 5, "density": 0.5}]})
        dispatch(project, "draw_image", {
            "output_path": "art/n3.png", "width": 16, "height": 16,
            "shapes": [{"type": "noise", "colors": ["#ff0000", "#00ff00"], "seed": 6, "density": 0.5}]})
        assert (project / "art/n1.png").read_bytes() == (project / "art/n2.png").read_bytes()
        assert (project / "art/n1.png").read_bytes() != (project / "art/n3.png").read_bytes()
        assert 0.3 < first["summary"]["opaque_ratio"] < 0.7, first["summary"]

        text = dispatch(project, "draw_image", {
            "output_path": "art/text.png", "width": 8, "height": 6,
            "shapes": [{"type": "text", "x": 0, "y": 0, "text": "hi", "color": "#ffffff"}]})
        # "hi" is upper-cased into the built-in 3x5 font: H, a 1px gap, then I.
        assert text["frame_reports"][0]["rows"] == [
            "A.A.AAA.", "A.A..A..", "AAA..A..", "A.A..A..", "A.A.AAA.", "........"], text

        unsupported = dispatch_raw(project, "draw_image", {
            "output_path": "art/text2.png", "width": 8, "height": 6,
            "shapes": [{"type": "text", "text": "ok~", "color": "#ffffff"}]}, expected_returncode=1)
        assert "3x5 font" in unsupported.stderr, unsupported.stderr


def test_tile_check() -> None:
    """tile_check answers "would this tile show a seam" as numbers."""
    with fixture_project() as project:
        checker = dispatch(project, "draw_image", {
            "output_path": "art/tile_ok.png", "width": 16, "height": 16, "tile_check": True,
            "shapes": [{"type": "checker", "colors": ["#8b9bb4", "#5a6988"], "cell": 4}]})
        report = checker["frame_reports"][0]["tile_check"]
        assert report["seamless"] is True, report

        gradient = dispatch(project, "draw_image", {
            "output_path": "art/tile_bad.png", "width": 16, "height": 16, "tile_check": True,
            "shapes": [{"type": "gradient_rect", "colors": ["#000000", "#ffffff"], "direction": "horizontal"}]})
        bad = gradient["frame_reports"][0]["tile_check"]
        assert bad["seamless"] is False, bad
        assert bad["wrap_delta_x"] > bad["interior_max_x"], bad
        # The vertical axis of a horizontal ramp is perfectly continuous.
        assert bad["top_bottom_match"] == 1.0 and bad["wrap_delta_y"] == 0.0, bad


def test_determinism_and_directory_creation() -> None:
    with fixture_project() as project:
        params = {
            "output_path": "art/deep/nested/hero.png",
            "palette": HERO_PALETTE, "rows": HERO_HALF, "mirror_x": True, "outline": "#000000",
        }
        first = dispatch(project, "draw_image", params)
        assert (first["width"], first["height"]) == (16, 16), first
        assert (project / "art/deep/nested/hero.png").exists()
        payload = (project / "art/deep/nested/hero.png").read_bytes()
        dispatch(project, "draw_image", params)
        assert (project / "art/deep/nested/hero.png").read_bytes() == payload, "draw_image is not deterministic"

        # The mirrored hero is symmetric by construction.
        for row in first["frame_reports"][0]["rows"]:
            assert row == row[::-1], row


def test_read_back_limits() -> None:
    with fixture_project() as project:
        big = dispatch(project, "draw_image", {
            "output_path": "art/big.png", "width": 128, "height": 128,
            "shapes": [{"type": "rect", "color": "#ffffff"}]})
        assert big["read_back"] is False, big
        assert "read_back" in big["read_back_note"], big
        assert "rows" not in big["frame_reports"][0], big

        forced = dispatch(project, "draw_image", {
            "output_path": "art/big2.png", "width": 128, "height": 128, "read_back": True,
            "shapes": [{"type": "rect", "color": "#ffffff"}]})
        assert len(forced["frame_reports"][0]["rows"]) == 128, forced

        huge = dispatch(project, "draw_image", {
            "output_path": "art/huge.png", "width": 300, "height": 300, "read_back": True,
            "shapes": [{"type": "rect", "color": "#ffffff"}]})
        assert huge["read_back"] is False, huge
        assert "hard cap" in huge["read_back_note"], huge

        off = dispatch(project, "draw_image", {
            "output_path": "art/small.png", "width": 4, "height": 4, "read_back": False,
            "shapes": [{"type": "rect", "color": "#ffffff"}]})
        assert "rows" not in off["frame_reports"][0], off
        # Turning it off must not be reported as "too big".
        assert "read_back is false" in off["read_back_note"], off

        quiet = dispatch(project, "draw_image", {
            "output_path": "art/quiet.png", "width": 4, "height": 4, "describe": False,
            "shapes": [{"type": "rect", "color": "#ffffff"}]})
        assert "summary" not in quiet and "ascii" not in quiet, quiet


def test_errors_leave_nothing_behind() -> None:
    with fixture_project() as project:
        before = sorted(path.name for path in (project / "art").glob("*")) if (project / "art").exists() else []

        no_output = dispatch_raw(project, "draw_image", {"rows": ["##"]}, expected_returncode=1)
        assert "requires output_path" in no_output.stderr, no_output.stderr

        wrong_type = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.gif", "palette": {"#": "#000000"}, "rows": ["##"]}, expected_returncode=1)
        assert "must end in .png" in wrong_type.stderr, wrong_type.stderr

        ragged = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"}, "rows": ["###", "##"]},
            expected_returncode=1)
        assert "ragged" in ragged.stderr and "row 1 is 2" in ragged.stderr, ragged.stderr

        unknown_char = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"}, "rows": ["#Q#", "###"]},
            expected_returncode=1)
        assert "'Q' at row 0, column 1" in unknown_char.stderr, unknown_char.stderr
        assert "Palette characters: '#'" in unknown_char.stderr, unknown_char.stderr

        no_palette = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "rows": ["##"]}, expected_returncode=1)
        assert "palette is empty" in no_palette.stderr, no_palette.stderr

        mixed_sizes = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"},
            "frames": [{"rows": ["##"]}, {"rows": ["###"]}]}, expected_returncode=1)
        assert "frames must all be the same size" in mixed_sizes.stderr, mixed_sizes.stderr
        assert "frame 1" in mixed_sizes.stderr, mixed_sizes.stderr

        bad_shape = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "width": 8, "height": 8,
            "shapes": [{"type": "rectangle", "color": "#ffffff"}]}, expected_returncode=1)
        assert 'unknown type "rectangle"' in bad_shape.stderr and "did you mean rect" in bad_shape.stderr, bad_shape.stderr

        off_canvas = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "width": 8, "height": 8,
            "shapes": [{"type": "rect", "x": 20, "y": 0, "width": 4, "height": 4, "color": "#ffffff"}]},
            expected_returncode=1)
        assert "entirely outside the 8x8 canvas" in off_canvas.stderr, off_canvas.stderr

        bad_palette = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette_name": "pico-8", "rows": ["01"]}, expected_returncode=1)
        assert 'unknown palette "pico-8"' in bad_palette.stderr and "pico8 (16)" in bad_palette.stderr, bad_palette.stderr

        reserved = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {".": "#000000"}, "rows": [".."]}, expected_returncode=1)
        assert "always mean a transparent pixel" in reserved.stderr, reserved.stderr

        two_chars = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"ab": "#000000"}, "rows": ["ab"]}, expected_returncode=1)
        assert "exactly one character" in two_chars.stderr, two_chars.stderr

        both = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"}, "rows": ["##"], "width": 4, "height": 4},
            expected_returncode=1)
        assert "rows already fix the canvas size" in both.stderr, both.stderr

        nothing = dispatch_raw(project, "draw_image", {"output_path": "art/x.png"}, expected_returncode=1)
        assert "nothing to draw" in nothing.stderr, nothing.stderr

        diffing = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"}, "rows": ["##"],
            "compare_to": "art/blob.png"}, expected_returncode=1)
        # The dispatcher's misplaced-key check answers first ("compare_to ... belongs to:
        # inspect_image"); the op keeps its own pointer for callers that skip that check.
        assert "compare_to" in diffing.stderr and "inspect_image" in diffing.stderr, diffing.stderr

        # An output key is not a parameter: the dispatcher's own check must reject it.
        output_key = dispatch_raw(project, "draw_image", {
            "output_path": "art/x.png", "palette": {"#": "#000000"}, "rows": ["##"], "frame_reports": []},
            expected_returncode=1)
        assert "Unknown parameter for draw_image: frame_reports" in output_key.stderr, output_key.stderr

        after = sorted(path.name for path in (project / "art").glob("*")) if (project / "art").exists() else []
        assert after == before, f"a failing draw_image wrote something: {set(after) - set(before)}"

        # overwrite: false refuses to replace a file that is already there.
        dispatch(project, "draw_image", {
            "output_path": "art/keep.png", "palette": {"#": "#000000"}, "rows": ["##"]})
        original = (project / "art/keep.png").read_bytes()
        refused = dispatch_raw(project, "draw_image", {
            "output_path": "art/keep.png", "palette": {"#": "#ffffff"}, "rows": ["##"], "overwrite": False},
            expected_returncode=1)
        assert "overwrite is false" in refused.stderr, refused.stderr
        assert (project / "art/keep.png").read_bytes() == original, "overwrite:false still rewrote the file"


def test_sheet_feeds_build_sprite_frames() -> None:
    """The `grid` in the payload is exactly what build_sprite_frames takes."""
    with fixture_project() as project:
        sheet = dispatch(project, "draw_image", {
            "output_path": "art/walk.png",
            "palette": {"#": "#ffffff", "o": "#ff0000"},
            "frames": [{"rows": ["##", "o."]}, {"rows": ["##", ".o"]},
                       {"rows": ["##", "oo"]}, {"rows": ["##", ".."]}],
        })
        dispatch_raw(project, "create_scene", {
            "scene_path": "scenes/mob.tscn", "root_node_type": "Node2D", "root_node_name": "Mob"})
        dispatch_raw(project, "add_node", {
            "scene_path": "scenes/mob.tscn", "node_type": "AnimatedSprite2D", "node_name": "Sprite"})
        built = dispatch_raw(project, "build_sprite_frames", {
            "scene_path": "scenes/mob.tscn",
            "node_path": "root/Sprite",
            "spritesheet": sheet["output_path"],
            "grid": sheet["grid"],
            "animations": [{"name": "walk", "fps": 8, "loop": True,
                            "frames": [{"row": 0, "cols": [0, 1, 2, 3]}]}],
            "resource_save_path": "art/walk_frames.tres",
        })
        assert built.returncode == 0, built.stderr
        text = (project / "art/walk_frames.tres").read_text()
        assert text.count("AtlasTexture") >= 4, text[:400]
        assert "art/walk.png" in text, text[:400]


# --- helpers ---------------------------------------------------------------

class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-draw-image-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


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
