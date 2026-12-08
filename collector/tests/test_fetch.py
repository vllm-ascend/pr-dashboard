"""Reading from GitHub: what a PR's checks mean, and how batches react to timeouts and budgets."""
from __future__ import annotations

import unittest

from .. import fetch
from ..github import BudgetExhausted, TransientError
from .helpers import DAY, HOUR, NOW, CannedClient, ago, check_run, light_node, pr_node, quiet, review_node


def run(name, status="COMPLETED", conclusion="SUCCESS", database_id=1, started=None):
    return check_run(name, status, conclusion, database_id) | ({"startedAt": started} if started else {})


class ChecksTest(unittest.TestCase):
    def test_the_latest_gate_run_wins_and_only_e2e_jobs_are_kept(self):
        contexts = [
            run("ci-gate", conclusion="FAILURE", database_id=1),
            run("pre-commit", conclusion="FAILURE", database_id=2),
            run("pre-commit", database_id=3),
            run("cpu-ut (vllm@0.17.0)", database_id=4),
            run("lint / pre-commit", conclusion="FAILURE", database_id=5),
            run("ci-gate", database_id=6),
            {"__typename": "StatusContext", "context": "DCO", "state": "PENDING", "createdAt": ago(3 * HOUR)},
            {"__typename": "StatusContext", "context": "Devin Review", "state": "FAILURE", "createdAt": ago(HOUR)},
            {"__typename": "StatusContext", "context": "DCO", "state": "SUCCESS", "createdAt": ago(HOUR)},
        ]
        checks = fetch.summarise_checks(contexts)
        self.assertEqual(checks["gate"]["conclusion"], "SUCCESS")
        self.assertEqual(checks["jobs"], {
            "pre-commit": {"status": "COMPLETED", "conclusion": "SUCCESS"},
            "cpu-ut (vllm@0.17.0)": {"status": "COMPLETED", "conclusion": "SUCCESS"},
        })
        self.assertEqual(checks["dco"], "SUCCESS")
        self.assertEqual(checks["checks"], 9)

    def test_nothing_ran(self):
        self.assertEqual(fetch.summarise_checks([]), {"gate": None, "jobs": {}, "dco": None, "checks": 0})


class NodeTest(unittest.TestCase):
    def test_requested_reviewers_are_folded_to_keys(self):
        node = {"reviewRequests": {"nodes": [
            {"requestedReviewer": {"__typename": "User", "login": "ZT-AIA"}},
            {"requestedReviewer": {"__typename": "Team", "name": "core"}},
            {"requestedReviewer": {"__typename": "User", "login": "zt-aia"}},
            {"requestedReviewer": None},
        ]}}
        self.assertEqual(fetch._requested(node), ["zt-aia", "@core"])

    def test_reviews_keep_the_body_length_not_the_body(self):
        raw = fetch._reviews_raw([
            review_node("alice", "APPROVED", HOUR, inline=2, body="  nice  "),
            review_node(None, "APPROVED", HOUR) | {"author": None},
        ])
        self.assertEqual(raw, [["alice", "User", "APPROVED", ago(HOUR), 2, 4]])

    def test_last_push_falls_back_to_the_committer_date(self):
        node = {"createdAt": ago(10 * DAY)}
        commits = [{"pushedDate": None, "committedDate": ago(3 * DAY)}, {"pushedDate": ago(DAY), "committedDate": ago(5 * DAY)}]
        self.assertEqual(fetch._last_push(node, commits), ago(DAY))
        self.assertEqual(fetch._last_push(node, []), ago(10 * DAY))


class CompleteTest(unittest.TestCase):
    def test_long_connections_are_read_to_the_end(self):
        node = pr_node(7, files=[f"f{i}" for i in range(100)], reviews=[review_node("a", "APPROVED", HOUR)])
        node["files"]["totalCount"] = 130
        node["files"]["pageInfo"] = {"hasNextPage": True, "endCursor": "c1"}
        node["reviews"]["pageInfo"] = {"hasPreviousPage": True, "startCursor": "s1"}
        node["statusCheckRollup"]["contexts"]["pageInfo"] = {"hasNextPage": True, "endCursor": "x1"}
        client = CannedClient(pages={
            ("files", 7): {"totalCount": 130, "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [{"path": f"f{i}"} for i in range(100, 130)]},
            ("reviews", 7): {"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": [review_node("b", "CHANGES_REQUESTED", 3 * DAY)]},
            ("contexts", 7): {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [run("ci-gate", conclusion="FAILURE", database_id=9)]},
        })
        record = fetch._complete(client, node)
        self.assertEqual(len(record["files"]), 130)
        self.assertEqual([r[0] for r in record["reviews"]], ["a", "b"])
        self.assertEqual(record["gate"]["conclusion"], "FAILURE")
        self.assertEqual(record["nf"], 100)
        self.assertTrue(record["full"])
        self.assertEqual(record["push"], ago(2 * DAY))
        self.assertEqual(record["requested"], [])
        self.assertEqual((record["decision"], record["unresolved"]), ("", 0))

    def test_githubs_review_verdict_and_open_threads_are_kept(self):
        node = pr_node(7, reviewDecision="REVIEW_REQUIRED", reviewThreads={"nodes": [{"isResolved": True}, {"isResolved": False}, {"isResolved": False}]})
        record = fetch._complete(CannedClient(), node)
        self.assertEqual((record["decision"], record["unresolved"]), ("REVIEW_REQUIRED", 2))

    def test_a_history_cut_short_by_the_page_limit_is_flagged(self):
        old_limit = fetch.MAX_REVIEW_PAGES
        fetch.MAX_REVIEW_PAGES = 1
        try:
            node = pr_node(7, createdAt=ago(100 * DAY))
            node["reviews"]["pageInfo"] = {"hasPreviousPage": True, "startCursor": "s1"}
            never_ends = {"pageInfo": {"hasPreviousPage": True, "startCursor": "s0"}, "nodes": [review_node("b", "COMMENTED", 50 * DAY)]}
            client = CannedClient(pages={("reviews", 7): never_ends})
            self.assertFalse(fetch._complete(client, node)["full"])
        finally:
            fetch.MAX_REVIEW_PAGES = old_limit


class FetchDetailsTest(unittest.TestCase):
    def setUp(self):
        self.old_delays = fetch.SINGLE_RETRY_DELAYS_SECONDS
        fetch.SINGLE_RETRY_DELAYS_SECONDS = (0, 0)

    def tearDown(self):
        fetch.SINGLE_RETRY_DELAYS_SECONDS = self.old_delays

    def test_a_timeout_splits_the_batch_and_retries_the_culprit_alone(self):
        client = CannedClient(nodes={n: pr_node(n) for n in range(1, 9)}, heavy={3})
        old_batch = fetch.DETAIL_BATCH_SIZE
        fetch.DETAIL_BATCH_SIZE = 8
        try:
            records, failed, exhausted = fetch.fetch_details(client, list(range(1, 9)), quiet)
        finally:
            fetch.DETAIL_BATCH_SIZE = old_batch
        self.assertEqual(sorted(records), list(range(1, 9)))
        self.assertEqual(failed, {})
        self.assertFalse(exhausted)
        # Halved depth first: 8, 4, 2 + 2, then the heavy PR by itself, then the other half.
        sizes = [query.count("pullRequest(number:") for query in client.queries]
        self.assertEqual(sizes, [8, 4, 2, 2, 1, 1, 4])

    def test_a_pr_that_never_answers_is_reported_not_retried_forever(self):
        nodes = {n: pr_node(n) for n in range(1, 4)}
        client = CannedClient(nodes=nodes, heavy={2})
        client.heavy_alone = True
        original = client._send

        def stubborn(url, payload=None):
            if any(f"pullRequest(number: {n})" in payload["query"] for n in (2,)):
                from ..github import TransientError
                raise TransientError("HTTP 504: Gateway Timeout")
            return original(url, payload)

        client._send = stubborn
        records, failed, exhausted = fetch.fetch_details(client, [1, 2, 3], quiet)
        self.assertEqual(sorted(records), [1, 3])
        self.assertIn("timed out", failed[2])
        self.assertFalse(exhausted)

    def test_a_page_that_comes_back_empty_costs_its_pr_and_nothing_else(self):
        # What a cold start ran into: HTTP 200, but the second page of checks
        # is not in the answer, either because GitHub gave up on the query or
        # because it left the connection out.
        node = pr_node(7)
        node["statusCheckRollup"]["contexts"]["pageInfo"] = {"hasNextPage": True, "endCursor": "x1"}
        later = {"totalCount": 101, "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}

        def given_up(body):
            body["data"] = {}
            body["errors"] = [{"path": ["repository"], "message": "Something went wrong"}]

        def left_out(body):
            body["data"]["repository"]["pullRequest"] = {"number": 7}

        for shape, rewrite in (("given up", given_up), ("left out", left_out)):
            with self.subTest(shape):
                client = CannedClient(nodes={7: node, 8: pr_node(8)}, pages={("contexts", 7): later})
                client.mangle = lambda query, body: rewrite(body) if "after: $cursor" in query else None
                records, failed, exhausted = fetch.fetch_details(client, [7, 8], quiet)
                self.assertEqual(sorted(records), [8])
                self.assertIn("timed out", failed[7])
                self.assertFalse(exhausted)

    def test_the_budget_stops_the_reads_and_says_so(self):
        client = CannedClient(nodes={n: pr_node(n) for n in range(50)})
        client.reserve_points = 150
        client.rate["remaining"] = 151
        records, failed, exhausted = fetch.fetch_details(client, list(range(50)), quiet)
        self.assertEqual(len(records), 40)
        self.assertEqual(failed, {})
        self.assertTrue(exhausted)

    def test_prs_github_does_not_return_are_failures(self):
        client = CannedClient(nodes={1: pr_node(1)})
        records, failed, exhausted = fetch.fetch_details(client, [1, 2], quiet)
        self.assertEqual(list(records), [1])
        self.assertEqual(list(failed), [2])


class ScanTest(unittest.TestCase):
    def test_scan_open_follows_the_pages(self):
        client = CannedClient(open_pages=[[light_node(2), light_node(1)], [light_node(3, draft=True)]])
        rows = fetch.scan_open(client)
        self.assertEqual([row["n"] for row in rows], [2, 1, 3])
        self.assertEqual([row["draft"] for row in rows], [False, False, True])
        self.assertEqual(len(client.queries), 2)

    def test_unresolved_mergeability_is_asked_for_again(self):
        old_waits = fetch.MERGEABLE_RECHECK_WAITS_SECONDS
        fetch.MERGEABLE_RECHECK_WAITS_SECONDS = (0, 0)
        try:
            rows = [{"n": 1, "draft": False, "mergeable": "UNKNOWN"}, {"n": 2, "draft": False, "mergeable": "UNKNOWN"}, {"n": 3, "draft": True, "mergeable": "UNKNOWN"}]
            client = CannedClient(mergeable={1: "MERGEABLE", 3: "CONFLICTING"})
            # PR 2 never answers and is asked for on every round; the draft is never asked for.
            self.assertEqual(fetch.resolve_mergeable(client, rows, quiet), 1)
            self.assertEqual([row["mergeable"] for row in rows], ["MERGEABLE", "UNKNOWN", "UNKNOWN"])
        finally:
            fetch.MERGEABLE_RECHECK_WAITS_SECONDS = old_waits

    def test_mergeability_settles_as_soon_as_everything_is_known(self):
        old_waits = fetch.MERGEABLE_RECHECK_WAITS_SECONDS
        fetch.MERGEABLE_RECHECK_WAITS_SECONDS = (0, 0, 0)
        try:
            rows = [{"n": 1, "draft": False, "mergeable": "MERGEABLE"}]
            self.assertEqual(fetch.resolve_mergeable(CannedClient(), rows, quiet), 0)
        finally:
            fetch.MERGEABLE_RECHECK_WAITS_SECONDS = old_waits

    def closed_node(self, n, updated_ago=DAY, reviews=()):
        return {
            "number": n,
            "createdAt": ago(10 * DAY),
            "updatedAt": ago(updated_ago),
            "closedAt": ago(DAY),
            "mergedAt": None,
            "mergedBy": {"login": None},
            "author": {"login": "a", "__typename": "User"},
            "authorAssociation": "NONE",
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
            "labels": {"nodes": []},
            "reviews": {"pageInfo": {"hasPreviousPage": False, "startCursor": None}, "nodes": list(reviews)},
        }

    def test_closed_scan_reads_what_changed_and_stops_at_the_past(self):
        horizon = NOW - 91 * DAY
        pages = [
            [self.closed_node(1), self.closed_node(2)],
            [self.closed_node(3), self.closed_node(4), self.closed_node(5, updated_ago=100 * DAY)],
        ]
        client = CannedClient(closed_pages=pages)
        fresh, exhausted = fetch.scan_closed(client, {1: ago(DAY), 3: ago(DAY)}, horizon, quiet)
        self.assertEqual([record["n"] for record in fresh], [2, 4])
        self.assertFalse(exhausted)
        self.assertEqual(fresh[0]["full"], True)
        self.assertEqual(len(client.queries), 2)

    def test_until_the_history_was_read_once_a_known_page_does_not_end_the_walk(self):
        horizon = 0
        pages = [[self.closed_node(1)], [self.closed_node(2), self.closed_node(3)]]
        client = CannedClient(closed_pages=[list(page) for page in pages])
        fresh, exhausted = fetch.scan_closed(client, {1: ago(DAY), 3: ago(DAY)}, horizon, quiet, settled=False)
        self.assertEqual(([record["n"] for record in fresh], exhausted, len(client.queries)), ([2], False, 2))
        client = CannedClient(closed_pages=[list(page) for page in pages])
        fresh, exhausted = fetch.scan_closed(client, {1: ago(DAY), 3: ago(DAY)}, horizon, quiet)
        self.assertEqual(([record["n"] for record in fresh], exhausted, len(client.queries)), ([], False, 1))

    def test_a_page_that_times_out_is_asked_for_in_smaller_pieces(self):
        horizon = NOW - 91 * DAY
        client = CannedClient(closed_pages=[[self.closed_node(1)], [self.closed_node(2), self.closed_node(3)]], slow_closed_sizes=(100, 50))
        fresh, stopped_early = fetch.scan_closed(client, {}, horizon, quiet)
        self.assertEqual([record["n"] for record in fresh], [1, 2, 3])
        self.assertFalse(stopped_early)
        # 100 fails, 50 fails, 25 works; the smaller page size is kept for the rest of the scan.
        self.assertEqual(len(client.queries), 4)
        self.assertFalse(client.closed_pages)

    def test_closed_scan_gives_up_after_the_smallest_page_fails(self):
        horizon = NOW - 91 * DAY
        client = CannedClient(closed_pages=[[self.closed_node(1)]], slow_closed_sizes=(100, 50, 25, 10))
        fresh, stopped_early = fetch.scan_closed(client, {}, horizon, quiet)
        self.assertEqual((fresh, stopped_early), ([], True))
        self.assertEqual(len(client.queries), len(fetch.CLOSED_PAGE_SIZES))

    def test_earlier_reviews_that_will_not_load_do_not_lose_the_pr(self):
        horizon = NOW - 91 * DAY
        node = self.closed_node(1, reviews=[review_node("a", "COMMENTED", DAY)])
        node["reviews"]["pageInfo"] = {"hasPreviousPage": True, "startCursor": "s"}
        client = CannedClient(pages_error=TransientError("HTTP 504"))
        record = fetch.normalise_closed(client, node, horizon)
        self.assertEqual([r[0] for r in record["reviews"]], ["a"])
        self.assertFalse(record["full"])

    def test_closed_scan_stops_at_a_page_that_did_not_change(self):
        horizon = NOW - 91 * DAY
        client = CannedClient(closed_pages=[[self.closed_node(1)], [self.closed_node(2)]])
        fresh, _ = fetch.scan_closed(client, {1: ago(DAY)}, horizon, quiet)
        self.assertEqual(fresh, [])
        self.assertEqual(len(client.closed_pages), 1)

    def test_closed_reviews_older_than_the_window_are_not_chased(self):
        horizon = NOW - 91 * DAY
        node = self.closed_node(1, reviews=[review_node("a", "COMMENTED", 100 * DAY)])
        node["reviews"]["pageInfo"] = {"hasPreviousPage": True, "startCursor": "s"}
        client = CannedClient()
        record = fetch.normalise_closed(client, node, horizon)
        self.assertEqual(len(record["reviews"]), 1)
        self.assertEqual(len(client.queries), 0)


if __name__ == "__main__":
    unittest.main()
