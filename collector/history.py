"""Monthly PR counts for the months the collector does not read PR by PR.

The collector keeps the last 13 weeks of closed PRs, each with its review
history. A monthly chart reaches back a year, and reading every closed PR of
a year for three counts would cost more than everything else together. The
search API answers a count per month in one request, so that is what is used.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .github import GitHubClient, GitHubError

MONTHS = 12
# The search API allows 30 requests a minute; 36 are made in a row.
SEARCH_PAUSE_SECONDS = 2.1
KINDS = {
    "created": "is:pr created:{first}..{last}",
    "merged": "is:pr merged:{first}..{last}",
    "closed": "is:pr is:unmerged closed:{first}..{last}",
}


def month_ranges(now_ms: int, months: int = MONTHS) -> list[dict]:
    """The last ``months`` calendar months in UTC, oldest first.

    Each has the label shown on the page and its first and last day as
    ``YYYY-MM-DD``; the current month ends today.
    """
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
    first_of_month = today.replace(day=1)
    oldest = first_of_month
    for _ in range(months - 1):
        oldest = (oldest - timedelta(days=1)).replace(day=1)
    ranges, first = [], oldest
    while len(ranges) < months:
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        ranges.append({"m": first.strftime("%Y-%m"), "first": first.isoformat(), "last": min(last, today).isoformat()})
        first = last + timedelta(days=1)
    return ranges


def monthly_flow(client: GitHubClient, now_ms: int, log) -> list[dict]:
    """PRs created, merged and closed without a merge, per month."""
    months = []
    for index, month in enumerate(month_ranges(now_ms)):
        row = {"m": month["m"]}
        for kind, pattern in KINDS.items():
            if index or kind != "created":
                time.sleep(SEARCH_PAUSE_SECONDS)
            row[kind] = client.search_count(f"repo:{client.owner}/{client.repo} " + pattern.format(**month))
        months.append(row)
    log("monthly counts: %s", ", ".join(f"{m['m']} {m['created']}/{m['merged']}/{m['closed']}" for m in months[-3:]))
    return months
