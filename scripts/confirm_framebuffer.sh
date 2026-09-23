#!/usr/bin/env bash
# Confirm this machine can really render a frame, before a test run assumes it can.
#
# Every test that needs a real framebuffer — the shader effect gate, the
# screenshot scenarios, the no-vision screenshot summaries, playbook §22 —
# probes the framebuffer first and prints SKIP when the probe fails, so a
# machine that cannot render leaves the suite green with a dozen tests quietly
# not run. Proven, not assumed: before this check existed, a GPU-less Linux box
# failed the probe for an unrelated reason and skipped all of them.
#
# The check is the smallest real render there is: a 64x64 screenshot of the
# fixture UI scene, taken through the same scenario runner the tests use, which
# has to come back non-blank.
#
# It deliberately does NOT wrap itself in xvfb-run; its callers do, both with
# the same arguments:
#   xvfb-run -a --server-args="-screen 0 1280x720x24" ./scripts/confirm_framebuffer.sh
# That is how .github/workflows/ci.yml and scripts/run_tests_linux.sh invoke it,
# and leaving Xvfb to them is what lets the identical script run on a developer's
# Mac, which has a real display and no Xvfb.
#
# Usage:
#   scripts/confirm_framebuffer.sh
#
# Environment:
#   GODOT_BIN   the Godot executable to probe with (default: godot)
#
# Prints "framebuffer ok: WxH, N colours" and exits 0. Otherwise it prints the
# head of the scenario report and exits 1 saying no usable frame came back. Its
# temporary directory is removed on every exit path.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
godot_bin="${GODOT_BIN:-godot}"

# Said plainly rather than left to the probe: with no engine at all the run
# below would fail too, and "no usable frame" would send whoever reads it
# looking for a graphics problem that is not there.
if ! command -v "$godot_bin" >/dev/null 2>&1; then
  echo "error: $godot_bin is not on PATH; install Godot or set GODOT_BIN to the executable." >&2
  exit 127
fi

work="$(mktemp -d)"
# Every exit path, including a Ctrl-C while the engine is still starting: the
# INT/TERM handlers exit, which is what runs the EXIT trap.
trap 'rm -rf "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# A throwaway copy, because Godot writes an import cache into the project it
# opens and tests/fixtures/minimal_project is asserted on by other modules.
cp -R "$repo_root/tests/fixtures/minimal_project" "$work/project"
cat > "$work/probe.json" <<JSON
{"scene_path": "scenes/existing_ui.tscn",
 "viewport_size": {"width": 64, "height": 64},
 "steps": [{"type": "screenshot", "path": "$work/probe.png", "expect": {"not_blank": true}}],
 "assertions": []}
JSON

# The runner exits non-zero when the scenario fails, and that failure is exactly
# what this gate exists to explain, so its status is captured instead of ending
# the script here; the report is what decides.
status=0
python3 "$repo_root/skill/godot/scripts/debug/run_scenario.py" \
  --godot-bin "$godot_bin" \
  "$work/project" "$work/probe.json" > "$work/out.json" || status=$?

python3 - "$work/out.json" "$status" <<'PY'
import json
import sys

path, status = sys.argv[1], sys.argv[2]
try:
    raw = open(path, encoding="utf-8", errors="replace").read()
except OSError as exc:
    raw = f"({exc})"
try:
    report = json.loads(raw)
except ValueError:
    # A runner that died before printing its JSON — no display at all, a crash
    # during start-up — still has to answer with this gate's verdict rather
    # than a traceback about the empty file.
    print(f"the scenario runner exited {status} without a readable report:")
    print(raw[:4000])
    # Flushed because SystemExit writes to stderr: without this the verdict
    # lands above the evidence in a log that merges the two, which is how both
    # callers run it.
    sys.stdout.flush()
    raise SystemExit("no usable frame: every real-render test would skip itself")
shots = report.get("screenshots") or []
if not report.get("ok") or not shots or shots[0]["summary"]["blank"]:
    print(json.dumps(report, indent=2)[:4000])
    sys.stdout.flush()
    raise SystemExit("no usable frame: every real-render test would skip itself")
summary = shots[0]["summary"]
print(f"framebuffer ok: {summary['width']}x{summary['height']}, "
      f"{summary['unique_colors']} colours")
PY
