"""Issues: how they are classified, counted and read."""
from __future__ import annotations

import os
import tempfile
import unittest

from .. import collect, issues, model
from .helpers import CODEOWNERS, CONTRIBUTORS, DAY, HOUR, NOW, CannedClient, issue_node

M, O = "MEMBER", "COLLABORATOR"


class ClassifyTest(unittest.TestCase):
    def test_state_follows_who_spoke_last(self):
        waiting = issues.classify(issue_node(1, comments=[("outsider", "NONE", 2 * DAY)]))
        info = issues.classify(issue_node(2, comments=[("outsider", "NONE", 3 * DAY), ("alice", M, 2 * DAY)]))
        discuss = issues.classify(issue_node(3, comments=[("alice", M, 3 * DAY), ("outsider", "NONE", 2 * DAY)]))
        self.assertEqual((waiting["state"], info["state"], discuss["state"]), ("pending", "info", "discuss"))
        self.assertEqual(issues.classify(issue_node(4))["state"], "pending")
        self.assertEqual((discuss["lc"], discuss["nc"]), ("outsider", 2))

    def test_bots_are_left_out_of_the_state(self):
        # A bot commenting after a member does not turn the issue into a discussion.
        node = issue_node(1, comments=[("alice", M, 3 * DAY), ("github-actions[bot]", "CONTRIBUTOR", 2 * DAY, "Bot"), ("vllm-ascend-ci", "NONE", DAY)])
        record = issues.classify(node)
        self.assertEqual((record["state"], record["lc"]), ("info", "alice"))
        self.assertFalse(record["bot"])
        self.assertTrue(issues.classify(issue_node(2, author="github-actions[bot]", kind="Bot"))["bot"])
        self.assertTrue(issues.classify(issue_node(3, author="vllm-ascend-ci"))["bot"])

    def test_who_spoke_last_is_read_from_the_last_comments_too(self):
        first = [(f"p{i}", "NONE", 25 * DAY - i * HOUR) for i in range(20)]
        node = issue_node(1, comments=first + [("alice", M, DAY)])
        self.assertEqual(len(node["comments"]["nodes"]), 21)
        self.assertEqual(issues.classify(node)["state"], "info")

    def test_type_comes_from_the_label_then_the_title(self):
        self.assertEqual(issues.classify(issue_node(1, labels=["bug", "module:ops"]))["type"], "bug")
        self.assertEqual(issues.classify(issue_node(1, labels=["bug", "module:ops"]))["lab"], ["bug", "module:ops"])
        self.assertEqual(issues.classify(issue_node(1, title="[RFC]: something", labels=["RFC"]))["type"], "RFC")
        self.assertEqual(issues.classify(issue_node(1, title="[Feature]: x"))["type"], "feature request")
        self.assertEqual(issues.classify(issue_node(1, title="[Bug][Compilation]: x"))["type"], "bug")
        self.assertEqual(issues.classify(issue_node(1))["type"], issues.UNTYPED)


class AggregateTest(unittest.TestCase):
    def test_first_answer_hours(self):
        self.assertEqual(issues.first_answer_hours(issue_node(1, created_days_ago=3, comments=[("alice", M, DAY), ("bob", O, DAY)])), 48)
        # The author's own comment and a bot's are not an answer.
        self.assertIsNone(issues.first_answer_hours(issue_node(1, author="alice", comments=[("alice", M, DAY), ("bot", M, DAY, "Bot")])))

    def test_flow_counts_opened_and_closed_by_week_and_month(self):
        starts = model.week_starts(NOW)
        nodes = [
            issue_node(1, created_days_ago=0, closed_days_ago=1, state="CLOSED"),  # opened this week, closed last week
            issue_node(2, created_days_ago=40, closed_days_ago=35, state="CLOSED"),  # a week and a month shown
            issue_node(3, created_days_ago=400, closed_days_ago=5, state="CLOSED"),  # opened before the chart
            issue_node(4, created_days_ago=300),
        ]
        flow = issues.flow(nodes, NOW, starts)
        self.assertEqual((sum(b["created"] for b in flow["week"]), sum(b["closed"] for b in flow["week"])), (2, 3))
        self.assertEqual((flow["week"][-1]["created"], flow["week"][-1]["closed"], flow["week"][-2]["closed"]), (1, 0, 2))
        self.assertEqual((len(flow["month"]), flow["month"][0]["d"], flow["month"][-1]["d"]), (12, "2026-01", "2026-12"))
        self.assertEqual((sum(b["created"] for b in flow["month"]), sum(b["closed"] for b in flow["month"])), (2, 3))
        self.assertEqual((flow["month"][-1]["created"], flow["month"][-1]["closed"]), (1, 2))

    def test_reply_counts_by_person_and_window(self):
        nodes = [
            issue_node(1, author="alice", comments=[("alice", M, 3 * DAY), ("bob", M, 2 * DAY), ("bot", M, DAY, "Bot")]),
            issue_node(2, state="CLOSED", closed_days_ago=200, comments=[("bob", "NONE", 190 * DAY), ("carol", M, 100 * DAY)]),
            issue_node(3, comments=[("bob", M, 2 * DAY)] + [("bob", M, 2 * DAY)]),  # the same comment twice: the tail
        ]
        counts = issues.reply_counts(nodes, ["alice", "bob", "Carol"], NOW)
        self.assertEqual(counts["alice"], {7: 0, 30: 0, 90: 0, 180: 0, 365: 0, 0: 0})
        self.assertEqual(counts["bob"], {7: 2, 30: 2, 90: 2, 180: 2, 365: 3, 0: 3})
        self.assertEqual((counts["carol"][90], counts["carol"][180]), (0, 1))


class ScanTest(unittest.TestCase):
    def test_pages_are_followed_until_the_end(self):
        client = CannedClient(issue_pages=[[issue_node(1)], [issue_node(2), issue_node(3)]])
        nodes = issues.scan(client, quiet)
        self.assertEqual([node["number"] for node in nodes], [1, 2, 3])
        self.assertEqual(len(client.queries), 2)

    def test_a_page_that_times_out_is_asked_for_in_smaller_pieces(self):
        client = CannedClient(issue_pages=[[issue_node(1)], [issue_node(2), issue_node(3)]], slow_closed_sizes=(100, 50))
        self.assertEqual(len(issues.scan(client, quiet)), 3)
        self.assertEqual(len(client.queries), 4)

    def test_the_open_issues_and_the_closed_ones_are_read_apart(self):
        client = CannedClient(issue_pages=[[issue_node(1)], [issue_node(2, state="CLOSED", closed_days_ago=3)]])
        self.assertEqual([node["number"] for node in issues.read_all(client, quiet)], [1, 2])
        first, second = (query for query in client.queries)
        self.assertEqual((client.variables[0]["states"], "since" in client.variables[0]), (["OPEN"], False))
        self.assertEqual((client.variables[1]["states"], "since" in client.variables[1]), (["CLOSED"], True))

    def test_nothing_read_is_not_an_error(self):
        self.assertEqual(issues.scan(CannedClient(), quiet), [])


class RunTest(unittest.TestCase):
    def run_once(self, client, *extra):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state, out = os.path.join(self.tmp.name, "state"), os.path.join(self.tmp.name, "out")
        self.assertEqual(collect.main(["--state", state, "--out", out, "--skip-closed", "--max-details", "1", "--only-counted", *extra], client=client), 0)
        return state, out

    def client(self, pages):
        client = CannedClient(
            open_pages=[[]],
            issue_pages=pages,
            files={collect.CODEOWNERS_PATH: (CODEOWNERS, "co"), collect.CONTRIBUTORS_PATH: (CONTRIBUTORS, "cb")},
        )
        client.search_counts = [0] * 40  # the monthly PR counts: 36 search requests, each with a pause
        return client

    def test_issues_are_written_and_the_people_get_their_replies(self):
        import json

        pages = [
            [issue_node(1, labels=["bug", "module:ops"], comments=[("alice", "MEMBER", DAY)]), issue_node(2, state="CLOSED", closed_days_ago=3)],
            [issue_node(3, author="github-actions[bot]", kind="Bot")],
        ]
        state, out = self.run_once(self.client(pages))
        with open(os.path.join(out, collect.OUT_ISSUES)) as handle:
            records = json.load(handle)
        self.assertEqual([(r["n"], r["state"], r["type"], r["bot"]) for r in records], [(1, "info", "bug", False), (3, "pending", issues.UNTYPED, True)])
        with open(os.path.join(out, collect.OUT_SUMMARY)) as handle:
            summary = json.load(handle)
        self.assertEqual((summary["issues"]["complete"], summary["issues"]["resp"], len(summary["issues"]["flow"]["week"])), (True, 24.0, 13))
        alice = next(o for o in summary["people"]["owners"] if o["login"] == "alice")
        self.assertEqual(alice["iw"], {"7": 1, "30": 1, "90": 1, "180": 1, "365": 1, "0": 1})
        self.assertEqual(summary["people"]["maintainers"][1]["iw"]["30"], 0)

    def test_a_failed_scan_keeps_the_last_issues(self):
        import json

        def broken(query, body):
            if "fragment issueNode on Issue" in query:
                body["data"]["repository"] = None

        state, out = self.run_once(self.client([[issue_node(1)]]))
        client = self.client([])
        client.mangle = broken
        self.run_once(client, "--state", state, "--out", out)
        with open(os.path.join(out, collect.OUT_ISSUES)) as handle:
            self.assertEqual([r["n"] for r in json.load(handle)], [1])
        with open(os.path.join(out, collect.OUT_SUMMARY)) as handle:
            summary = json.load(handle)
        self.assertEqual((summary["issues"]["complete"], summary["notes"]), (False, ["Issue 未读取，沿用上一轮数据"]))


def quiet(*args, **kwargs):
    return None


if __name__ == "__main__":
    unittest.main()
