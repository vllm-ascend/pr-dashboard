"""Fetch pull request data from GitHub.

Three kinds of reads, cheapest first: a light scan of every open PR, full
records for the PRs that need one, and closed PRs for the
review history. Everything is normalised into small dictionaries right after
fetching, so nothing downstream talks to the GraphQL shape.
"""
from __future__ import annotations

import time
from collections.abc import Callable

from . import model, queries
from .github import BudgetExhausted, GitHubClient, GitHubError, TransientError

DETAIL_BATCH_SIZE = 40
# Pages of 100 read beyond the first one when a PR has more of something.
MAX_REVIEW_PAGES = 10
MAX_FILE_PAGES = 20
MAX_CONTEXT_PAGES = 6
MERGEABLE_RECHECK_BATCH = 100
# Waits before a second and third try for a single PR that keeps timing out.
SINGLE_RETRY_DELAYS_SECONDS = (10, 30)
# GitHub computes mergeability the first time a PR is asked for. A scan of
# 4,000 PRs therefore comes back with most of them still UNKNOWN; asking again
# after these waits gets the computed values.
MERGEABLE_RECHECK_WAITS_SECONDS = (10, 15, 20, 30, 45, 60)
# -- open PRs: the light scan ----------------------------------------------


def scan_open(client: GitHubClient) -> list[dict]:
    """Number, dates, draft flag, mergeability and labels of every open PR."""
    rows: list[dict] = []
    after: str | None = None
    while True:
        page = client.graphql(queries.OPEN_PAGE, {"owner": client.owner, "repo": client.repo, "after": after})
        connection = client.repository(page)["pullRequests"]
        for node in connection["nodes"]:
            rows.append(
                {
                    "n": node["number"],
                    "created": node["createdAt"],
                    "updated": node["updatedAt"],
                    "draft": bool(node["isDraft"]),
                    "mergeable": node.get("mergeable") or "UNKNOWN",
                    "author": (node.get("author") or {}).get("login"),
                    "labels": sorted(label["name"] for label in node["labels"]["nodes"]),
                }
            )
        if not connection["pageInfo"]["hasNextPage"]:
            return rows
        after = connection["pageInfo"]["endCursor"]


def resolve_mergeable(client: GitHubClient, rows: list[dict], log) -> int:
    """Ask again for the PRs whose mergeability was still being computed.

    Whether a PR is mergeable decides if it is counted at all, so this runs
    before anything is planned. Returns how many PRs resolved; the rest stay
    ``UNKNOWN`` and are left out of the counted set until a later run.
    """
    resolved = 0
    by_number = {row["n"]: row for row in rows}
    for wait in MERGEABLE_RECHECK_WAITS_SECONDS:
        unknown = [row["n"] for row in rows if not row["draft"] and row["mergeable"] == "UNKNOWN"]
        if not unknown:
            break
        time.sleep(wait)
        for start in range(0, len(unknown), MERGEABLE_RECHECK_BATCH):
            numbers = unknown[start : start + MERGEABLE_RECHECK_BATCH]
            page = client.graphql(queries.mergeable_query(numbers), {"owner": client.owner, "repo": client.repo})
            repository = client.repository(page)
            for index, number in enumerate(numbers):
                state = (repository.get(f"p{index}") or {}).get("mergeable")
                if state and state != "UNKNOWN":
                    by_number[number]["mergeable"] = state
                    resolved += 1
        left = sum(1 for row in rows if not row["draft"] and row["mergeable"] == "UNKNOWN")
        log("mergeability: %d resolved, %d still unknown", resolved, left)
    return resolved


# -- one PR, read in full ---------------------------------------------------


def _page(client: GitHubClient, number: int, query: str, path: list[str], cursor: str) -> dict:
    data = client.graphql(
        query, {"owner": client.owner, "repo": client.repo, "number": number, "cursor": cursor}
    )
    connection = client.repository(data).get("pullRequest")
    for key in path:
        if not isinstance(connection, dict):
            # GitHub gave up on the page and said so in an error with a path.
            raise TransientError(f"no page for PR #{number}" + (f" ({client.last_field_error})" if client.last_field_error else ""))
        connection = connection.get(key)
    if not isinstance(connection, dict):
        raise TransientError(f"no page for PR #{number}")
    return connection


def _paged(
    client: GitHubClient,
    number: int,
    first: dict,
    query: str,
    path: list[str],
    max_pages: int,
    backwards: bool = False,
    stop=None,
) -> tuple[list, bool]:
    """All nodes of a connection.

    Returns ``(nodes, reached_start)``; the second value is False when the
    pages ran out at ``max_pages`` or ``stop`` asked to stop before the oldest
    review, so the earliest node is then not the first one ever.
    """
    nodes = list(first["nodes"])
    page = first["pageInfo"]
    more = page["hasPreviousPage"] if backwards else page["hasNextPage"]
    cursor = page["startCursor"] if backwards else page["endCursor"]
    reached_start = True
    used = 0
    while more:
        if used >= max_pages or (stop is not None and stop(nodes)):
            reached_start = False
            break
        connection = _page(client, number, query, path, cursor)
        nodes.extend(connection["nodes"])
        page = connection["pageInfo"]
        more = page["hasPreviousPage"] if backwards else page["hasNextPage"]
        cursor = page["startCursor"] if backwards else page["endCursor"]
        used += 1
    return nodes, reached_start


def _oldest_review_ms(nodes: list) -> int:
    moments = [model.iso_ms(node.get("submittedAt")) for node in nodes]
    return min(moment for moment in moments if moment is not None)


def _review_raw(node: dict) -> list:
    author = node.get("author") or {}
    return [
        author.get("login") or "",
        author.get("__typename"),
        node.get("state"),
        node.get("submittedAt"),
        (node.get("comments") or {}).get("totalCount") or 0,
        len((node.get("body") or "").strip()),
    ]


def _reviews_raw(nodes: list) -> list:
    # A deleted account leaves no login behind; its reviews cannot be attributed to anyone.
    return [_review_raw(node) for node in nodes if (node.get("author") or {}).get("login")]


def _requested(node: dict) -> list[str]:
    requested: list[str] = []
    for item in node["reviewRequests"]["nodes"]:
        reviewer = item.get("requestedReviewer") or {}
        login = reviewer.get("login")
        entry = login.lower() if login else (f"@{reviewer['name']}" if reviewer.get("name") else None)
        if entry and entry not in requested:
            requested.append(entry)
    return requested


def summarise_checks(contexts: list) -> dict:
    """The gate check, the E2E job results and the DCO status among a commit's checks.

    A commit can carry several runs of the same check; GitHub takes the most
    recent one as the verdict, so the checks are walked in creation order and
    the last one wins.
    """
    gate: dict | None = None
    jobs: dict[str, dict] = {}
    dco: dict | None = None
    runs = sorted(
        (c for c in contexts if c.get("__typename") == "CheckRun"),
        key=lambda c: c.get("databaseId") or 0,
    )
    for run in runs:
        name = run.get("name") or ""
        if name == model.GATE_CHECK:
            gate = {"status": run.get("status"), "conclusion": run.get("conclusion"), "at": run.get("startedAt")}
        elif model.is_e2e_job(name):
            jobs[name] = {"status": run.get("status"), "conclusion": run.get("conclusion")}
    for context in contexts:
        if context.get("__typename") == "StatusContext" and context.get("context") == model.DCO_STATUS:
            if dco is None or (context.get("createdAt") or "") >= dco["at"]:
                dco = {"state": context.get("state"), "at": context.get("createdAt") or ""}
    return {"gate": gate, "jobs": jobs, "dco": dco["state"] if dco else None, "checks": len(contexts)}


def _last_push(node: dict, commits: list) -> str:
    # Fork commits carry no push date, so the newest committer date of the
    # last few commits stands in for "when the author last pushed".
    moments = [
        model.iso_ms(commit.get("pushedDate")) or model.iso_ms(commit.get("committedDate"))
        for commit in commits
        if commit
    ]
    newest = max((moment for moment in moments if moment is not None), default=None)
    return model.ms_iso(newest) if newest is not None else node["createdAt"]


def _complete(client: GitHubClient, node: dict) -> dict:
    """Read the rest of long connections, then normalise an open PR's record.

    The record holds nothing that changes between two reads of the same
    state, so an unchanged PR is not rewritten in the state.
    """
    reviews, reached_start = _paged(
        client, node["number"], node["reviews"], queries.REVIEWS_BEFORE, ["reviews"], MAX_REVIEW_PAGES, backwards=True
    )
    files, _ = _paged(client, node["number"], node["files"], queries.FILES_AFTER, ["files"], MAX_FILE_PAGES)
    rollup = node.get("statusCheckRollup") or {}
    connection = rollup.get("contexts") or {"nodes": [], "pageInfo": {}}
    if connection.get("pageInfo", {}).get("hasNextPage"):
        contexts, _ = _paged(
            client,
            node["number"],
            connection,
            queries.CONTEXTS_AFTER,
            ["statusCheckRollup", "contexts"],
            MAX_CONTEXT_PAGES,
        )
    else:
        contexts = connection["nodes"]
    commits = [item["commit"] for item in node["commits"]["nodes"] if item.get("commit")]
    return {
        "n": node["number"],
        "title": node.get("title") or "",
        "created": node["createdAt"],
        "updated": node["updatedAt"],
        "draft": bool(node["isDraft"]),
        "mergeable": node.get("mergeable") or "UNKNOWN",
        "mergeState": node.get("mergeStateStatus"),
        "author": (node.get("author") or {}).get("login"),
        "assoc": node.get("authorAssociation") or "NONE",
        "add": node.get("additions") or 0,
        "del": node.get("deletions") or 0,
        "nf": node.get("changedFiles") or 0,
        "labels": sorted(label["name"] for label in node["labels"]["nodes"]),
        "requested": _requested(node),
        "push": _last_push(node, commits),
        "head": node.get("headRefOid"),
        **summarise_checks(contexts),
        # GitHub's own verdict on the reviews it requires, and the comment
        # threads still open: both can block a merge the gate is happy with.
        "decision": node.get("reviewDecision") or "",
        "unresolved": sum(1 for thread in (node.get("reviewThreads") or {}).get("nodes", []) if not thread.get("isResolved")),
        "reviews": _reviews_raw(reviews),
        "files": [item["path"] for item in files],
        # Whether the reviews reach back to the first one on this PR.
        "full": reached_start,
    }


def _detail_batch(client: GitHubClient, batch: list[int]) -> dict[int, dict]:
    page = client.graphql(queries.detail_query(batch), {"owner": client.owner, "repo": client.repo})
    repository = client.repository(page)
    return {index: repository[f"p{index}"] for index in range(len(batch)) if repository.get(f"p{index}") is not None}


def _halves(batch: list[int]) -> list[list[int]]:
    middle = len(batch) // 2
    return [batch[:middle], batch[middle:]]


def fetch_details(client: GitHubClient, numbers: list[int], log) -> tuple[dict[int, dict], dict[int, str], bool]:
    """Full records for ``numbers``.

    A batch that GitHub times out on is split in halves down to single PRs,
    so a few heavy PRs cannot block the rest. Returns the records read, the
    PRs that failed with the reason, and whether the point budget ran out
    before every number was tried.
    """
    records: dict[int, dict] = {}
    failed: dict[int, str] = {}
    numbers = list(numbers)
    queue: list[list[int]] = [numbers[start : start + DETAIL_BATCH_SIZE] for start in range(0, len(numbers), DETAIL_BATCH_SIZE)]
    try:
        while queue:
            batch = queue.pop(0)
            batch = [number for number in batch if number not in records and number not in failed]
            if not batch:
                continue
            single = len(batch) == 1
            try:
                nodes = client.retry(
                    lambda: _detail_batch(client, batch), tries=3 if single else 1, delays=SINGLE_RETRY_DELAYS_SECONDS
                )
            except TransientError as err:
                if single:
                    failed[batch[0]] = f"timed out: {err}"
                else:
                    queue[0:0] = _halves(batch)
                continue
            except BudgetExhausted:
                raise
            except GitHubError as err:
                if single:
                    failed[batch[0]] = str(err)
                else:
                    # One bad PR fails the whole batch; ask for each on its own.
                    queue[0:0] = [[number] for number in batch]
                continue
            except Exception as err:  # a defect or an answer shape nobody expected
                if single:
                    failed[batch[0]] = f"{type(err).__name__}: {err}"
                else:
                    queue[0:0] = [[number] for number in batch]
                continue
            log("detail %d/%d", len(records) + len(failed), len(numbers))
            for index, number in enumerate(batch):
                node = nodes.get(index)
                if node is None:
                    failed[number] = "GitHub returned nothing for this PR"
                    continue
                try:
                    records[number] = _complete(client, node)
                except TransientError as err:
                    failed[number] = f"timed out: {err}"
                except BudgetExhausted:
                    raise
                except GitHubError as err:
                    failed[number] = str(err)
                except Exception as err:
                    # One PR with an answer nobody expected must not cost the run.
                    failed[number] = f"{type(err).__name__}: {err}"
    except BudgetExhausted:
        return records, failed, True
    return records, failed, False


# -- closed PRs: review and merge history -----------------------------------

# Page sizes to step through when GitHub times out on a closed-PR page: one
# PR with hundreds of long reviews is enough to make a page of 100 too slow.
CLOSED_PAGE_SIZES = (100, 50, 25, 10)
# Pages between two saves of the records read so far.
CLOSED_SAVE_PAGES = 10


def normalise_closed(client: GitHubClient, node: dict, horizon_ms: int) -> dict:
    """A closed PR's record, keeping the reviews back to the window edge."""

    def old_enough(nodes: list) -> bool:
        return _oldest_review_ms(nodes) < horizon_ms

    try:
        reviews, reached_start = _paged(
            client,
            node["number"],
            node["reviews"],
            queries.REVIEWS_BEFORE,
            ["reviews"],
            MAX_REVIEW_PAGES,
            backwards=True,
            stop=old_enough,
        )
    except TransientError:
        # The earlier reviews of this one PR would not load; the newest page is kept.
        reviews, reached_start = list(node["reviews"]["nodes"]), False
    return {
        "n": node["number"],
        "created": node["createdAt"],
        "updated": node["updatedAt"],
        "closed": node.get("closedAt"),
        "merged": node.get("mergedAt"),
        "by": (node.get("mergedBy") or {}).get("login"),
        "author": (node.get("author") or {}).get("login"),
        "reviews": _reviews_raw(reviews),
        # False when the reviews were cut off before the first one (a page that
        # would not load, the page limit, or the window edge): the earliest
        # kept review is then not the PR's first, and no first-response time
        # can be derived from it.
        "full": reached_start,
    }


def scan_closed(
    client: GitHubClient,
    known: dict[int, str],
    horizon_ms: int,
    log,
    max_pages: int = 0,
    save: Callable[[], None] | None = None,
    into: dict[int, dict] | None = None,
    settled: bool = True,
) -> tuple[list[dict], bool]:
    """The closed PRs that changed since they were last read.

    Walks the closed PRs from the most recently updated one and stops at the
    first page in which nothing changed since it was last read, unless
    ``settled`` is false: the earlier pages were then never read, so the walk
    goes on to the oldest closed PR. ``known`` maps
    a PR number to the ``updatedAt`` already stored for it. A page GitHub
    cannot deliver is asked for again with fewer PRs; if even that fails the
    scan returns what it has, and the second value says it stopped early.

    Every few pages ``save`` is called, and by then ``into`` holds the records
    read so far: a run stopped midway hands over what it read.
    """
    fresh: list[dict] = []
    after: str | None = None
    pages = 0
    size_index = 0
    pages_since_save = 0
    try:
        while True:
            if max_pages and pages >= max_pages:
                return fresh, True
            size = CLOSED_PAGE_SIZES[size_index]
            try:
                page = client.graphql(
                    queries.CLOSED_PAGE,
                    {"owner": client.owner, "repo": client.repo, "after": after, "first": size},
                )
            except TransientError as err:
                if size_index + 1 < len(CLOSED_PAGE_SIZES):
                    size_index += 1
                    log("closed page timed out at %d PRs, retrying with %d", size, CLOSED_PAGE_SIZES[size_index])
                    continue
                log("closed PRs could not be read past this point: %s", str(err)[:120])
                return fresh, True
            connection = client.repository(page)["pullRequests"]
            nodes = connection["nodes"]
            pages += 1
            if not nodes:
                return fresh, False
            in_window = [node for node in nodes if (model.iso_ms(node["updatedAt"]) or 0) >= horizon_ms]
            for node in in_window:
                if known.get(node["number"]) == node["updatedAt"]:
                    continue
                record = normalise_closed(client, node, horizon_ms)
                fresh.append(record)
                if into is not None:
                    into[record["n"]] = record
            pages_since_save += 1
            if save is not None and pages_since_save >= CLOSED_SAVE_PAGES:
                save()
                pages_since_save = 0
            log("closed page: %d read, %d new", len(nodes), len(fresh))
            past_window = len(in_window) < len(nodes)
            unchanged = all(known.get(node["number"]) == node["updatedAt"] for node in in_window)
            if past_window or (unchanged and settled) or not connection["pageInfo"]["hasNextPage"]:
                return fresh, False
            after = connection["pageInfo"]["endCursor"]
    except BudgetExhausted:
        return fresh, True
