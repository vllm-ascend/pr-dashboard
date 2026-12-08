"""Issues: what is open, how long they wait for a first answer, and who replies.

Two scans read every open issue, and every issue updated in the last year
that is closed now, with their labels and their first comments. The open ones
make the queue, the closed ones the flow of issues coming and going, and the
comments the reply counts of the people tables. Nothing is kept between
runs: the scans are cheap enough to be repeated whole.
"""
from __future__ import annotations

from . import model, queries, stats
from .github import GitHubClient, GitHubError, TransientError

# How far back issues are read: the flow chart and the reply counts of the
# longest window before "all time" reach back a year.
ISSUE_DAYS = 365
WEEKS = 13
MONTHS = 12
# Page sizes to step through when GitHub times out on a page.
PAGE_SIZES = (100, 50, 25)

# A label that names the kind of an issue, and the title prefixes used when
# an issue has none of them.
TYPE_LABELS = ("bug", "feature request", "new model", "documentation", "RFC")
TYPE_PREFIXES = (("[bug", "bug"), ("[rfc", "RFC"), ("[feature", "feature request"), ("[doc", "documentation"))
UNTYPED = "未分类"
# Whose comment counts as an answer from the project.
INSIDERS = ("MEMBER", "OWNER", "COLLABORATOR")

# The states of an open issue, and their order on the page.
ISSUE_STATES = {"pending": "待响应", "info": "待补充信息", "discuss": "讨论中"}
ISSUE_STATE_ORDER = ("pending", "info", "discuss")

# -- records ---------------------------------------------------------------


def _login(author: dict | None) -> str:
    return (author or {}).get("login") or ""


def is_bot(login: str, kind: str | None) -> bool:
    """Whether an account is automation: a GitHub App, or one known by name."""
    return kind == "Bot" or login.endswith("[bot]") or not model.is_human(login, kind)


def issue_type(title: str, labels: list[str]) -> str:
    for name in TYPE_LABELS:
        if name in labels:
            return name
    lowered = title.lower()
    for prefix, name in TYPE_PREFIXES:
        if lowered.startswith(prefix):
            return name
    return UNTYPED


def classify(node: dict) -> dict:
    """An open issue as the queue shows it."""

    def human(comment: dict) -> dict | None:
        login, kind = _login(comment.get("author")), (comment.get("author") or {}).get("__typename")
        if not login or is_bot(login, kind):
            return None
        return {"login": login, "aa": comment.get("authorAssociation") or "NONE"}

    author, kind = _login(node.get("author")), (node.get("author") or {}).get("__typename")
    comments = [human(comment) for comment in node["comments"]["nodes"]]
    comments = [comment for comment in comments if comment]
    # The latest comments as well: a long thread's first twenty do not say who spoke last.
    for comment in reversed(node["tail"]["nodes"]):
        speaker = human(comment)
        if speaker:
            comments.append(speaker)
            break
    answered = [comment for comment in comments if comment["aa"] in INSIDERS]
    if not answered:
        state = "pending"
    elif comments and comments[-1]["aa"] in INSIDERS:
        state = "info"
    else:
        state = "discuss"
    labels = [label["name"] for label in node["labels"]["nodes"]]
    return {
        "n": node["number"],
        "t": node["title"],
        "a": author,
        "bot": is_bot(author, kind),
        "aa": node.get("authorAssociation") or "NONE",
        "lab": labels,
        "type": issue_type(node["title"], labels),
        "nc": node["comments"]["totalCount"],
        "lc": comments[-1]["login"] if comments else "",
        "state": state,
        "c": node["createdAt"],
        "u": node["updatedAt"],
    }


def _people_comments(node: dict, author: str) -> list[dict]:
    """Every comment by a person other than the issue author, oldest first."""
    seen: set[int] = set()
    out = []
    for comment in node["comments"]["nodes"] + node["tail"]["nodes"]:
        login, kind = _login(comment.get("author")), (comment.get("author") or {}).get("__typename")
        if not model.is_human(login, kind) or login.lower() == author.lower():
            continue
        moment = model.iso_ms(comment.get("createdAt"))
        if moment is None:
            continue
        # The tail overlaps with the first page on a short thread.
        key = hash((login, comment.get("createdAt")))
        if key in seen:
            continue
        seen.add(key)
        out.append({"who": login.lower(), "at": moment})
    out.sort(key=lambda reply: reply["at"])
    return out


def first_answer_hours(node: dict) -> float | None:
    created = model.iso_ms(node["createdAt"])
    if created is None:
        return None
    author = _login(node.get("author")).lower()
    moments = [
        model.iso_ms(comment.get("createdAt"))
        for comment in node["comments"]["nodes"]
        if (comment.get("authorAssociation") or "") in INSIDERS
        and model.is_human(_login(comment.get("author")), (comment.get("author") or {}).get("__typename"))
        and _login(comment.get("author")).lower() != author
    ]
    moments = [moment for moment in moments if moment is not None]
    return (min(moments) - created) / model.MS_PER_HOUR if moments else None


# -- the scan --------------------------------------------------------------


def scan(client: GitHubClient, log, *, closed: bool = False) -> list[dict]:
    """Every open issue, or with ``closed`` every issue closed or otherwise
    updated in the last ``ISSUE_DAYS`` days.

    A page GitHub cannot deliver is asked for again with fewer issues; if
    even that fails the scan raises :class:`GitHubError` and the run keeps
    the issues of the previous one.
    """
    variables = {"owner": client.owner, "repo": client.repo, "states": ["CLOSED"] if closed else ["OPEN"], "after": None, "first": PAGE_SIZES[0]}
    if closed:
        variables["since"] = model.ms_iso(model.now_ms() - ISSUE_DAYS * model.MS_PER_DAY)
    nodes: list[dict] = []
    size_index = 0
    try:
        while True:
            size = PAGE_SIZES[size_index]
            variables["first"] = size
            try:
                page = client.graphql(queries.ISSUES_PAGE, variables)
            except TransientError as err:
                if size_index + 1 < len(PAGE_SIZES):
                    size_index += 1
                    log("issue page timed out at %d issues, retrying with %d", size, PAGE_SIZES[size_index])
                    continue
                raise GitHubError(f"issues could not be read past this point: {str(err)[:120]}") from err
            connection = client.repository(page)["issues"]
            if not connection["nodes"]:
                return nodes
            nodes.extend(connection["nodes"])
            log("issue page: %d read, %d in all", len(connection["nodes"]), len(nodes))
            if not connection["pageInfo"]["hasNextPage"]:
                return nodes
            variables["after"] = connection["pageInfo"]["endCursor"]
    except (KeyError, TypeError) as err:
        raise GitHubError(f"the issue page did not have the expected shape: {err!r}") from err


def read_all(client: GitHubClient, log) -> list[dict]:
    """The open issues and the recently closed ones, the open ones first."""
    return scan(client, log) + scan(client, log, closed=True)


# -- aggregates ------------------------------------------------------------


def flow(nodes: list[dict], now: int, starts: list[int]) -> dict:
    """Issues opened and closed per week (the last ``WEEKS``) and per month (the last ``MONTHS``)."""
    months = model.month_keys(model.months_back(now, MONTHS), now)
    week = [{"d": model.ms_iso(start), "created": 0, "closed": 0} for start in starts]
    month = [{"d": key, "created": 0, "closed": 0} for key in months]
    for node in nodes:
        created = model.iso_ms(node.get("createdAt"))
        closed = model.iso_ms(node.get("closedAt")) if node["state"] == "CLOSED" else None

        def add(moment: int | None, key: str) -> None:
            if moment is None:
                return
            index = model.week_index(moment, starts)
            if index is not None:
                week[index][key] += 1
            name = model.month_key(moment)
            if name in months:
                month[months.index(name)][key] += 1

        add(created, "created")
        add(closed, "closed")
    return {"week": week, "month": month}


def reply_counts(nodes: list[dict], logins: list[str], now: int) -> dict[str, dict]:
    """Per person: how many issue comments they wrote in each window."""
    wanted = {login.lower() for login in logins}
    out = {login: {days: 0 for days in stats.WINDOWS} for login in wanted}
    for node in nodes:
        for reply in _people_comments(node, _login(node.get("author"))):
            login = reply["who"]
            if login not in wanted:
                continue
            for days in out[login]:
                if days == 0 or reply["at"] >= now - days * model.MS_PER_DAY:
                    out[login][days] += 1
    return out
