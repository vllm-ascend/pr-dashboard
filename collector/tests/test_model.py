"""The state model: who counts as a reviewer, when a file is approved, and which of the seven states a PR is in."""
from __future__ import annotations

import unittest

from .. import codeowners, model
from .helpers import CODEOWNERS, DAY, HOUR, NOW, ago, detail, review

RUNNING = {"status": "IN_PROGRESS", "conclusion": None}
FAILED = {"status": "COMPLETED", "conclusion": "FAILURE", "at": ago(HOUR)}
PASSED = {"status": "COMPLETED", "conclusion": "SUCCESS", "at": ago(HOUR)}


def job(status="COMPLETED", conclusion="SUCCESS"):
    return {"status": status, "conclusion": conclusion}


class TimeTest(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(model.iso_ms("2026-12-07T10:00:00Z"), NOW)
        self.assertEqual(model.ms_iso(NOW), "2026-12-07T10:00:00Z")
        self.assertIsNone(model.iso_ms(None))

    def test_weeks_start_on_monday_beijing_time(self):
        starts = model.week_starts(NOW)
        self.assertEqual(len(starts), 13)
        self.assertEqual(model.ms_iso(starts[-1]), "2026-12-06T16:00:00Z")
        self.assertEqual(starts[1] - starts[0], 7 * DAY)
        self.assertEqual(model.week_index(starts[0], starts), 0)
        self.assertEqual(model.week_index(starts[-1] + 6 * DAY, starts), 12)
        self.assertIsNone(model.week_index(starts[0] - 1, starts))


class ReviewerTest(unittest.TestCase):
    def test_bots_automation_and_the_author_are_not_reviewers(self):
        reviews = [
            review("gemini-code-assist", "COMMENTED", HOUR, kind="Bot"),
            review("vllm-ascend-ci", "COMMENTED", HOUR),
            review("author", "COMMENTED", HOUR),
            review("", "COMMENTED", HOUR),
            review("Erin", "APPROVED", 2 * HOUR),
        ]
        self.assertEqual([r["who"] for r in model.reviews_of(reviews, "Author")], ["erin"])

    def test_reviews_come_oldest_first(self):
        reviews = [review("erin", "COMMENTED", HOUR), review("dave", "COMMENTED", 3 * HOUR)]
        self.assertEqual([r["who"] for r in model.reviews_of(reviews, "author")], ["dave", "erin"])

    def test_dismissed_is_an_approval_and_a_later_comment_changes_nothing(self):
        latest = model.latest_states(model.reviews_of(
            [review("erin", "APPROVED", 9 * HOUR), review("erin", "DISMISSED", 8 * HOUR), review("erin", "COMMENTED", 7 * HOUR)], "author"
        ))
        self.assertEqual(latest["erin"]["state"], "APPROVED")

    def test_latest_decisive_review_wins(self):
        latest = model.latest_states(model.reviews_of(
            [review("erin", "CHANGES_REQUESTED", 9 * HOUR), review("erin", "APPROVED", 7 * HOUR)], "author"
        ))
        self.assertEqual(latest["erin"], {"state": "APPROVED", "t": NOW - 7 * HOUR})


class GroupTest(unittest.TestCase):
    def setUp(self):
        self.rules = codeowners.parse_codeowners(CODEOWNERS)

    def groups(self, files, reviews=(), author="author"):
        latest = model.latest_states(model.reviews_of(reviews, author))
        return model.build_groups(files, self.rules, author, latest)

    def test_unapproved_waiting_blocked_and_approved(self):
        groups = self.groups(
            ["vllm_ascend/models/qwen3.py", "vllm_ascend/ops/k.py", "vllm_ascend/ops/triton/x.py", "README.md", "tests/ut/a.py"],
            [review("alice", "APPROVED", DAY), review("erin", "CHANGES_REQUESTED", DAY)],
        )
        self.assertEqual([(g["owners"], g["st"], g["paths"]) for g in groups], [
            (["alice", "bob", "carol"], "ok", ["vllm_ascend/models/qwen3.py"]),
            (["dave"], "wait", ["vllm_ascend/ops/k.py"]),
            (["erin"], "blocked", ["vllm_ascend/ops/triton/x.py"]),
        ])

    def test_a_change_request_blocks_even_when_another_owner_approved(self):
        groups = self.groups(["vllm_ascend/models/qwen3.py"], [review("alice", "APPROVED", 2 * DAY), review("bob", "CHANGES_REQUESTED", DAY)])
        self.assertEqual([g["st"] for g in groups], ["blocked"])

    def test_files_with_the_same_owners_share_a_group(self):
        groups = self.groups(["vllm_ascend/ops/a.py", "vllm_ascend/ops/b.py", "vllm_ascend/ops/triton/c.py"])
        self.assertEqual([(g["owners"], g["paths"]) for g in groups], [
            (["dave"], ["vllm_ascend/ops/a.py", "vllm_ascend/ops/b.py"]),
            (["erin"], ["vllm_ascend/ops/triton/c.py"]),
        ])

    def test_the_author_is_never_an_owner(self):
        self.assertEqual(self.groups(["release_notes/fragments/1.yaml"], author="alice"), [])
        # Left as an owner of another file the author still cannot approve it.
        groups = self.groups(["vllm_ascend/models/qwen3.py"], [review("carol", "APPROVED", DAY)], author="bob")
        self.assertEqual(groups[0]["owners"], ["alice", "carol"])

    def test_areas_come_from_the_sections(self):
        files = ["vllm_ascend/models/qwen3.py", "docs/a.md", "README.md", "tests/ut/x.py"]
        self.assertEqual(model.areas_of(files, self.rules), ["models", "docs"])


class CiTest(unittest.TestCase):
    SOURCE = ["vllm_ascend/core.py"]
    DOCS = ["docs/a.md"]

    def test_never_evaluated(self):
        self.assertEqual(model.ci_status(None, {}, [], self.SOURCE)["ci"], None)

    def test_a_run_in_flight_has_no_gate_check_yet(self):
        status = model.ci_status(None, {"pre-commit": job("IN_PROGRESS", None)}, [], self.SOURCE)
        self.assertEqual(status["ci"], "IN_PROGRESS")

    def test_gate_running_and_passed(self):
        self.assertEqual(model.ci_status(RUNNING, {}, [], self.SOURCE)["ci"], "IN_PROGRESS")
        self.assertEqual(model.ci_status(PASSED, {}, [], self.SOURCE)["ci"], "SUCCESS")

    def test_red_gate_with_a_failing_job_is_a_real_failure(self):
        jobs = {"pre-commit": job(conclusion="FAILURE"), "run-selected-tests (vllm@0.17.0) / a": job(conclusion="CANCELLED")}
        status = model.ci_status(FAILED, jobs, [], self.SOURCE)
        self.assertEqual(status["ci"], "FAILURE")
        self.assertEqual(status["ciWhy"], "未通过：pre-commit、run-selected-tests (vllm@0.17.0) / a")

    def test_red_gate_on_an_unlabelled_source_change_only_needs_a_label(self):
        status = model.ci_status(FAILED, {"pre-commit": job()}, ["ci-run"], self.SOURCE)
        self.assertEqual(status["ci"], model.NEEDS_LABEL)
        self.assertEqual(status["ciLabel"], "ci-run")

    def test_gate_label_turns_a_red_gate_into_a_failure(self):
        self.assertEqual(model.ci_status(FAILED, {}, ["ready-precise"], self.SOURCE)["ci"], "FAILURE")

    def test_a_docs_only_change_never_waits_for_a_label(self):
        status = model.ci_status(FAILED, {}, [], self.DOCS)
        self.assertEqual(status["ci"], "FAILURE")

    def test_e2e_jobs_are_recognised_with_their_matrix_suffix(self):
        self.assertTrue(model.is_e2e_job("cpu-ut (vllm@0.17.0)"))
        self.assertTrue(model.is_e2e_job("run-selected-tests-a5 (vllm@0.17.0) / a2 (0)"))
        self.assertTrue(model.is_e2e_job("select-tests"))
        self.assertFalse(model.is_e2e_job("lint / pre-commit"))
        self.assertFalse(model.is_e2e_job("ci-gate"))


class SourcePathTest(unittest.TestCase):
    def test_what_makes_ci_need_a_label(self):
        for path in ("vllm_ascend/core.py", "vllm_ascend/deep/nested/x.py", "csrc/a.cpp", "tests/ut/test_a.py", "tests/e2e/test_a.py", "tools/x.py", ".github/workflows/pr_test.yaml", "CMakeLists.txt"):
            self.assertTrue(model.touches_source([path]), path)
        for path in ("docs/a.md", "vllm_ascend/README.md", "README.md", "tools/collect_contributors.py", "vllm_ascend/patch/__init__.py", "examples/a.py", ".github/workflows/other.yml"):
            self.assertFalse(model.touches_source([path]), path)

    def test_one_source_file_is_enough(self):
        self.assertTrue(model.touches_source(["docs/a.md", "vllm_ascend/core.py"]))


class StateTest(unittest.TestCase):
    def setUp(self):
        self.rules = codeowners.parse_codeowners(CODEOWNERS)

    def analyse(self, **overrides):
        return model.analyse(detail(**overrides), self.rules, NOW)

    def test_waiting_states(self):
        pr = self.analyse()
        self.assertEqual((pr["state"], pr["ci"]), ("first_review", None))
        self.assertEqual(pr["owners"], ["alice", "bob", "carol"])
        self.assertEqual(pr["ost"]["alice"], {"st": "none", "waiting": 1, "total": 1})
        self.assertEqual(pr["pending"], {"alice": ["owner"], "bob": ["owner"], "carol": ["owner"]})

        # Only a bot looked at it: still waiting for the first review.
        self.assertEqual(self.analyse(reviews=[review("gemini-code-assist", "COMMENTED", HOUR, kind="Bot")])["state"], "first_review")
        self.assertEqual(self.analyse(reviews=[review("vllm-ascend-ci", "COMMENTED", HOUR)])["state"], "first_review")
        self.assertEqual(self.analyse(reviews=[review("erin", "COMMENTED", 3 * DAY)])["state"], "reviewed")

    def test_approval_survives_a_later_push(self):
        pr = self.analyse(reviews=[review("alice", "APPROVED", 3 * DAY)])
        self.assertEqual((pr["state"], pr["sinceReview"]), ("ci_trigger", True))
        self.assertEqual(pr["ost"]["alice"]["st"], "ok")
        self.assertEqual(pr["pending"], {"alice": ["recheck"]})

    def test_author_is_next_while_a_change_request_stands(self):
        pr = self.analyse(reviews=[review("alice", "CHANGES_REQUESTED", DAY)])
        self.assertEqual((pr["state"], pr["pending"]), ("author", {}))
        # A push after the request hands the PR back to the reviewers.
        pushed = self.analyse(reviews=[review("alice", "CHANGES_REQUESTED", 3 * DAY)], push=ago(HOUR))
        self.assertEqual(pushed["state"], "reviewed")
        self.assertEqual(pushed["pending"]["alice"], ["owner", "recheck"])

    def test_ci_side(self):
        approved = [review("alice", "APPROVED", 3 * DAY)]
        self.assertEqual(self.analyse(reviews=approved, gate=RUNNING)["state"], "ci_running")
        # The gate went red because a job of the same run failed.
        broken = {"pre-commit": job(conclusion="FAILURE")}
        self.assertEqual(self.analyse(reviews=approved, gate=FAILED, jobs=broken)["state"], "ci_failed")
        # Red only for want of a run-enabling label: a maintainer is next.
        self.assertEqual(self.analyse(reviews=approved, gate=FAILED)["state"], "ci_trigger")
        ready = self.analyse(reviews=approved, gate=PASSED, dco="FAILURE", mergeState="BEHIND")
        self.assertEqual((ready["state"], ready["hints"]), ("ready", ["DCO 未通过", "分支落后于 main"]))
        self.assertEqual(self.analyse(reviews=approved, gate=PASSED)["hints"], [])

    def test_who_waits(self):
        # GitHub requests a review from every code owner on opening; for an
        # owner whose files are unapproved that adds nothing.
        pr = self.analyse(files=["vllm_ascend/ops/k.py"], requested=["dave"])
        self.assertEqual(pr["pending"], {"dave": ["owner_sole"]})

        # Someone who was asked but owns nothing is a separate kind of waiting.
        asked = self.analyse(requested=["erin"])
        self.assertEqual(asked["pending"]["erin"], ["requested"])

        # Someone who was asked and did review is no longer waited for.
        answered = self.analyse(requested=["erin"], reviews=[review("erin", "COMMENTED", DAY)])
        self.assertEqual(answered["pending"], {"alice": ["owner"], "bob": ["owner"], "carol": ["owner"]})

        # Carol looked at the PR but is the only one who can approve her file.
        partly = self.analyse(
            files=["vllm_ascend/models/qwen3.py", "vllm_ascend/models/sub/x.py"],
            reviews=[review("bob", "APPROVED", DAY), review("carol", "COMMENTED", 2 * DAY)],
        )
        self.assertEqual(partly["state"], "reviewed")
        self.assertEqual(partly["ost"]["carol"], {"st": "seen", "waiting": 1, "total": 2})
        self.assertEqual(partly["ost"]["bob"], {"st": "ok", "waiting": 0, "total": 1})
        self.assertEqual(partly["pending"], {"carol": ["owner_sole"]})

    def test_author_who_is_the_only_owner_needs_no_one(self):
        pr = model.analyse(detail(author="alice", files=["release_notes/fragments/1.yaml"]), self.rules, NOW)
        self.assertEqual((pr["state"], pr["owners"], pr["pending"]), ("ci_trigger", [], {}))

    def test_author_associations_fold_onto_four_kinds(self):
        for raw, shown in (("FIRST_TIME_CONTRIBUTOR", "NONE"), ("FIRST_TIMER", "NONE"), ("OWNER", "MEMBER"), ("MEMBER", "MEMBER"), (None, "NONE")):
            self.assertEqual(model.association(raw), shown)
        self.assertEqual(self.analyse(assoc="FIRST_TIME_CONTRIBUTOR")["assoc"], "NONE")

    def test_github_may_still_require_an_approving_review(self):
        # Nobody owns the files: the gate is satisfied, GitHub is not.
        unowned = self.analyse(files=["README.md"], decision="REVIEW_REQUIRED", gate=PASSED)
        self.assertEqual(unowned["state"], "first_review")
        self.assertEqual(unowned["hints"], ["没有需要批准的 owner，任何 maintainer 批准即可"])
        # An owner without write access approved; a maintainer is still needed.
        outside = self.analyse(reviews=[review("bob", "APPROVED", DAY)], decision="REVIEW_REQUIRED", gate=PASSED)
        self.assertEqual(outside["state"], "reviewed")
        self.assertEqual(outside["hints"], ["owner 已批齐，GitHub 还要求一个有写权限账号的批准"])
        self.assertEqual(outside["ost"]["bob"]["st"], "ok")

    def test_ready_prs_say_what_still_blocks_the_merge(self):
        ready = self.analyse(reviews=[review("alice", "APPROVED", DAY)], gate=PASSED, unresolved=3, decision="CHANGES_REQUESTED")
        self.assertEqual(ready["state"], "ready")
        self.assertEqual(ready["hints"], ["3 个评论线程没解决", "还有审稿人要求修改"])

    def test_a_request_for_a_waived_path_is_not_a_wait(self):
        # dave owns the tests tree, but tests/ut is waived: GitHub still asks
        # him, the gate does not. erin was asked without owning anything here.
        rules = codeowners.parse_codeowners(
            "# tests\n/tests/ @dave\n# SKIP(owner): /tests/ut/\n/release_notes/ @alice\n"
        )
        record = detail(
            files=["tests/ut/a.py", "release_notes/fragments/1.yaml"],
            requested=["dave", "erin"],
            reviews=[review("alice", "APPROVED", DAY)],
        )
        pr = model.analyse(record, rules, NOW)
        self.assertEqual(pr["owners"], ["alice"])
        self.assertEqual(pr["pending"], {"erin": ["requested"]})
        # Owning a waived path does not make dave an owner of the PR.
        self.assertNotIn("dave", pr["ost"])

    def test_a_request_the_pr_does_not_wait_on_is_not_a_wait(self):
        # bob approved the file he owns with alice and carol: GitHub's request
        # to alice is still open, but the PR does not wait for her.
        done = self.analyse(files=["vllm_ascend/models/qwen3.py"], requested=["alice", "erin"], reviews=[review("bob", "APPROVED", DAY)])
        self.assertEqual(done["pending"], {"erin": ["requested"]})
        # A PR that is ready waits for nobody's review; what still blocks its
        # merge is said next to the state instead.
        ready = self.analyse(requested=["erin"], reviews=[review("alice", "APPROVED", DAY)], gate=PASSED)
        self.assertEqual((ready["state"], ready["pending"]), ("ready", {}))
        # While the PR waits, a person asked without owning anything is waited for.
        waiting = self.analyse(requested=["erin"], reviews=[review("bob", "APPROVED", DAY)])
        self.assertEqual(waiting["state"], "ci_trigger")
        self.assertEqual(waiting["pending"], {"erin": ["requested"]})

    def test_record_fields(self):
        pr = self.analyse(**{"labels": ["ci-run", "documentation"], "add": 40, "del": 5, "nf": 3, "assoc": "MEMBER", "title": "Title"})
        self.assertEqual(pr["ageDays"], 10)
        self.assertEqual(pr["pushDays"], 2)
        self.assertEqual((pr["ciLabel"], pr["nf"], pr["assoc"], pr["title"], pr["areas"]), ("ci-run", 3, "MEMBER", "Title", ["models"]))
        self.assertEqual(pr["reviews"], [])


if __name__ == "__main__":
    unittest.main()
