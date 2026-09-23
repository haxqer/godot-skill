#!/usr/bin/env bash
# Run the test suite on Linux, in Docker, exactly the way CI runs it.
#
# The suite normally runs on macOS; CI runs it on ubuntu-latest with python 3.12
# under Xvfb. This script closes that gap locally: it builds the image in
# ci/Dockerfile (ubuntu 24.04 + python 3.12 + Mesa software GL + the pinned
# Godot editor build), copies the checkout into the container, and runs CI's two
# commands in CI's order —
#   xvfb-run -a --server-args="-screen 0 1280x720x24" ./scripts/confirm_framebuffer.sh
#   xvfb-run -a --server-args="-screen 0 1280x720x24" ./scripts/run_tests.sh
# which are the exact commands in .github/workflows/ci.yml. The framebuffer gate
# runs first, before the whole suite and before a named subset alike, for the
# reason CI runs it: every real-render test skips itself when it cannot get a
# frame, so an image whose GL is broken would otherwise report a green run with
# a dozen tests quietly not executed.
#
# Usage:
#   scripts/run_tests_linux.sh                                  # the whole suite
#   scripts/run_tests_linux.sh tests/test_move_resource.py      # one test
#   scripts/run_tests_linux.sh tests/test_a.py tests/test_b.py  # a subset
#   scripts/run_tests_linux.sh --rebuild                        # force an image rebuild
#   scripts/run_tests_linux.sh --shell                          # interactive shell in the image
#   scripts/run_tests_linux.sh --platform linux/amd64           # x86_64 pass (needs Rosetta/qemu)
#
# Environment:
#   GODOT_BIN          forwarded into the container when set (default: godot)
#   GODOT_CI_IMAGE     override the image tag
#   DOCKER             override the docker executable
#
# The checkout is mounted read-only and copied to a work directory inside the
# container, and PYTHONDONTWRITEBYTECODE=1 is set, so a run can never leave
# root-owned __pycache__ directories (or anything else) in your working tree.
# Exits with the suite's own status.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker_bin="${DOCKER:-docker}"

rebuild=0
shell_only=0
platform=""
tests=()

while [ $# -gt 0 ]; do
  case "$1" in
    --rebuild|--build) rebuild=1; shift ;;
    --shell) shell_only=1; shift ;;
    --platform) platform="${2:?--platform needs an argument, e.g. linux/amd64}"; shift 2 ;;
    --platform=*) platform="${1#--platform=}"; shift ;;
    # The header comment is the help text: print it up to the first line that
    # is not a comment, so the two can never drift apart.
    -h|--help) sed -n '2,/^[^#]/p' "${BASH_SOURCE[0]}" | sed '$d'; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) tests+=("$1"); shift ;;
  esac
done

if ! command -v "$docker_bin" >/dev/null 2>&1; then
  echo "error: $docker_bin is not on PATH. Install Docker (or colima) first." >&2
  exit 127
fi
if ! "$docker_bin" info >/dev/null 2>&1; then
  echo "error: the Docker daemon is not reachable. Start Docker Desktop or 'colima start'." >&2
  exit 127
fi

# The Godot version lives in exactly one place: the Dockerfile's build arg.
godot_version="$(sed -n 's/^ARG GODOT_VERSION=//p' "$repo_root/ci/Dockerfile" | head -1)"
if [ -z "$godot_version" ]; then
  echo "error: could not read ARG GODOT_VERSION from ci/Dockerfile" >&2
  exit 1
fi

if [ -n "$platform" ]; then
  target_arch="${platform##*/}"
else
  target_arch="$("$docker_bin" version --format '{{.Server.Arch}}' 2>/dev/null || echo amd64)"
fi
case "$target_arch" in
  amd64|x86_64) target_arch=amd64 ;;
  arm64|aarch64) target_arch=arm64 ;;
  *) echo "error: unsupported architecture '$target_arch'" >&2; exit 1 ;;
esac

image="${GODOT_CI_IMAGE:-godot-skill-ci:${godot_version}-${target_arch}}"

platform_args=()
[ -n "$platform" ] && platform_args=(--platform "$platform")

# Cached: the image is ~1 GB with a ~110 MB Godot download, so it is built once
# and reused until --rebuild or a Dockerfile change.
if [ "$rebuild" = 1 ] || ! "$docker_bin" image inspect "$image" >/dev/null 2>&1; then
  echo "=== building $image (this takes a few minutes the first time)"
  "$docker_bin" build ${platform_args[@]+"${platform_args[@]}"} \
    --build-arg "TARGETARCH=${target_arch}" \
    -f "$repo_root/ci/Dockerfile" \
    -t "$image" \
    "$repo_root/ci"
fi

env_args=()
[ -n "${GODOT_BIN:-}" ] && env_args+=(-e "GODOT_BIN=${GODOT_BIN}")

# A bind mount of a host path the Docker VM does not share is not an error: it
# silently produces an EMPTY /repo (colima shares only your home directory by
# default; Docker Desktop shares what its File Sharing settings list). The copy
# inside the container then copies nothing and the run dies with a bare
# "./scripts/run_tests.sh: not found", exit 127, which says nothing about the
# real cause. Measured: a checkout under /private/tmp on a colima host does it
# every time. So the mount is probed first, in the same image, before anything
# depends on it.
if ! "$docker_bin" run --rm ${platform_args[@]+"${platform_args[@]}"} \
     -v "$repo_root:/repo:ro" "$image" test -f /repo/scripts/run_tests.sh; then
  echo "error: $repo_root mounts as an empty directory inside the Docker VM, so it is not on a path the VM shares." >&2
  echo "       colima shares only your home directory by default; Docker Desktop shares the paths in Settings > Resources > File sharing." >&2
  echo "       Move the checkout under a shared path, or add this one to the VM's mounts, then run again." >&2
  exit 1
fi

if [ "$shell_only" = 1 ]; then
  exec "$docker_bin" run --rm -it --init ${platform_args[@]+"${platform_args[@]}"} ${env_args[@]+"${env_args[@]}"} \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$repo_root:/repo:ro" \
    "$image" \
    bash -lc 'cp -a /repo/. /work/ && cd /work && find . -name __pycache__ -type d -prune -exec rm -rf {} + ; exec bash'
fi

# Built here rather than inlined so quoting survives: the test list is passed as
# positional arguments to the inner bash.
inner_script='
set -uo pipefail
cp -a /repo/. /work/
cd /work
find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
export PYTHONDONTWRITEBYTECODE=1
# The framebuffer gate CI runs, the same script under the same Xvfb, before
# either run below: without it a container with broken GL turns every
# real-render test into a SKIP and still reports success. It sits above the
# branch so a named subset is gated exactly like the full suite.
echo "=== scripts/confirm_framebuffer.sh"
xvfb-run -a --server-args="-screen 0 1280x720x24" ./scripts/confirm_framebuffer.sh || exit $?
if [ "$#" -eq 0 ]; then
  # Deliberately not replaced with exec: xvfb-run waits for Xvfb to hand it a
  # SIGUSR1, and a container PID 1 only receives signals it already has a
  # handler installed for, so an exec-ed xvfb-run hangs forever. docker run
  # --init puts tini at PID 1 as well; both guards stay.
  xvfb-run -a --server-args="-screen 0 1280x720x24" ./scripts/run_tests.sh
  exit $?
fi
passed=()
failed=()
for test_file in "$@"; do
  echo "=== ${test_file}"
  if xvfb-run -a --server-args="-screen 0 1280x720x24" python3 "${test_file}"; then
    passed+=("${test_file}")
  else
    failed+=("${test_file}")
  fi
done
echo
echo "${#passed[@]} passed, ${#failed[@]} failed"
if [ "${#failed[@]}" -gt 0 ]; then
  printf "FAILED: %s\n" "${failed[@]}" >&2
  exit 1
fi
'

exec "$docker_bin" run --rm --init ${platform_args[@]+"${platform_args[@]}"} ${env_args[@]+"${env_args[@]}"} \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$repo_root:/repo:ro" \
  "$image" \
  bash -c "$inner_script" bash "${tests[@]+"${tests[@]}"}"
