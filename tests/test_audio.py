#!/usr/bin/env python3
"""Tests for the audio work package: scripts/assets/make_sfx.py (sfxr-style SFX),
scripts/assets/make_music.py (looping chiptune tracker) and the `inspect_audio`
dispatcher op backed by core/audio_describe.gd.

The generators are pure stdlib Python, so their tests run without Godot. The
`inspect_audio` tests need the engine and print SKIP when `godot` is missing, in
the house style of tests/test_inspect_image.py.

Every measurement is checked against a signal whose answer is known by
construction (a 440 Hz sine, digital silence, a full-scale square, a file with
exactly 100 ms of leading silence), and the OGG/MP3 paths run against real
encoded files carried here as base64 so no encoder has to be installed."""
from __future__ import annotations

import base64
import json
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
DISPATCHER = REPO_ROOT / "skill/godot/scripts/core/dispatcher.gd"
MAKE_SFX = REPO_ROOT / "skill/godot/scripts/assets/make_sfx.py"
MAKE_MUSIC = REPO_ROOT / "skill/godot/scripts/assets/make_music.py"

PRESETS = ["coin", "jump", "laser", "shoot", "explosion", "hit", "hurt", "powerup", "pickup",
           "blip", "select", "confirm", "cancel", "error", "footstep", "door", "land", "dash",
           "splash", "alarm"]
MUSIC_PRESETS = ["menu", "overworld", "battle", "victory"]

# 0.25 s of a 440 Hz sine encoded with libvorbis (stereo, 32 kbit) and LAME
# (mono, 32 kbit). Carried inline so the OGG and MP3 code paths are exercised
# against real container bytes without needing ffmpeg on the test machine.
OGG_SINE_B64 = (
    "T2dnUwACAAAAAAAAAABBgTyUAAAAACDY5ekBHgF2b3JiaXMAAAAAAkSsAAAAAAAAAAAAAAAAAAC7AU9nZ1MAAAAAAAAAAAAAQYE8lAEA"
    "AADCO2sgDj3///////////////+7A3ZvcmJpcw0AAABMYXZmNjIuMTIuMTAyAQAAABwAAABlbmNvZGVyPUxhdmM2Mi4yOC4xMDIgdm9y"
    "YmlzAQV2b3JiaXMcQkNWAgAQAACEdJpZqgEizECGgdCQlQAAAgAAYIQiDDEgNGQlAAAQAAAghpKDaEJrzjfnOGiWg6ZSbE4HJ1JtnuSm"
    "Ym7OOeecc7I5Z4xzzjmnKGcWg2ZCa845JzFoloJmQmvOOedJbB60pkprzjlnnHM6GGeEcc45p0lrHqRmY23OOWdBa5qj5lJszjknUm6e"
    "1OZSbc4555xzzjnnnHPOOad6cToH54Rzzjknam+u5SZ0cc4555NxujcnhHPOOeecc84555xzzjknCA1ZCQAAAQAQhGFjGHcKgvQ5GohR"
    "hJiGTHrQPTpMgsYgp5B6NDoaKaUOQkllnJTSCUJDVgIAgAAAEEJIIYUUUkghhRRSSCGFGGKIIYaccsopqKCSSiqqKKPMMssss8wyyyyz"
    "DjvrrMMOQwwxxNBKK7HUVFuNNdaae8655iCtldZaa62UUkoppZSC0JCVAAAIAACBkEEGGWQUUkghhRhiyimnnIIKKiA0ZCUAAAYAwCFn"
    "oIEGGmiggQYaaKBxxhmIIIIIIqikkkw6Cim12GrMMddegw46955777n4HIRSSimllFJKKaWUUkopJQgNWQkAgAAAAAghhBBSSCGFFFKK"
    "McYccw46CSUEQkNWAgBgAAAMMcQYZJBBSCGFGGKKKccccww6CCGUUlJooYVcaoglllZaiaWlmGqLsdZYc+0x1t5777333nvvvffee86B"
    "0JCVAEAEAACDDCKIIIKMMQYhBISGrAQAQAAAEGKIMcYghBBSiCGnnIJMMumko5ACoSErAQAnAACEEUckcQQSZ6CBCCqpIKPMQiyxtdZa"
    "a6211lprrbXWWmuttdZaa6211lprrbXWWmstEBqyEgCIAABgkEEGGUQQQQQZZIDQkJUAAAgAACOMQAQZpRRjjjnmGHTQQScdhRZaIDRk"
    "JQDgBABAIKGIMswwBBFVVFFGFVUUUkcppZRSSimllFJKKaWUUkoppZRSSimllFJKKaVUSimlBEJDVgIAZAAAkKKUUiktRYIipRikGEtG"
    "FXNQWoqocgxSzalSziDmJJaIMYSUk1Qy5hRCDELqHHVMKQYtlRhCxhik2HJLoXMOCA1ZIQCEZgA4HAeQLAuQLAsAAAAAAAAAJE0DNM8D"
    "LM0DAAAAAAAAAEnTAMvTAM3zAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAACQNA3QPA/QPA8AAAAAAAAANM8DPE8EPFEEAAAAAAAAAMvzAE30AE8UAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACQNA3QPA/QPA8AAAAAAAAALM8DPFEENE8EAAAAAAAAAMvzAE8UAU/0"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    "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"
)
MP3_SINE_B64 = (
    "SUQzBAAAAAAAI1RTU0UAAAAPAAADTGF2ZjYyLjEyLjEwMgAAAAAAAAAAAAAA//tAwAAAAAAAAAAAAAAAAAAAAAAASW5mbwAAAA8AAAAL"
    "AAAFMwA3Nzc3Nzc3NzdLS0tLS0tLS0tfX19fX19fX19zc3Nzc3Nzc3OHh4eHh4eHh4ebm5ubm5ubm5uvr6+vr6+vr6/Dw8PDw8PDw8PX"
    "19fX19fX19fr6+vr6+vr6+v///////////8AAAAATGF2YzYyLjI4AAAAAAAAAAAAAAAAJAQvAAAAAAAABTMIblsfAAAAAAD/+xDEAAAE"
    "hBNxtDCAMKcIsLcaIAIAAEpuOYWwAO7nAgAAIBwfB8HygIAgcxOf4IcHwff/0+c5fwwAABtqBQMBgMAAAAAAAoao/TIoyBI0EiC1FKlC"
    "gPgJjfgQKneoGhL86DQAAAKegP/7EsQCgkT8G0W90AAwkQNotJ7wDjAAAPq+pf1RRBEaWy6ZzD6YaAuYFACX+QDILP9Oo31//81eHMAA"
    "LMKMPLgGCYXmiEPnCReAhIgDXezhNN/zgJght///+5blVQCIAAgDACzFnjRUTP/7EMQGAAWYITBNeyJwqgNotM7wDhvEqM3SbYzXRJDB"
    "kBDARyJpliGpGDjXms9////+3/56WIAADgAGAkACwCbOC75gkFhovBRw4WAIToAGGMPTQfw+Dgf//3W///+zctUgBAoegDUA//sSxAOA"
    "hOQdR67thLCZA2i0nnAOAM5XMylCcYBBmZayWdcYgoCQCrud1hwGnTXTt//1O/WAAAHMBAA2GGdl3DCopOOfU4qKQMKEF2HsMTTf84CY"
    "Ibf//////Wow0QMOHzGz4zqNMKMd//sQxAaCRKQfKg37ImiGg+j1zbCWw0vvADSdHSMJAHkz1AMKcKB4dmwCv6dGFgcAW2I21xFcwcHj"
    "fueP0HgcPpgM4a2qoCD8g58v//2fqgACAhgABAAA1llSaIVYYHC+Z/8mfstmFgz/+xLEDIDE7B1BrHdiMI+D5cGvaE2PLTmCpDNOsmn6"
    "////4uzcFBDMkThPDC3DvNTJ8M1Ew8TC4BKOOvMuhMccMbDAIV/K5GoARgAAf5wVpCIZgGIRllYx1qAAAFaTquMu1es8qAA4Cgv/+xDE"
    "EIDDlB1FDHdiOGiDaOBubA9riRZhAMHBbof8MA4jR8aw1tYBrB5aMILMKYMY3NL+MHIbczjd1TNyGtMGMHAEMixxvCnXICqmazyoQFEA"
    "FG6idYCQYYhubpTCbjhyYYAIBnonp//7EsQegkR0HywNeyJohgNn9Y7gTiCM7hnAj9X0VUCHAAGFAAdppLpKGhUTGYPMd1Il6JEYqqOk"
    "4ZzP///0//9YAAAYFPA2wQt+YeEB2fYHXBABh+W8WEYGgw+h8HG+tSAAAgMBQAAAsP/7EMQlgMRUHUtOaeQwe4NoUJ5wDqlUqqI0GAAq"
    "mVOonRKYFBmwwe2qmzzXjX5P/1IABWW621v/Ddt9FVDulOkFdcjhtMNU6t7AGISz9GZmvuwcGB4nAgBxEvP/YcbJBg5ra9e/i9+a//sS"
    "xC4ARJQdQ6x3YjELDiv2ssAHdt74vXlgAR/vwcAKAAA1Gw1GwwGAoAAAAAIiF0vDpia8AG4GgxaNsCdAGsSRvg2QLkPyvhbyTF4dVo1+"
    "MMO0fCop/+UC6XjExMPy4FBoSUxBTUUz//sQxCQACFyHc7k2gBAAADSDgAAELjEwMFVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV"
    "VVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVU="
)


def main() -> None:
    # Generator tests need no engine.
    test_sfx_presets_render_in_bounds()
    test_sfx_determinism_and_variations()
    test_sfx_custom_params()
    test_sfx_input_errors()
    test_music_presets_render_and_loop()
    test_music_custom_song()
    test_music_input_errors()
    if shutil.which("godot") is None:
        print("SKIP: godot is not on PATH; skipping inspect_audio tests.")
        print("make_sfx.py and make_music.py tests passed.")
        return
    test_inspect_audio_known_signals()
    test_inspect_audio_bit_depths_and_channels()
    test_inspect_audio_compressed_formats()
    test_inspect_audio_expect_gates()
    test_inspect_audio_directory_and_text()
    test_inspect_audio_input_errors()
    test_generated_audio_round_trip()
    test_wav_loop_import_option()
    print("All audio tests passed.")


# --- make_sfx.py ------------------------------------------------------------

def test_sfx_presets_render_in_bounds() -> None:
    """Every preset must render audible, unclipped, DC-free audio inside the
    duration bounds it advertises, and must not start or end on a hard edge."""
    listing = run_json([sys.executable, str(MAKE_SFX), "--list-presets"])
    assert listing["counts"]["presets"] == len(PRESETS), listing["counts"]
    assert sorted(listing["presets"]) == sorted(PRESETS), sorted(listing["presets"])

    with tempfile.TemporaryDirectory(prefix="godot-skill-sfx-") as raw:
        out = Path(raw)
        for preset in PRESETS:
            result = run_json([sys.executable, str(MAKE_SFX), "--preset", preset,
                               "--seed", "3", "--out", str(out)])
            entry = result["files"][0]
            low, high = result["duration_bounds"]
            path = Path(entry["path"])
            assert path.is_file(), entry
            assert low <= entry["duration_s"] <= high, (preset, entry["duration_s"], low, high)
            assert entry["peak_db"] == -1.0, (preset, entry["peak_db"])
            assert entry["clipping_ratio"] == 0.0, (preset, entry["clipping_ratio"])
            assert entry["silent"] is False, preset
            assert abs(entry["dc_offset"]) < 0.01, (preset, entry["dc_offset"])
            assert entry["rms_db"] < -1.0, (preset, entry["rms_db"])
            assert entry["expect"]["min_duration"] == low, entry["expect"]
            assert set("@%#*+=-:. ").issuperset(entry["envelope"]), entry["envelope"]
            assert len(entry["envelope"]) == 48, entry["envelope"]

            frames = read_wav(path)
            assert frames["sample_rate"] == 44100 and frames["channels"] == 1, frames
            # Every file is faded over ~2 ms, so no preset can click on trigger.
            assert abs(frames["samples"][0]) < 0.02, (preset, frames["samples"][0])
            assert abs(frames["samples"][-1]) < 0.02, (preset, frames["samples"][-1])

        # The documented UI/impact size classes hold.
        for quick in ("blip", "select", "footstep"):
            assert run_json([sys.executable, str(MAKE_SFX), "--preset", quick, "--out", str(out)]
                            )["duration_bounds"][1] <= 0.15, quick
        boom = run_json([sys.executable, str(MAKE_SFX), "--preset", "explosion", "--out", str(out)])
        assert boom["duration_bounds"] == [0.5, 1.2], boom["duration_bounds"]


def test_sfx_determinism_and_variations() -> None:
    with tempfile.TemporaryDirectory(prefix="godot-skill-sfx-seed-") as raw:
        out = Path(raw)
        first = render_sfx(out / "a.wav", "coin", seed=5)
        again = render_sfx(out / "b.wav", "coin", seed=5)
        other = render_sfx(out / "c.wav", "coin", seed=6)
        assert first == again, "the same seed must produce byte-identical audio"
        assert first != other, "a different seed must produce different audio"

        # Noise presets are seeded too, not just the pitch jitter.
        assert render_sfx(out / "n1.wav", "explosion", seed=1) != render_sfx(out / "n2.wav", "explosion", seed=2)

        result = run_json([sys.executable, str(MAKE_SFX), "--preset", "hit", "--seed", "9",
                           "--variations", "4", "--out", str(out)])
        assert result["counts"]["files"] == 4, result["counts"]
        names = [Path(entry["path"]).name for entry in result["files"]]
        assert names == ["hit_1.wav", "hit_2.wav", "hit_3.wav", "hit_4.wav"], names
        blobs = [Path(entry["path"]).read_bytes() for entry in result["files"]]
        assert len(set(blobs)) == 4, "variations must differ from each other"
        durations = [entry["duration_s"] for entry in result["files"]]
        low, high = result["duration_bounds"]
        assert all(low <= value <= high for value in durations), durations
        # Audibly different, still the same sound: lengths spread but stay close.
        assert max(durations) / min(durations) > 1.02, durations
        assert max(durations) / min(durations) < 1.6, durations

        repeat = run_json([sys.executable, str(MAKE_SFX), "--preset", "hit", "--seed", "9",
                           "--variations", "4", "--out", str(out)])
        assert [Path(e["path"]).read_bytes() for e in repeat["files"]] == blobs, "variations must be deterministic"


def test_sfx_custom_params() -> None:
    with tempfile.TemporaryDirectory(prefix="godot-skill-sfx-params-") as raw:
        out = Path(raw)
        result = run_json([sys.executable, str(MAKE_SFX), "--name", "swoop", "--out", str(out),
                           "--params", json.dumps({"wave": "saw", "freq_start": 200, "freq_end": 900,
                                                   "attack": 0.01, "decay": 0.05, "sustain": 0.1,
                                                   "release": 0.1})])
        entry = result["files"][0]
        assert Path(entry["path"]).name == "swoop.wav", entry["path"]
        assert entry["pitch_start_hz"] < entry["pitch_end_hz"], entry
        assert entry["pitch_direction"] == "rising", entry
        assert abs(entry["duration_s"] - 0.26) < 0.01, entry["duration_s"]
        # No preset -> no contour gate, because nothing was verified for it.
        assert "pitch_direction" not in entry["expect"], entry["expect"]

        # --duration rescales the envelope instead of truncating it.
        stretched = run_json([sys.executable, str(MAKE_SFX), "--preset", "coin", "--duration", "1.0",
                              "--out", str(out)])["files"][0]
        assert abs(stretched["duration_s"] - 1.0) < 0.01, stretched["duration_s"]

        # --sample-rate and --volume are honoured.
        quiet = run_json([sys.executable, str(MAKE_SFX), "--preset", "blip", "--volume", "0.25",
                          "--sample-rate", "22050", "--out", str(out)])["files"][0]
        assert quiet["sample_rate"] == 22050, quiet
        assert abs(quiet["peak_db"] - (-1.0 - 20 * math.log10(4))) < 0.1, quiet["peak_db"]

        # A preset can be used as a starting point and edited.
        edited = run_json([sys.executable, str(MAKE_SFX), "--preset", "laser", "--out", str(out),
                           "--params", json.dumps({"freq_start": 300, "freq_end": 2000})])["files"][0]
        assert edited["pitch_direction"] == "rising", edited


def test_sfx_input_errors() -> None:
    with tempfile.TemporaryDirectory(prefix="godot-skill-sfx-err-") as raw:
        out = Path(raw)
        cases = [
            (["--preset", "cointoss"], "unknown preset 'cointoss'", "did you mean coin"),
            (["--params", '{"wave":"squeare"}'], "unknown wave", "did you mean square"),
            (["--params", '{"freq_startt":100}'], "unknown sound parameter 'freq_startt'", "freq_start"),
            (["--params", '{"duty":5}'], "duty must be between 0.01 and 0.99", ""),
            (["--params", '{"arpeggio":[{"at":9}]}'], "is a fraction of the sound", ""),
            (["--params", '{"attack":0,"decay":0,"sustain":0,"release":0}'], "give the sound a length", ""),
            (["--params", "not json"], "not valid JSON", ""),
            (["--params", '"a string"'], "must be a JSON object", ""),
            (["--preset", "coin", "--volume", "5"], "--volume must be", ""),
            (["--preset", "coin", "--sample-rate", "10"], "--sample-rate must be", ""),
            (["--preset", "coin", "--duration", "99"], "--duration must be", ""),
            (["--params-file", str(out / "nope.json")], "--params-file does not exist", ""),
        ]
        for extra, needle, second in cases:
            done = run([sys.executable, str(MAKE_SFX), "--out", str(out)] + extra, expected_returncode=1)
            assert needle in done.stderr, (extra, done.stderr)
            if second:
                assert second in done.stderr, (extra, done.stderr)
            assert done.stdout.strip() == "", (extra, done.stdout)

        run([sys.executable, str(MAKE_SFX), "--preset", "coin", "--out", str(out)])
        clash = run([sys.executable, str(MAKE_SFX), "--preset", "coin", "--out", str(out),
                     "--no-overwrite"], expected_returncode=1)
        assert "refusing to overwrite" in clash.stderr, clash.stderr


# --- make_music.py ----------------------------------------------------------

def test_music_presets_render_and_loop() -> None:
    listing = run_json([sys.executable, str(MAKE_MUSIC), "--list-presets"])
    assert sorted(listing["presets"]) == sorted(MUSIC_PRESETS), sorted(listing["presets"])
    assert "C4" in listing["note_syntax"], listing["note_syntax"]

    with tempfile.TemporaryDirectory(prefix="godot-skill-music-") as raw:
        out = Path(raw)
        for preset in MUSIC_PRESETS:
            result = run_json([sys.executable, str(MAKE_MUSIC), "--preset", preset, "--out", str(out)])
            expected = result["bars"] * result["beats_per_bar"] * 60.0 / result["tempo"]
            assert abs(result["duration_s"] - expected) < 0.01, (preset, result["duration_s"], expected)
            assert result["loop_safe"] is True, (preset, result["loop_seam_delta"])
            assert result["loop_seam_delta"] <= 0.001, (preset, result["loop_seam_delta"])
            assert result["clipping_ratio"] == 0.0, preset
            assert result["silent"] is False, preset
            assert abs(result["dc_offset"]) < 0.001, (preset, result["dc_offset"])
            assert result["channels"] == 1 and result["bit_depth"] == 16, result
            assert result["counts"]["notes"] > 0, preset
            assert Path(result["path"]).name == preset + ".wav", result["path"]
            # Every preset's pattern must tile the loop exactly.
            assert result["steps"] % 16 == 0, result["steps"]

        # A preset rendered twice is byte-identical, and the drums are seeded.
        first = Path(run_json([sys.executable, str(MAKE_MUSIC), "--preset", "battle",
                               "--out", str(out / "b1.wav")])["path"]).read_bytes()
        second = Path(run_json([sys.executable, str(MAKE_MUSIC), "--preset", "battle",
                                "--out", str(out / "b2.wav")])["path"]).read_bytes()
        assert first == second, "the same song must render byte-identically"


def test_music_custom_song() -> None:
    song = {
        "name": "probe",
        "tempo": 120,
        "steps_per_beat": 4,
        "beats_per_bar": 4,
        "bars": 2,
        "tracks": [
            {"name": "lead", "wave": "square", "notes": "C4 . E4 - G4 - - . C5 - - - . . . ."},
            {"name": "bass", "wave": "triangle", "volume": 0.9,
             "notes": [{"note": "C3", "len": 8}, {"note": "G2", "len": 8}]},
        ],
        "drums": {"kick": "x.......x.......", "snare": "....x.......x..."},
    }
    with tempfile.TemporaryDirectory(prefix="godot-skill-song-") as raw:
        out = Path(raw)
        result = run_json([sys.executable, str(MAKE_MUSIC), "--song-json", json.dumps(song), "--out", str(out)])
        assert Path(result["path"]).name == "probe.wav", result["path"]
        # 2 bars of 4 beats at 120 BPM = 4 s exactly.
        assert abs(result["duration_s"] - 4.0) < 0.001, result["duration_s"]
        assert result["steps"] == 32, result["steps"]
        assert result["counts"]["drum_hits"] == 8, result["counts"]
        assert result["loop_safe"] is True, result
        # Each 16-step pattern is tiled twice to fill the two bars.
        assert [track["tiled"] for track in result["tracks"]] == [2, 2], result["tracks"]

        # A song file works the same way, and --bars/--tempo override it.
        song_path = out / "song.json"
        song_path.write_text(json.dumps(song), encoding="utf-8")
        override = run_json([sys.executable, str(MAKE_MUSIC), "--song", str(song_path),
                             "--bars", "4", "--tempo", "100", "--stereo", "--out", str(out / "wide.wav")])
        assert override["bars"] == 4 and override["tempo"] == 100.0, override
        assert abs(override["duration_s"] - 9.6) < 0.001, override["duration_s"]
        assert override["channels"] == 2, override
        assert override["loop_safe"] is True, override

        # Chords stack with "+", and a drums-only song is legal.
        chord = run_json([sys.executable, str(MAKE_MUSIC), "--out", str(out / "chord.wav"),
                          "--song-json", json.dumps({"bars": 1, "tracks": [
                              {"name": "pad", "notes": "C4+E4+G4 - - - - - - - - - - - - - - -"}]})])
        assert chord["counts"]["notes"] == 1, chord["counts"]
        drums_only = run_json([sys.executable, str(MAKE_MUSIC), "--out", str(out / "drums.wav"),
                               "--song-json", json.dumps({"bars": 1, "drums": {"kick": "x...x...x...x..."}})])
        assert drums_only["counts"]["drum_hits"] == 4, drums_only["counts"]


def test_music_input_errors() -> None:
    with tempfile.TemporaryDirectory(prefix="godot-skill-song-err-") as raw:
        out = Path(raw)
        bad_note = run([sys.executable, str(MAKE_MUSIC), "--out", str(out), "--song-json",
                        json.dumps({"tracks": [{"name": "lead", "notes": "C4 . H4 ."}]})],
                       expected_returncode=1)
        # Names the track, the step, and the legal syntax.
        assert "track 'lead'" in bad_note.stderr, bad_note.stderr
        assert "step 2" in bad_note.stderr, bad_note.stderr
        assert "unknown note 'H4'" in bad_note.stderr, bad_note.stderr
        assert "<A-G>[#|b]<octave>" in bad_note.stderr, bad_note.stderr
        assert '"." is a rest' in bad_note.stderr, bad_note.stderr
        assert bad_note.stdout.strip() == "", bad_note.stdout

        cases = [
            ({"tempoo": 120, "tracks": []}, ["unknown song key(s) tempoo", "did you mean tempo"]),
            ({"tracks": [{"name": "l", "notes": "C4", "envelop": {}}]}, ["unknown key(s) envelop", "envelope"]),
            ({"tracks": [{"name": "l", "wave": "squere", "notes": "C4"}]}, ["unknown wave", "did you mean square"]),
            ({"tracks": [{"name": "l", "notes": "C99"}]}, ["step 0", "C99"]),
            ({"tracks": [{"name": "l", "notes": ""}]}, ['"notes" is empty']),
            ({"tracks": [{"name": "l", "notes": "C4", "octave": 9}]}, ['"octave" must be an integer']),
            ({"tracks": [], "drums": {"kick": "x..o"}}, ["drums.kick step 3", '"x" for a hit']),
            ({"tracks": [], "drums": {"kik": "x..."}}, ["unknown key(s) kik", "kick"]),
            ({"tracks": []}, ["no tracks and no drum rows"]),
            ({"tempo": 5, "tracks": [{"name": "l", "notes": "C4"}]}, ['"tempo" must be between']),
            ({"bars": 0, "tracks": [{"name": "l", "notes": "C4"}]}, ['"bars" must be an integer from 1']),
        ]
        for song, needles in cases:
            done = run([sys.executable, str(MAKE_MUSIC), "--out", str(out), "--song-json", json.dumps(song)],
                       expected_returncode=1)
            for needle in needles:
                assert needle in done.stderr, (song, needle, done.stderr)

        missing = run([sys.executable, str(MAKE_MUSIC), "--out", str(out)], expected_returncode=1)
        assert "--preset <name>" in missing.stderr, missing.stderr
        both = run([sys.executable, str(MAKE_MUSIC), "--out", str(out), "--preset", "menu",
                    "--song-json", "{}"], expected_returncode=1)
        assert "pass only one of" in both.stderr, both.stderr
        unknown = run([sys.executable, str(MAKE_MUSIC), "--out", str(out), "--preset", "overwold"],
                      expected_returncode=1)
        assert "did you mean overworld" in unknown.stderr, unknown.stderr


# --- inspect_audio ----------------------------------------------------------

def test_inspect_audio_known_signals() -> None:
    """Signals whose answer is arithmetic, not opinion."""
    with fixture_project() as project:
        rate = 44100
        write_wav(project / "audio/silence.wav", [0.0] * (rate // 2), rate)
        write_wav(project / "audio/sine440.wav",
                  [0.9 * math.sin(math.tau * 440 * i / rate) for i in range(rate // 2)], rate)
        write_wav(project / "audio/square_full.wav",
                  [1.0 if (300 * i / rate) % 1.0 < 0.5 else -1.0 for i in range(rate // 2)], rate)
        edges = ([0.0] * (rate // 10)
                 + [0.6 * math.sin(math.tau * 440 * i / rate) for i in range(rate // 5)]
                 + [0.0] * (rate // 5))
        write_wav(project / "audio/edges.wav", edges, rate)

        silence = dispatch(project, "inspect_audio", {"audio_path": "audio/silence.wav"})
        assert silence["silent"] is True, silence
        assert silence["peak_db"] == -144.0, silence
        assert silence["dominant_frequency_hz"] is None, silence
        assert silence["duration_s"] == 0.5, silence
        assert silence["leading_silence_ms"] == 500.0, silence
        assert silence["envelope"] == " " * 48, silence["envelope"]
        assert silence["ok"] is True, silence

        sine = dispatch(project, "inspect_audio", {"audio_path": "audio/sine440.wav"})
        assert abs(sine["dominant_frequency_hz"] - 440.0) < 5.0, sine["dominant_frequency_hz"]
        assert sine["pitch_direction"] == "flat", sine
        assert sine["tonality"] > 0.8, sine["tonality"]
        # A sine's RMS is its peak / sqrt(2), i.e. 3.01 dB down.
        assert abs((sine["peak_db"] - sine["rms_db"]) - 3.01) < 0.1, sine
        assert sine["clipping_ratio"] == 0.0, sine
        assert sine["silent"] is False and sine["channels"] == 1, sine
        assert sine["format"] == "wav" and sine["codec"] == "pcm" and sine["bit_depth"] == 16, sine
        assert sine["pcm_analysis"] is True, sine
        assert sine["import_loop"] is None, sine
        assert sine["loop"] == {"mode": "none", "begin": 0, "end": 0, "source": "none"}, sine["loop"]

        square = dispatch(project, "inspect_audio", {"audio_path": "audio/square_full.wav"})
        assert square["peak_db"] == 0.0, square["peak_db"]
        assert square["clipping_ratio"] > 0.99, square["clipping_ratio"]
        assert abs(square["dominant_frequency_hz"] - 300.0) < 4.0, square["dominant_frequency_hz"]
        # A full-scale square wraps from +1 to -1: the worst possible loop seam.
        assert square["loop_seam_delta"] > 1.5, square["loop_seam_delta"]

        edged = dispatch(project, "inspect_audio", {"audio_path": "audio/edges.wav"})
        assert abs(edged["leading_silence_ms"] - 100.0) < 0.1, edged["leading_silence_ms"]
        assert abs(edged["trailing_silence_ms"] - 200.0) < 0.1, edged["trailing_silence_ms"]
        # Raising the floor swallows more of the tone's own quiet edges.
        loose = dispatch(project, "inspect_audio", {"audio_path": "audio/edges.wav",
                                                    "silence_threshold_db": -6})
        assert loose["leading_silence_ms"] > edged["leading_silence_ms"], (loose, edged)
        assert loose["silence_threshold_db"] == -6.0, loose

        narrow = dispatch(project, "inspect_audio", {"audio_path": "audio/edges.wav",
                                                     "envelope_columns": 10})
        assert len(narrow["envelope"]) == 10, narrow["envelope"]
        assert narrow["envelope"].startswith(" "), narrow["envelope"]
        assert narrow["envelope"].endswith(" "), narrow["envelope"]
        none_wanted = dispatch(project, "inspect_audio", {"audio_path": "audio/edges.wav",
                                                          "envelope": False})
        assert "envelope" not in none_wanted, none_wanted


def test_inspect_audio_bit_depths_and_channels() -> None:
    """8-, 16-, 24- and 32-bit PCM plus 32-bit float and stereo, all read from the
    RIFF directly - AudioStreamWAV.load_from_file refuses 24-bit outright."""
    with fixture_project() as project:
        rate = 44100
        tone = [0.5 * math.sin(math.tau * 440 * i / rate) for i in range(rate // 4)]
        write_wav(project / "audio/pcm8.wav", tone, rate, bits=8)
        write_wav(project / "audio/pcm24.wav", tone, rate, bits=24)
        write_wav(project / "audio/pcm32.wav", tone, rate, bits=32)
        write_wav(project / "audio/float32.wav", tone, rate, bits=32, float_format=True)
        write_wav(project / "audio/rate22k.wav",
                  [0.5 * math.sin(math.tau * 440 * i / 22050) for i in range(22050 // 4)], 22050)
        stereo = [value for index, sample in enumerate(tone) for value in (sample, sample * 0.5)]
        write_wav(project / "audio/stereo.wav", stereo, rate, channels=2)

        result = dispatch(project, "inspect_audio", {"audio_paths": ["audio"], "envelope": False})
        by_name = {Path(entry["audio_path"]).name: entry for entry in result["files"]}
        assert result["count"] == 6, sorted(by_name)

        assert by_name["pcm8.wav"]["bit_depth"] == 8, by_name["pcm8.wav"]
        assert by_name["pcm24.wav"]["bit_depth"] == 24, by_name["pcm24.wav"]
        assert by_name["pcm32.wav"]["bit_depth"] == 32, by_name["pcm32.wav"]
        assert by_name["float32.wav"]["codec"] == "pcm_float", by_name["float32.wav"]
        assert by_name["rate22k.wav"]["sample_rate"] == 22050, by_name["rate22k.wav"]
        assert by_name["stereo.wav"]["channels"] == 2, by_name["stereo.wav"]
        for name, entry in by_name.items():
            assert abs(entry["dominant_frequency_hz"] - 440.0) < 6.0, (name, entry["dominant_frequency_hz"])
            # -6 dBFS, except 8-bit which quantises a touch coarser.
            assert -6.6 < entry["peak_db"] < -5.4, (name, entry["peak_db"])
            assert entry["frames"] == entry["sample_rate"] // 4, (name, entry["frames"])


def test_inspect_audio_compressed_formats() -> None:
    """Ogg Vorbis and MP3 decode through AudioStreamPlayback.mix_audio, and the
    sample rate / channel count come from the codec's own header."""
    with fixture_project() as project:
        (project / "audio").mkdir(parents=True, exist_ok=True)
        (project / "audio/tone.ogg").write_bytes(base64.b64decode(OGG_SINE_B64))
        (project / "audio/tone.mp3").write_bytes(base64.b64decode(MP3_SINE_B64))

        ogg = dispatch(project, "inspect_audio", {"audio_path": "audio/tone.ogg", "envelope": False})
        assert ogg["format"] == "ogg" and ogg["codec"] == "vorbis", ogg
        assert ogg["bit_depth"] is None and ogg["pcm_analysis"] is True, ogg
        assert "mix_audio" in ogg["decoded_via"], ogg
        assert ogg["sample_rate"] == 44100 and ogg["channels"] == 2, ogg
        assert abs(ogg["duration_s"] - 0.25) < 0.02, ogg["duration_s"]
        assert abs(ogg["dominant_frequency_hz"] - 440.0) < 8.0, ogg["dominant_frequency_hz"]
        assert ogg["silent"] is False and ogg["peak_db"] < 0.0, ogg
        assert ogg["loop"]["source"] == "stream", ogg["loop"]

        mp3 = dispatch(project, "inspect_audio", {"audio_path": "audio/tone.mp3", "envelope": False})
        assert mp3["format"] == "mp3" and mp3["codec"] == "mp3", mp3
        assert mp3["sample_rate"] == 44100 and mp3["channels"] == 1, mp3
        assert abs(mp3["dominant_frequency_hz"] - 440.0) < 8.0, mp3["dominant_frequency_hz"]
        assert mp3["silent"] is False, mp3

        gated = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.ogg", "expect": {"channels": 1}}, expected_returncode=1)
        assert "expect.channels failed" in gated.stderr, gated.stderr


def test_inspect_audio_expect_gates() -> None:
    with fixture_project() as project:
        rate = 44100
        write_wav(project / "audio/tone.wav",
                  [0.5 * math.sin(math.tau * 440 * i / rate) for i in range(rate // 2)], rate)
        write_wav(project / "audio/silence.wav", [0.0] * (rate // 2), rate)
        # 440 Hz over exactly 0.5 s is 220 whole cycles: a gapless loop.
        write_wav(project / "audio/loop.wav",
                  [0.5 * math.sin(math.tau * 2 * i / (rate // 2)) for i in range(rate // 2)], rate)

        passing = dispatch(project, "inspect_audio", {
            "audio_path": "audio/tone.wav",
            "expect": {"not_silent": True, "no_clipping": True, "min_duration": 0.4,
                       "max_duration": 0.6, "max_peak_db": -3.0, "min_rms_db": -12.0,
                       "sample_rate": 44100, "channels": 1, "max_leading_silence_ms": 5,
                       "max_trailing_silence_ms": 5, "pitch_direction": "flat"}})
        assert passing["expect_passed"] is True and passing["ok"] is True, passing
        assert passing["expect_failures"] == [], passing["expect_failures"]
        assert len(passing["expect_results"]) == 11, passing["expect_results"]

        failing = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/silence.wav",
            "expect": {"not_silent": True, "min_rms_db": -20.0, "pitch_direction": "rising"}},
            expected_returncode=1)
        assert "expect.not_silent failed" in failing.stderr, failing.stderr
        assert "nothing was synthesized" in failing.stderr, failing.stderr
        assert "expect.min_rms_db failed" in failing.stderr, failing.stderr
        payload = last_json(failing)
        assert payload["ok"] is False and payload["expect_passed"] is False, payload
        assert [item["check"] for item in payload["expect_failures"]] == [
            "not_silent", "min_rms_db", "pitch_direction"], payload["expect_failures"]

        loopable = dispatch(project, "inspect_audio", {
            "audio_path": "audio/loop.wav", "expect": {"loopable": True}})
        assert loopable["expect_passed"] is True, loopable
        clicky = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/loop.wav", "expect": {"loopable": 0.0000001}}, expected_returncode=1)
        assert "the loop clicks once per pass" in clicky.stderr, clicky.stderr

        unknown = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav", "expect": {"is_catchy": True}}, expected_returncode=1)
        assert "Unknown inspect_audio expect key: is_catchy" in unknown.stderr, unknown.stderr
        assert "not_silent" in unknown.stderr, unknown.stderr

        bad_direction = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav", "expect": {"pitch_direction": "up"}}, expected_returncode=1)
        assert "expect.pitch_direction must be one of" in bad_direction.stderr, bad_direction.stderr

        not_object = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav", "expect": True}, expected_returncode=1)
        assert "expect must be an object" in not_object.stderr, not_object.stderr

        # Output keys must not be accepted as parameters.
        bad_param = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav", "peak_db": -1.0}, expected_returncode=1)
        assert "Unknown parameter for inspect_audio: peak_db" in bad_param.stderr, bad_param.stderr


def test_inspect_audio_directory_and_text() -> None:
    with fixture_project() as project:
        rate = 22050
        for index in (1, 2, 10):
            write_wav(project / f"audio/steps/step_{index}.wav",
                      [0.4 * math.sin(math.tau * 300 * i / rate) for i in range(rate // 10)], rate)
        listing = dispatch(project, "inspect_audio", {"audio_paths": ["audio/steps"], "envelope": False})
        assert listing["count"] == 3, listing
        # Natural order: step_10 sorts after step_2, not between step_1 and step_2.
        assert [Path(entry["audio_path"]).name for entry in listing["files"]] == [
            "step_1.wav", "step_2.wav", "step_10.wav"], listing["audio_paths"]
        assert listing["expect_passed"] is True and listing["expect_failures"] == [], listing

        per_file = dispatch_raw(project, "inspect_audio", {
            "audio_paths": ["audio/steps"], "expect": {"min_duration": 1.0}}, expected_returncode=1)
        assert per_file.stderr.count("expect.min_duration failed") == 3, per_file.stderr
        assert len(last_json(per_file)["expect_failures"]) == 3, last_json(per_file)

        text = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/steps/step_1.wav", "format": "text", "envelope_columns": 16})
        lines = [line for line in text.stdout.splitlines() if not line.startswith("[INFO]")]
        assert "audio_path: res://audio/steps/step_1.wav" in lines, lines
        assert "format: wav (pcm, 16-bit)" in lines, lines
        assert "sample_rate: 22050 Hz, channels: 1, frames: 2205" in lines, lines
        # "envelope: |" + 16 columns + "|"
        assert any(line.startswith("envelope: |") and len(line) == 28 for line in lines), lines
        assert any(line.startswith("import_loop: none") for line in lines), lines
        assert not any(line.startswith("{") for line in lines), lines

        multi_text = dispatch_raw(project, "inspect_audio", {
            "audio_paths": ["audio/steps"], "format": "text"})
        assert "files: 3" in multi_text.stdout, multi_text.stdout


def test_inspect_audio_input_errors() -> None:
    with fixture_project() as project:
        write_wav(project / "audio/tone.wav", [0.2] * 4410, 44100)

        missing = dispatch_raw(project, "inspect_audio", {"audio_path": "audio/nope.wav"},
                               expected_returncode=1)
        assert "Audio file does not exist: res://audio/nope.wav" in missing.stderr, missing.stderr

        as_dir = dispatch_raw(project, "inspect_audio", {"audio_path": "audio"}, expected_returncode=1)
        assert "is a directory" in as_dir.stderr and "audio_paths" in as_dir.stderr, as_dir.stderr

        (project / "audio/notes.txt").write_text("not audio", encoding="utf-8")
        wrong_type = dispatch_raw(project, "inspect_audio", {"audio_path": "audio/notes.txt"},
                                  expected_returncode=1)
        assert "unsupported extension" in wrong_type.stderr, wrong_type.stderr
        assert "wav, ogg, mp3" in wrong_type.stderr, wrong_type.stderr
        assert "import artefact" not in wrong_type.stderr, wrong_type.stderr

        (project / "audio/tone.wav-0123abcd.sample").write_bytes(b"\x00")
        artefact = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav-0123abcd.sample"}, expected_returncode=1)
        assert "import artefact" in artefact.stderr, artefact.stderr
        assert "res://audio/jump.wav" in artefact.stderr, artefact.stderr

        no_path = dispatch_raw(project, "inspect_audio", {"envelope": True}, expected_returncode=1)
        assert "requires audio_path" in no_path.stderr, no_path.stderr

        empty_list = dispatch_raw(project, "inspect_audio", {"audio_paths": []}, expected_returncode=1)
        assert "audio_paths is empty" in empty_list.stderr, empty_list.stderr

        (project / "audio/empty").mkdir(parents=True, exist_ok=True)
        empty_dir = dispatch_raw(project, "inspect_audio", {"audio_paths": ["audio/empty"]},
                                 expected_returncode=1)
        assert "No audio files in directory" in empty_dir.stderr, empty_dir.stderr

        bad_format = dispatch_raw(project, "inspect_audio", {
            "audio_path": "audio/tone.wav", "format": "yaml"}, expected_returncode=1)
        assert 'format must be "json" or "text"' in bad_format.stderr, bad_format.stderr

        # A compressed (IMA ADPCM) WAV cannot be measured and says exactly that.
        (project / "audio/adpcm.wav").write_bytes(adpcm_wav_header())
        adpcm = dispatch_raw(project, "inspect_audio", {"audio_path": "audio/adpcm.wav"},
                             expected_returncode=1)
        assert "IMA ADPCM" in adpcm.stderr, adpcm.stderr
        assert "re-export it as uncompressed 16-bit PCM" in adpcm.stderr, adpcm.stderr

        (project / "audio/truncated.wav").write_bytes(b"RIFF\x04\x00\x00\x00WAVE")
        truncated = dispatch_raw(project, "inspect_audio", {"audio_path": "audio/truncated.wav"},
                                 expected_returncode=1)
        assert "too short to be a WAV" in truncated.stderr, truncated.stderr

        (project / "audio/nonsense.ogg").write_bytes(b"this is not an ogg stream" * 8)
        nonsense = dispatch_raw(project, "inspect_audio", {"audio_path": "audio/nonsense.ogg"},
                                expected_returncode=1)
        assert "could not decode" in nonsense.stderr, nonsense.stderr


def test_generated_audio_round_trip() -> None:
    """The loop that matters in practice: generate, then verify with the gates the
    generator itself printed."""
    with fixture_project() as project:
        audio = project / "audio"
        for preset in ("jump", "coin", "explosion", "laser", "confirm", "cancel", "pickup",
                       "powerup", "hurt", "shoot", "blip", "splash"):
            written = run_json([sys.executable, str(MAKE_SFX), "--preset", preset,
                                "--seed", "11", "--out", str(audio)])
            entry = written["files"][0]
            checked = dispatch(project, "inspect_audio", {
                "audio_path": "audio/%s.wav" % preset, "expect": entry["expect"]})
            assert checked["expect_passed"] is True, (preset, checked["expect_results"])
            # The synthesizer's own contour and the measured one agree.
            if "pitch_direction" in entry["expect"]:
                assert checked["pitch_direction"] == entry["expect"]["pitch_direction"], (preset, checked)
            assert abs(checked["duration_s"] - entry["duration_s"]) < 0.001, (preset, checked, entry)
            assert abs(checked["peak_db"] - entry["peak_db"]) < 0.02, (preset, checked, entry)

        music = run_json([sys.executable, str(MAKE_MUSIC), "--preset", "overworld",
                          "--bars", "2", "--out", str(audio)])
        loop = dispatch(project, "inspect_audio", {
            "audio_path": "audio/overworld.wav", "expect": music["expect"]})
        assert loop["expect_passed"] is True, loop["expect_results"]
        assert loop["loop_seam_delta"] <= 0.02, loop["loop_seam_delta"]


def test_wav_loop_import_option() -> None:
    """The WAV importer's loop_mode enum is OFFSET from AudioStreamWAV.LoopMode:
    0 Detect / 1 Disabled / 2 Forward / 3 Ping-Pong / 4 Backward, against the
    resource's 0 Disabled / 1 Forward / 2 Ping-Pong / 3 Backward."""
    with fixture_project() as project:
        run_json([sys.executable, str(MAKE_MUSIC), "--preset", "victory", "--bars", "1",
                  "--out", str(project / "audio/loop.wav")])
        subprocess.run(["godot", "--headless", "--path", str(project), "--import"],
                       capture_output=True, text=True, check=False, timeout=180)
        assert (project / "audio/loop.wav.import").is_file(), "the import pass wrote no sidecar"

        dispatch(project, "set_import_options", {
            "file_path": "audio/loop.wav", "options": {"edit/loop_mode": 2}})
        subprocess.run(["godot", "--headless", "--path", str(project), "--import"],
                       capture_output=True, text=True, check=False, timeout=180)

        described = dispatch(project, "inspect_audio", {"audio_path": "audio/loop.wav",
                                                        "envelope": False})
        assert described["import_loop"]["edit/loop_mode"] == 2, described["import_loop"]
        assert described["import_loop"]["loop_mode_name"] == "forward", described["import_loop"]

        # Importer 2 (Forward) must arrive as AudioStreamWAV.LOOP_FORWARD == 1.
        probe = dispatch(project, "inspect_resource", {"resource_path": "audio/loop.wav"})
        assert int(probe["properties"]["loop_mode"]) == 1, probe["properties"]


# --- helpers ---------------------------------------------------------------

class fixture_project:
    def __enter__(self) -> Path:
        self.root = Path(tempfile.mkdtemp(prefix="godot-skill-audio-"))
        self.project = self.root / "project"
        shutil.copytree(FIXTURE_ROOT, self.project)
        (self.project / "audio").mkdir(parents=True, exist_ok=True)
        return self.project

    def __exit__(self, *_: object) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def write_wav(path: Path, samples: list[float], rate: int, channels: int = 1,
              bits: int = 16, float_format: bool = False) -> None:
    """Write interleaved float samples as a PCM (or IEEE float) WAV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if float_format:
        data = b"".join(struct.pack("<f", value) for value in samples)
        tag, width = 3, 4
    elif bits == 8:
        data = bytes(max(0, min(255, int(round(value * 127)) + 128)) for value in samples)
        tag, width = 1, 1
    elif bits == 16:
        data = b"".join(struct.pack("<h", clamp(value, 32767)) for value in samples)
        tag, width = 1, 2
    elif bits == 24:
        data = b"".join(struct.pack("<i", clamp(value, 8388607))[:3] for value in samples)
        tag, width = 1, 3
    else:
        data = b"".join(struct.pack("<i", clamp(value, 2147483647)) for value in samples)
        tag, width = 1, 4
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, tag, channels, rate,
                                    rate * channels * width, channels * width, width * 8)
    path.write_bytes(header + b"data" + struct.pack("<I", len(data)) + data)


def clamp(value: float, top: int) -> int:
    return max(-top - 1, min(top, int(round(value * top))))


def read_wav(path: Path) -> dict:
    with wave.open(str(path)) as handle:
        frames = handle.getnframes()
        raw = handle.readframes(frames)
        values = struct.unpack("<%dh" % (len(raw) // 2), raw)
        return {"sample_rate": handle.getframerate(), "channels": handle.getnchannels(),
                "frames": frames, "samples": [value / 32768.0 for value in values]}


def adpcm_wav_header() -> bytes:
    """A syntactically valid WAV whose codec is IMA ADPCM (format tag 17)."""
    fmt = struct.pack("<HHIIHHH", 17, 1, 44100, 22050, 512, 4, 2)
    return (b"RIFF" + struct.pack("<I", 36 + len(fmt) + 16) + b"WAVE"
            + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", 16) + bytes(16))


def render_sfx(path: Path, preset: str, seed: int) -> bytes:
    run_json([sys.executable, str(MAKE_SFX), "--preset", preset, "--seed", str(seed),
              "--out", str(path)])
    return path.read_bytes()


def run(command: list[str], expected_returncode: int = 0) -> subprocess.CompletedProcess:
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
    if result.returncode != expected_returncode:
        raise AssertionError(
            "%s returned %d, expected %d.\n%s\n%s" % (" ".join(command[1:]), result.returncode,
                                                      expected_returncode, result.stdout, result.stderr))
    return result


def run_json(command: list[str]) -> dict:
    return json.loads(run(command).stdout)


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
    return run(["godot", "--headless", "--path", str(project), "--script", str(DISPATCHER),
                operation, json.dumps(params, separators=(",", ":"))], expected_returncode)


if __name__ == "__main__":
    main()
