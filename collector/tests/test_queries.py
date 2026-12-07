"""The GraphQL documents must be well formed before they are ever sent."""
from __future__ import annotations

import unittest

from .. import queries


class DocumentTest(unittest.TestCase):
    def test_document_rejects_unbalanced_braces(self):
        with self.assertRaises(ValueError):
            queries.document("query { repository { }")
        with self.assertRaises(ValueError):
            queries.document("query { repository { } } }")

    def test_every_document_is_balanced_and_names_a_repository(self):
        for name in ("OPEN_PAGE", "CLOSED_PAGE", "REVIEWS_BEFORE", "FILES_AFTER", "CONTEXTS_AFTER"):
            text = getattr(queries, name)
            self.assertIn("repository(owner: $owner, name: $repo)", text, name)
            self.assertEqual(text.count("{"), text.count("}"), name)

    def test_detail_query_addresses_each_pr_by_alias(self):
        text = queries.detail_query([11, 22])
        self.assertIn("p0: pullRequest(number: 11) { ...pr }", text)
        self.assertIn("p1: pullRequest(number: 22) { ...pr }", text)
        self.assertEqual(text.count("fragment pr on PullRequest"), 1)

    def test_detail_fragment_reads_everything_the_model_needs(self):
        for field in (
            "mergeStateStatus",
            "authorAssociation",
            "reviewRequests",
            "commits(last: 5)",
            "statusCheckRollup",
            "reviews(last: 100)",
            "files(first: 100)",
            "databaseId name status conclusion",
        ):
            self.assertIn(field, queries.DETAIL_FRAGMENT, field)

    def test_a_later_page_asks_for_the_same_fields_as_the_first_one(self):
        self.assertIn("nodes { " + queries.CONTEXT_FIELDS + " }", queries.DETAIL_FRAGMENT)
        self.assertIn("nodes { " + queries.CONTEXT_FIELDS + " }", queries.CONTEXTS_AFTER)
        self.assertIn("nodes { ...reviewNode }", queries.REVIEWS_BEFORE)
        self.assertIn(queries.REVIEW_FIELDS, queries.REVIEW_FRAGMENT)

    def test_the_check_context_union_is_never_named(self):
        # A fragment declared on CheckRunOrStatusContext made GitHub reject
        # every second page of check contexts with "No such type": the union
        # was renamed between API versions. Only its member types are named.
        for name, text in vars(queries).items():
            if name.isupper() and isinstance(text, str):
                self.assertNotIn("CheckRunOrStatusContext", text, name)


if __name__ == "__main__":
    unittest.main()
