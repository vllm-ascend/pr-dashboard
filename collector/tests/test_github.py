"""How the client reads what GitHub answers: answers that failed in part, and the point budget."""
from __future__ import annotations

import http.client
import io
import json
import unittest
import urllib.error
from unittest import mock

from ..github import BudgetExhausted, GitHubClient, GitHubError, TransientError


def answering(*bodies: dict) -> GitHubClient:
    """A client answered with ``bodies`` in order, the last one repeating."""
    queue = list(bodies)
    client = GitHubClient("token", "owner", "repo", pause_seconds=0)

    def send(url, payload=None):
        client._check_budget()  # the real _send starts with the same guard
        return json.dumps(queue.pop(0) if len(queue) > 1 else queue[0]).encode("utf-8")

    client._send = send  # type: ignore[method-assign]
    return client


def budget(remaining: int) -> dict:
    return {"rateLimit": {"limit": 5000, "cost": 2, "remaining": remaining, "resetAt": "x"}}


class GraphqlTest(unittest.TestCase):
    def test_an_answer_without_the_repository_is_detected(self):
        # HTTP 200, but GitHub gave up on the query and said so in an error with a path.
        client = answering({"data": {}, "errors": [{"path": ["repository"], "message": "Something went wrong while executing your query."}]})
        self.assertEqual(client.graphql("{ repository { name } }"), {})
        self.assertEqual(client.last_field_error, "repository: Something went wrong while executing your query.")
        with self.assertRaises(TransientError) as caught:
            client.repository({})
        self.assertIn("Something went wrong", str(caught.exception))

    def test_an_error_on_one_field_leaves_the_rest_of_the_answer_usable(self):
        data = {"repository": {"name": "vllm-ascend", "p0": None, "p1": {"number": 2}}}
        client = answering({"data": data, "errors": [{"path": ["repository", "p0"], "message": "too heavy"}]}, {"data": data})
        self.assertEqual(client.graphql("{ repository { name } }"), data)
        self.assertEqual(client.field_errors, ["repository.p0: too heavy"])
        self.assertEqual(client.repository(data)["p1"], {"number": 2})
        # The next answer starts with a clean slate.
        client.graphql("{ repository { name } }")
        self.assertEqual(client.last_field_error, "")

    def test_errors_without_a_path_end_the_query(self):
        cases = [
            ({"type": "RATE_LIMITED", "message": "rate limit"}, BudgetExhausted),
            ({"message": "Some node limit was reached"}, TransientError),
            ({"message": "Field 'foo' doesn't exist"}, GitHubError),
        ]
        for error, expected in cases:
            with self.subTest(error=error["message"]), self.assertRaises(expected):
                answering({"data": None, "errors": [error]}).graphql("{ repository { name } }")

    def test_the_budget_is_read_from_every_answer(self):
        client = answering({"data": dict(budget(998), repository={})}, {"data": dict(budget(996), repository={})})
        client.graphql("{ repository { name } }")
        client.graphql("{ repository { name } }")
        self.assertEqual((client.points_spent, client.points_limit, client.points_remaining), (4, 5000, 996))

    def test_the_reserve_stops_the_reads(self):
        client = answering({"data": budget(150)})
        with self.assertRaises(BudgetExhausted):
            client.graphql("{ repository { name } }")
            client.graphql("{ repository { name } }")

    def test_retry_waits_out_a_transient_failure(self):
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        answers = iter([TransientError("HTTP 502"), TransientError("HTTP 502"), "ok"])

        def flaky():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch("time.sleep") as sleep:
            self.assertEqual(client.retry(flaky, delays=(5, 20)), "ok")
        self.assertEqual([call.args for call in sleep.call_args_list], [(5,), (20,)])

    def test_retry_gives_up_after_the_last_try(self):
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        with mock.patch("time.sleep") as sleep, self.assertRaises(TransientError):
            client.retry(lambda: (_ for _ in ()).throw(TransientError("HTTP 504")), tries=3)
        self.assertEqual(sleep.call_count, 2)

    def test_a_connection_that_drops_mid_answer_is_asked_again(self):
        # Seen on a real run: 219 KB of a 284 KB answer, then the connection closed.
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        answer = mock.MagicMock()
        answer.__enter__.return_value = answer
        answer.read.return_value = b'{"data": {}}'
        outcomes = [http.client.IncompleteRead(b"half"), urllib.error.URLError(ConnectionResetError()), answer]

        def opening(request, timeout):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with mock.patch("urllib.request.urlopen", opening), mock.patch("time.sleep") as sleep:
            self.assertEqual(client.graphql("{ repository { name } }"), {})
        self.assertEqual(outcomes, [])
        self.assertEqual([call.args for call in sleep.call_args_list], [(5,), (20,)])

    def test_a_secondary_rate_limit_is_waited_out(self):
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        limited = urllib.error.HTTPError("https://api.github.com/graphql", 403, "Forbidden", {"Retry-After": "7"}, io.StringIO('{"message": "You have exceeded a secondary rate limit."}'))
        fine = mock.MagicMock()
        fine.__enter__.return_value = fine
        fine.read.return_value = b'{"data": {"repository": {}}}'
        outcomes = [limited, limited, fine]

        def opening(request, timeout):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with mock.patch("urllib.request.urlopen", opening), mock.patch("time.sleep") as sleep:
            self.assertEqual(client.graphql("{ repository { name } }"), {"repository": {}})
        self.assertEqual((outcomes, [call.args for call in sleep.call_args_list]), ([], [(7,), (7,)]))

    def test_a_secondary_rate_limit_that_does_not_lift_ends_the_request(self):
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        limited = urllib.error.HTTPError("https://api.github.com/graphql", 403, "Forbidden", {}, io.StringIO('{"message": "You have exceeded a secondary rate limit."}'))

        def opening(request, timeout):
            raise limited

        with mock.patch("urllib.request.urlopen", opening), mock.patch("time.sleep") as sleep, self.assertRaises(TransientError):
            client.graphql("{ repository { name } }")
        self.assertEqual([call.args for call in sleep.call_args_list], [(30,)] * 3)

    def test_an_answer_that_is_not_an_object_is_retried_later(self):
        client = GitHubClient("token", "owner", "repo", pause_seconds=0)
        client._send = lambda url, payload=None: b"[]"  # type: ignore[method-assign]
        with self.assertRaises(TransientError):
            client.graphql("{ repository { name } }")


if __name__ == "__main__":
    unittest.main()
