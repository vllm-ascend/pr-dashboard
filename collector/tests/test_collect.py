"""The run itself: what gets re-read, how logins are spelled, and two passes over the same data."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from .. import collect
from .helpers import CODEOWNERS, CONTRIBUTORS, DAY, HOUR, NOW, CannedClient, ago, closed_node, detail, light_node, pr_node, review_node


def row(n, *, draft=False, mergeable="MERGEABLE", created_days_ago=1, updated="u"):
    return {"n": n, "created": ago(created_days_ago * DAY), "updated": updated, "draft": draft, "mergeable": mergeable, "author": f"a{n}", "labels": []}


def read(n, *, updated="u", fetched_ago=HOUR, gate=None):
    return {"n": n, "u": updated, "f": NOW - fetched_ago, "d": detail(n=n, gate=gate)}


class PlanReadsTest(unittest.TestCase):
    def test_what_a_run_reads_again(self):
        light = [
            row(1),
            row(2),
            row(3),
            row(4),
            row(5, draft=True),
            row(6, created_days_ago=100),
            row(7, mergeable="CONFLICTING"),
        ]
        detail_state = {
            2: read(2),
            3: read(3, updated="changed"),
            4: read(4, gate={"status": "IN_PROGRESS", "conclusion": None, "at": ago(HOUR)}),
            5: read(5, fetched_ago=HOUR),
            6: read(6, fetched_ago=8 * DAY),
            7: read(7, updated="changed"),
        }
        # Counted PRs first: CI running, never read, changed, then read again; then the rest in the same order.
        self.assertEqual(collect.plan_reads(light, detail_state, NOW, NOW - 90 * DAY), [4, 1, 3, 2, 7, 6])

    def test_above_the_limit_only_changed_prs_and_a_rotating_slice_are_read(self):
        old_limit = collect.FULL_REFRESH_LIMIT
        collect.FULL_REFRESH_LIMIT = 1
        try:
            light = [row(1), row(2), row(3)]
            # Read an hour ago and unchanged: skipped. Thirteen hours ago: read again. Changed: read.
            detail_state = {1: read(1, fetched_ago=HOUR), 2: read(2, fetched_ago=13 * HOUR), 3: read(3, updated="changed")}
            self.assertEqual(collect.plan_reads(light, detail_state, NOW, NOW - 90 * DAY), [3, 2])
        finally:
            collect.FULL_REFRESH_LIMIT = old_limit


class NamesTest(unittest.TestCase):
    def test_github_spelling_wins_then_the_roster_files(self):
        detail_state = {
            1: {"d": detail(n=1, author="Wangxy", reviews=[["ZT-AIA", "User", "APPROVED", ago(HOUR), 0, 0], ["Heidi", "User", "APPROVED", ago(HOUR), 0, 0], ["Heidi", "User", "COMMENTED", ago(HOUR), 0, 0]])},
            2: {"d": detail(n=2, author="dave")},
        }
        closed = {9: {"n": 9, "author": "someone", "by": "liqian79", "reviews": [["bob", "User", "APPROVED", ago(HOUR), 0, 0]]}}
        light = [row(3, created_days_ago=0) | {"author": "Foo"}]
        names = collect.display_names(detail_state, closed, light, CODEOWNERS, ["alice", "Carol"])
        self.assertEqual(names, {
            "wangxy": "Wangxy", "zt-aia": "ZT-AIA", "heidi": "Heidi", "dave": "dave", "liqian79": "liqian79", "someone": "someone",
            "bob": "bob", "foo": "Foo", "alice": "alice", "carol": "Carol", "erin": "erin",
        })


class StateFilesTest(unittest.TestCase):
    def test_jsonl_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "detail.jsonl")
            collect._write_jsonl(path, [{"n": 2, "u": "b"}, {"n": 1, "u": "a"}])
            self.assertEqual([record["n"] for record in collect._read_jsonl(path).values()], [2, 1])
            self.assertEqual(collect._read_json(os.path.join(tmp, "missing.json"), {"runs": 0}), {"runs": 0})
            collect._write_json(os.path.join(tmp, "sync.json"), {"runs": 1})
            self.assertEqual(collect._read_json(os.path.join(tmp, "sync.json"), {}), {"runs": 1})
            self.assertFalse(os.path.exists(path + ".tmp"))


class MainTest(unittest.TestCase):
    @staticmethod
    def load(out, name):
        with open(os.path.join(out, name), encoding="utf-8") as handle:
            return json.load(handle)

    def canned(self):
        return CannedClient(
            nodes={n: pr_node(n) for n in (1, 2, 3, 4)},
            open_pages=[
                [light_node(1), light_node(2, draft=True)],
                [light_node(3, mergeable="CONFLICTING"), light_node(4, created_days_ago=100, updated_days_ago=50)],
            ],
            closed_pages=[[closed_node(9, by="alice")], [closed_node(10, updated_days_ago=100)]],
            files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co-sha"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb-sha")},
        )

    def test_two_runs_over_the_same_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            first = self.canned()
            self.assertEqual(collect.main(["--state", state, "--out", out], client=first), 0)

            prs = self.load(out, "prs.json")
            summary = self.load(out, "summary.json")
            self.assertEqual([(pr["n"], pr["state"]) for pr in prs], [(1, "first_review")])
            self.assertEqual(summary["scope"], {"open": 4, "draft": 1, "old": 1, "conflict": 1, "unknown": 0, "counted": 1})
            self.assertEqual((summary["complete"], summary["notes"]), (True, []))
            self.assertEqual(summary["people"]["pending"]["bob"], {"total": 1, "owner": 1, "sole": 0, "recheck": 0, "requested": 0, "oldest": 10})
            self.assertEqual([(o["login"], o["name"]) for o in summary["people"]["owners"]], [
                ("alice", "alice"), ("bob", "bob"), ("carol", "Carol"), ("dave", "dave"), ("erin", "erin"), ("heidi", "heidi"),
            ])
            alice = summary["people"]["maintainers"][0]
            self.assertEqual((alice["name"], alice["isO"], alice["win"]["7"]["merges"]), ("alice", True, 1))
            self.assertEqual(summary["sources"], {"codeowners": "co-sha", "committers": "cb-sha"})
            self.assertEqual(len(collect._read_jsonl(os.path.join(state, collect.STATE_DETAIL))), 4)
            self.assertEqual([record["n"] for record in collect._read_jsonl(os.path.join(state, collect.STATE_CLOSED)).values()], [9])
            self.assertEqual(collect._read_json(os.path.join(state, collect.STATE_SYNC), {})["runs"], 1)

            # Second run: the counted PR is read again, the other open PRs are
            # still fresh, and the closed PRs did not change.
            second = self.canned()
            self.assertEqual(collect.main(["--state", state, "--out", out], client=second), 0)
            batches = [query for query in second.queries if "fragment pr on PullRequest" in query]
            self.assertEqual([query.count("pullRequest(number:") for query in batches], [1])
            self.assertEqual(len(second.closed_pages), 1)
            self.assertEqual(collect._read_json(os.path.join(state, collect.STATE_SYNC), {})["runs"], 2)

            # Offline: the same page again without asking GitHub for anything.
            before = collect._read_json(os.path.join(out, "prs.json"), {})
            unused = self.canned()

            def refused(*args, **kwargs):
                raise AssertionError("the offline run asked GitHub")

            unused._send = refused
            unused.file = refused
            self.assertEqual(collect.main(["--state", state, "--out", out, "--offline"], client=unused), 0)
            self.assertEqual(collect._read_json(os.path.join(out, "prs.json"), {}), before)

    def test_offline_needs_the_rosters_an_earlier_run_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            self.assertEqual(collect.main(["--state", state, "--out", out, "--offline"]), 2)

    def test_a_pr_that_cannot_be_read_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            client = CannedClient(
                nodes={},
                open_pages=[[light_node(1)]],
                files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb")},
            )
            self.assertEqual(collect.main(["--state", state, "--out", out, "--skip-closed"], client=client), 0)
            summary = self.load(out, "summary.json")
            self.assertEqual(self.load(out, "prs.json"), [])
            self.assertFalse(summary["complete"])
            self.assertEqual(len(summary["notes"]), 1)
            self.assertIn("1 个计入的 PR", summary["notes"][0])

    def test_a_closed_history_that_cannot_be_read_does_not_cost_the_run(self):
        from ..github import GitHubError

        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            client = CannedClient(
                nodes={1: pr_node(1)},
                open_pages=[[light_node(1)]],
                closed_error=GitHubError("GraphQL: boom"),
                files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb")},
            )
            self.assertEqual(collect.main(["--state", state, "--out", out], client=client), 0)
            summary = self.load(out, "summary.json")
            self.assertEqual([(pr["n"], pr["state"]) for pr in self.load(out, "prs.json")], [(1, "first_review")])
            self.assertFalse(summary["complete"])
            self.assertIn("已关闭 PR 的历史没有读到", summary["notes"][0])
            # What was read before the failure is on disk for the next run.
            self.assertEqual([record["n"] for record in collect._read_jsonl(os.path.join(state, collect.STATE_DETAIL)).values()], [1])
            self.assertEqual([row["n"] for row in collect._read_jsonl(os.path.join(state, collect.STATE_LIGHT)).values()], [1])

    def test_an_answer_nobody_expected_costs_one_pr_not_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            client = CannedClient(
                nodes={1: pr_node(1), 3: pr_node(3)},
                open_pages=[[light_node(1), light_node(3, mergeable="CONFLICTING")]],
                closed_pages=[[]],
                files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb")},
            )
            original = client._send

            def breaking(url, payload=None):
                if "pullRequest(number: 3)" in payload["query"]:
                    raise KeyError("repository")
                return original(url, payload)

            client._send = breaking
            self.assertEqual(collect.main(["--state", state, "--out", out], client=client), 0)
            summary = self.load(out, "summary.json")
            self.assertEqual([pr["n"] for pr in self.load(out, "prs.json")], [1])
            # PR 3 is outside the counted set, so the page is complete without it.
            self.assertTrue(summary["complete"])

    def test_a_defect_in_one_phase_keeps_what_the_phases_before_it_read(self):
        from unittest import mock

        read = collect.fetch.fetch_details
        cases = [
            # The phase that breaks, what the page says, what is still published.
            (1, ["计入的 PR 没有读完", "1 个计入的 PR 还没有读到完整数据"], []),
            (3, ["范围外的 PR 没有读完"], [1]),
        ]
        for broken, expected, published in cases:
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as tmp:
                state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
                client = CannedClient(
                    nodes={1: pr_node(1), 3: pr_node(3)},
                    open_pages=[[light_node(1), light_node(3, mergeable="CONFLICTING")]],
                    closed_pages=[[]],
                    files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb")},
                )

                def leaking(client, numbers, now, log):
                    if broken in numbers:
                        raise KeyError("repository")
                    return read(client, numbers, now, log)

                with mock.patch.object(collect.fetch, "fetch_details", leaking):
                    self.assertEqual(collect.main(["--state", state, "--out", out], client=client), 0)
                summary = self.load(out, "summary.json")
                self.assertEqual([pr["n"] for pr in self.load(out, "prs.json")], published)
                self.assertFalse(summary["complete"])
                self.assertEqual(len(summary["notes"]), len(expected))
                for note, text in zip(summary["notes"], expected):
                    self.assertIn(text, note)
                self.assertEqual([row["n"] for row in collect._read_jsonl(os.path.join(state, collect.STATE_LIGHT)).values()], [1, 3])

    def test_no_token_is_an_error(self):
        self.assertEqual(collect.main(["--state", "/tmp/unused-state", "--out", "/tmp/unused-out"]), 2)


if __name__ == "__main__":
    unittest.main()
