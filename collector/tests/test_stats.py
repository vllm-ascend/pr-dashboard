"""Aggregate numbers: scope funnel, weekly flow, and the two people tables."""
from __future__ import annotations

import unittest

from .. import model, stats
from .helpers import DAY, HOUR, NOW, ago, detail, review


def light(n, *, draft=False, mergeable="MERGEABLE", created_days_ago=1):
    return {"n": n, "draft": draft, "mergeable": mergeable, "created": ago(created_days_ago * DAY), "author": f"a{n}"}


def closed(n, *, reviews=(), author="someone", created_days_ago=5, merged_days_ago=None, closed_days_ago=1, by=None, full=True):
    merged = ago(merged_days_ago * DAY) if merged_days_ago else None
    return {
        "n": n,
        "created": ago(created_days_ago * DAY),
        "updated": ago(DAY),
        "closed": merged or ago(closed_days_ago * DAY),
        "merged": merged,
        "by": by,
        "author": author,
        "reviews": list(reviews),
        "full": full,
    }


def counted(n, *, owners=("alice",), reviews=(), created_days_ago=10, pending=None, state="first_review"):
    # ``reviews`` names an owner and how many hours after the PR was opened they approved.
    reviews = [{"who": who, "state": "APPROVED", "t": NOW - created_days_ago * DAY + after * HOUR} for who, after in reviews]
    return {
        "n": n,
        "owners": list(owners),
        "reviews": reviews,
        "createdAt": NOW - created_days_ago * DAY,
        "ageDays": created_days_ago,
        "state": state,
        "pending": pending or {},
    }


class BasicTest(unittest.TestCase):
    def test_median(self):
        self.assertIsNone(stats.median([]))
        self.assertEqual(stats.median([3]), 3)
        self.assertEqual(stats.median([3, 1, 2]), 2)
        self.assertEqual(stats.median([4, 1, 3, 2]), 2.5)

    def test_scope_funnel_excludes_in_order(self):
        rows = [
            light(1, draft=True),
            light(2, created_days_ago=100),
            light(3, created_days_ago=100, mergeable="CONFLICTING"),
            light(4, mergeable="CONFLICTING"),
            light(5, mergeable="UNKNOWN"),
            light(6),
        ]
        cutoff = NOW - 90 * DAY
        scope = stats.scope_counts(rows, cutoff, counted=1)
        self.assertEqual(scope, {"open": 6, "draft": 1, "old": 2, "conflict": 1, "unknown": 1, "counted": 1})
        self.assertEqual(scope["draft"] + scope["old"] + scope["conflict"] + scope["unknown"] + scope["counted"], scope["open"])
        # A PR whose mergeability is still unknown is left out until a later read resolves it.
        self.assertEqual([row["n"] for row in rows if stats.in_scope(row, cutoff)], [6])

    def test_weekly_flow(self):
        starts = model.week_starts(NOW)
        rows = [light(1, created_days_ago=0)]  # opened this week
        history = [
            closed(2, merged_days_ago=12 * 7 - 2),  # merged in the oldest week shown
            closed(3, closed_days_ago=12 * 7 - 9),  # closed without merge in the second week
            closed(4, created_days_ago=120, merged_days_ago=119),  # before the window
        ]
        flow = stats.weekly_flow(starts, rows, history)
        self.assertEqual(len(flow), 13)
        self.assertEqual([week["created"] for week in flow], [0] * 11 + [2, 1])
        self.assertEqual([week["merged"] for week in flow], [1] + [0] * 12)
        self.assertEqual([week["closed"] for week in flow], [0, 1] + [0] * 11)
        self.assertEqual(flow[-1]["d"], "2026-12-06T16:00:00Z")


class PeopleTest(unittest.TestCase):
    def test_pending_stats(self):
        prs = [
            counted(1, pending={"alice": ["owner", "recheck"], "bob": ["owner_sole"]}, created_days_ago=20),
            counted(2, pending={"alice": ["requested"], "carol": ["recheck"]}, created_days_ago=5),
        ]
        pending = stats.pending_stats(prs)
        self.assertEqual(pending["alice"], {"total": 2, "owner": 1, "sole": 0, "recheck": 1, "requested": 1, "oldest": 20})
        self.assertEqual(pending["bob"], {"total": 1, "owner": 1, "sole": 1, "recheck": 0, "requested": 0, "oldest": 20})
        self.assertEqual(pending["carol"], {"total": 1, "owner": 0, "sole": 0, "recheck": 1, "requested": 0, "oldest": 0})

    def test_owner_stats(self):
        rules = {"alice": 2, "dave": 1, "carol": 1}
        prs = [
            counted(1, owners=["alice", "bob"], reviews=[("alice", 5)]),
            counted(2, owners=["alice"]),
            counted(3, owners=["carol"], reviews=[("carol", 2), ("erin", 1)]),
        ]
        rows = stats.owner_stats(prs, rules, ["alice"])
        self.assertEqual([(row["login"], row["rules"], row["isM"], row["touched"], row["responded"], row["resp"]) for row in rows], [
            ("alice", 2, True, 2, 1, 5),
            ("carol", 1, False, 1, 1, 2),
            ("dave", 1, False, 0, 0, None),
        ])

    def test_activity_windows_quality_and_first_response(self):
        starts = model.week_starts(NOW)
        history = [
            closed(1, author="m1", merged_days_ago=2, by="m2", reviews=[
                review("m1", "APPROVED", 4 * DAY),  # the author replying in a thread
                review("m2", "COMMENTED", 3 * DAY, inline=2),
                review("gemini-code-assist", "APPROVED", 3 * DAY, kind="Bot"),
            ]),
            closed(2, created_days_ago=40, reviews=[review("m2", "APPROVED", 20 * DAY)]),
            dict(detail(n=3, created=ago(100 * DAY), author="x", reviews=[review("m1", "CHANGES_REQUESTED", 2 * DAY, body=10)])),
        ]
        trend = {}
        activity = stats.activity(history, ["m1", "m2"], now=NOW, starts=starts, trend=trend)
        week = model.week_index(NOW - 2 * DAY, starts)
        long = {"reviews": 1, "ap": 0, "cr": 1, "sub": 1, "inline": 0, "merges": 0}
        self.assertEqual(activity["m1"]["win"], {7: long, 30: long, 90: long, 180: long, 365: long, 0: long})
        self.assertEqual(activity["m1"]["resp"], {days: 98 * 24 for days in stats.WINDOWS})
        # The comment three days ago (Friday) fell in the same week; the approval twenty days ago two weeks earlier.
        self.assertEqual(activity["m2"]["tr"]["w"], [0] * (week - 2) + [1] + [0] + [1] + [0] * (12 - week))
        recent = {"reviews": 1, "ap": 0, "cr": 0, "sub": 1, "inline": 2, "merges": 1}
        earlier = {"reviews": 2, "ap": 1, "cr": 0, "sub": 1, "inline": 2, "merges": 1}
        self.assertEqual(activity["m2"]["win"], {7: recent, 30: earlier, 90: earlier, 180: earlier, 365: earlier, 0: earlier})
        # First response on PR 1 after two days, on PR 2 after twenty; a bare approval is not substantive.
        self.assertEqual(activity["m2"]["resp"], {7: 48, **{days: (48 + 480) / 2 for days in (30, 90, 180, 365, 0)}})
        # Per day for a month, per week for the weeks given, per month since the first review.
        self.assertEqual(len(activity["m2"]["tr"]["d"]), stats.TREND_DAYS)
        self.assertEqual(activity["m2"]["tr"]["d"][model.day_index(NOW - 3 * DAY, model.day_starts(NOW))], 1)
        self.assertEqual(sum(activity["m2"]["tr"]["d"]), 2)
        self.assertEqual((activity["m1"]["tr"]["m"][-1], sum(activity["m1"]["tr"]["m"])), (1, 1))
        self.assertEqual(len(trend), 3)
        self.assertEqual((len(trend["d"]), len(trend["w"]), len(trend["m"])), (stats.TREND_DAYS, 13, 2))
        self.assertRegex(trend["d"][-1], r"^\d\d-\d\d$")
        self.assertRegex(trend["m"][-1], r"^\d{4}-\d\d$")

    def test_no_latency_when_the_review_history_is_truncated(self):
        starts = model.week_starts(NOW)
        history = [closed(1, created_days_ago=100, full=False, reviews=[review("m1", "APPROVED", 2 * DAY)])]
        activity = stats.activity(history, ["m1"], starts=starts, now=NOW)
        self.assertEqual(activity["m1"]["win"][7]["reviews"], 1)
        self.assertEqual(activity["m1"]["win"][0]["reviews"], 1)
        self.assertIsNone(activity["m1"]["resp"][7])

    def test_maintainer_rows_follow_the_roster(self):
        starts = model.week_starts(NOW)
        activity = stats.activity([], ["m1", "m2"], now=NOW)
        rows = stats.maintainer_rows(["m1", "m2"], activity, {"m2"}, {"m2": stats.zero_pending()})
        self.assertEqual([(row["login"], row["isO"]) for row in rows], [("m1", False), ("m2", True)])
        self.assertEqual(set(rows[0]["win"]), {"7", "30", "90", "180", "365", "0"})
        for window in rows[0]["win"].values():
            self.assertEqual(window, {"reviews": 0, "ap": 0, "cr": 0, "sub": 0, "inline": 0, "merges": 0, "resp": None})
        self.assertEqual(len(rows[0]["tr"]["w"]), stats.TREND_WEEKS)
        self.assertEqual(rows[0]["tr"]["m"], [0])

    def test_months_run_from_the_first_review_to_now(self):
        last_year = review("m1", "APPROVED", 400 * DAY)
        activity = stats.activity([closed(1, created_days_ago=410, reviews=[last_year])], ["m1", "m2"], now=NOW)
        months = activity["m1"]["tr"]["m"]
        self.assertEqual(len(months), 14)
        self.assertEqual((months[0], months[-1], sum(months)), (1, 0, 1))
        self.assertEqual(activity["m2"]["tr"]["m"], [0] * 14)


if __name__ == "__main__":
    unittest.main()
