"""Collect vllm-ascend PR data and write the JSON the dashboard reads.

    GH_TOKEN=... python3 -m collector.collect --state .state --out site/data

The ``--state`` directory carries what was read over to the next run, so a
run only asks GitHub for what changed since. The counted PRs (open, not
draft, mergeable, at most 90 days old) are re-read on every run: CI results
and review requests change without the PR's ``updatedAt`` moving, and at
0.05 GraphQL points per PR it costs less than a page of the light scan.

A run saves its state after every phase, and a phase that fails leaves the
others alone: a cold start takes a quarter of an hour, and one timed-out
page must not cost the whole run.

``--offline`` needs no network: it rebuilds the page from the saved state,
rosters included, which is how a change to the rules is tried out locally.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from collections import Counter

if __package__ in (None, ""):  # python3 collector/collect.py
    raise SystemExit("Run it as a module from the repository root: python3 -m collector.collect --help")

from . import codeowners, fetch, history, issues, model, roster, stats
from .github import BudgetExhausted, GitHubClient, GitHubError

DEFAULT_OWNER = "vllm-project"
DEFAULT_REPO = "vllm-ascend"
CODEOWNERS_PATH = ".github/CODEOWNERS"
CONTRIBUTORS_PATH = "docs/source/community/contributors.md"
STATE_OPEN = "open"  # one file per PR
STATE_CLOSED = "closed"  # one file per PR
STATE_LIGHT = "light.json"
STATE_FETCHED = "fetched.json"
STATE_SYNC = "sync.json"
STATE_ROSTERS = "rosters.json"
STATE_MONTHS = "months.json"
STATE_ISSUES = "issues.json"
# What a state written before the per-PR files is made of.
LEGACY_FILES = ("light.jsonl", "detail.jsonl", "closed.jsonl")
OUT_SUMMARY = "summary.json"
OUT_PRS = "prs.json"
OUT_ISSUES = "issues.json"
# How often the workflow runs; shown on the page next to the generation time.
CADENCE_HOURS = 1
# An open PR outside the counted set only feeds the review history, so it is
# re-read when it changed, or at least this often.
OUT_OF_SCOPE_REFRESH_MS = 7 * 24 * model.MS_PER_HOUR
# Past this many counted PRs a run no longer re-reads all of them and falls
# back to what changed plus a rotating slice.
FULL_REFRESH_LIMIT = 2500
ROTATION_MS = 12 * model.MS_PER_HOUR
LABEL_CHOICES = 8
JSON_SEPARATORS = (",", ":")
log = logging.getLogger("collect")


# -- files ------------------------------------------------------------------
# The state is one small file per PR. Every run rewrites the data branch as a
# single commit, so a run must change only the files whose content changed:
# one big file would add a new copy of everything to the repository on every run.


def _atomic_write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=JSON_SEPARATORS)


def _read_text(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _read_jsonl(path: str) -> dict[int, dict]:
    records: dict[int, dict] = {}
    text = _read_text(path)
    for line in text.splitlines() if text else []:
        if line.strip():
            record = json.loads(line)
            records[record["n"]] = record
    return records


def _read_json(path: str, default):
    text = _read_text(path)
    return json.loads(text) if text is not None else default


def _write_json(path: str, value) -> bool:
    """Write ``value`` unless the file already holds exactly it. True when the file changed."""
    text = _dump(value)
    if _read_text(path) != text:
        _atomic_write(path, text)
        return True
    return False


def _read_prs(folder: str) -> dict[int, dict]:
    """The records of a per-PR folder, by PR number."""
    records: dict[int, dict] = {}
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            if name.endswith(".json"):
                records[int(name[: -len(".json")])] = _read_json(os.path.join(folder, name), {})
    return records


def _write_prs(folder: str, records: dict[int, dict]) -> None:
    """One file per record. A file whose content did not change is left alone; the files of records that are gone are removed."""
    os.makedirs(folder, exist_ok=True)
    keep = set()
    for number, record in records.items():
        path = os.path.join(folder, f"{number}.json")
        _write_json(path, record)
        keep.add(path)
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if path not in keep:
            os.remove(path)


def load_state(state_dir: str) -> tuple[list[dict], dict[int, dict], dict[int, dict]]:
    """What earlier runs left: the light rows of every open PR, the open PRs read in full
    (each with ``f``, when it was read), and the closed PRs."""
    if not os.path.isdir(os.path.join(state_dir, STATE_OPEN)):
        # A state written before there were per-PR files, read one last time.
        return (
            list(_read_jsonl(os.path.join(state_dir, "light.jsonl")).values()),
            _read_jsonl(os.path.join(state_dir, "detail.jsonl")),
            _read_jsonl(os.path.join(state_dir, "closed.jsonl")),
        )
    fetched = _read_json(os.path.join(state_dir, STATE_FETCHED), {})
    detail = {
        number: dict(record, f=fetched.get(str(number), 0))
        for number, record in _read_prs(os.path.join(state_dir, STATE_OPEN)).items()
    }
    light = _read_json(os.path.join(state_dir, STATE_LIGHT), None)
    closed = _read_prs(os.path.join(state_dir, STATE_CLOSED))
    # A run that stopped while replacing the files from before the per-PR
    # ones leaves a part of the state only in those files.
    if not os.path.isdir(os.path.join(state_dir, STATE_CLOSED)):
        closed = _read_jsonl(os.path.join(state_dir, "closed.jsonl"))
    if light is None:
        light = list(_read_jsonl(os.path.join(state_dir, "light.jsonl")).values())
    return light, detail, closed


def _drop_legacy(state_dir: str) -> None:
    """Remove the files from before the per-PR ones, once the whole state is written the new way."""
    for name in LEGACY_FILES:
        legacy = os.path.join(state_dir, name)
        if os.path.exists(legacy):
            os.remove(legacy)


def _checkpoint(state_dir: str, light=None, detail=None, closed=None) -> None:
    """Write the state of the phases that have finished so far, the files that changed only."""
    if light is not None:
        _write_json(os.path.join(state_dir, STATE_LIGHT), sorted(light, key=lambda row: row["n"]))
    if detail is not None:
        _write_prs(
            os.path.join(state_dir, STATE_OPEN),
            {number: {"n": number, "u": entry["u"], "d": entry["d"]} for number, entry in detail.items()},
        )
        _write_json(os.path.join(state_dir, STATE_FETCHED), {str(number): entry["f"] for number, entry in detail.items()})
    if closed is not None:
        _write_prs(os.path.join(state_dir, STATE_CLOSED), closed)


# -- what to read -----------------------------------------------------------


def plan_reads(light: list[dict], detail: dict[int, dict], now: int, cutoff_ms: int) -> list[int]:
    """Open PRs to read in full, counted ones first and the most urgent of those first.

    Priority 0 is a PR that was never read or whose CI was still running,
    1 one that changed since it was read, 2 one read long enough ago to be
    read again. Within a priority the newest PRs come first, so a run that
    runs out of budget keeps the most recent PRs.
    """
    counted_rows = [row for row in light if stats.in_scope(row, cutoff_ms)]
    rotation = 0 if len(counted_rows) <= FULL_REFRESH_LIMIT else ROTATION_MS
    counted: list[tuple[int, int]] = []
    rest: list[tuple[int, int]] = []
    for row in light:
        in_scope = stats.in_scope(row, cutoff_ms)
        entry = detail.get(row["n"])
        if entry is not None:
            gate = entry["d"].get("gate")
            running = bool(gate) and gate["status"] in model.CHECK_RUNNING
            changed = entry["u"] != row["updated"]
            max_age = rotation if in_scope else OUT_OF_SCOPE_REFRESH_MS
            if not (changed or running or now - entry["f"] >= max_age):
                continue
            priority = 0 if running else (1 if changed else 2)
        else:
            priority = 0
        (counted if in_scope else rest).append((priority, -row["n"]))
    counted.sort()
    rest.sort()
    return [-number for _, number in counted + rest]


def _keep_reads(detail: dict[int, dict], records: dict[int, dict], by_number: dict[int, dict], now: int) -> dict[int, dict]:
    """Add this run's reads and drop the PRs that are no longer open."""
    for number, record in records.items():
        row = by_number[number]
        detail[number] = {"n": number, "u": row["updated"], "f": now, "d": record}
    return {number: entry for number, entry in detail.items() if number in by_number}


# -- outputs ----------------------------------------------------------------


def display_names(detail: dict[int, dict], closed: dict[int, dict], light: list[dict], codeowners_text: str, committers: list[str]) -> dict[str, str]:
    """How to spell each login: as GitHub does, else as the roster files do."""
    seen: dict[str, dict[str, int]] = {}

    def note(login: str | None) -> None:
        if login:
            spellings = seen.setdefault(login.lower(), {})
            spellings[login] = spellings.get(login, 0) + 1

    for entry in detail.values():
        record = entry["d"]
        note(record.get("author"))
        for review in record["reviews"]:
            note(review[model.R_WHO])
    for record in closed.values():
        note(record.get("author"))
        note(record.get("by"))
        for review in record["reviews"]:
            note(review[model.R_WHO])
    for row in light:
        note(row.get("author"))
    names = {login: max(spellings.items(), key=lambda item: item[1])[0] for login, spellings in seen.items()}
    for login, spelling in codeowners.owner_spellings(codeowners_text).items():
        names.setdefault(login, spelling)
    for spelling in committers:
        names[spelling.lower()] = spelling
    return names


def counted_records(light: list[dict], detail: dict[int, dict], cutoff_ms: int):
    """The counted PRs with a full record, carrying this run's scan values."""
    for row in light:
        entry = detail.get(row["n"])
        if entry is None or not stats.in_scope(row, cutoff_ms):
            continue
        # Dates, draft flag, mergeability and labels come from the latest scan.
        yield dict(entry["d"], draft=row["draft"], mergeable=row["mergeable"], labels=row["labels"], updated=row["updated"])


def cutoff_ms_of(now: int) -> int:
    return now - stats.SCOPE_DAYS * model.MS_PER_DAY


def build(
    now: int,
    light: list[dict],
    detail: dict[int, dict],
    closed: dict[int, dict],
    rules: list[codeowners.Rule],
    maintainers: list[str],
    names: dict[str, str],
    counts: dict,
    months: list[dict],
    issue: dict | None = None,
) -> tuple[list[dict], dict]:
    """The PR list and the summary the dashboard reads.

    ``issue`` is what :func:`read_issues` found, or nothing when the issues
    could not be read and none were saved before.
    """
    cutoff_ms = cutoff_ms_of(now)
    prs = [model.analyse(record, rules, now) for record in counted_records(light, detail, cutoff_ms)]
    prs.sort(key=lambda pr: (pr["createdAt"], pr["n"]))

    open_numbers = {row["n"] for row in light}
    closed_records = [record for number, record in closed.items() if number not in open_numbers]
    open_records = [entry["d"] for number, entry in detail.items() if number in open_numbers]
    starts = model.week_starts(now)
    trend: dict = {}
    pending = stats.pending_stats(prs)
    owner_counts = codeowners.rule_counts(rules)

    # Owners and maintainers are both read for their review history.
    people = sorted(maintainers + [login for login in owner_counts if login not in maintainers])
    activity = stats.activity(open_records + closed_records, people, now, trend=trend)
    owner_rows = []
    for row in stats.owner_stats(prs, owner_counts, maintainers):
        owner_rows.append(
            {
                "login": row["login"],
                "name": names.get(row["login"], row["login"]),
                "rules": row["rules"],
                "isM": row["isM"],
                "touched": row["touched"],
                "responded": row["responded"],
                "resp": row["resp"],
                "win": stats.windows_of(activity[row["login"]]),
                "tr": activity[row["login"]]["tr"],
                "pending": pending.get(row["login"], stats.zero_pending()),
            }
        )
    replies = (issue or {}).get("replies", {})
    no_replies = {str(days): 0 for days in stats.WINDOWS}
    for row in owner_rows:
        row["iw"] = replies.get(row["login"], no_replies)
    maintainer_rows = [
        dict(row, name=names.get(row["login"], row["login"]), iw=replies.get(row["login"], no_replies))
        for row in stats.maintainer_rows(maintainers, activity, set(owner_counts), pending)
    ]

    labels: Counter = Counter()
    for pr in prs:
        labels.update(pr["labels"])
    summary = {
        "generatedAt": model.ms_iso(now),
        "repo": f"{counts['owner']}/{counts['repo']}",
        "windowDays": stats.SCOPE_DAYS,
        "cadenceHours": CADENCE_HOURS,
        "complete": counts["complete"],
        "notes": counts["notes"],
        "scope": stats.scope_counts(light, cutoff_ms, len(prs)),
        "flow": stats.weekly_flow(starts, light, closed_records),
        "months": months,
        "areas": [
            {"area": section, "owners": owners}
            for section, owners in codeowners.section_owners(rules).items()
        ],
        "labels": [name for name, _ in labels.most_common(LABEL_CHOICES)],
        "sources": {"codeowners": counts["codeowners_sha"], "committers": counts["committers_sha"]},
        "people": {"owners": owner_rows, "maintainers": maintainer_rows, "pending": pending, "trend": trend},
        "issues": {
            "resp": (issue or {}).get("resp"),
            "flow": (issue or {}).get("flow"),
            "complete": bool(issue and issue.get("complete")),
        },
    }
    return prs, summary


def read_issues(client, args, state_dir: str, now: int, people: list[str], notes: list[str]) -> dict:
    """The open issues, their flow and the reply counts, or the ones saved by an earlier run.

    Nothing is kept between two successful runs: the scan is repeated whole.
    Only when it fails do the last results serve again.
    """
    saved = _read_json(os.path.join(state_dir, STATE_ISSUES), {})
    if args.offline:
        return dict(saved, complete=False)
    try:
        nodes = issues.scan(client, now, log.info)
    except GitHubError as err:
        log.warning("the issues could not be read: %s", str(err)[:160])
        notes.append("Issue 未读取，沿用上一轮数据" if saved else "Issue 数据暂缺")
        return dict(saved, complete=False)
    open_nodes = [node for node in nodes if node["state"] == "OPEN"]
    found = {
        "records": [issues.classify(node) for node in open_nodes],
        "replies": issues.reply_counts(nodes, people, now),
        "flow": issues.flow(nodes, now, model.week_starts(now, issues.WEEKS)),
        "resp": stats.median([hours for hours in (issues.first_answer_hours(node) for node in open_nodes) if hours is not None]),
        "complete": True,
    }
    # An empty answer is not a repository without issues.
    if not nodes:
        log.warning("the issue scan returned nothing")
        return dict(saved, complete=False)
    _write_json(os.path.join(state_dir, STATE_ISSUES), found)
    log.info("issues: %d open of %d read, first answer after %s hours", len(found["records"]), len(nodes), found["resp"])
    return found


# -- the run ----------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", required=True, help="directory carried over between runs")
    parser.add_argument("--out", required=True, help="directory that receives summary.json and prs.json")
    parser.add_argument("--owner", default=DEFAULT_OWNER)
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--reserve", type=int, default=150, help="GraphQL points left untouched for other workflows")
    parser.add_argument("--offline", action="store_true", help="do not ask GitHub for anything; rebuild from the saved state")
    parser.add_argument("--max-details", type=int, default=0, help="testing: read at most this many counted PRs")
    parser.add_argument("--max-closed-pages", type=int, default=0, help="testing: read at most this many pages of closed PRs")
    parser.add_argument("--skip-closed", action="store_true", help="testing: do not read closed PRs")
    parser.add_argument("--only-counted", action="store_true", help="testing: skip the open PRs outside the counted set")
    return parser.parse_args(argv)


def _read_details(client, numbers: list[int], what: str, problems: list[str]):
    """Read PRs in full, turning anything unexpected into a note instead of a failed run."""
    try:
        return fetch.fetch_details(client, numbers, log.info)
    except BudgetExhausted:
        return {}, {}, True
    except Exception:  # a defect must not cost the run the phases before it
        log.exception("%s", what)
        problems.append(what)
        return {}, {}, False


def gather(client, args, state_dir: str, detail: dict, closed: dict, now: int, cutoff_ms: int, horizon_ms: int, settled: bool = True):
    """Read from GitHub what the saved state lacks, saving after every phase.

    Returns ``(light, detail, closed, failed, in_scope, problems)``: the scan
    of every open PR, the updated states, the counted PRs that could not be
    read, and short descriptions of what had to be left for the next run.
    """
    problems: list[str] = []
    failed: dict[int, str] = {}
    if args.offline:
        light = load_state(state_dir)[0]
        in_scope = {row["n"] for row in light if stats.in_scope(row, cutoff_ms)}
        log.info("offline: rebuilding the page from the saved state")
        return light, detail, closed, failed, in_scope, problems

    # Every open PR, lightly. Mergeability decides what is counted, so it is
    # settled before anything else is planned. Without this scan there is
    # nothing to publish, so a failure here ends the run.
    light = fetch.scan_open(client)
    by_number = {row["n"]: row for row in light}
    fetch.resolve_mergeable(client, light, log.info)
    in_scope = {row["n"] for row in light if stats.in_scope(row, cutoff_ms)}
    log.info("open PRs: %d (%d counted)", len(light), len(in_scope))
    _checkpoint(state_dir, light=light)

    # Counted PRs first: they are what the page is about.
    wanted = plan_reads(light, detail, now, cutoff_ms)
    first = [number for number in wanted if number in in_scope]
    rest = [number for number in wanted if number not in in_scope]
    if args.max_details:
        rest = []
        first = first[: args.max_details]
    if args.only_counted:
        rest = []
    records, failed, out_of_budget = _read_details(client, first, "待处理的 PR 未读取完整", problems)
    log.info("counted PRs read: %d, failed: %d", len(records), len(failed))
    detail = _keep_reads(detail, records, by_number, now)
    _checkpoint(state_dir, detail=detail)
    if out_of_budget:
        problems.append("API 额度已用尽")

    # Closed PRs, for the review and merge history.
    new_closed: list[dict] = []
    if not args.skip_closed and not out_of_budget:
        known = {number: record["updated"] for number, record in closed.items()}
        try:
            # The records read so far are kept as the scan goes: reading the
            # whole history takes longer than one run the first time.
            new_closed, stopped_early = fetch.scan_closed(
                client, known, horizon_ms, log.info, args.max_closed_pages, save=lambda: _checkpoint(state_dir, closed=closed), into=closed, settled=settled
            )
            if stopped_early:
                problems.append("已关闭 PR 未读取完整")
        except BudgetExhausted:
            problems.append("API 额度已用尽")
        except GitHubError as err:
            log.warning("closed PRs could not be read: %s", err)
            problems.append("已关闭 PR 未读取")
        except Exception:
            log.exception("closed PRs could not be read")
            problems.append("已关闭 PR 未读取")
        closed = {
            number: record
            for number, record in closed.items()
            if number not in by_number and (model.iso_ms(record["updated"]) or 0) >= horizon_ms
        }
        log.info("closed PRs read: %d", len(new_closed))
        _checkpoint(state_dir, closed=closed)

    # The other open PRs only feed the review history.
    if not out_of_budget and rest:
        more, more_failed, _ = _read_details(client, rest, "范围外的 PR 未读取完整", problems)
        failed.update(more_failed)
        detail = _keep_reads(detail, more, by_number, now)
        _checkpoint(state_dir, detail=detail)
        log.info("other open PRs read: %d", len(more))
    return light, detail, closed, failed, in_scope, problems


def main(argv: list[str] | None = None, client: GitHubClient | None = None) -> int:
    """Run one collection. ``client`` is replaced by the tests with a canned one."""
    args = _parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    started = time.time()
    now = model.now_ms()
    cutoff_ms = cutoff_ms_of(now)
    # Every closed PR feeds the review history: the people tables reach back a year and more.
    horizon_ms = 0
    if client is None:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token and not args.offline:
            log.error("GH_TOKEN or GITHUB_TOKEN must be set")
            return 2
        client = GitHubClient(token or "", args.owner, args.repo, reserve_points=args.reserve)
    notes: list[str] = []

    # 1. Who reviews what: both rosters are re-read from the default branch on
    #    every run and kept with the state, so an offline run needs no network at all.
    os.makedirs(args.state, exist_ok=True)
    os.makedirs(args.out, exist_ok=True)
    notes: list[str] = []
    rosters_path = os.path.join(args.state, STATE_ROSTERS)
    if args.offline:
        saved = _read_json(rosters_path, {})
        codeowners_text = saved.get("codeowners")
        contributors_text = saved.get("committers")
        if codeowners_text is None or contributors_text is None:
            log.error("--offline needs the rosters an earlier run saved in --state")
            return 2
        codeowners_sha, contributors_sha = saved["codeowners_sha"], saved["committers_sha"]
    else:
        codeowners_text, codeowners_sha = client.file(CODEOWNERS_PATH, "main")
        contributors_text, contributors_sha = client.file(CONTRIBUTORS_PATH, "main")
        _write_json(
            rosters_path,
            {
                "codeowners": codeowners_text,
                "committers": contributors_text,
                "codeowners_sha": codeowners_sha,
                "committers_sha": contributors_sha,
            },
        )
    rules = codeowners.parse_codeowners(codeowners_text)
    committers = roster.parse_committers(contributors_text)
    maintainers = [login.lower() for login in committers]
    if not rules or not maintainers:
        log.error("CODEOWNERS or the Committers table parsed to nothing; refusing to publish")
        return 2
    log.info(
        "rosters: %d active CODEOWNERS rules owned by %d people, %d committers",
        sum(1 for rule in rules if rule.status == "active"),
        len(codeowners.rule_counts(rules)),
        len(maintainers),
    )

    # Whether an earlier run reached the oldest closed PR. Until one has, a
    # page of already-read PRs does not end the scan: the older ones are still missing.
    closed_settled = bool(_read_json(os.path.join(args.state, STATE_SYNC), {}).get("closedSettled"))

    # 2. What the previous runs read.
    saved_light, detail, closed = load_state(args.state)
    log.info("state: %d open PRs and %d closed PRs already read", len(detail), len(closed))

    # 3. What is missing.
    light, detail, closed, failed, in_scope, problems = gather(
        client, args, args.state, detail, closed, now, cutoff_ms, horizon_ms, closed_settled
    )

    closed_settled_now = closed_settled or (not args.offline and not args.skip_closed and not any(problem.startswith("已关闭") for problem in problems))

    # A counted PR that could not be read either keeps its previous record or,
    # if there is none, is left out of the queue until a later run reads it.
    for number, reason in sorted(failed.items()):
        log.warning("PR #%s could not be read: %s", number, reason)
    stale = sorted(number for number in failed if number in in_scope and number in detail)
    missing = sorted(number for number in in_scope if number not in detail)
    complete = not problems and not stale and not missing
    if problems:
        notes.append("本轮采集未完成（" + "，".join(problems) + "），未读取部分沿用上一轮数据。")
    if stale:
        notes.append(f"{len(stale)} 个待处理的 PR 本轮未读取，沿用上一轮数据。")
    if missing:
        notes.append(f"{len(missing)} 个待处理的 PR 尚无完整数据，暂未列入队列。")

    # 4. The two files the page reads.
    names = display_names(detail, closed, light, codeowners_text, committers)
    counts = {
        "owner": args.owner,
        "repo": args.repo,
        "complete": complete,
        "notes": notes,
        "codeowners_sha": codeowners_sha,
        "committers_sha": contributors_sha,
    }
    # Monthly counts reach back a year, further than the closed PRs read above,
    # so they come from the search API. When that cannot be read, the last
    # counts saved are used.
    months_path = os.path.join(args.state, STATE_MONTHS)
    months = _read_json(months_path, [])
    if not args.offline:
        try:
            months = history.monthly_flow(client, now, log.info)
            _write_json(months_path, months)
        except GitHubError as err:
            log.warning("the monthly counts could not be read: %s", str(err)[:160])
            if not months:
                notes.append("月度数据暂缺")

    issue = read_issues(client, args, args.state, now, sorted(set(maintainers) | set(codeowners.rule_counts(rules))), notes)
    prs, summary = build(now, light, detail, closed, rules, maintainers, names, counts, months, issue)
    _write_json(os.path.join(args.out, OUT_PRS), prs)
    if issue.get("records"):
        _write_json(os.path.join(args.out, OUT_ISSUES), issue["records"])
    _write_json(os.path.join(args.out, OUT_SUMMARY), summary)
    log.info("states: %s", ", ".join(f"{model.STATES[state]} {n}" for state, n in sorted(Counter(pr["state"] for pr in prs).items(), key=lambda item: model.STATE_ORDER.index(item[0]))))

    # 5. State for the next run.
    _checkpoint(args.state, light=light, detail=detail, closed=closed)
    _drop_legacy(args.state)
    previous_runs = _read_json(os.path.join(args.state, STATE_SYNC), {}).get("runs", 0)
    _write_json(
        os.path.join(args.state, STATE_SYNC),
        {"lastRun": model.ms_iso(now), "runs": previous_runs + 1, "complete": complete, "closedSettled": closed_settled_now},
    )
    log.info(
        "done in %ds: %d GraphQL points, %d requests, %s; %d PRs published",
        time.time() - started,
        client.points_spent,
        client.request_count,
        f"{client.points_remaining} of {client.points_limit} GraphQL points left"
        if client.points_remaining is not None
        else "GraphQL points left: unknown",
        len(prs),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
