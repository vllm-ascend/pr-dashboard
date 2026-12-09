"""GitHub client for the collector: GraphQL plus the two REST file reads.

Only the standard library is used, so the collector runs on the bare
``python3`` of a GitHub Actions runner. Every request goes through
:meth:`GitHubClient._send`, which keeps the token out of error messages and
turns the failure modes into the three exceptions the collector reacts to.
"""
from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPHQL_URL = "https://api.github.com/graphql"
API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"
REQUEST_TIMEOUT_SECONDS = 40
# Waits before retrying a connection-level failure (reset, timeout).
NETWORK_RETRY_DELAYS_SECONDS = (5, 20, 60)
# GitHub also limits the pace of requests ("secondary rate limit") and answers
# 403 for a while. It passes; waiting is all that is needed.
SECONDARY_WAITS = 3
SECONDARY_WAIT_SECONDS = 30
SECONDARY_WAIT_MAX_SECONDS = 120
USER_AGENT = "vllm-ascend-pr-dashboard"


class GitHubError(Exception):
    """A request failed for a reason that retrying the same request will not fix."""


class TransientError(GitHubError):
    """GitHub gave up on the request (server error, node limit).

    Retry later or, for batched queries, ask for less per request.
    """


class BudgetExhausted(GitHubError):
    """The run reached the point budget set aside for it."""


def _describe(err: urllib.error.HTTPError) -> str:
    body = err.read().decode("utf-8", "replace")
    return f"HTTP {err.code}: {body[:300]}"


def _secondary_wait_seconds(err: urllib.error.HTTPError) -> int:
    """How long to wait after a secondary rate limit: what GitHub says, within bounds."""
    try:
        asked = int((err.headers or {}).get("Retry-After", ""))
    except (TypeError, ValueError):
        asked = 0
    return min(SECONDARY_WAIT_MAX_SECONDS, asked or SECONDARY_WAIT_SECONDS)


class GitHubClient:
    """GraphQL and REST access with a point budget.

    ``reserve_points`` is kept untouched at the end of the hour so that one
    collector run can never starve the repository's other workflows of API
    quota. Once the remaining points drop to the reserve, every call raises
    :class:`BudgetExhausted` and the collector finishes with what it has.
    """

    def __init__(
        self,
        token: str,
        owner: str,
        repo: str,
        reserve_points: int = 150,
        pause_seconds: float = 0.5,
    ):
        self._token = token
        self.owner = owner
        self.repo = repo
        self.reserve_points = reserve_points
        self.pause_seconds = pause_seconds
        self.points_spent = 0
        self.points_limit: int | None = None
        self.points_remaining: int | None = None
        self.points_reset_at: str | None = None
        self.request_count = 0
        self.field_errors: list[str] = []
        self.last_field_error = ""

    # -- low level ---------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": API_VERSION,
        }

    def _check_budget(self) -> None:
        if self.points_remaining is not None and self.points_remaining <= self.reserve_points:
            raise BudgetExhausted(
                f"{self.points_remaining} GraphQL points left, at the reserve of {self.reserve_points}"
            )

    def _send(self, url: str, payload: dict | None = None) -> bytes:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = self._headers()
        if data is not None:
            headers["Content-Type"] = "application/json"
        self._check_budget()
        attempt, secondary_waits = 0, 0
        while True:
            self.request_count += 1
            try:
                request = urllib.request.Request(url, data=data, headers=headers)
                with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    body = response.read()
            except urllib.error.HTTPError as err:
                text = _describe(err)
                lowered = text.lower()
                if err.code in (403, 429) and "rate limit" in lowered:
                    if "secondary rate limit" in lowered:
                        if secondary_waits < SECONDARY_WAITS:
                            secondary_waits += 1
                            time.sleep(_secondary_wait_seconds(err))
                            continue
                        raise TransientError(text) from None
                    raise BudgetExhausted(text) from None
                if err.code in (502, 503, 504):
                    # Almost always a query that ran past GitHub's execution
                    # time. Sending the same query again just times out again,
                    # so let the caller ask for less.
                    raise TransientError(text) from None
                raise GitHubError(text) from None
            except (OSError, http.client.HTTPException) as err:
                # URLError, a reset or a timeout while connecting, and a
                # connection that drops halfway through the answer.
                if attempt < len(NETWORK_RETRY_DELAYS_SECONDS):
                    time.sleep(NETWORK_RETRY_DELAYS_SECONDS[attempt])
                    attempt += 1
                    continue
                raise TransientError(f"network error: {err}") from None
            if self.pause_seconds:
                time.sleep(self.pause_seconds)
            return body

    # -- GraphQL -----------------------------------------------------------

    def _note_rate_limit(self, data: dict) -> None:
        rate = data.get("rateLimit")
        if not rate:
            return
        self.points_limit = rate.get("limit")
        self.points_spent += rate.get("cost", 0)
        self.points_remaining = rate.get("remaining")
        self.points_reset_at = rate.get("resetAt")

    def graphql(self, query: str, variables: dict | None = None) -> dict:
        """Run one query and return ``data``.

        A response can fail in part: one alias of a batch resolving to null,
        or the whole repository missing because GitHub gave up on a heavy
        query. Such errors are recorded (``field_errors``, ``last_field_error``)
        and the caller decides whether the data it needed is there, with
        :meth:`repository` doing that check for the common case.
        """
        self.last_field_error = ""
        body = json.loads(self._send(GRAPHQL_URL, {"query": query, "variables": variables or {}}))
        if not isinstance(body, dict):
            raise TransientError(f"GitHub answered with {type(body).__name__} instead of an object")
        errors = body.get("errors") or []
        data = body.get("data")
        if isinstance(data, dict):
            self._note_rate_limit(data)
        for err in errors:
            message = err.get("message", "")
            if not err.get("path"):
                if err.get("type") == "RATE_LIMITED":
                    raise BudgetExhausted(message)
                lowered = message.lower()
                if "node limit" in lowered or "timeout" in lowered:
                    raise TransientError(message)
                raise GitHubError(f"GraphQL: {message[:300]}")
            where = ".".join(str(p) for p in err["path"])
            self.field_errors.append(f"{where}: {message[:200]}")
            if not self.last_field_error or where == "repository":
                self.last_field_error = f"{where}: {message[:200]}"
        return data or {}

    def repository(self, data: dict) -> dict:
        """The ``repository`` object of a response, or :class:`TransientError`.

        A heavy query sometimes comes back with HTTP 200 and no repository at
        all. That is worth another try, or a smaller request.
        """
        repository = data.get("repository")
        if not isinstance(repository, dict):
            raise TransientError("GitHub returned no repository data" + (f" ({self.last_field_error})" if self.last_field_error else ""))
        return repository

    # -- REST --------------------------------------------------------------

    def file(self, path: str, ref: str) -> tuple[str, str]:
        """Return ``(text, blob sha)`` of a file on ``ref``."""
        url = "{}/repos/{}/{}/contents/{}?ref={}".format(
            API_ROOT,
            urllib.parse.quote(self.owner),
            urllib.parse.quote(self.repo),
            urllib.parse.quote(path),
            urllib.parse.quote(ref),
        )
        body = json.loads(self._send(url))
        if not isinstance(body, dict) or "content" not in body:
            raise GitHubError(f"{path} on {ref} is not a file")
        return base64.b64decode(body["content"]).decode("utf-8"), body["sha"]

    def search_count(self, query: str) -> int:
        """How many issues and pull requests match ``query``."""
        url = API_ROOT + "/search/issues?per_page=1&q=" + urllib.parse.quote(query)
        body = json.loads(self._send(url))
        if not isinstance(body, dict) or "total_count" not in body:
            raise GitHubError("the search API returned no count")
        return body["total_count"]

    def retry(self, action, tries: int = 3, delays: tuple[int, ...] = (5, 20)):
        """Run ``action`` again after a transient failure, at most ``tries`` times."""
        for attempt in range(tries):
            try:
                return action()
            except TransientError:
                if attempt == tries - 1:
                    raise
                time.sleep(delays[min(attempt, len(delays) - 1)])
        raise TransientError("unreachable")  # pragma: no cover
