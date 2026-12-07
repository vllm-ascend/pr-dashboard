"""The maintainer roster: the Committers table of contributors.md.

The roster is re-read from the default branch on every collection run, so
people added to or removed from the table show up on the next update without
any change to this code.
"""
from __future__ import annotations

import re

# ``[@login](https://github.com/login)``; the link target must repeat the login
# so a "thanks @someone" link in prose cannot be mistaken for a row.
LOGIN_LINK = re.compile(r"\[@([A-Za-z0-9-]+)\]\(\s*https?://github\.com/\1/?\s*\)", re.IGNORECASE)
TABLE_HEADING = re.compile(r"^##\s+committers\s*$", re.IGNORECASE)
NEXT_HEADING = re.compile(r"^##\s+")


def _committers_section(markdown: str) -> str:
    lines: list[str] = []
    inside = False
    for line in markdown.splitlines():
        if TABLE_HEADING.match(line):
            inside = True
            continue
        if inside:
            # "## Emeritus Committers" and everything after it is another table.
            if NEXT_HEADING.match(line):
                break
            lines.append(line)
    if not inside:
        raise ValueError("contributors.md has no '## Committers' section")
    return "\n".join(lines)


def parse_committers(markdown: str) -> list[str]:
    """GitHub logins of the Committers table, spelled as in the file, in file order.

    GitHub logins are case-insensitive; the caller lower-cases them to use
    as keys and keeps this spelling for display.
    """
    logins: list[str] = []
    for login in LOGIN_LINK.findall(_committers_section(markdown)):
        if login.lower() not in {seen.lower() for seen in logins}:
            logins.append(login)
    if not logins:
        raise ValueError("the Committers table lists nobody")
    return logins
