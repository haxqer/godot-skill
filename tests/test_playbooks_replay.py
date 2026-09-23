#!/usr/bin/env python3
"""Replay every playbook literally, the way a model following it would.

`references/playbooks.md` promises that each numbered section is a finished
recipe: copy its fenced ```bash blocks in order, substitute the two absolute
path placeholders, and the whole thing runs — including the Verify block. This
test is that promise, checked. It never holds a private copy of the commands: it
extracts them from the markdown, so a playbook that drifts from what the tools
actually do fails here rather than in a user's terminal.

Each section opens with a `**Requires.**` line naming the earlier sections it is
built on. The test builds the transitive chain from those declarations, replays
it into one fresh project — snapshotting shared prefixes, so Playbook 1 is built
once instead of twenty times — and then replays the section under test on top.
A section that needs more than it declares fails; the chain the test used is
asserted to be exactly the declared one.

Four cheap checks run without Godot (a broken placeholder or an unparseable
scenario is caught in milliseconds); the replay itself skips with a notice when
no `godot` is on PATH. Blocks that need a real framebuffer — a scenario with a
`screenshot` step — are named and skipped when no display is available; CI runs
under Xvfb, where they run for real.

Debugging aids, for a human chasing one failure:
    python3 tests/test_playbooks_replay.py --sections 5,6   # replay a subset
    python3 tests/test_playbooks_replay.py --keep           # keep the projects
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
PLAYBOOKS = SKILL_ROOT / "references/playbooks.md"
FIXTURE_ROOT = REPO_ROOT / "tests/fixtures/minimal_project"
RUN_SCENARIO = SKILL_ROOT / "scripts/debug/run_scenario.py"
GODOT_BIN = os.environ.get("GODOT_BIN", "godot")

# The two, and only two, substitutions a reader is told to make.
SKILL_PLACEHOLDER = "/absolute/path/to/godot"
PROJECT_PLACEHOLDER = "/absolute/path/to/project"
PLACEHOLDER_PREFIX = "/absolute/path/to"

# Generous: the slowest single block (Playbook 18's art pass) runs in seconds.
BLOCK_TIMEOUT = 300.0

HEREDOC = re.compile(r"cat > (\S+) <<'(\w+)'\n(.*?)\n\2\n", re.S)


# --- the markdown ----------------------------------------------------------

class Section:
    def __init__(self, number: int, title: str, body: str) -> None:
        self.number = number
        self.title = title
        self.body = body
        self.blocks = re.findall(r"^```bash\n(.*?)^```", body, re.S | re.M)

    @property
    def requires(self) -> list[int]:
        """The `**Requires.**` paragraph, as playbook numbers."""
        match = re.search(r"^\*\*Requires\.\*\*(.*?)(?:\n\n|\Z)", self.body, re.S | re.M)
        assert match, (
            f"playbook §{self.number} ({self.title}) has no `**Requires.**` line. Every "
            f"section must name the earlier sections it is built on, e.g. `**Requires.** §1, §2`")
        declaration = match.group(1)
        numbers = [int(value) for value in re.findall(r"§(\d+)", declaration)]
        assert numbers or declaration.strip().lower().startswith("nothing"), (
            f"playbook §{self.number}: `**Requires.**` must name §N sections or start with "
            f"'Nothing', got: {declaration.strip()[:120]}")
        for number in numbers:
            assert number < self.number, (
                f"playbook §{self.number} requires §{number}, which comes later in the file")
        assert len(numbers) == len(set(numbers)), f"playbook §{self.number} lists a §N twice"
        return numbers

    def heredocs(self) -> list[tuple[str, str, str]]:
        """(path, terminator, body) for every `cat > path <<'TAG'` in the section."""
        return [(m.group(1), m.group(2), m.group(3))
                for block in self.blocks for m in HEREDOC.finditer(block)]

    def __repr__(self) -> str:
        return f"§{self.number}"


def sections() -> dict[int, Section]:
    text = PLAYBOOKS.read_text(encoding="utf-8")
    heads = [(m.start(), int(m.group(1)), m.group(2))
             for m in re.finditer(r"^## (\d+)\. (.+)$", text, re.M)]
    assert len(heads) >= 22, f"expected at least 22 numbered playbooks, found {len(heads)}"
    tail = text.find("\n## When A Playbook Fails")
    assert tail > 0, "playbooks.md lost its 'When A Playbook Fails' trailer"
    ends = [head[0] for head in heads[1:]] + [tail]
    return {number: Section(number, title, text[start:end])
            for (start, number, title), end in zip(heads, ends)}


def substitute(text: str, project: Path) -> str:
    """The two placeholders are the only substitutions. Nothing else is touched:
    a block that needs another absolute path has to write it itself."""
    return (text
            .replace(SKILL_PLACEHOLDER, str(SKILL_ROOT))
            .replace(PROJECT_PLACEHOLDER, str(project)))


def chain_of(number: int, book: dict[int, Section], ordered: list[int] | None = None) -> list[int]:
    """Transitive prerequisites in declaration order, then the section itself."""
    chain = ordered if ordered is not None else []
    for prerequisite in book[number].requires:
        assert prerequisite in book, f"playbook §{number} requires missing §{prerequisite}"
        if prerequisite not in chain:
            chain_of(prerequisite, book, chain)
    if number not in chain:
        chain.append(number)
    return chain


# --- checks that need no Godot ---------------------------------------------

def test_every_playbook_declares_its_prerequisites(book: dict[int, Section]) -> dict[int, list[int]]:
    chains = {}
    for number in sorted(book):
        book[number].requires  # raises with the section number when it is missing
        chains[number] = chain_of(number, book)
    for number, chain in chains.items():
        assert chain[-1] == number, (number, chain)
        for position, member in enumerate(chain):
            missing = set(book[member].requires) - set(chain[:position])
            assert not missing, (
                f"playbook §{number}'s chain {chain} replays §{member} before its "
                f"prerequisites {sorted(missing)}")
    return chains


def test_no_placeholder_survives_substitution(book: dict[int, Section]) -> None:
    """`/absolute/path/to/player_scenario.json` is not a placeholder a reader can
    substitute — it is a file nobody was told to write. Only the documented two
    may appear in a bash block."""
    project = Path("/tmp/example-project")
    for section in book.values():
        for index, block in enumerate(section.blocks, 1):
            leftovers = re.findall(rf"{PLACEHOLDER_PREFIX}/\S*", substitute(block, project))
            assert not leftovers, (
                f"playbook §{section.number} block {index} still names "
                f"{sorted(set(leftovers))} after substituting the two placeholders. "
                f"Write the file from the playbook (a `cat > … <<'JSON'` heredoc) and "
                f"point the command at it under {PROJECT_PLACEHOLDER}/.")


def test_every_heredoc_json_parses(book: dict[int, Section]) -> None:
    """The scenarios, item resources and songs the playbooks write as heredocs are
    fed straight to a tool; a stray comma there fails at the far end of a
    two-minute chain."""
    checked = 0
    project = Path("/tmp/example-project")
    for section in book.values():
        for path, terminator, body in section.heredocs():
            if terminator != "JSON" and not path.endswith(".json"):
                continue
            try:
                json.loads(substitute(body, project))
            except json.JSONDecodeError as error:
                raise AssertionError(f"playbook §{section.number}: {path} is not valid JSON: {error}")
            checked += 1
    assert checked >= 10, f"only found {checked} JSON heredocs; did the convention change?"


def test_every_scenario_a_command_runs_is_written_by_the_playbook(book: dict[int, Section]) -> None:
    """`run_scenario.py PROJECT X.json` must be preceded, in the same section, by
    the block that writes X.json — the reader has no other copy of it."""
    project = Path("/tmp/example-project")
    for section in book.values():
        written = {substitute(path, project) for path, _, _ in section.heredocs()}
        for index, block in enumerate(section.blocks, 1):
            script = substitute(block, project)
            for match in re.finditer(r"run_scenario\.py\s+\S+\s+\\?\s*(\S+\.json)", script):
                assert match.group(1) in written, (
                    f"playbook §{section.number} block {index} runs {match.group(1)}, which no "
                    f"block in that section writes. Scenarios are written with "
                    f"`cat > … <<'JSON'`, not shown as a bare ```json block.")


# --- the replay ------------------------------------------------------------

_DISPLAY: dict[str, bool] = {}


def can_render() -> bool:
    """Screenshot steps need a real framebuffer. Probe once, with the same tool
    the playbooks use, rather than guessing from environment variables."""
    if "ok" not in _DISPLAY:
        root = Path(tempfile.mkdtemp(prefix="godot-playbook-probe-"))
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


def rendered_scenarios(section: Section, project: Path) -> set[str]:
    """Scenario files this section writes whose steps include a `screenshot`."""
    return {substitute(path, project)
            for path, terminator, body in section.heredocs()
            if terminator == "JSON" and '"screenshot"' in substitute(body, project)}


class BlockFailure(AssertionError):
    pass


def replay(section: Section, project: Path) -> tuple[float, int]:
    """Run every bash block of one section in order. Returns (seconds, skipped)."""
    assert section.blocks, f"playbook §{section.number} has no bash blocks to replay"
    needs_display = rendered_scenarios(section, project)
    total = 0.0
    skipped = 0
    for index, block in enumerate(section.blocks, 1):
        script = substitute(block, project)
        # The block that *writes* a screenshot scenario runs anywhere; only the
        # one that runs it needs the framebuffer.
        runs = HEREDOC.sub("", script)
        if needs_display and any(name in runs for name in needs_display) and not can_render():
            print(f"      SKIP §{section.number} block {index}: needs a rendered window "
                  f"(screenshot step) and no display is available")
            skipped += 1
            continue
        started = time.time()
        try:
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script],
                                    capture_output=True, text=True, check=False, cwd=str(project),
                                    stdin=subprocess.DEVNULL, timeout=BLOCK_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise BlockFailure(
                f"playbook §{section.number} ({section.title}) block {index} of "
                f"{len(section.blocks)} hung for {BLOCK_TIMEOUT:.0f}s\n"
                f"---- script ----\n{script}")
        elapsed = time.time() - started
        if result.returncode != 0:
            raise BlockFailure(
                f"playbook §{section.number} ({section.title}) block {index} of "
                f"{len(section.blocks)} exited {result.returncode} after {elapsed:.1f}s\n"
                f"---- script ----\n{script}\n"
                f"---- stdout tail ----\n{result.stdout[-2000:]}\n"
                f"---- stderr tail ----\n{result.stderr[-2000:]}")
        total += elapsed
    return total, skipped


def test_every_playbook_replays(book: dict[int, Section], chains: dict[int, list[int]],
                                wanted: list[int], keep: bool) -> int:
    root = Path(tempfile.mkdtemp(prefix="godot-playbook-replay-"))
    project = root / "project"
    snapshots = root / "snapshots"
    snapshots.mkdir()
    # Only a prefix some other chain reuses is worth the copy.
    shared = {tuple(chains[number][:length])
              for number in wanted for length in range(1, len(chains[number]))}

    timings: list[tuple[int, float, int, int]] = []
    failure = ""
    started_all = time.time()
    number = 0
    chain: list[int] = []
    try:
        for number in wanted:
            chain = chains[number]
            start = 0
            for length in range(len(chain) - 1, 0, -1):
                snapshot = snapshots / key_of(chain[:length])
                if snapshot.is_dir():
                    shutil.rmtree(project, ignore_errors=True)
                    shutil.copytree(snapshot, project)
                    start = length
                    break
            else:
                shutil.rmtree(project, ignore_errors=True)
                project.mkdir(parents=True)

            replayed = list(chain[:start])
            seconds = 0.0
            skips = 0
            for position in range(start, len(chain)):
                member = book[chain[position]]
                elapsed, member_skips = replay(member, project)
                replayed.append(member.number)
                if position == len(chain) - 1:
                    seconds, skips = elapsed, member_skips
                else:
                    print(f"      (prerequisite §{member.number} replayed in {elapsed:.1f}s)")
                prefix = tuple(chain[:position + 1])
                if prefix in shared and not (snapshots / key_of(prefix)).is_dir():
                    shutil.copytree(project, snapshots / key_of(prefix))

            assert replayed == chain, (
                f"playbook §{number} was replayed on top of {replayed}, not the declared "
                f"chain {chain}")
            timings.append((number, seconds, len(book[number].blocks), skips))
            note = f", {skips} block(s) skipped (no display)" if skips else ""
            print(f"  ok §{number} {book[number].title}: {len(book[number].blocks)} blocks, "
                  f"chain {'+'.join(str(m) for m in chain[:-1]) or 'none'}, "
                  f"{seconds:.1f}s{note}", flush=True)
    except BlockFailure as error:
        failure = (f"FAILED while replaying chain {'+'.join(str(m) for m in chain)} "
                   f"for playbook §{number}:\n\n{error}")
    finally:
        if keep:
            print(f"kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    print(f"\nReplayed {len(timings)}/{len(wanted)} playbooks in {time.time() - started_all:.1f}s")
    for number, seconds, blocks, skips in timings:
        print(f"  §{number:<3} {blocks:>2} blocks {seconds:>6.1f}s"
              + (f"  ({skips} skipped)" if skips else ""))
    if failure:
        print("\n" + failure)
        return 1
    return 0


def key_of(chain: tuple[int, ...] | list[int]) -> str:
    return "-".join(str(number) for number in chain)


def main(argv: list[str]) -> int:
    book = sections()
    chains = test_every_playbook_declares_its_prerequisites(book)
    test_no_placeholder_survives_substitution(book)
    test_every_heredoc_json_parses(book)
    test_every_scenario_a_command_runs_is_written_by_the_playbook(book)
    print(f"{len(book)} playbooks declare their prerequisites, write every scenario they run, "
          f"and leave no unsubstituted placeholder.")

    if shutil.which(GODOT_BIN) is None:
        print("SKIP: godot is not on PATH; skipping the playbook replay itself.")
        return 0

    wanted = sorted(book)
    if "--sections" in argv:
        wanted = [int(value) for value in argv[argv.index("--sections") + 1].split(",")]
    return test_every_playbook_replays(book, chains, wanted, "--keep" in argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
