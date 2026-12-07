"""Aggregate numbers for the dashboard: the scope funnel, the weekly flow and the two people tables.

Every function takes plain records and an epoch ``now``, so the outputs are
reproducible from a saved state and testable without network access.
"""
from __future__ import annotations

from . import model
from .model import MS_PER_DAY, MS_PER_HOUR, iso_ms, ms_iso

WINDOWS = (7, 30, 90)
WEEKS = 13
# A PR counts when it is open, not a draft, at most this old, and mergeable.
SCOPE_DAYS = 90


def median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) >> 1
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def in_scope(pr: dict, cutoff_ms: int) -> bool:
    return (
        not pr["draft"]
        and pr.get("mergeable") == "MERGEABLE"
        and (iso_ms(pr["created"]) or 0) >= cutoff_ms
    )


def scope_counts(light: list[dict], cutoff_ms: int, counted: int) -> dict:
    """How the open PRs split into counted and excluded.

    The exclusions apply in order: drafts first, then age, then conflicts,
    so the four numbers add up to the open total.
    """
    old = conflict = unknown = 0
    for pr in light:
        if pr["draft"]:
            continue
        if (iso_ms(pr["created"]) or 0) < cutoff_ms:
            old += 1
            continue
        if pr.get("mergeable") == "CONFLICTING":
            conflict += 1
        elif pr.get("mergeable") != "MERGEABLE":
            unknown += 1
    return {
        "open": len(light),
        "draft": sum(1 for pr in light if pr["draft"]),
        "old": old,
        "conflict": conflict,
        "unknown": unknown,
        "counted": counted,
    }


def weekly_flow(starts: list[int], light: list[dict], closed: list[dict]) -> list[dict]:
    """PRs opened, merged and closed without merge per calendar week."""
    bins = [{"d": ms_iso(start), "created": 0, "merged": 0, "closed": 0} for start in starts]

    def add(value: str | None, key: str) -> None:
        moment = iso_ms(value)
        if moment is None:
            return
        index = model.week_index(moment, starts)
        if index is not None:
            bins[index][key] += 1

    for pr in light:
        add(pr["created"], "created")
    for pr in closed:
        add(pr["created"], "created")
        if pr.get("merged"):
            add(pr["merged"], "merged")
        else:
            add(pr.get("closed"), "closed")
    return bins


def zero_pending() -> dict:
    return {"total": 0, "owner": 0, "sole": 0, "recheck": 0, "requested": 0, "oldest": 0}


def pending_stats(prs: list[dict]) -> dict[str, dict]:
    """Per person: how many counted PRs wait for them, and why."""
    out: dict[str, dict] = {}
    for pr in prs:
        for login, why in pr["pending"].items():
            counts = out.setdefault(login, zero_pending())
            counts["total"] += 1
            waits_for_approval = "owner" in why or "owner_sole" in why
            if waits_for_approval:
                counts["owner"] += 1
                counts["oldest"] = max(counts["oldest"], pr["ageDays"])
            if "owner_sole" in why:
                counts["sole"] += 1
            if "recheck" in why:
                counts["recheck"] += 1
            if "requested" in why:
                counts["requested"] += 1
    return out


def owner_stats(prs: list[dict], rule_counts: dict[str, int], maintainers: list[str]) -> list[dict]:
    """One row per CODEOWNERS owner: rules, counted PRs in their area, and whether they responded."""
    rows = {
        login: {"login": login, "rules": count, "isM": login in maintainers, "touched": 0, "responded": 0, "_latency": []}
        for login, count in rule_counts.items()
    }
    for pr in prs:
        for owner in pr["owners"]:
            row = rows.get(owner)
            if row is None:
                continue
            row["touched"] += 1
            mine = [review for review in pr["reviews"] if review["who"] == owner]
            if mine:
                row["responded"] += 1
                row["_latency"].append((mine[0]["t"] - pr["createdAt"]) / MS_PER_HOUR)
    for row in rows.values():
        row["resp"] = median(row.pop("_latency"))
    # Most rules first, as on the dashboard's default sort.
    return sorted(rows.values(), key=lambda row: (-row["rules"], row["login"]))


def _new_activity() -> dict:
    return {
        "wk": [0] * WEEKS,
        "win": {days: {"reviews": 0, "ap": 0, "cr": 0, "sub": 0, "inline": 0, "merges": 0} for days in WINDOWS},
    }


def activity(records: list[dict], maintainers: list[str], now: int, starts: list[int]) -> dict[str, dict]:
    """Review and merge activity per maintainer, for the 7/30/90-day windows and the last 13 weeks.

    ``records`` are open and closed PRs alike. A review by the PR author is
    the author replying in a comment thread, not a review, and is skipped.
    """
    stats = {login: _new_activity() for login in maintainers}
    first_review: dict[tuple[str, int], int] = {}
    created_of: dict[int, int] = {}
    # PRs whose stored reviews do not reach back to the first one: the earliest
    # stored review is then not a first response, and no latency is derived.
    incomplete: set[int] = set()

    for pr in records:
        number = pr["n"]
        author = (pr.get("author") or "").lower()
        created_of[number] = iso_ms(pr["created"]) or now
        if not pr.get("full"):
            incomplete.add(number)
        for raw in pr["reviews"]:
            login = raw[model.R_WHO]
            if not model.is_human(login, raw[model.R_KIND]):
                continue
            login = login.lower()
            if login == author or login not in stats:
                continue
            if raw[model.R_STATE] not in model.COUNTED_REVIEW_STATES:
                continue
            at = iso_ms(raw[model.R_AT])
            if at is None:
                continue
            entry = stats[login]
            key = (login, number)
            if key not in first_review or at < first_review[key]:
                first_review[key] = at
            week = model.week_index(at, starts)
            if week is not None:
                entry["wk"][week] += 1
            inline = raw[model.R_INLINE] or 0
            substantive = inline > 0 or (raw[model.R_BODY] or 0) > 0
            for days in WINDOWS:
                if at >= now - days * MS_PER_DAY:
                    window = entry["win"][days]
                    window["reviews"] += 1
                    if raw[model.R_STATE] == "APPROVED":
                        window["ap"] += 1
                    elif raw[model.R_STATE] == "CHANGES_REQUESTED":
                        window["cr"] += 1
                    if substantive:
                        window["sub"] += 1
                    window["inline"] += inline
        merged_by = (pr.get("by") or "").lower()
        merged_at = iso_ms(pr.get("merged")) if pr.get("merged") else None
        if merged_at is not None and merged_by in stats:
            for days in WINDOWS:
                if merged_at >= now - days * MS_PER_DAY:
                    stats[merged_by]["win"][days]["merges"] += 1

    latency: dict[str, dict[int, list[float]]] = {login: {days: [] for days in WINDOWS} for login in stats}
    for (login, number), at in first_review.items():
        if number in incomplete:
            continue
        for days in WINDOWS:
            if at >= now - days * MS_PER_DAY:
                latency[login][days].append((at - created_of[number]) / MS_PER_HOUR)
    for login, windows in latency.items():
        stats[login]["resp"] = {days: median(values) for days, values in windows.items()}
    return stats


def maintainer_rows(
    maintainers: list[str],
    stats: dict[str, dict],
    owner_logins: set[str],
    pending: dict[str, dict],
) -> list[dict]:
    """One row per committer, in roster order."""
    rows = []
    for login in maintainers:
        stats_of = stats[login]
        rows.append(
            {
                "login": login,
                "isO": login in owner_logins,
                "wk": stats_of["wk"],
                "win": {str(days): dict(stats_of["win"][days], resp=stats_of["resp"][days]) for days in WINDOWS},
                "pending": pending.get(login, zero_pending()),
            }
        )
    return rows
