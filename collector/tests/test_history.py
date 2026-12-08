"""The months the monthly counts cover."""
from __future__ import annotations

import unittest

from .. import history
from ..github import GitHubError
from .helpers import NOW, CannedClient


class MonthRangesTest(unittest.TestCase):
    def test_the_last_twelve_calendar_months_in_utc(self):
        ranges = history.month_ranges(NOW)
        self.assertEqual(len(ranges), 12)
        self.assertEqual((ranges[0]["m"], ranges[0]["first"], ranges[0]["last"]), ("2026-01", "2026-01-01", "2026-01-31"))
        # The current month ends today.
        self.assertEqual((ranges[-1]["m"], ranges[-1]["first"], ranges[-1]["last"]), ("2026-12", "2026-12-01", "2026-12-07"))
        self.assertEqual(ranges[1]["first"], "2026-02-01")
        self.assertEqual([r["m"] for r in ranges[8:11]], ["2026-09", "2026-10", "2026-11"])

    def test_each_month_asks_for_three_counts(self):
        old = history.SEARCH_PAUSE_SECONDS
        history.SEARCH_PAUSE_SECONDS = 0
        try:
            client = CannedClient()
            client.search_counts = [10, 7, 1, 4, 2, 2, 0, 0, 0]
            rows = history.monthly_flow(client, NOW, lambda *a: None)
        finally:
            history.SEARCH_PAUSE_SECONDS = old
        self.assertEqual(rows[:2], [{"m": "2026-01", "created": 10, "merged": 7, "closed": 1}, {"m": "2026-02", "created": 4, "merged": 2, "closed": 2}])
        self.assertEqual(len(client.searches), 36)
        self.assertEqual(client.searches[0], "repo:owner/repo is:pr created:2026-01-01..2026-01-31")
        self.assertEqual(client.searches[35], "repo:owner/repo is:pr is:unmerged closed:2026-12-01..2026-12-07")

    def test_a_failed_search_is_reported_not_swallowed(self):
        client = CannedClient()

        def refusing(query):
            raise GitHubError("HTTP 403")

        client.search_count = refusing
        with self.assertRaises(GitHubError):
            history.monthly_flow(client, NOW, lambda *a: None)


if __name__ == "__main__":
    unittest.main()
