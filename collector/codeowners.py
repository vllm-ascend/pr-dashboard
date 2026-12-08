"""CODEOWNERS parsing and owner resolution, with the merge gate's semantics.

The parsing and matching rules are copied from the repository's merge gate
(``.github/workflows/scripts/codeowner_gate.py`` in vllm-project/vllm-ascend,
Apache-2.0, https://github.com/vllm-project/vllm-ascend/blob/main/LICENSE): the dashboard answers
"who should review this" exactly the way the gate does. Section names (the
``# name`` comment lines) are an addition used only for grouping on the
dashboard.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

# Comment lines longer than this are prose, not a section title.
SECTION_TITLE_MAX_CHARS = 60
UNSECTIONED = "未分区"


@dataclass
class Rule:
    """One CODEOWNERS entry (active, TODO, or SKIP)."""

    pattern: str  # without leading '/', trailing '/' stripped
    owners: list[str] = field(default_factory=list)  # lower-case logins, without '@'
    status: str = "active"  # active | todo | skip
    line: int = 0
    section: str = ""


def _normalize_pattern(raw: str) -> str:
    return raw.lstrip("/").rstrip("/")


def _is_section_title(comment_body: str, line_number: int) -> bool:
    """Whether a comment line names the section of the rules below it.

    Per-rule notes in this file quote the path they talk about, so a comment
    that starts with ``/`` is a note. The very first comment links to the
    CODEOWNERS documentation.
    """
    if not comment_body or len(comment_body) > SECTION_TITLE_MAX_CHARS:
        return False
    if comment_body.startswith("/") or "help.github.com" in comment_body:
        return False
    return True


def parse_codeowners(text: str) -> list[Rule]:
    """Parse CODEOWNERS content into rules, honoring TODO/SKIP comment markers.

    Every rule also records the section title in effect at its line, so a
    changed CODEOWNERS is picked up by simply parsing the new file.
    """
    rules: list[Rule] = []
    section = UNSECTIONED
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        comment_body = stripped[1:].strip() if stripped.startswith("#") else ""
        if comment_body.startswith("TODO(owner):"):
            todo_parts = comment_body[len("TODO(owner):") :].split()
            pattern = _normalize_pattern(todo_parts[0])
            owners: list[str] = []
            # Optional rule line follows: "# /path @owner1 @owner2"
            if i + 1 < len(lines):
                nxt = lines[i + 1].strip()
                if nxt.startswith("# /"):
                    parts = nxt[2:].split()
                    owners = [_owner(p) for p in parts[1:] if p.startswith("@")]
            rules.append(Rule(pattern, owners, "todo", i + 1, section))
            i += 2
            continue
        if comment_body.startswith("SKIP(owner):"):
            pattern = _normalize_pattern(comment_body[len("SKIP(owner):") :].strip())
            rules.append(Rule(pattern, [], "skip", i + 1, section))
            i += 1
            continue
        if not stripped or stripped.startswith("#"):
            if _is_section_title(comment_body, i + 1):
                section = comment_body
            i += 1
            continue
        parts = stripped.split()
        owners = [_owner(p) for p in parts[1:] if p.startswith("@")]
        rules.append(Rule(_normalize_pattern(parts[0]), owners, "active", i + 1, section))
        i += 1
    return rules


def _owner(raw: str) -> str:
    # CODEOWNERS entries may carry a doubled '@' by mistake; the gate strips all of them.
    return raw.lstrip("@").lower()


def pattern_matches(pattern: str, path: str) -> bool:
    """CODEOWNERS matching: gitignore-style prefix for dirs, fnmatch for globs.

    A ``*`` never crosses a path separator (gitignore semantics), so
    ``ops/*.py`` matches ``ops/foo.py`` but not ``ops/sub/foo.py``.
    """
    if "*" in pattern:
        pat_parts = pattern.split("/")
        path_parts = path.split("/")
        if len(pat_parts) != len(path_parts):
            return False
        return all(fnmatch.fnmatch(p, g) for p, g in zip(path_parts, pat_parts))
    return path == pattern or path.startswith(pattern + "/")


def resolve_owners(rules: list[Rule], path: str) -> tuple[list[str], bool]:
    """Owners responsible for ``path``.

    Returns ``(owners, skipped)``. Owners of EVERY matching active rule are
    unioned: a parent module owner also covers its submodules, so a more
    specific rule adds owners rather than replacing them.

    - one approval from any owner satisfies the approval gate;
    - a pending "changes requested" from any owner blocks the file;
    - a matching ``SKIP(owner)`` rule is the last word on its subtree -
      deliberately unowned, neither approval nor veto applies.
      ``TODO(owner)`` fills owners only when no active rule with owners
      matched and no SKIP overrode the subtree.
    """
    owners: list[str] = []
    skipped = False
    for rule in rules:
        if not pattern_matches(rule.pattern, path):
            continue
        if rule.status == "skip":
            owners = []
            skipped = True
        elif rule.status == "active" and rule.owners:
            for o in rule.owners:
                if o not in owners:
                    owners.append(o)
            skipped = False
        elif rule.status == "todo" and not owners and not skipped:
            owners = list(rule.owners)
    return owners, skipped


def owners_ignoring_waivers(rules: list[Rule], path: str) -> list[str]:
    """Owners of ``path`` going by the active rules alone.

    GitHub does not read the ``SKIP(owner)`` markers: it still asks these
    owners to review a change to the path, although the gate needs nobody's
    approval for it.
    """
    owners: list[str] = []
    for rule in rules:
        if rule.status == "active" and rule.owners and pattern_matches(rule.pattern, path):
            for owner in rule.owners:
                if owner not in owners:
                    owners.append(owner)
    return owners


def section_of(rules: list[Rule], path: str) -> str:
    """Section of the most specific active rule with owners that matches ``path``."""
    found = ""
    for rule in rules:
        if rule.status == "active" and rule.owners and pattern_matches(rule.pattern, path):
            found = rule.section
    return found


def rule_counts(rules: list[Rule]) -> dict[str, int]:
    """How many active rules list each owner."""
    counts: dict[str, int] = {}
    for rule in rules:
        if rule.status != "active":
            continue
        for owner in rule.owners:
            counts[owner] = counts.get(owner, 0) + 1
    return counts


def section_owners(rules: list[Rule]) -> dict[str, list[str]]:
    """Owners of each section, in CODEOWNERS order."""
    sections: dict[str, list[str]] = {}
    for rule in rules:
        if rule.status != "active" or not rule.owners:
            continue
        owners = sections.setdefault(rule.section, [])
        for owner in rule.owners:
            if owner not in owners:
                owners.append(owner)
    return sections


def owner_spellings(text: str) -> dict[str, str]:
    """How each owner login is spelled in the active rules, keyed by lower-case login."""
    spellings: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for token in stripped.split()[1:]:
            if token.startswith("@"):
                spellings.setdefault(_owner(token), token.lstrip("@"))
    return spellings
