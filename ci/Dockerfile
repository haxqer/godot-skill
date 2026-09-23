# Linux image that mirrors the CI runner (ubuntu-latest + python 3.12 + Xvfb +
# the Godot editor build) so `scripts/run_tests_linux.sh` can reproduce a CI
# run locally on any machine that has Docker.
#
# Build (usually via scripts/run_tests_linux.sh, which passes TARGETARCH):
#   docker build -f ci/Dockerfile -t godot-skill-ci:4.7-stable ci
#
# The Godot version is pinned in exactly one place: the GODOT_VERSION build arg
# below. Keep it in step with .github/workflows/ci.yml and SKILL.md.
FROM ubuntu:24.04

ARG GODOT_VERSION=4.7-stable

# Set automatically by BuildKit ("amd64" / "arm64"); defaulted so a plain
# `docker build` without BuildKit still works on x86_64.
ARG TARGETARCH=amd64

ENV DEBIAN_FRONTEND=noninteractive

# Three groups, one layer:
#  * tooling the suite itself needs: python 3.12, curl/unzip for this install,
#    xvfb for the display the scenario runner's screenshot steps need, locales
#    so Godot's UTF-8 paths behave, and x11-utils purely so `xdpyinfo` is there
#    when you go in with --shell to find out why a display is not coming up;
#  * Mesa software GL. There is no GPU here, so the engine gives up on Vulkan
#    and falls back to OpenGL 3 (see references/playbooks.md §22) — that still
#    needs a real GL/EGL implementation. Measured, not assumed: with this list
#    the effect tests render; purging libgl1-mesa-dri alone still renders
#    (the engine falls back once more, to OpenGLES), so the DRI driver is
#    belt-and-braces rather than the single load-bearing package;
#  * the shared libraries the official Godot linux editor build links against.
RUN apt-get update -qq \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      unzip \
      python3 \
      locales \
      xvfb \
      x11-utils \
      libgl1-mesa-dri \
      libglx-mesa0 \
      libegl-mesa0 \
      libgl1 \
      libegl1 \
      libx11-6 \
      libxcursor1 \
      libxinerama1 \
      libxrandr2 \
      libxi6 \
      libxext6 \
      libxkbcommon0 \
      libasound2t64 \
      libpulse0 \
      libudev1 \
      libdbus-1-3 \
      libfontconfig1 \
      libfreetype6 \
      libspeechd2 \
      libwayland-client0 \
      libwayland-cursor0 \
      libwayland-egl1 \
 && locale-gen en_US.UTF-8 \
 && rm -rf /var/lib/apt/lists/*

ENV LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8

# The editor build, not an export template: the suite drives GDScript through
# `--headless --script` and never exports.
RUN set -eux; \
    case "${TARGETARCH}" in \
      amd64) godot_arch=x86_64 ;; \
      arm64) godot_arch=arm64 ;; \
      *) echo "unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    url="https://github.com/godotengine/godot-builds/releases/download/${GODOT_VERSION}/Godot_v${GODOT_VERSION}_linux.${godot_arch}.zip"; \
    curl -fsSL -o /tmp/godot.zip "$url"; \
    unzip -q -o /tmp/godot.zip -d /tmp/godot; \
    mv /tmp/godot/Godot_v*_linux."${godot_arch}" /usr/local/bin/godot; \
    chmod +x /usr/local/bin/godot; \
    rm -rf /tmp/godot.zip /tmp/godot

# Godot writes ~/.local/share/godot and ~/.config/godot on every run, so the
# suite cannot run as a user without a writable HOME. Running as non-root also
# keeps a bind-mounted checkout free of root-owned __pycache__ directories.
RUN useradd --create-home --shell /bin/bash --uid 1001 runner \
 && mkdir -p /work \
 && chown runner:runner /work
USER runner
ENV HOME=/home/runner
WORKDIR /work

# Same confirmation CI does: a missing or unusable binary would otherwise turn
# the whole suite into skips. Captured into a variable rather than piped into
# grep, because `grep -q` exits on the first match and SIGPIPEs the writer.
RUN set -eu; \
    version="$(godot --headless --version)"; \
    echo "$version"; \
    case "$version" in \
      "${GODOT_VERSION%-*}."*) ;; \
      *) echo "Godot version does not match ${GODOT_VERSION}" >&2; exit 1 ;; \
    esac

CMD ["bash"]
