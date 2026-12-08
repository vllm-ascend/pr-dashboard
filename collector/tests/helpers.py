"""Shared fixtures for the collector tests: sample rosters, PR records and a canned GitHub client."""
from __future__ import annotations

import json
import re

from .. import model
from ..github import GitHubClient, TransientError

NOW = model.iso_ms("2026-12-07T10:00:00Z")  # a Monday, 18:00 in Beijing
DAY = model.MS_PER_DAY
HOUR = model.MS_PER_HOUR
ALIAS_NUMBER = re.compile(r"pullRequest\(number: (\d+)\)")


def ago(ms_ago: int) -> str:
    return model.ms_iso(NOW - ms_ago)


# The constructs of the real file: section titles, a note quoting a path, a
# directory rule, a glob, a SKIP marker comment and a doubled '@'.
CODEOWNERS = """\
# See https://help.github.com/articles/about-codeowners/ for info
# models
/vllm_ascend/models/qwen3.py @alice @@bob
/vllm_ascend/models/ @Carol
# ops
/vllm_ascend/ops/*.py @dave
/vllm_ascend/ops/triton/ @erin
# /vllm_ascend/ops/triton/README.md is tracked elsewhere
# SKIP(owner): /tests/ut/
# release_notes
/release_notes/ @alice
# docs
/docs/ @heidi
"""

CONTRIBUTORS = """\
# Committers and Contributors

## Committers

| Name | GitHub ID | Date |
|:-----------:|:-----:|:-----------:|
| Alice A | [@alice](https://github.com/alice) | 2025/01 |
| Carol C | [@Carol](https://github.com/Carol) | 2026/01 |

## Emeritus Committers

| Name | GitHub ID | Date |
|:-----------:|:-----:|:-----------:|
| Old One | [@old-one](https://github.com/old-one) | 2025/01 |

## Contributors

Thanks to [@someone](https://github.com/someone).
"""


def review(who: str, state: str, ms_ago: int, *, kind: str = "User", inline: int = 0, body: int = 0) -> list:
    return [who, kind, state, ago(ms_ago), inline, body]


def detail(**overrides) -> dict:
    """A stored open-PR record in the shape ``fetch._complete`` produces."""
    base = {
        "n": 1,
        "title": "PR 1",
        "created": ago(10 * DAY),
        "updated": ago(DAY),
        "draft": False,
        "mergeable": "MERGEABLE",
        "mergeState": "CLEAN",
        "author": "author",
        "assoc": "NONE",
        "add": 10,
        "del": 2,
        "nf": 1,
        "labels": [],
        "requested": [],
        "push": ago(2 * DAY),
        "head": "abc",
        "gate": None,
        "jobs": {},
        "dco": None,
        "decision": "",
        "unresolved": 0,
        "reviews": [],
        "files": ["vllm_ascend/models/qwen3.py"],
        "full": True,
    }
    base.update(overrides)
    return base


def review_node(who, state, ms_ago, *, kind="User", inline=0, body=""):
    return {
        "databaseId": 1,
        "state": state,
        "submittedAt": ago(ms_ago),
        "body": body,
        "author": {"login": who, "__typename": kind},
        "comments": {"totalCount": inline},
    }


def pr_node(number: int, **overrides) -> dict:
    """A PR as the detail query returns it."""
    files = overrides.pop("files", ["vllm_ascend/models/qwen3.py"])
    labels = overrides.pop("labels", [])
    requested = overrides.pop("requested", [])
    reviews = overrides.pop("reviews", [])
    contexts = overrides.pop("contexts", [])
    commits = overrides.pop("commits", [{"committedDate": ago(2 * DAY), "pushedDate": None}])
    node = {
        "number": number,
        "title": f"PR {number}",
        "createdAt": ago(10 * DAY),
        "updatedAt": ago(DAY),
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "author": {"login": f"author{number}", "__typename": "User"},
        "authorAssociation": "NONE",
        "additions": 10,
        "deletions": 2,
        "changedFiles": len(files),
        "labels": {"nodes": [{"name": name} for name in labels]},
        "reviewRequests": {"nodes": [{"requestedReviewer": {"__typename": "User", "login": who}} for who in requested]},
        "headRefOid": "abc",
        "commits": {"nodes": [{"commit": commit} for commit in commits]},
        "statusCheckRollup": {
            "contexts": {
                "totalCount": len(contexts),
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": contexts,
            }
        },
        "reviews": {
            "totalCount": len(reviews),
            "pageInfo": {"hasPreviousPage": False, "startCursor": None},
            "nodes": reviews,
        },
        "reviewThreads": {"nodes": []},
        "reviewDecision": "",
        "files": {
            "totalCount": len(files),
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"path": path} for path in files],
        },
    }
    node.update(overrides)
    return node


def check_run(name, status="COMPLETED", conclusion="SUCCESS", database_id=1):
    return {"__typename": "CheckRun", "databaseId": database_id, "name": name, "status": status, "conclusion": conclusion, "startedAt": ago(HOUR)}


def light_node(number, *, draft=False, mergeable="MERGEABLE", created_days_ago=1, updated_days_ago=1, labels=()):
    return {
        "number": number,
        "createdAt": ago(created_days_ago * DAY),
        "updatedAt": ago(updated_days_ago * DAY),
        "isDraft": draft,
        "mergeable": mergeable,
        "author": {"login": f"author{number}"},
        "labels": {"nodes": [{"name": name} for name in labels]},
    }


def closed_node(number, *, updated_days_ago=1, closed_days_ago=1, reviews=(), by=None):
    """A closed PR as the closed-page query returns it."""
    return {
        "number": number,
        "createdAt": ago(10 * DAY),
        "updatedAt": ago(updated_days_ago * DAY),
        "closedAt": ago(closed_days_ago * DAY),
        "mergedAt": ago(closed_days_ago * DAY) if by else None,
        "mergedBy": {"login": by},
        "author": {"login": f"author{number}", "__typename": "User"},
        "reviews": {"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": list(reviews)},
    }

class CannedClient(GitHubClient):
    """A GitHub client that answers from memory.

    ``heavy`` numbers time out whenever they share a batch with another PR,
    the way a PR with a long E2E history does on the real API.
    """

    def __init__(
        self,
        nodes: dict[int, dict] | None = None,
        heavy: tuple[int, ...] = (),
        pages: dict | None = None,
        open_pages: list[list[dict]] | None = None,
        closed_pages: list[list[dict]] | None = None,
        issue_pages: list[list[dict]] | None = None,
        files: dict[str, tuple[str, str]] | None = None,
        mergeable: dict[int, str] | None = None,
        slow_closed_sizes: tuple[int, ...] = (),
        closed_error: Exception | None = None,
        pages_error: Exception | None = None,
        mangle=None,
    ):
        super().__init__("token", "owner", "repo", pause_seconds=0)
        # Raised for every request of a second page (earlier reviews, later files or checks).
        self.pages_error = pages_error
        # Last word on an answer, for shapes the options above do not cover:
        # called with the query and the whole response body before it is returned.
        self.mangle = mangle
        # Page sizes of the closed-PR query that time out, and an error to
        # raise for every closed page.
        self.slow_closed_sizes = set(slow_closed_sizes)
        self.closed_error = closed_error
        self.nodes = nodes or {}
        self.heavy = set(heavy)
        self.pages = pages or {}
        self.open_pages = list(open_pages or [])
        self.closed_pages = list(closed_pages or [])
        self.issue_pages = list(issue_pages or [])
        self.variables = []
        self.files = files or {}
        self.mergeable_states = mergeable or {}
        # Answers to the search API, in the order asked; 0 once used up.
        self.search_counts: list[int] = []
        self.searches: list[str] = []
        self.queries: list[str] = []
        self.rate = {"limit": 5000, "cost": 1, "remaining": 5000, "resetAt": "x"}

    def file(self, path, ref):
        return self.files[path]

    def search_count(self, query):
        self.searches.append(query)
        return self.search_counts.pop(0) if self.search_counts else 0

    def _send(self, url, payload=None):
        self._check_budget()  # the real _send starts with the same guard
        query = payload["query"]
        self.queries.append(query)
        self.variables.append(dict(payload["variables"]))
        self.request_count += 1
        data = {"rateLimit": self.rate}
        repository = data.setdefault("repository", {})
        if "fragment pr on PullRequest" in query:
            numbers = [int(text) for text in ALIAS_NUMBER.findall(query)]
            if len(numbers) > 1 and any(number in self.heavy for number in numbers):
                raise TransientError("HTTP 502: Server Error")
            for index, number in enumerate(numbers):
                if number in self.nodes:
                    repository[f"p{index}"] = self.nodes[number]
        elif "states: [OPEN]" in query:
            page = self.open_pages.pop(0)
            more = bool(self.open_pages)
            repository["pullRequests"] = {"pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None}, "nodes": page}
        elif "fragment issueNode on Issue" in query:
            if payload["variables"].get("first") in self.slow_closed_sizes:
                raise TransientError("HTTP 502: Bad Gateway")
            page = self.issue_pages.pop(0) if self.issue_pages else []
            more = bool(self.issue_pages)
            repository["issues"] = {"pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None}, "nodes": page}
        elif "states: [MERGED, CLOSED]" in query:
            if self.closed_error is not None:
                raise self.closed_error
            if payload["variables"].get("first") in self.slow_closed_sizes:
                raise TransientError("HTTP 502: Bad Gateway")
            if not self.closed_pages:
                raise AssertionError("no closed page left")
            page = self.closed_pages.pop(0)
            more = bool(self.closed_pages)
            repository["pullRequests"] = {"pageInfo": {"hasNextPage": more, "endCursor": "c" if more else None}, "nodes": page}
        elif "pullRequest(number: " in query and " number mergeable" in query:
            for index, text in enumerate(re.findall(r"p(\d+): pullRequest\(number: (\d+)\) \{ number mergeable \}", query)):
                if int(text[1]) in self.mergeable_states:
                    repository[f"p{index}"] = {"number": int(text[1]), "mergeable": self.mergeable_states[int(text[1])]}
        else:
            number = payload["variables"]["number"]
            if self.pages_error is not None:
                raise self.pages_error
            pull = repository.setdefault("pullRequest", {"number": number})
            if "reviews(last: 100, before: $cursor)" in query:
                pull["reviews"] = self.pages[("reviews", number)]
            elif "files(first: 100, after: $cursor)" in query:
                pull["files"] = self.pages[("files", number)]
            elif "contexts(first: 100, after: $cursor)" in query:
                pull["statusCheckRollup"] = {"contexts": self.pages[("contexts", number)]}
        # The real API reports the budget on every response; graphql() reads it back.
        self.rate["remaining"] -= self.rate["cost"]
        body = {"data": data}
        if self.mangle is not None:
            self.mangle(query, body)
        return json.dumps(body).encode("utf-8")


def quiet(*args, **kwargs):
    """A stand-in for the logger the collector passes down."""
    return None

def issue_node(number, *, state="OPEN", author="someone", kind="User", labels=(), comments=(), title="A bug", created_days_ago=10, closed_days_ago=None, association="NONE"):
    """An issue as the issue query returns it.

    ``comments`` are ``(login, association, ms_ago)`` or ``(login, association, ms_ago, kind)``.
    """
    nodes = [
        {"author": {"login": who, "__typename": rest[0] if rest else "User"}, "authorAssociation": member, "createdAt": ago(when)}
        for who, member, when, *rest in comments
    ]
    return {
        "number": number,
        "title": title,
        "createdAt": ago(created_days_ago * DAY),
        "updatedAt": ago(0),
        "closedAt": ago(closed_days_ago * DAY) if closed_days_ago else None,
        "state": state,
        "author": {"login": author, "__typename": kind},
        "authorAssociation": association,
        "labels": {"nodes": [{"name": name} for name in labels]},
        "comments": {"totalCount": len(nodes), "nodes": nodes},
        "tail": {"nodes": nodes[-5:]},
    }
