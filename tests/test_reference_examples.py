#!/usr/bin/env python3
"""Replay every fenced bash block in SKILL.md and references/*.md.

`tests/test_playbooks_replay.py` proves the playbooks run and
`tests/test_help_examples.py` proves the `help` catalog's examples run. Between
them they cover 206 + 46 commands — and none of the ~85 commands a reader
actually meets first, in SKILL.md and the other reference docs. Those were
written by hand, reviewed by eye, and never executed; the first replay of the
catalog found seven examples that had never worked, and there was no reason to
expect the prose to be in better shape.

This test closes that gap. Every ```bash block in every in-scope doc is a
command a reader pastes, so it is run here exactly as the reader would run it:
one `bash -e -o pipefail -c` subprocess per block, cwd = a throw-away copy of
the `_example_world` project (the same world `help`'s examples are checked
against), in document order, sharing one filesystem per doc so a later block may
use a file an earlier block wrote.

Scope: `skill/godot/SKILL.md` and `skill/godot/references/*.md` except
`playbooks.md`. Other fence languages (```json, ```text, ```gdscript, …) are
documentation, never executed.

Placeholders, substituted before the block runs:
    /absolute/path/to/godot, /absolute/godot, <skill>    -> skill/godot
    /absolute/path/to/project, /absolute/project, <project> -> the sandbox project
    /absolute/<word> (output, build, dest, moves, …)     -> <sandbox>/<word>
Nothing named `/absolute/…` may survive; a leftover is a doc bug, not a test
bug, because a reader has nothing to substitute it with.

Three directives, written as an HTML comment on the line before the fence:
    <!-- replay: skip — <reason> -->  <reason> must start with
        `export-templates`, `external-tool:<name>`, `network`,
        `destructive-outside-project` or `interactive`. Anything else fails: make
        the block run. `export-templates` is *conditional* — where this engine's
        templates are installed the block runs for real (probed with
        `probe_environment.py`'s own search), elsewhere it prints a SKIP line. A
        reason may carry a `host:<darwin|linux|win32>` qualifier, and then it also
        has to be that platform.
    <!-- replay: fails -->     the block must exit non-zero (it shows an error).
    <!-- replay: display -->   needs a real framebuffer; skipped when there is
        none. Blocks that run a scenario whose heredoc holds a "screenshot"
        step are detected automatically.

Exit 0 is not accepted as proof on its own: `godot --script <path that does not
resolve>` prints `Can't load script` and exits 0, so a block whose log says that
fails, `fails` directive or not.

Five checks run without Godot (well-formed directives, allowed skip reasons,
parseable heredoc JSON, no block leaning on an undefined `$VAR`, and that
never-loaded-script rule); the replay itself skips with a notice when no `godot`
is on PATH.

Debugging aids, for a human chasing one failure:
    python3 tests/test_reference_examples.py --list
    python3 tests/test_reference_examples.py --doc automation_api.md --keep
    python3 tests/test_reference_examples.py --continue
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
REFERENCES = SKILL_ROOT / "references"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
RUN_SCENARIO = SKILL_ROOT / "scripts/debug/run_scenario.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# `playbooks.md` has its own replay (with prerequisite chains); replaying it here
# too would double a three-minute run for nothing.
EXCLUDED = {"playbooks.md"}

BLOCK_TIMEOUT = 300.0
# A whole-project smoke run, an export and a windowed run are minutes, not seconds.
SLOW_TOOLS = ("smoke_scenes.py", "export_project.py", "run_project.py")
SLOW_TIMEOUT = 600.0

HEREDOC = re.compile(r"cat > (\S+) <<'(\w+)'\n(.*?)\n\2\n", re.S)
DIRECTIVE = re.compile(r"^<!--\s*replay:\s*(.+?)\s*-->$")
# `$Node` in a GDScript heredoc is not a shell variable: the trailing lookahead
# keeps `$N` from matching inside it.
SHELL_VAR = re.compile(r"\$\{?([A-Z_][A-Z0-9_]*)\}?(?![A-Za-z0-9_])")
ASSIGNMENT = re.compile(r"(?:^|[;&|(]\s*)(?:export\s+|local\s+)?([A-Z_][A-Z0-9_]*)=", re.M)
# `godot --headless --path P --script <path that does not resolve> op '{...}'` prints
# this and exits **0**: the operation never ran, and the block passes while doing
# nothing. Five audio.md blocks were green that way (WP-D2's finding).
UNLOADABLE_SCRIPT = re.compile(r"can't load script|failed to load script", re.I)
# The engine's wording for the script named on the *command line* (main.cpp's
# `start()`); the other spelling comes from the resource loader and is printed for
# any script, including one a tool is correctly reporting as broken.
COMMAND_LINE_SCRIPT = re.compile(r"can't load script", re.I)
FOR_LOOP = re.compile(r"\bfor\s+([A-Z_][A-Z0-9_]*)\s+in\b")

# The variables the harness guarantees, plus the two a shell always has.
AMBIENT_VARS = {"SKILL", "PROJECT", "GODOT_SKILL_CACHE", "HOME", "PATH"}

SKIP_REASONS = ("export-templates", "external-tool:", "network", "destructive-outside-project",
                "interactive")
# `export-templates` is a statement about the machine, not about the block: where
# the templates for this engine are installed the block runs for real. The others
# are unconditional — nothing here installs GUT, downloads 1.2 GB, or waits for a
# reader to press Ctrl+C.
CONDITIONAL_REASONS = ("export-templates",)
HOSTS = ("darwin", "linux", "win32")
# `skip — export-templates host:darwin (runs the exported .app)`
SKIP_QUALIFIER = re.compile(r"^(?P<token>\S+)(?:\s+host:(?P<host>[a-z0-9]+))?(?:\s|$)")


# --- the markdown ----------------------------------------------------------

class Block:
    def __init__(self, doc: str, index: int, line: int, heading: str, text: str,
                 directive: str) -> None:
        self.doc = doc
        self.index = index          # 1-based, within the doc
        self.line = line            # line number of the ```bash fence
        self.heading = heading
        self.text = text
        self.directive = directive  # "", "fails", "display" or "skip — reason"

    @property
    def skip_reason(self) -> str:
        match = re.match(r"skip\s*(?:—|--|-|:)\s*(.*)$", self.directive)
        return match.group(1).strip() if match else ""

    @property
    def skip_token(self) -> str:
        """The first word of the skip reason — the part that has to be allowed."""
        match = SKIP_QUALIFIER.match(self.skip_reason)
        return match.group("token") if match else ""

    @property
    def skip_host(self) -> str:
        """The optional `host:<sys.platform>` qualifier, "" when there is none."""
        match = SKIP_QUALIFIER.match(self.skip_reason)
        return (match.group("host") or "") if match else ""

    @property
    def must_fail(self) -> bool:
        return self.directive == "fails"

    @property
    def needs_display(self) -> bool:
        return self.directive == "display"

    def heredocs(self) -> list[tuple[str, str, str]]:
        """(path, terminator, body) for every `cat > path <<'TAG'` in the block."""
        return [(m.group(1), m.group(2), m.group(3)) for m in HEREDOC.finditer(self.text)]

    @property
    def timeout(self) -> float:
        return SLOW_TIMEOUT if any(tool in self.text for tool in SLOW_TOOLS) else BLOCK_TIMEOUT

    def __repr__(self) -> str:
        return f"{self.doc} block {self.index}"


class Doc:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.name = path.name
        self.blocks = parse_blocks(path)

    def __repr__(self) -> str:
        return self.name


def parse_blocks(path: Path) -> list[Block]:
    """Fenced bash blocks in document order, with the heading they sit under and
    the `<!-- replay: … -->` comment on the line before the fence.

    Fences indented inside a numbered list are blocks too; their content is
    dedented by the fence's own indentation, which is what a reader copies."""
    lines = path.read_text(encoding="utf-8").split("\n")
    blocks: list[Block] = []
    heading = ""
    index = 0
    position = 0
    while position < len(lines):
        line = lines[position]
        stripped = line.strip()
        if stripped.startswith("#") and re.match(r"^#{1,6}\s", stripped):
            heading = stripped.lstrip("#").strip()
        if stripped == "```bash":
            indent = len(line) - len(line.lstrip())
            body: list[str] = []
            end = position + 1
            while end < len(lines) and lines[end].strip() != "```":
                body.append(lines[end][indent:] if lines[end][:indent].strip() == ""
                            else lines[end].lstrip())
                end += 1
            assert end < len(lines), f"{path.name}:{position + 1} has an unterminated ```bash fence"
            directive = ""
            if position:
                match = DIRECTIVE.match(lines[position - 1].strip())
                if match:
                    directive = match.group(1)
            index += 1
            blocks.append(Block(path.name, index, position + 1, heading,
                                "\n".join(body) + "\n", directive))
            position = end + 1
            continue
        position += 1
    return blocks


def docs(only: list[str] | None = None) -> list[Doc]:
    found = [SKILL_ROOT / "SKILL.md"] + sorted(
        p for p in REFERENCES.glob("*.md") if p.name not in EXCLUDED)
    assert len(found) >= 20, f"expected the reference set, found {len(found)} files"
    if only:
        wanted = {name if name.endswith(".md") else f"{name}.md" for name in only}
        by_name = {path.name: path for path in found}
        missing = wanted - set(by_name)
        assert not missing, (f"no such in-scope doc: {sorted(missing)}. "
                             f"Choose from {sorted(by_name)}")
        found = [by_name[name] for name in sorted(wanted)]
    return [Doc(path) for path in found]


# --- placeholders -----------------------------------------------------------

def substitute(text: str, sandbox: Path, project: Path) -> str:
    """Every documented placeholder, longest form first. The generic
    `/absolute/<word>` rule deliberately does not swallow `/absolute/path/to/…`,
    so an undocumented `/absolute/path/to/whatever` survives and is caught."""
    for placeholder in ("/absolute/path/to/godot", "/absolute/godot", "<skill>"):
        text = text.replace(placeholder, str(SKILL_ROOT))
    for placeholder in ("/absolute/path/to/project", "/absolute/project", "<project>"):
        text = text.replace(placeholder, str(project))
    return re.sub(r"/absolute/(?!path/to/)([A-Za-z0-9_.-]+)",
                  lambda m: str(sandbox / m.group(1)), text)


# --- checks that need no Godot ---------------------------------------------

def test_every_directive_is_well_formed(book: list[Doc]) -> int:
    """`<!-- replay: skips -->` would silently run the block; a skip reason the
    contract does not allow would silently hide it."""
    directives = 0
    for doc in book:
        for block in doc.blocks:
            if not block.directive:
                continue
            directives += 1
            known = (block.directive in ("fails", "display")
                     or re.match(r"skip\s*(?:—|--|-|:)\s*\S", block.directive))
            assert known, (
                f"{doc.name}:{block.line} block {block.index} has an unknown replay "
                f"directive {block.directive!r}. Use `fails`, `display` or "
                f"`skip — <reason>`.")
            reason = block.skip_reason
            if reason:
                assert reason.startswith(SKIP_REASONS), (
                    f"{doc.name}:{block.line} block {block.index} is skipped for "
                    f"{reason!r}, which is not an allowed reason. Allowed: "
                    f"{', '.join(SKIP_REASONS)}. Anything else means the block should "
                    f"be rewritten so it runs.")
                assert not block.skip_host or block.skip_host in HOSTS, (
                    f"{doc.name}:{block.line} block {block.index} is qualified "
                    f"`host:{block.skip_host}`, which is not a sys.platform value. "
                    f"Use one of {', '.join(HOSTS)}.")
    return directives


def test_every_heredoc_json_parses(book: list[Doc]) -> int:
    """A scenario or resource written with `cat > … <<'JSON'` is fed straight to a
    tool; a stray comma there fails at the far end of a slow command."""
    checked = 0
    sandbox, project = Path("/tmp/sandbox"), Path("/tmp/sandbox/project")
    for doc in book:
        for block in doc.blocks:
            for path, terminator, body in block.heredocs():
                if terminator != "JSON" and not path.endswith(".json"):
                    continue
                try:
                    json.loads(substitute(body, sandbox, project))
                except json.JSONDecodeError as error:
                    raise AssertionError(
                        f"{doc.name}:{block.line} block {block.index} writes {path}, "
                        f"which is not valid JSON: {error}")
                checked += 1
    return checked


def test_no_placeholder_survives_substitution(book: list[Doc]) -> None:
    """`/absolute/path/to/build/windows/game.exe` and `/abs/project` are not
    placeholders a reader can substitute — they are paths nobody was told about.
    Only the documented spellings may appear in a bash block."""
    sandbox, project = Path("/tmp/sandbox"), Path("/tmp/sandbox/project")
    for doc in book:
        for block in doc.blocks:
            substituted = substitute(block.text, sandbox, project)
            leftovers = re.findall(r"(?:^|[\s'\"=(])(/abs(?:olute)?/\S*)", substituted, re.M)
            assert not leftovers, (
                f"{doc.name}:{block.line} block {block.index} still names "
                f"{sorted(set(leftovers))} after substitution. A reader is told about "
                f"/absolute/path/to/godot (the skill), /absolute/path/to/project and "
                f"/absolute/<word> scratch paths — nothing else. `/abs/…` and "
                f"`/absolute/path/to/<anything-else>` are not substituted.")


def test_a_script_that_never_loaded_is_a_failure() -> None:
    """Exit 0 is not proof that a block did anything.

    `godot --headless --path P --script <missing> op '{…}'` prints `ERROR: Can't
    load script: …` and exits **0**. Five `audio.md` blocks pointing at an unset
    `$DISPATCH` passed that way while running no operation at all. This is the
    rule that catches it, checked here without needing a Godot on PATH."""
    probe = Block("probe.md", 1, 1, "unit check",
                  "godot --headless --path . --script /nope/dispatcher.gd help '{}'\n", "")
    stdout = "Godot Engine v4.7.stable.official - https://godotengine.org\n"
    stderr = ("ERROR: Can't load script: /nope/dispatcher.gd\n"
              "   at: start (main/main.cpp:4366)\n")

    verdict = judge(probe, probe.text, 0, stdout, stderr, 0.4)
    assert "Can't load script" in verdict, (
        f"an exit-0 block whose log says the script never loaded must fail, got: {verdict!r}")

    probe.directive = "fails"
    assert "Can't load script" in judge(probe, probe.text, 0, stdout, stderr, 0.4), (
        "a `fails` block must demonstrate the error it claims, not a path that does not resolve")
    assert "Can't load script" in judge(probe, probe.text, 1, stdout, stderr, 0.4), (
        "exiting non-zero does not excuse it either: the operation still never ran")

    probe.directive = ""
    assert judge(probe, probe.text, 0, stdout, "", 0.4) == "", (
        "a clean exit-0 block must still pass")
    assert "Failed to load script" in judge(
        probe, probe.text, 0, "", 'ERROR: Failed to load script "res://x.gd"\n', 0.4), (
        "the resource loader's spelling must be caught too when the block exits 0")
    # But a tool that exits non-zero while *reporting* a broken project script is
    # doing its job — mini's TDD "red" step (testing.md) is exactly that.
    probe.directive = "fails"
    reported = judge(probe, probe.text, 1, "",
                     'SCRIPT ERROR: Parse Error: Preload file "res://scripts/damage.gd" does not '
                     'exist.\nERROR: Failed to load script "res://tests/test_damage.gd" with error '
                     '"Parse error".\n', 0.4)
    assert reported == "", (
        f"a `fails` block whose tool correctly reported a broken project script must still "
        f"pass, got: {reported!r}")


def test_no_block_needs_a_variable_from_another_block(book: list[Doc]) -> None:
    """A reader copies one block. `$D`, `$OUT` or a `$SCENE` set three blocks ago
    is a command that works only in the author's terminal."""
    for doc in book:
        for block in doc.blocks:
            defined = set(ASSIGNMENT.findall(block.text)) | set(FOR_LOOP.findall(block.text))
            used = set(SHELL_VAR.findall(block.text))
            unknown = sorted(used - defined - AMBIENT_VARS)
            assert not unknown, (
                f"{doc.name}:{block.line} block {block.index} uses ${{{'}, ${'.join(unknown)}}}, "
                f"which nothing in the block defines. Blocks are pasted one at a time: "
                f"write the value out, or set it in the same block. "
                f"(Always available: {', '.join(sorted(AMBIENT_VARS))}.)")


# --- the replay ------------------------------------------------------------

_DISPLAY: dict[str, bool] = {}


def can_render() -> bool:
    """Screenshot steps need a real framebuffer. Probe once, with the same tool
    the docs use, rather than guessing from environment variables.

    Copied from tests/test_playbooks_replay.py rather than imported: that module
    is import-safe (its tests run under `if __name__ == '__main__'`), but this
    harness is depended on by other work packages and should not break when the
    playbook test is refactored."""
    if "ok" not in _DISPLAY:
        root = Path(tempfile.mkdtemp(prefix="godot-reference-probe-"))
        try:
            project = root / "project"
            shutil.copytree(FIXTURE_ROOT, project)
            scenario = root / "probe.json"
            scenario.write_text(json.dumps({
                "scene_path": "scenes/existing_ui.tscn",
                "viewport_size": {"width": 32, "height": 32},
                "steps": [{"type": "screenshot", "path": str(root / "probe.png")}],
                "assertions": [],
            }), encoding="utf-8")
            result = subprocess.run(
                ["python3", str(RUN_SCENARIO), str(project), str(scenario)],
                capture_output=True, text=True, check=False, timeout=300, stdin=subprocess.DEVNULL)
            payload = json.loads(result.stdout) if result.stdout.strip().startswith("{") else {}
            _DISPLAY["ok"] = result.returncode == 0 and bool(payload.get("screenshots"))
        except (OSError, ValueError, subprocess.SubprocessError):
            _DISPLAY["ok"] = False
        finally:
            shutil.rmtree(root, ignore_errors=True)
    return _DISPLAY["ok"]


_TEMPLATES: dict[str, str] = {}


def can_export() -> bool:
    """Are this engine's export templates installed on this machine?

    `export-templates` is a fact about the host, so it is probed rather than
    assumed: on a developer's Mac the export blocks run for real, and in a
    container or a CI runner the same blocks print a SKIP line. The search is
    `probe_environment.py`'s own `template_candidates()`, imported from the
    script the docs tell readers to run, so the two can never disagree."""
    if "path" not in _TEMPLATES:
        _TEMPLATES["path"] = ""
        try:
            sys.path.insert(0, str(SKILL_ROOT / "scripts/debug"))
            from probe_environment import template_candidates  # noqa: PLC0415
            version = subprocess.run([GODOT_BIN, "--version"], capture_output=True, text=True,
                                     check=False, timeout=60, stdin=subprocess.DEVNULL)
            if version.returncode == 0:
                found = next((path for path in template_candidates(version.stdout.strip())
                              if path.is_dir()), None)
                _TEMPLATES["path"] = str(found) if found else ""
        except (ImportError, OSError, subprocess.SubprocessError):
            _TEMPLATES["path"] = ""
    return bool(_TEMPLATES["path"])


def blocked(block: Block) -> str:
    """Why this block will not run here, or "" when its skip directive does not
    apply to this machine."""
    reason = block.skip_reason
    if not reason:
        return ""
    if block.skip_token not in CONDITIONAL_REASONS:
        return reason
    if block.skip_host and block.skip_host != sys.platform:
        return f"{reason} [this host is {sys.platform}]"
    if not can_export():
        return f"{reason} [no export templates for this Godot on this machine]"
    return ""


def rendered_scenarios(doc: Doc, sandbox: Path, project: Path) -> set[str]:
    """Scenario files this doc writes whose steps include a `screenshot`. A doc's
    blocks share a filesystem, so the heredoc may be in an earlier block than the
    command that runs it."""
    return {substitute(path, sandbox, project)
            for block in doc.blocks
            for path, terminator, body in block.heredocs()
            if terminator == "JSON" and '"screenshot"' in substitute(body, sandbox, project)}


class BlockFailure(AssertionError):
    pass


def judge(block: Block, script: str, returncode: int, stdout: str, stderr: str,
          elapsed: float) -> str:
    """The verdict on one finished block: "" for a pass, the failure text otherwise.

    Separate from running it so the rules can be checked without a Godot on PATH.
    """
    where = (f"{block.doc}:{block.line} block {block.index} (under '{block.heading}')")
    tails = (f"---- script ----\n{script}\n"
             f"---- stdout tail ----\n{stdout[-2000:]}\n"
             f"---- stderr tail ----\n{stderr[-2000:]}")

    # Checked before the exit code, and for `fails` blocks too: a block that
    # "demonstrates an error" must demonstrate the error it claims, not a path typo.
    # Two shapes count. Exit 0 with *any* "script did not load" line is the silent
    # failure this rule exists for. A non-zero exit only counts when the engine
    # could not load the script named on the command line, because then the
    # operation never ran; a tool that exits non-zero while reporting a broken
    # *project* script (mini's TDD "red" step) is working exactly as documented.
    broken = next((line for line in f"{stdout}\n{stderr}".splitlines()
                   if UNLOADABLE_SCRIPT.search(line)), "")
    if broken and (returncode == 0 or COMMAND_LINE_SCRIPT.search(broken)):
        why = ("exits 0 when that path does not resolve, so the operation never ran and the "
               "block passed while doing nothing"
               if returncode == 0 else
               "never ran the operation: the script named on the command line did not load")
        return (f"{where} exited {returncode} after {elapsed:.1f}s and did nothing:\n"
                f"    {broken.strip()}\n"
                f"`godot --script <path>` {why}. Write the dispatcher path out in full — "
                f"/absolute/path/to/godot/scripts/core/dispatcher.gd — rather than through a "
                f"variable the block does not set.\n{tails}")

    if block.must_fail and returncode == 0:
        return (f"{where} is marked `<!-- replay: fails -->` but exited 0 after {elapsed:.1f}s. "
                f"Either the tool stopped reporting the error the block demonstrates, or the "
                f"directive is wrong.\n{tails}")
    if not block.must_fail and returncode != 0:
        return f"{where} exited {returncode} after {elapsed:.1f}s\n{tails}"
    return ""


def run_block(block: Block, script: str, sandbox: Path, project: Path) -> tuple[float, str]:
    """Run one block the way a reader pastes it. Returns (seconds, failure text)."""
    environment = dict(os.environ)
    environment.update({"SKILL": str(SKILL_ROOT), "PROJECT": str(project),
                        "GODOT_SKILL_CACHE": str(sandbox / "cache")})
    started = time.time()
    try:
        result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script],
                                capture_output=True, text=True, check=False, cwd=str(project),
                                env=environment, stdin=subprocess.DEVNULL, timeout=block.timeout)
    except subprocess.TimeoutExpired:
        return time.time() - started, (
            f"{block.doc}:{block.line} block {block.index} (under '{block.heading}') hung for "
            f"{block.timeout:.0f}s\n---- script ----\n{script}")
    elapsed = time.time() - started
    return elapsed, judge(block, script, result.returncode, result.stdout, result.stderr, elapsed)


def replay(doc: Doc, sandbox: Path, keep_going: bool) -> tuple[int, int, float, list[str]]:
    """Run every bash block of one doc in order.

    Returns (run, skipped, seconds, failures)."""
    project = sandbox / "project"
    needs_display = rendered_scenarios(doc, sandbox, project)
    run = skipped = 0
    seconds = 0.0
    failures: list[str] = []
    for block in doc.blocks:
        reason = blocked(block)
        if reason:
            print(f"      SKIP {doc.name} block {block.index}: {reason}")
            skipped += 1
            continue
        script = substitute(block.text, sandbox, project)
        # The block that *writes* a screenshot scenario runs anywhere; only the
        # one that runs it needs the framebuffer.
        commands = HEREDOC.sub("", script)
        wants_display = block.needs_display or any(name in commands for name in needs_display)
        if wants_display and not can_render():
            print(f"      SKIP {doc.name} block {block.index}: needs a rendered window "
                  f"(screenshot) and no display is available")
            skipped += 1
            continue
        elapsed, failure = run_block(block, script, sandbox, project)
        seconds += elapsed
        if failure:
            failures.append(failure)
            if not keep_going:
                raise BlockFailure(failure)
            print(f"      FAIL {doc.name} block {block.index} ({elapsed:.1f}s)")
            continue
        run += 1
    return run, skipped, seconds, failures


def test_every_doc_replays(book: list[Doc], keep: bool, keep_going: bool) -> int:
    root = Path(tempfile.mkdtemp(prefix="godot-reference-replay-"))
    template = root / "_template"
    failures: list[str] = []
    replayed: list[str] = []
    started_all = time.time()
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_help_examples import build_world  # noqa: PLC0415 - one build per run
        build_world(template)

        for doc in book:
            if not doc.blocks:
                continue
            sandbox = root / doc.name.replace(".md", "")
            sandbox.mkdir(parents=True)
            shutil.copytree(template, sandbox / "project")
            try:
                run, skipped, seconds, doc_failures = replay(doc, sandbox, keep_going)
            except BlockFailure as error:
                failures.append(str(error))
                break
            failures.extend(doc_failures)
            replayed.append(doc.name)
            status = "ok" if not doc_failures else "FAILED"
            print(f"  {status} {doc.name} {run}/{len(doc.blocks)} skipped={skipped} "
                  f"{seconds:.1f}s", flush=True)
    finally:
        if keep:
            print(f"kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    expected = [doc.name for doc in book if doc.blocks]
    print(f"\nReplayed {len(replayed)}/{len(expected)} docs in {time.time() - started_all:.1f}s")
    if failures:
        for failure in failures:
            print("\n" + failure)
        print(f"\n{len(failures)} block(s) failed.")
        return 1
    missed = [name for name in expected if name not in replayed]
    assert not missed, (
        f"these in-scope docs have bash blocks that were never replayed: {missed}. "
        f"Every doc with at least one bash block is in scope; there is no per-doc opt-out.")
    return 0


# --- CLI --------------------------------------------------------------------

def list_blocks(book: list[Doc]) -> None:
    sandbox, project = Path("/tmp/sandbox"), Path("/tmp/sandbox/project")
    for doc in book:
        if not doc.blocks:
            print(f"{doc.name}: no bash blocks")
            continue
        print(f"{doc.name}: {len(doc.blocks)} bash block(s)")
        screenshots = rendered_scenarios(doc, sandbox, project)
        for block in doc.blocks:
            commands = HEREDOC.sub("", substitute(block.text, sandbox, project))
            auto = " [display: screenshot scenario]" if (
                screenshots and any(name in commands for name in screenshots)) else ""
            mark = f"  <{block.directive}>" if block.directive else ""
            if block.skip_reason:
                mark += "" if blocked(block) else "  [runs here: this machine has the templates]"
            first = next((line for line in block.text.splitlines() if line.strip()), "")
            print(f"  {block.index:>3}. line {block.line:<5} {first[:96]}{mark}{auto}")


def main(argv: list[str]) -> int:
    only = [argv[index + 1] for index, value in enumerate(argv) if value == "--doc"]
    book = docs(only or None)

    directives = test_every_directive_is_well_formed(book)
    heredocs = test_every_heredoc_json_parses(book)
    test_no_placeholder_survives_substitution(book)
    test_no_block_needs_a_variable_from_another_block(book)
    test_a_script_that_never_loaded_is_a_failure()
    total = sum(len(doc.blocks) for doc in book)
    print(f"{total} bash blocks in {len([d for d in book if d.blocks])} docs: "
          f"{directives} well-formed directives, {heredocs} parseable JSON heredocs, "
          f"no unsubstituted placeholder, no block leaning on another block's variables, "
          f"and a block whose log says the script never loaded fails even at exit 0.")

    if "--list" in argv:
        list_blocks(book)
        return 0

    if shutil.which(GODOT_BIN) is None:
        print(f"SKIP test_reference_examples (no godot): {GODOT_BIN} is not on PATH; "
              f"ran the 4 static checks only.")
        return 0
    return test_every_doc_replays(book, "--keep" in argv, "--continue" in argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
