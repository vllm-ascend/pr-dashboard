"""The PR state model: the seven states of the dashboard and who each PR waits for.

Pure functions over the records the collector stores, so every rule here is
unit tested without network access. Two sources of truth are mirrored on
purpose:

- owner approval follows the repository's merge gate (``codeowner_gate.py``);
- the CI half follows the ``ci-gate`` job of the E2E workflow.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Iterable

from . import codeowners

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MS_PER_SECOND = 1000
MS_PER_MINUTE = 60 * MS_PER_SECOND
MS_PER_HOUR = 60 * MS_PER_MINUTE
MS_PER_DAY = 24 * MS_PER_HOUR

STATES = {
    "first_review": "待首审",
    "reviewed": "已审未批",
    "author": "待作者修改",
    "ci_trigger": "待触发 CI",
    "ci_running": "CI 进行中",
    "ci_failed": "CI 未过",
    "ready": "待合并",
}
STATE_ORDER = ("first_review", "reviewed", "author", "ci_trigger", "ci_running", "ci_failed", "ready")
# The ball is with the code owners.
WAITING_STATES = ("first_review", "reviewed")

# A maintainer adds one of these to have CI look at a PR.
CI_LABELS = ("ci-run", "ready-precise", "main2main", "ready-a5")
# Only these satisfy the gate for a PR that changes source code.
GATE_LABELS = ("ready-precise", "main2main")

GATE_CHECK = "ci-gate"
DCO_STATUS = "DCO"
# Jobs of the E2E workflow that the gate aggregates. Matrix jobs carry a
# suffix ("cpu-ut (vllm@0.17.0)"), hence the prefixes.
E2E_JOB_NAMES = ("pre-commit", "select-tests")
E2E_JOB_PREFIXES = ("cpu-ut", "run-selected-tests")
CHECK_RUNNING = ("IN_PROGRESS", "QUEUED", "PENDING", "WAITING", "REQUESTED")
# Conclusions that do not mean the gate found something broken.
CHECK_PASSED = ("SUCCESS", "SKIPPED", "NEUTRAL", "NONE", "", None)
NEEDS_LABEL = "NEEDS_LABEL"

# Accounts that post reviews but are not people. Bots are recognised by their
# GraphQL type; these are ordinary user accounts driven by automation.
AUTOMATION_ACCOUNTS = ("vllm-ascend-ci",)
# Review states that count as review activity.
COUNTED_REVIEW_STATES = ("APPROVED", "CHANGES_REQUESTED", "COMMENTED")

# Why a PR waits for a person.
REASONS = ("owner", "owner_sole", "recheck", "requested")

# GitHub's finer-grained author associations, folded onto the four the
# dashboard shows: a first-time contributor is an outsider too.
ASSOCIATION_ALIASES = {"FIRST_TIME_CONTRIBUTOR": "NONE", "FIRST_TIMER": "NONE", "OWNER": "MEMBER"}

# Paths for which the E2E gate demands a run-enabling label before merge.
# Mirrors the ``src`` and ``ci_pipeline`` filters of vllm-ascend's
# pr_test.yaml; a file matching an exclusion never counts (the workflow uses
# ``some-with-excludes`` so that Markdown-only changes do not match).
SOURCE_PATHS = (
    "vllm_ascend/**",
    "setup.py",
    "csrc/**",
    "packages.txt",
    "requirements.txt",
    "requirements-dev.txt",
    "pyproject.toml",
    "cmake/**",
    "tests/ut/**",
    "tests/e2e/pull_request/**",
    "tests/e2e/*.py",
    "tests/e2e/*.sh",
    "tools/**",
    "CMakeLists.txt",
    ".github/workflows/scripts/test_selector.py",
    ".github/workflows/pr_test.yaml",
    ".github/workflows/_selected_tests.yaml",
    ".github/workflows/_selected_tests_upstream.yaml",
    ".github/workflows/_ensure_csrc_cache.yaml",
    ".github/workflows/_build_csrc_cache.yaml",
    ".github/workflows/scripts/csrc_cache_targets.json",
    ".github/workflows/scripts/resolve_csrc_cache_targets.py",
    ".github/workflows/scripts/select_tests.py",
    ".github/workflows/scripts/run_selected_tests.sh",
    ".github/workflows/scripts/test_config.yaml",
    ".github/workflows/scripts/runner_label.json",
    ".github/workflows/scripts/coverage.py",
)
SOURCE_EXCLUSIONS = ("**/*.md", "vllm_ascend/patch/__init__.py", "tools/collect_contributors.py")

# Positions in a stored review record, kept compact because closed PRs carry
# thousands of them.
R_WHO, R_KIND, R_STATE, R_AT, R_INLINE, R_BODY = range(6)
FRACTIONAL_SECONDS = re.compile(r"\.\d+")


# -- time ------------------------------------------------------------------


def iso_ms(value: str | None) -> int | None:
    """Epoch milliseconds of a GitHub timestamp (``2026-12-07T10:10:39Z``)."""
    if not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(FRACTIONAL_SECONDS.sub("", text))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * MS_PER_SECOND)


def ms_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / MS_PER_SECOND, tz=timezone.utc).strftime(ISO_FORMAT)


def now_ms() -> int:
    return iso_ms(datetime.now(tz=timezone.utc).strftime(ISO_FORMAT)) or 0


# -- people ----------------------------------------------------------------


def association(value: str | None) -> str:
    return ASSOCIATION_ALIASES.get(value or "", value or "NONE")


def is_human(login: str | None, kind: str | None) -> bool:
    """Whether the author of a review is a person rather than automation."""
    return bool(login) and kind == "User" and login.lower() not in AUTOMATION_ACCOUNTS


def reviews_of(reviews: Iterable[list], author: str | None) -> list[dict]:
    """Reviews by people other than the PR author, oldest first."""
    author_key = (author or "").lower()
    out = []
    for raw in reviews:
        login = raw[R_WHO]
        if not login or login.lower() == author_key or not is_human(login, raw[R_KIND]):
            continue
        out.append({"who": login.lower(), "state": raw[R_STATE], "t": iso_ms(raw[R_AT]) or 0})
    out.sort(key=lambda r: r["t"])
    return out


def latest_states(reviews: list[dict]) -> dict[str, dict]:
    """Latest APPROVED / CHANGES_REQUESTED per reviewer, as the merge gate counts them.

    The repository auto-dismisses reviews on every push and policy keeps
    approvals alive across pushes, so a DISMISSED review is an approval. A
    later comment-only review does not change the recorded state.
    """
    latest: dict[str, dict] = {}
    for review in reviews:  # oldest first
        state = "APPROVED" if review["state"] == "DISMISSED" else review["state"]
        if state in ("APPROVED", "CHANGES_REQUESTED"):
            latest[review["who"]] = {"state": state, "t": review["t"]}
    return latest


# -- owner approval --------------------------------------------------------


def build_groups(files: list[str], rules: list[codeowners.Rule], author: str | None, latest: dict[str, dict]) -> list[dict]:
    """Group the PR's files by owner set and gate status.

    Files the gate never blocks on are left out: deliberately unowned
    (``SKIP(owner)``), not claimed by anyone, and files whose only owner is
    the PR author. Status per group is ``ok`` (an owner approved), ``blocked``
    (an owner still requests changes) or ``wait``.
    """
    author_key = (author or "").lower()
    never_reviewed = {"state": "", "t": 0}
    merged: dict[tuple, dict] = {}
    order: list[tuple] = []
    for path in files:
        owners, skipped = codeowners.resolve_owners(rules, path)
        if skipped or not owners:
            continue
        eligible = [owner for owner in owners if owner != author_key]
        if not eligible:
            continue
        if any(latest.get(owner, never_reviewed)["state"] == "CHANGES_REQUESTED" for owner in eligible):
            status = "blocked"
        elif any(latest.get(owner, never_reviewed)["state"] == "APPROVED" for owner in eligible):
            status = "ok"
        else:
            status = "wait"
        key = (tuple(eligible), status)
        group = merged.get(key)
        if group is None:
            group = merged[key] = {"paths": [], "owners": eligible, "st": status}
            order.append(key)
        group["paths"].append(path)
    return [merged[key] for key in order]


def areas_of(files: list[str], rules: list[codeowners.Rule]) -> list[str]:
    """CODEOWNERS sections of the files that have owners, most specific rule first."""
    areas: list[str] = []
    for path in files:
        owners, skipped = codeowners.resolve_owners(rules, path)
        if skipped or not owners:
            continue
        section = codeowners.section_of(rules, path)
        if section and section not in areas:
            areas.append(section)
    return areas


# -- CI --------------------------------------------------------------------


def is_e2e_job(name: str) -> bool:
    return name in E2E_JOB_NAMES or name.startswith(E2E_JOB_PREFIXES)


def _glob_to_regex(pattern: str) -> re.Pattern:
    parts = ["^"]
    i = 0
    while i < len(pattern):
        rest = pattern[i:]
        if rest.startswith("**/"):
            parts.append("(?:.*/)?")
            i += 3
        elif rest.startswith("**"):
            parts.append(".*")
            i += 2
        elif rest[0] == "*":
            parts.append("[^/]*")
            i += 1
        elif rest[0] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(rest[0]))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


_SOURCE_MATCHERS = tuple(_glob_to_regex(p) for p in SOURCE_PATHS)
_SOURCE_EXCLUSIONS = tuple(_glob_to_regex(p.lstrip("!")) for p in SOURCE_EXCLUSIONS)


def touches_source(files: Iterable[str]) -> bool:
    """Whether the E2E gate requires precision tests, hence a run-enabling label."""
    return any(
        not any(excluded.match(path) for excluded in _SOURCE_EXCLUSIONS)
        and any(included.match(path) for included in _SOURCE_MATCHERS)
        for path in files
    )


def ci_status(gate: dict | None, jobs: dict[str, dict], labels: list[str], files: list[str]) -> dict:
    """Status of the required ``ci-gate`` check on the PR's current head.

    Returns ``{"ci": ..., "ciLabel": ..., "ciWhy": ...}`` where ``ci`` is
    ``None`` when this commit was never evaluated, ``NEEDS_LABEL`` when the
    gate is red only because nobody requested the tests, ``IN_PROGRESS``,
    ``SUCCESS`` or the gate's failing conclusion.
    """
    label = next((name for name in CI_LABELS if name in labels), None)
    why = ""
    if gate is None:
        # The gate job is created only once the jobs it depends on exist, so
        # an E2E run in flight has no ci-gate check yet.
        if any(job["status"] in CHECK_RUNNING for job in jobs.values()):
            return {"ci": "IN_PROGRESS", "ciLabel": label, "ciWhy": "E2E 运行中"}
        return {"ci": None, "ciLabel": label, "ciWhy": "最新提交未运行 E2E；需 maintainer 添加标签或执行 /run"}
    if gate["status"] in CHECK_RUNNING:
        return {"ci": "IN_PROGRESS", "ciLabel": label, "ciWhy": "ci-gate 尚未出结果"}
    if gate["conclusion"] == "SUCCESS":
        return {"ci": "SUCCESS", "ciLabel": label, "ciWhy": ""}

    failing = sorted(
        name
        for name, job in jobs.items()
        if job["status"] not in CHECK_RUNNING and job["conclusion"] not in CHECK_PASSED
    )
    if not failing and not any(name in labels for name in GATE_LABELS) and touches_source(files):
        return {
            "ci": NEEDS_LABEL,
            "ciLabel": label,
            "ciWhy": "源码已变更但缺少 ready-precise 或 main2main 标签，E2E 未运行",
        }
    if failing:
        shown = "、".join(failing[:3]) + ("…" if len(failing) > 3 else "")
        why = f"未通过：{shown}"
    else:
        why = "ci-gate 未通过"
    return {"ci": gate["conclusion"] or "FAILURE", "ciLabel": label, "ciWhy": why}


# -- the whole record ------------------------------------------------------


def merge_hints(state: str, *, dco: str | None, merge_state: str | None, unresolved: int = 0, decision: str = "", gate_ok: bool = False, has_owners: bool = False) -> list[str]:
    """What the state alone does not say, shown next to it.

    GitHub's merge rules ask for more than the gate does: an approving review
    that counts (files nobody owns need none from the gate), and every
    comment thread resolved.
    """
    hints = []
    if state in WAITING_STATES and decision == "REVIEW_REQUIRED" and gate_ok:
        hints.append("owner 已批准；GitHub 另需具备写权限账号的批准" if has_owners else "无需 owner 批准；需具备写权限账号的批准")
    if state == "ready":
        if unresolved:
            hints.append(f"{unresolved} 条评论未解决")
        if decision == "CHANGES_REQUESTED":
            hints.append("仍有评审人要求修改")
        if dco and dco != "SUCCESS":
            hints.append("DCO 未通过")
        if merge_state == "BEHIND":
            hints.append("分支落后于 main")
        elif merge_state == "BLOCKED":
            hints.append("其他合并条件未满足")
        elif merge_state == "UNSTABLE":
            hints.append("有非必需检查失败")
    return hints


def reasons(pr: dict, login: str) -> list[str]:
    """Why ``pr`` waits for ``login``; empty when it does not."""
    out: list[str] = []
    if pr["state"] in WAITING_STATES:
        waiting = [g for g in pr["groups"] if g["st"] != "ok" and login in g["owners"]]
        if waiting:
            out.append("owner_sole" if any(len(g["owners"]) == 1 for g in waiting) else "owner")
    mine = [r for r in pr["reviews"] if r["who"] == login]
    if mine and pr["lastPush"] > mine[-1]["t"] and pr["state"] != "author":
        out.append("recheck")
    # GitHub asks every code owner for a review when a PR opens, so for an
    # owner whose files are unapproved that is the same wait. "Requested" is
    # kept for people who were asked without owning the files.
    if login in pr["requested"] and not mine and not out:
        out.append("requested")
    return out


def analyse(detail: dict, rules: list[codeowners.Rule], now: int) -> dict:
    """The dashboard record of one open PR: its state, per-owner status and who it waits for."""
    author = detail.get("author")
    author_key = (author or "").lower()
    reviews = reviews_of(detail["reviews"], author_key)
    latest = latest_states(reviews)
    groups = build_groups(detail["files"], rules, author_key, latest)
    gate_ok = all(group["st"] == "ok" for group in groups)
    ci = ci_status(detail.get("gate"), detail.get("jobs") or {}, detail["labels"], detail["files"])
    decision = detail.get("decision") or ""
    # Every owner is satisfied, yet GitHub still waits for an approving review
    # that counts for it: nobody owns the files, or the owners who approved
    # have no write access.
    needs_approval = gate_ok and decision == "REVIEW_REQUIRED"

    created = iso_ms(detail["created"]) or now
    last_push = iso_ms(detail.get("push")) or created
    # A reviewer still requesting changes, with nothing pushed since, means the author is next.
    changes_requested = [entry["t"] for entry in latest.values() if entry["state"] == "CHANGES_REQUESTED"]
    blocking_t = max(changes_requested, default=0)
    if blocking_t and last_push <= blocking_t:
        state = "author"
    elif not gate_ok or needs_approval:
        state = "reviewed" if reviews else "first_review"
    elif ci["ci"] in (None, NEEDS_LABEL):
        state = "ci_trigger"
    elif ci["ci"] == "IN_PROGRESS":
        state = "ci_running"
    elif ci["ci"] != "SUCCESS":
        state = "ci_failed"
    else:
        state = "ready"

    owners: list[str] = []
    for group in groups:
        for owner in group["owners"]:
            if owner not in owners:
                owners.append(owner)
    ost: dict[str, dict] = {}
    for owner in owners:
        mine = [group for group in groups if owner in group["owners"]]
        all_ok = all(group["st"] == "ok" for group in mine)
        seen = any(review["who"] == owner for review in reviews)
        ost[owner] = {
            "st": "ok" if all_ok else ("seen" if seen else "none"),
            "waiting": sum(1 for group in mine if group["st"] != "ok"),
            "total": len(mine),
        }

    decisive_t = [entry["t"] for entry in latest.values()]
    record = {
        "n": detail["n"],
        "title": detail.get("title") or "",
        "author": author_key or None,
        "assoc": association(detail.get("assoc")),
        "createdAt": created,
        "lastPush": last_push,
        "ageDays": max(0, (now - created) // MS_PER_DAY),
        # How long the PR has waited in its current state, for "waiting for a re-check" rows.
        "pushDays": max(0, round((now - last_push) / MS_PER_DAY)),
        "areas": areas_of(detail["files"], rules),
        "add": detail.get("add") or 0,
        "del": detail.get("del") or 0,
        "nf": detail.get("nf") or len(detail["files"]),
        "ci": ci["ci"],
        "ciLabel": ci["ciLabel"],
        "ciWhy": ci["ciWhy"],
        "reviews": reviews,
        "requested": detail.get("requested") or [],
        "labels": detail.get("labels") or [],
        "state": state,
        "sinceReview": bool(decisive_t) and last_push > max(decisive_t),
        "groups": groups,
        "owners": owners,
        "ost": ost,
        "hints": merge_hints(
            state,
            dco=detail.get("dco"),
            merge_state=detail.get("mergeState"),
            unresolved=detail.get("unresolved") or 0,
            decision=decision,
            gate_ok=gate_ok,
            has_owners=bool(groups),
        ),
    }

    pending: dict[str, list[str]] = {}
    candidates = set(owners) | set(record["requested"]) | {review["who"] for review in reviews}
    waived = waived_owners(detail["files"], rules)
    for login in candidates:
        why = reasons(record, login)
        # GitHub asks every code owner for a review when a PR opens and keeps
        # asking after a co-owner approved. A request the PR does not wait on
        # is not a wait.
        if why == ["requested"] and (
            record["state"] == "ready"  # nothing is left to review
            or login in owners  # a co-owner approved the files
            or login in waived  # the gate waived the path with SKIP(owner)
        ):
            continue
        if why:
            pending[login] = why
    record["pending"] = pending
    return record


def waived_owners(files: list[str], rules: list[codeowners.Rule]) -> set[str]:
    """Owners GitHub asks to review a path the gate has waived with ``SKIP(owner)``."""
    waived: set[str] = set()
    for path in files:
        _, skipped = codeowners.resolve_owners(rules, path)
        if skipped:
            waived.update(codeowners.owners_ignoring_waivers(rules, path))
    return waived


def week_starts(now: int, weeks: int = 13, tz_hours: int = 8) -> list[int]:
    """Starts of the last ``weeks`` calendar weeks (Monday, Beijing time), oldest first."""
    local_now = datetime.fromtimestamp(now / MS_PER_SECOND, tz=timezone(timedelta(hours=tz_hours)))
    monday = local_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=local_now.weekday())
    return [int((monday - timedelta(weeks=back)).timestamp() * MS_PER_SECOND) for back in reversed(range(weeks))]


def day_starts(now: int, days: int = 30, tz_hours: int = 8) -> list[int]:
    """Starts of the last ``days`` calendar days (Beijing time), oldest first."""
    local_now = datetime.fromtimestamp(now / MS_PER_SECOND, tz=timezone(timedelta(hours=tz_hours)))
    today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [int((today - timedelta(days=back)).timestamp() * MS_PER_SECOND) for back in reversed(range(days))]


def day_index(t: int, starts: list[int]) -> int | None:
    index = (t - starts[0]) // MS_PER_DAY
    return index if 0 <= index < len(starts) else None


def month_key(t: int, tz_hours: int = 8) -> str:
    """The calendar month (Beijing time) of a moment, as ``YYYY-MM``."""
    local = datetime.fromtimestamp(t / MS_PER_SECOND, tz=timezone(timedelta(hours=tz_hours)))
    return f"{local.year:04d}-{local.month:02d}"


def months_back(now: int, count: int, tz_hours: int = 8) -> str:
    """The month ``count - 1`` months before the one ``now`` is in, as ``YYYY-MM``."""
    local = datetime.fromtimestamp(now / MS_PER_SECOND, tz=timezone(timedelta(hours=tz_hours)))
    index = local.year * 12 + local.month - 1 - (count - 1)
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def month_keys(first: str, now: int) -> list[str]:
    """Every month from ``first`` up to the one ``now`` is in, oldest first."""
    year, month = (int(part) for part in first.split("-"))
    local_now = datetime.fromtimestamp(now / MS_PER_SECOND, tz=timezone(timedelta(hours=8)))
    keys = []
    while (year, month) <= (local_now.year, local_now.month):
        keys.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return keys


def period_label(t: int, tz_hours: int = 8) -> str:
    """A day or a week start as ``MM-DD``."""
    local = datetime.fromtimestamp(t / MS_PER_SECOND, tz=timezone(timedelta(hours=tz_hours)))
    return f"{local.month:02d}-{local.day:02d}"


def week_index(t: int, starts: list[int]) -> int | None:
    index = (t - starts[0]) // (7 * MS_PER_DAY)
    return index if 0 <= index < len(starts) else None
