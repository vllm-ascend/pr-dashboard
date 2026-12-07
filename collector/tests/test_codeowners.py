"""CODEOWNERS parsing must follow the merge gate, plus the section titles."""
from __future__ import annotations

import unittest

from .. import codeowners, roster
from .helpers import CODEOWNERS, CONTRIBUTORS


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.rules = codeowners.parse_codeowners(CODEOWNERS)

    def test_comments_are_not_rules_and_sections_are_kept(self):
        active = [rule for rule in self.rules if rule.status == "active"]
        self.assertEqual([rule.pattern for rule in active], [
            "vllm_ascend/models/qwen3.py",
            "vllm_ascend/models",
            "vllm_ascend/ops/*.py",
            "vllm_ascend/ops/triton",
            "release_notes",
            "docs",
        ])
        self.assertEqual([rule.section for rule in active], ["models", "models", "ops", "ops", "release_notes", "docs"])

    def test_doubled_at_and_case(self):
        # The gate strips every '@'; logins are folded to lower case so one
        # person is one key whatever the spelling in the file.
        self.assertEqual(self.rules[0].owners, ["alice", "bob"])
        self.assertEqual(self.rules[1].owners, ["carol"])

    def test_skip_marker(self):
        skip = [rule for rule in self.rules if rule.status == "skip"]
        self.assertEqual([(rule.pattern, rule.line) for rule in skip], [("tests/ut", 9)])
        # A section title is a rule for the rules below it only.
        self.assertEqual([rule.section for rule in self.rules if rule.pattern == "docs"], ["docs"])

    def test_todo_marker_takes_owners_from_the_commented_rule(self):
        rules = codeowners.parse_codeowners("# TODO(owner): /new/path\n# /new/path @someone\n/other @x\n")
        self.assertEqual([(r.pattern, r.owners, r.status) for r in rules], [("new/path", ["someone"], "todo"), ("other", ["x"], "active")])


class MatchTest(unittest.TestCase):
    def test_glob_stays_in_one_directory(self):
        self.assertTrue(codeowners.pattern_matches("ops/*.py", "ops/a.py"))
        self.assertFalse(codeowners.pattern_matches("ops/*.py", "ops/sub/a.py"))
        self.assertTrue(codeowners.pattern_matches("ops/*.py", "ops/sub.py.py"))

    def test_directory_rule_is_a_prefix(self):
        self.assertTrue(codeowners.pattern_matches("docs", "docs/a.md"))
        self.assertTrue(codeowners.pattern_matches("docs", "docs/sub/a.md"))
        self.assertFalse(codeowners.pattern_matches("docs", "docs_old/a.md"))


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.rules = codeowners.parse_codeowners(CODEOWNERS)

    def test_owners_of_every_matching_rule_are_unioned(self):
        self.assertEqual(codeowners.resolve_owners(self.rules, "vllm_ascend/models/qwen3.py"), (["alice", "bob", "carol"], False))

    def test_parent_owner_covers_submodules(self):
        self.assertEqual(codeowners.resolve_owners(self.rules, "vllm_ascend/models/sub/x.py"), (["carol"], False))

    def test_unowned_and_skipped(self):
        self.assertEqual(codeowners.resolve_owners(self.rules, "README.md"), ([], False))
        self.assertEqual(codeowners.resolve_owners(self.rules, "tests/ut/test_a.py"), ([], True))

    def test_section_of_most_specific_rule(self):
        self.assertEqual(codeowners.section_of(self.rules, "vllm_ascend/models/qwen3.py"), "models")
        self.assertEqual(codeowners.section_of(self.rules, "README.md"), "")

    def test_rule_counts_and_section_owners(self):
        self.assertEqual(codeowners.rule_counts(self.rules), {"alice": 2, "bob": 1, "carol": 1, "dave": 1, "erin": 1, "heidi": 1})
        self.assertEqual(codeowners.section_owners(self.rules), {
            "models": ["alice", "bob", "carol"],
            "ops": ["dave", "erin"],
            "release_notes": ["alice"],
            "docs": ["heidi"],
        })

    def test_spellings_kept_for_display(self):
        spellings = codeowners.owner_spellings(CODEOWNERS)
        self.assertEqual(spellings["carol"], "Carol")
        self.assertEqual(spellings["bob"], "bob")


class RosterTest(unittest.TestCase):
    def test_committers_table_only(self):
        self.assertEqual(roster.parse_committers(CONTRIBUTORS), ["alice", "Carol"])

    def test_missing_table_is_an_error(self):
        with self.assertRaises(ValueError):
            roster.parse_committers("# Nothing here\n")


if __name__ == "__main__":
    unittest.main()
