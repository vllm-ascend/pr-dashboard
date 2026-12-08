"""The run itself: what gets re-read, how logins are spelled, and two passes over the same data."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from .. import collect, history, stats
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
    @staticmethod
    def stamps(folder):
        return {name: os.stat(os.path.join(folder, name)).st_mtime_ns for name in os.listdir(folder)}

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            collect._checkpoint(tmp, light=[row(2), row(1)], detail={2: read(2), 1: read(1)}, closed={9: {"n": 9}})
            light, detail, closed = collect.load_state(tmp)
            self.assertEqual([r["n"] for r in light], [1, 2])
            self.assertEqual({n: (e["u"], e["f"], e["d"]["n"]) for n, e in detail.items()}, {1: ("u", NOW - HOUR, 1), 2: ("u", NOW - HOUR, 2)})
            self.assertEqual(list(closed), [9])
            self.assertEqual(collect._read_json(os.path.join(tmp, "missing.json"), {"runs": 0}), {"runs": 0})
            self.assertFalse([name for name in os.listdir(os.path.join(tmp, collect.STATE_OPEN)) if name.endswith(".tmp")])

    def test_only_what_changed_is_written_again(self):
        # The data branch gets a new copy of every changed file on every run,
        # so a PR that reads the same must keep its file as it is.
        with tempfile.TemporaryDirectory() as tmp:
            collect._checkpoint(tmp, detail={1: read(1), 2: read(2), 3: read(3)}, closed={9: {"n": 9}})
            folder = os.path.join(tmp, collect.STATE_OPEN)
            before = self.stamps(folder)
            # Read again a moment later: PR 1 is the same, PR 2 changed, PR 3 closed, PR 4 is new.
            later = {n: dict(e, f=e["f"] + 5 * HOUR) for n, e in collect.load_state(tmp)[1].items()}
            later[2] = dict(later[2], u="changed")
            del later[3]
            later[4] = read(4)
            collect._checkpoint(tmp, detail=later)
            after = self.stamps(folder)
            # Not written again, so the same file as before; the others are new.
            self.assertEqual((after["1.json"], collect._read_json(os.path.join(folder, "1.json"), None)), (before["1.json"], {"n": 1, "u": "u", "d": read(1)["d"]}))
            self.assertEqual(collect._read_json(os.path.join(folder, "2.json"), {})["u"], "changed")
            self.assertEqual(sorted(after), ["1.json", "2.json", "4.json"])
            self.assertEqual(sorted(collect.load_state(tmp)[1]), [1, 2, 4])
            self.assertEqual(collect.load_state(tmp)[1][1]["f"], NOW + 4 * HOUR)

    @staticmethod
    def write_legacy(tmp):
        for name, records in (("light.jsonl", [row(1), row(2)]), ("detail.jsonl", [read(1)]), ("closed.jsonl", [{"n": 9}])):
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as handle:
                handle.write("".join(collect._dump(record) + "\n" for record in records))

    def test_a_state_from_before_the_per_pr_files_is_read_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write_legacy(tmp)
            light, detail, closed = collect.load_state(tmp)
            self.assertEqual(([r["n"] for r in light], sorted(detail), sorted(closed)), ([1, 2], [1], [9]))
            self.assertEqual(detail[1]["f"], NOW - HOUR)
            collect._checkpoint(tmp, light=light, detail=detail, closed=closed)
            self.assertEqual(collect.load_state(tmp)[1][1]["d"]["n"], 1)
            # The old files go only once the whole state is written the new way.
            for name in collect.LEGACY_FILES:
                self.assertTrue(os.path.exists(os.path.join(tmp, name)), name)
            collect._drop_legacy(tmp)
            self.assertEqual(sorted(os.listdir(tmp)), ["closed", "fetched.json", "light.json", "open"])

    def test_a_run_stopped_halfway_through_replacing_the_old_files_loses_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write_legacy(tmp)
            light, detail, closed = collect.load_state(tmp)
            # Stopped after the open PRs were written, before the closed ones.
            collect._checkpoint(tmp, light=light, detail=detail)
            light, detail, closed = collect.load_state(tmp)
            self.assertEqual(([r["n"] for r in light], sorted(detail), sorted(closed)), ([1, 2], [1], [9]))

    def test_a_file_whose_content_is_the_same_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sync.json")
            self.assertTrue(collect._write_json(path, {"runs": 1}))
            self.assertFalse(collect._write_json(path, {"runs": 1}))
            self.assertTrue(collect._write_json(path, {"runs": 2}))
            self.assertEqual(collect._read_json(path, {}), {"runs": 2})


class MainTest(unittest.TestCase):
    def setUp(self):
        # The real pause keeps the search API under its 30 requests a minute.
        self.old_pause = history.SEARCH_PAUSE_SECONDS
        history.SEARCH_PAUSE_SECONDS = 0

    def tearDown(self):
        history.SEARCH_PAUSE_SECONDS = self.old_pause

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
            self.assertEqual(sorted(collect.load_state(state)[1]), [1, 2, 3, 4])
            # The closed PR updated 100 days ago is kept too: the history reaches back further than the queue.
            self.assertEqual(sorted(collect.load_state(state)[2]), [9, 10])
            self.assertEqual((len(summary["people"]["trend"]["m"]), summary["people"]["trend"]["w"][-1]), (1, "12-07"))
            bob = next(o for o in summary["people"]["owners"] if o["login"] == "bob")
            self.assertEqual((bob["win"]["365"]["reviews"], len(bob["tr"]["w"])), (0, stats.TREND_WEEKS))
            sync = collect._read_json(os.path.join(state, collect.STATE_SYNC), {})
            self.assertEqual([(key, value) for key, value in sync.items() if key != "lastRun"], [("runs", 1), ("complete", True), ("closedSettled", True)])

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
            self.assertIn("1 个待处理的 PR", summary["notes"][0])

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
            self.assertIn("已关闭 PR 未读取", summary["notes"][0])
            # What was read before the failure is on disk for the next run.
            self.assertEqual(sorted(collect.load_state(state)[1]), [1])
            self.assertEqual([row["n"] for row in collect.load_state(state)[0]], [1])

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
            (1, ["待处理的 PR 未读取完整", "1 个待处理的 PR 尚无完整数据"], []),
            (3, ["范围外的 PR 未读取完整"], [1]),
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

                def leaking(client, numbers, log):
                    if broken in numbers:
                        raise KeyError("repository")
                    return read(client, numbers, log)

                with mock.patch.object(collect.fetch, "fetch_details", leaking):
                    self.assertEqual(collect.main(["--state", state, "--out", out], client=client), 0)
                summary = self.load(out, "summary.json")
                self.assertEqual([pr["n"] for pr in self.load(out, "prs.json")], published)
                self.assertFalse(summary["complete"])
                self.assertEqual(len(summary["notes"]), len(expected))
                for note, text in zip(summary["notes"], expected):
                    self.assertIn(text, note)
                self.assertEqual([row["n"] for row in collect.load_state(state)[0]], [1, 3])

    def test_monthly_counts_come_from_the_search_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            client = self.canned()
            client.search_counts = list(range(36))
            self.assertEqual(collect.main(["--state", state, "--out", out, "--skip-closed"], client=client), 0)
            months = self.load(out, "summary.json")["months"]
            self.assertEqual((len(months), months[0]["m"], months[-1]["m"]), (12, history.month_ranges(NOW)[0]["m"], history.month_ranges(NOW)[-1]["m"]))
            self.assertEqual((months[1]["created"], months[1]["merged"], months[1]["closed"]), (3, 4, 5))
            self.assertEqual(len(client.searches), 36)
            self.assertIn("is:pr is:unmerged closed:", client.searches[2])
            self.assertNotIn("is:unmerged", client.searches[1])
            self.assertEqual(collect._read_json(os.path.join(state, collect.STATE_MONTHS), []), months)

    def test_monthly_counts_that_cannot_be_read_keep_the_last_ones(self):
        from ..github import GitHubError

        with tempfile.TemporaryDirectory() as tmp:
            state, out = os.path.join(tmp, "state"), os.path.join(tmp, "out")
            os.makedirs(state)
            saved = [{"m": "2026-01", "created": 9, "merged": 8, "closed": 1}]
            collect._write_json(os.path.join(state, collect.STATE_MONTHS), saved)
            client = self.canned()
            client.search_error = GitHubError("HTTP 403: secondary rate limit")

            def refusing(query):
                raise client.search_error

            client.search_count = refusing
            self.assertEqual(collect.main(["--state", state, "--out", out, "--skip-closed"], client=client), 0)
            summary = self.load(out, "summary.json")
            self.assertEqual(summary["months"], saved)
            self.assertEqual(summary["notes"], [])

    def test_no_token_is_an_error(self):
        self.assertEqual(collect.main(["--state", "/tmp/unused-state", "--out", "/tmp/unused-out"]), 2)


if __name__ == "__main__":
    unittest.main()
