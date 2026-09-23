#!/usr/bin/env python3
"""Manifest guard for SKILL.md's frontmatter and the OpenAI agent manifest.

The frontmatter is the only part of this repo a host reads before it decides
whether to load the skill at all, and it is the easiest thing to break without
anyone noticing:

- the `description` used to be exactly 1024 characters but 1030 UTF-8 bytes
  (three em dashes). Hosts cap it at 1024 - a byte-counting host rejects that
  outright, and on a character-counting host the very next word pushed it over.
  This test holds the value to 1000 bytes so there is room to edit it;
- a `: ` or a ` #` inside a plain YAML scalar silently changes what the host
  parses, or makes the whole block fail to parse, and nothing else here looks;
- a description that quietly drops a trigger word (`.tscn`, `shaders`, `lint`,
  `no vision`) stops the skill being picked for exactly the work it can do -
  the keyword list below is what makes such an edit fail instead of ship;
- SKILL.md's body points at reference docs, scripts and templates by relative
  path, and `op_examples.json`'s `see` values point at headings; a renamed file
  or heading turns those into dead ends for the next reader.

Pure file reads: no Godot, no network, so this test never skips.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = REPO_ROOT / "skill/godot"
SKILL_MD = SKILL_ROOT / "SKILL.md"
AGENTS_YAML = SKILL_ROOT / "agents/openai.yaml"
CATALOG = SKILL_ROOT / "scripts/core/op_examples.json"
PACKAGER = REPO_ROOT / "scripts/package_skill.sh"

# Hosts cap the description at 1024; the budget keeps real headroom for edits
# and is measured in BYTES, because a byte-counting host is the strict one.
DESCRIPTION_BYTE_BUDGET = 1000
NAME_RE = re.compile(r"^[a-z0-9-]+$")
NAME_MAX = 64
# A YAML plain scalar may not begin with any of these.
YAML_INDICATORS = "-?:,[]{}#&*!|>'\"%@`"
REQUIRED_PHRASE = "Use when Codex needs to"

# Locked in from the description this repo shipped. Every one of these is a
# reason a host should route work here; losing one is a silent capability loss.
TRIGGER_KEYWORDS = (
    "Godot", "4.7", "scaffold", "inspect", "edit", "headlessly",
    "tileset", "ASCII", "themes", "animation", "audio", "custom Resources",
    "collision", "navmesh", "shaders", "export preset",
    "pixel art", "sound effects", "looping music",
    "API", "lint", "Godot 3", "un-inferable :=", "node paths", "input actions",
    "res://", "node warnings", "move files",
    "unit-test", "smoke-run", "input fuzzing", "debug", "export",
    "node trees", "UI layout", "2D/3D", "read-backs", "no vision", "hearing",
    ".gd", ".tscn", ".tres", ".gdshader",
    "migrate", "reorganize", "validate", "test",
)

# Paths SKILL.md's body may name. A match that is preceded by a quote is a path
# inside the *user's* Godot project (a JSON payload value such as
# "script_path":"scripts/menu_controller.gd"), not a file in this payload.
PAYLOAD_PATH_RE = re.compile(
    r"references/[\w./-]+\.md"
    r"|scripts/[\w./-]+\.(?:py|gd|sh)"
    r"|templates/[\w./-]+\.(?:gd|gdshader|tscn|tres)"
    r"|agents/[\w.-]+\.yaml"
)
HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$", re.MULTILINE)


# --- helpers ---------------------------------------------------------------


def frontmatter_lines() -> list[str]:
    """The raw lines between the opening `---` and the closing `---`."""
    lines = SKILL_MD.read_text(encoding="utf-8").split("\n")
    assert lines and lines[0] == "---", (
        f"{SKILL_MD} must start with `---` on line 1, found {lines[0]!r}" if lines
        else f"{SKILL_MD} is empty")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise AssertionError(f"{SKILL_MD} has no closing `---` for its frontmatter")
    return lines[1:end]


def frontmatter() -> dict[str, str]:
    """A deliberately tiny `key: value` parser - the same one a host can use."""
    parsed: dict[str, str] = {}
    for index, line in enumerate(frontmatter_lines(), start=2):
        assert line.strip(), f"blank line {index} inside the frontmatter block"
        assert line == line.lstrip(), f"indented frontmatter line {index}: {line!r}"
        key, sep, value = line.partition(": ")
        assert sep, f"frontmatter line {index} is not `key: value`: {line!r}"
        assert key not in parsed, f"duplicate frontmatter key: {key}"
        parsed[key] = value
    return parsed


def description() -> str:
    return frontmatter()["description"]


def skill_body() -> str:
    raw = SKILL_MD.read_text(encoding="utf-8")
    return raw.split("\n---\n", 1)[1] if "\n---\n" in raw else raw


def slugify(heading: str) -> str:
    """GitHub-style anchor: lowercase, spaces to hyphens, drop the rest."""
    text = heading.strip().lower().replace(" ", "-")
    return "".join(char for char in text if re.match(r"[a-z0-9\-_]", char))


def yaml_interface() -> dict[str, str]:
    """Parse agents/openai.yaml's `interface:` block - quoted one-liners only."""
    lines = [line for line in AGENTS_YAML.read_text(encoding="utf-8").split("\n")
             if line.strip() and not line.lstrip().startswith("#")]
    assert lines and lines[0] == "interface:", (
        f"{AGENTS_YAML} must start with `interface:`, found {lines[0]!r}" if lines
        else f"{AGENTS_YAML} is empty")
    entry_re = re.compile(r'^  ([a-z_]+): "([^"\\]*)"$')
    fields: dict[str, str] = {}
    for line in lines[1:]:
        match = entry_re.match(line)
        assert match, (
            f"{AGENTS_YAML}: every interface field must be a double-quoted "
            f"single-line string indented two spaces, found {line!r}")
        key, value = match.group(1), match.group(2)
        assert key not in fields, f"{AGENTS_YAML}: duplicate field {key}"
        fields[key] = value
    return fields


# --- tests -----------------------------------------------------------------


def test_frontmatter_is_exactly_name_and_description() -> None:
    """Catches a stray, misspelled, duplicated or blank-separated frontmatter key,
    and a frontmatter block that was never closed."""
    lines = frontmatter_lines()
    assert lines, "the frontmatter block is empty"
    keys = [line.partition(":")[0] for line in lines]
    assert keys == ["name", "description"], (
        f"frontmatter must carry exactly `name` then `description`, found {keys}")
    parsed = frontmatter()
    assert set(parsed) == {"name", "description"}, sorted(parsed)


def test_name_is_the_lowercase_directory_name() -> None:
    """Catches a `name` that no longer matches skill/godot/, or one a host would
    reject (uppercase, spaces, punctuation, over-long)."""
    name = frontmatter()["name"]
    assert NAME_RE.match(name), f"name must be lowercase letters, digits and hyphens: {name!r}"
    assert len(name) <= NAME_MAX, f"name is {len(name)} chars, over {NAME_MAX}: {name!r}"
    assert name == "godot", f"name must stay `godot`, found {name!r}"
    assert name == SKILL_MD.parent.name, (
        f"name {name!r} does not match the payload directory {SKILL_MD.parent.name!r}")


def test_description_is_a_safe_plain_yaml_scalar() -> None:
    """Catches the 1030-byte/1024-char overflow that hosts truncate or reject, a
    non-ASCII character that costs extra bytes, and the `: ` / ` #` / leading
    indicator sequences that break (or silently re-parse) a plain scalar."""
    value = description()
    size = len(value.encode("utf-8"))
    assert "\n" not in value and "\r" not in value, "description must be one line"
    assert size <= DESCRIPTION_BYTE_BUDGET, (
        f"description is {size} bytes ({len(value)} chars), over the "
        f"{DESCRIPTION_BYTE_BUDGET}-byte budget (hosts cap at 1024); "
        f"trim it. Tail: ...{value[-60:]!r}")
    assert value.isascii(), (
        "description must be ASCII - non-ASCII characters cost extra bytes: "
        f"{sorted(set(char for char in value if not char.isascii()))}")
    assert ": " not in value, (
        "`: ` ends a YAML plain scalar; use `,` or ` - ` instead. Near: "
        f"{value[max(0, value.find(': ') - 30):value.find(': ') + 30]!r}")
    assert " #" not in value, (
        "` #` starts a YAML comment inside a plain scalar. Near: "
        f"{value[max(0, value.find(' #') - 30):value.find(' #') + 30]!r}")
    assert value == value.strip(), f"description has leading/trailing whitespace: {value!r}"
    assert value[0] not in YAML_INDICATORS, (
        f"description starts with the YAML indicator {value[0]!r}, which needs quoting")


def test_description_keeps_every_trigger_keyword() -> None:
    """Catches a rewrite that tightens the wording but drops a capability the
    skill still has - the host then never routes that work here."""
    value = description()
    assert REQUIRED_PHRASE in value, (
        f"description must keep the trigger sentence starting {REQUIRED_PHRASE!r}")
    missing = [keyword for keyword in TRIGGER_KEYWORDS if keyword not in value]
    assert not missing, f"description dropped trigger keywords: {missing}"


def test_description_needs_no_yaml_quoting() -> None:
    """Catches a description that only survives because something quoted or
    folded it: the tiny `key: value` parser must hand back the raw text."""
    raw = [line for line in frontmatter_lines() if line.startswith("description: ")]
    assert len(raw) == 1, f"expected exactly one `description: ` line, found {len(raw)}"
    literal = raw[0][len("description: "):]
    assert description() == literal, "parsed description differs from the raw line text"
    assert not (literal.startswith(('"', "'")) and literal.endswith(('"', "'"))), (
        f"description is quoted, so it is no longer a plain scalar: {literal[:40]!r}...")


def test_openai_agent_manifest_stays_a_one_line_interface() -> None:
    """Catches a missing or reshaped agents/openai.yaml: a wrapped or unquoted
    value, a one-liner that grew into a paragraph, or a default prompt that
    stopped naming $godot."""
    assert AGENTS_YAML.is_file(), f"missing {AGENTS_YAML}"
    fields = yaml_interface()
    assert set(fields) == {"display_name", "short_description", "default_prompt"}, sorted(fields)
    short = fields["short_description"]
    assert 0 < len(short) <= 120, f"short_description is {len(short)} chars, over 120: {short!r}"
    assert fields["display_name"].strip(), "display_name is empty"
    assert "$godot" in fields["default_prompt"], (
        f"default_prompt must name $godot: {fields['default_prompt']!r}")


def test_every_payload_path_skill_md_mentions_exists() -> None:
    """Catches a reference doc, script or template that SKILL.md still points at
    after it was renamed, moved or deleted."""
    body = skill_body()
    offenders = []
    for match in PAYLOAD_PATH_RE.finditer(body):
        before = body[match.start() - 1] if match.start() else ""
        if before in ('"', "'"):
            continue  # a path inside the user's project, quoted in a JSON payload
        relative = match.group(0).rstrip(".,;:`")
        if not (SKILL_ROOT / relative).exists():
            offenders.append(relative)
    assert not offenders, (
        f"SKILL.md points at payload files that do not exist: {sorted(set(offenders))}")


def test_every_reference_doc_is_mentioned_in_skill_md() -> None:
    """Catches an orphaned reference doc: one that ships in the payload but that
    SKILL.md never sends the reader to, so nobody ever opens it."""
    body = skill_body()
    orphans = sorted(path.name for path in (SKILL_ROOT / "references").glob("*.md")
                     if f"references/{path.name}" not in body)
    assert not orphans, (
        f"reference docs never mentioned in SKILL.md: {orphans}")


def test_op_example_see_pointers_resolve() -> None:
    """Catches a `see` pointer in op_examples.json left behind by a renamed doc
    or a reworded heading - `help` would send the caller nowhere."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    offenders = []
    checked = 0
    for op_name, entry in catalog.items():
        if not isinstance(entry, dict) or not entry.get("see"):
            continue
        checked += 1
        pointer = entry["see"]
        file_part, _, anchor = pointer.partition("#")
        target = SKILL_ROOT / file_part
        if not target.is_file():
            offenders.append(f"{op_name}: {pointer} (no such file)")
            continue
        if not anchor:
            continue
        slugs = {slugify(heading) for heading
                 in HEADING_RE.findall(target.read_text(encoding="utf-8"))}
        if anchor not in slugs:
            offenders.append(f"{op_name}: {pointer} (no heading slugifies to #{anchor})")
    assert checked, f"{CATALOG} carries no `see` pointers - did the catalog change shape?"
    assert not offenders, "dead `see` pointers:\n  " + "\n  ".join(offenders)


def test_package_payload_carries_the_manifest_files() -> None:
    """Catches a release archive that would ship without the frontmatter or the
    agent manifest - a skill a host cannot load or describe."""
    for path in (SKILL_MD, AGENTS_YAML):
        assert path.is_file(), f"missing {path}"
        assert path.stat().st_size > 0, f"empty file would be packaged: {path}"
    assert PACKAGER.is_file(), f"missing {PACKAGER}"
    packager = PACKAGER.read_text(encoding="utf-8")
    assert 'skill_root="$repo_root/skill/godot"' in packager, (
        f"{PACKAGER} no longer stages skill/godot; this guard is checking the wrong tree")
    assert 'cp -R "$skill_root"/. "$stage_root"/' in packager, (
        f"{PACKAGER} no longer copies the whole payload, so SKILL.md and "
        "agents/openai.yaml may not ship")


def main() -> None:
    tests = [value for key, value in sorted(globals().items())
             if key.startswith("test_") and callable(value)]
    failures = []
    for test in tests:
        try:
            test()
        except AssertionError as error:
            failures.append((test.__name__, str(error)))
    for name, message in failures:
        print(f"FAIL {name}: {message}")
    if failures:
        print(f"{len(failures)} of {len(tests)} skill-manifest tests failed.")
        sys.exit(1)
    print(f"All {len(tests)} skill-manifest tests passed.")


if __name__ == "__main__":
    main()
