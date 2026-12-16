"""
Unit tests for rerun_pr_checks.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_rerun_pr_checks.py
"""

import contextlib
import datetime as dt
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rerun_pr_checks as rpc  # noqa: E402

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
PR = 194
_next_id = [1000]


def run(name, conclusion="success", status="completed", event="pull_request", prs=(PR,),
        created="2026-11-30T10:00:00Z", workflow_id=None, path=None, attempt=1):
    """A workflow run as the GitHub API returns it, with only the fields that matter."""
    _next_id[0] += 1
    file = path or f".github/workflows/{name.split(':')[0]}.yml"
    return {
        "id": _next_id[0],
        "name": name,
        "path": file,
        "workflow_id": workflow_id if workflow_id is not None else hash(file) % 100000,
        "event": event,
        "status": status,
        "conclusion": conclusion if status == "completed" else None,
        "pull_requests": [{"number": number} for number in prs],
        "created_at": created,
        "run_attempt": attempt,
        "html_url": f"https://github.com/ucsb-cs156/proj-dining/actions/runs/{_next_id[0]}",
    }


GATE = "00 - All Checks Pass"
GATE_PATH = ".github/workflows/00-all-checks-pass.yml"


def gate(conclusion="success", status="completed"):
    return run(GATE, conclusion=conclusion, status=status, path=GATE_PATH)


def actions(decisions):
    return {decision.name: decision.action for decision in decisions}


class ParsePrUrlTests(unittest.TestCase):
    def test_a_pull_request_url_is_split_into_owner_repo_and_number(self):
        self.assertEqual(
            rpc.parse_pr_url("https://github.com/ucsb-cs156/proj-dining/pull/194"),
            ("ucsb-cs156", "proj-dining", 194),
        )

    def test_a_term_organization_is_accepted(self):
        self.assertEqual(
            rpc.parse_pr_url("https://github.com/ucsb-cs156-f26/proj-dining-f26-07/pull/12"),
            ("ucsb-cs156-f26", "proj-dining-f26-07", 12),
        )

    def test_a_tab_of_the_pull_request_and_surrounding_spaces_are_accepted(self):
        for url in (
            " https://github.com/ucsb-cs156/proj-dining/pull/194/files ",
            "https://github.com/ucsb-cs156/proj-dining/pull/194#issuecomment-1",
            "https://github.com/ucsb-cs156/proj-dining/pull/194?diff=split",
        ):
            self.assertEqual(rpc.parse_pr_url(url)[2], 194, url)

    def test_other_urls_are_refused(self):
        for url in (
            "",
            "https://github.com/ucsb-cs156/proj-dining",
            "https://github.com/ucsb-cs156/proj-dining/issues/194",
            "https://github.com/ucsb-cs156/proj-dining/pull/abc",
            "https://github.com/ucsb-cs156/proj-dining/pull/194abc",
            "https://example.com/ucsb-cs156/proj-dining/pull/194",
        ):
            with self.assertRaises(rpc.UsageError, msg=url):
                rpc.parse_pr_url(url)

    def test_other_owners_are_refused(self):
        for owner in ("octocat", "ucsb-cs156x", "not-ucsb-cs156", "ucsb-cs"):
            with self.assertRaises(rpc.UsageError, msg=owner) as caught:
                rpc.parse_pr_url(f"https://github.com/{owner}/some-repo/pull/1")
            self.assertIn("only acts on", str(caught.exception))


class SelectRunsTests(unittest.TestCase):
    def test_runs_not_triggered_by_a_pull_request_are_dropped(self):
        runs = [
            run("12-backend-jacoco"),
            run("60-deploy-to-production", event="push", prs=()),
            run("61-deploy-to-qa", event="deployment", prs=()),
            run("02-gh-pages-rebuild", event="workflow_dispatch", prs=()),
        ]
        self.assertEqual([r["name"] for r in rpc.select_runs(runs, PR)], ["12-backend-jacoco"])

    def test_pull_request_target_runs_are_kept(self):
        runs = [run("84-pull-request-slack-msg", event="pull_request_target")]
        self.assertEqual(len(rpc.select_runs(runs, PR)), 1)

    def test_only_the_most_recent_run_of_each_workflow_is_kept(self):
        old = run("32-frontend-coverage", conclusion="failure", created="2026-11-30T09:00:00Z", workflow_id=7)
        new = run("32-frontend-coverage", conclusion="success", created="2026-11-30T11:00:00Z", workflow_id=7)
        self.assertEqual(rpc.select_runs([new, old], PR), [new])
        self.assertEqual(rpc.select_runs([old, new], PR), [new])

    def test_runs_of_another_pull_request_for_the_same_commit_are_dropped(self):
        mine = run("12-backend-jacoco", prs=(PR,), workflow_id=1)
        other = run("13-backend-incremental-pitest", prs=(7,), workflow_id=2)
        both = run("15-backend-format", prs=(7, PR), workflow_id=3)
        self.assertEqual(rpc.select_runs([mine, other, both], PR), [mine, both])

    def test_a_run_that_lists_no_pull_request_is_kept(self):
        # that is what GitHub returns for a pull request from a fork
        fork = run("12-backend-jacoco", prs=())
        self.assertEqual(rpc.select_runs([fork], PR), [fork])


class DecideTests(unittest.TestCase):
    def decide(self, a_run, which=rpc.WHICH_ALL, exclude="chromatic"):
        return rpc.decide(a_run, which, rpc.compile_exclude(exclude), NOW)

    def test_a_finished_run_is_re_run_whatever_its_result(self):
        for conclusion in ("success", "failure", "cancelled", "timed_out", "skipped", "startup_failure"):
            self.assertEqual(self.decide(run("12-backend-jacoco", conclusion)).action, rpc.RERUN, conclusion)

    def test_a_run_that_has_not_finished_is_left_alone(self):
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            decision = self.decide(run("12-backend-jacoco", status=status))
            self.assertEqual(decision.action, rpc.LEFT_RUNNING, status)
            self.assertEqual(decision.previous, status)

    def test_a_run_whose_name_matches_the_exclude_pattern_is_excluded(self):
        decision = self.decide(run("55-chromatic-pr: Update chromatic for a pr to main", "failure"))
        self.assertEqual(decision.action, rpc.EXCLUDED)

    def test_the_exclude_pattern_ignores_case_and_also_looks_at_the_file_name(self):
        self.assertEqual(self.decide(run("55-Chromatic-PR"), exclude="CHROMATIC").action, rpc.EXCLUDED)
        by_file = run("Deploy the review app", path=".github/workflows/45-deploy-pr-to-dokku.yml")
        self.assertEqual(self.decide(by_file, exclude="dokku").action, rpc.EXCLUDED)

    def test_the_exclude_pattern_is_a_regular_expression(self):
        self.assertEqual(self.decide(run("45-deploy-pr-to-dokku"), exclude="chromatic|dokku").action, rpc.EXCLUDED)
        self.assertEqual(self.decide(run("12-backend-jacoco"), exclude="chromatic|dokku").action, rpc.RERUN)

    def test_an_empty_exclude_pattern_excludes_nothing(self):
        for pattern in ("", "   ", None):
            self.assertEqual(self.decide(run("55-chromatic-pr"), exclude=pattern).action, rpc.RERUN)

    def test_an_invalid_exclude_pattern_is_a_usage_error(self):
        with self.assertRaises(rpc.UsageError):
            rpc.compile_exclude("chromatic(")

    def test_failed_only_skips_runs_that_succeeded_or_were_skipped(self):
        for conclusion in ("success", "skipped", "neutral"):
            decision = self.decide(run("12-backend-jacoco", conclusion), which=rpc.WHICH_FAILED)
            self.assertEqual(decision.action, rpc.SKIPPED_SUCCEEDED, conclusion)

    def test_failed_only_re_runs_runs_that_did_not_succeed(self):
        for conclusion in ("failure", "cancelled", "timed_out", "startup_failure", "action_required"):
            decision = self.decide(run("12-backend-jacoco", conclusion), which=rpc.WHICH_FAILED)
            self.assertEqual(decision.action, rpc.RERUN, conclusion)

    def test_a_run_older_than_thirty_days_cannot_be_re_run(self):
        old = self.decide(run("12-backend-jacoco", "failure", created="2026-10-31T11:59:00Z"))
        self.assertEqual(old.action, rpc.TOO_OLD)
        recent = self.decide(run("12-backend-jacoco", "failure", created="2026-11-01T12:01:00Z"))
        self.assertEqual(recent.action, rpc.RERUN)

    def test_running_wins_over_excluded_and_excluded_wins_over_succeeded(self):
        self.assertEqual(self.decide(run("55-chromatic-pr", status="in_progress")).action, rpc.LEFT_RUNNING)
        self.assertEqual(
            self.decide(run("55-chromatic-pr", "success"), which=rpc.WHICH_FAILED).action, rpc.EXCLUDED
        )


class PlanTests(unittest.TestCase):
    def plan(self, runs, which=rpc.WHICH_ALL, exclude="chromatic"):
        return rpc.plan(runs, PR, which, rpc.compile_exclude(exclude), NOW)

    def test_the_all_checks_pass_workflow_comes_last(self):
        decisions = self.plan([gate(), run("12-backend-jacoco"), run("58-javadoc-pr"), run("32-frontend-coverage")])
        self.assertEqual(decisions[-1].name, GATE)
        self.assertEqual(
            [d.name for d in decisions[:-1]], ["12-backend-jacoco", "32-frontend-coverage", "58-javadoc-pr"]
        )
        self.assertTrue(all(d.action == rpc.RERUN for d in decisions))

    def test_it_is_recognized_by_its_file_or_by_its_name(self):
        self.assertTrue(rpc.is_gate(run("Anything", path=".github/workflows/00-all-checks-pass.yml")))
        self.assertTrue(rpc.is_gate(run("00 - All Checks Pass", path=".github/workflows/zero.yml")))
        self.assertFalse(rpc.is_gate(run("12-backend-jacoco")))

    def test_failed_only_still_re_runs_it_when_another_run_is_re_run(self):
        decisions = self.plan(
            [gate("success"), run("12-backend-jacoco", "failure"), run("58-javadoc-pr", "success")],
            which=rpc.WHICH_FAILED,
        )
        self.assertEqual(
            actions(decisions),
            {"12-backend-jacoco": rpc.RERUN, "58-javadoc-pr": rpc.SKIPPED_SUCCEEDED, GATE: rpc.RERUN},
        )
        self.assertIn("depends on", decisions[-1].note)

    def test_failed_only_leaves_it_alone_when_nothing_else_is_re_run(self):
        decisions = self.plan([gate("success"), run("12-backend-jacoco", "success")], which=rpc.WHICH_FAILED)
        self.assertEqual(actions(decisions)[GATE], rpc.SKIPPED_SUCCEEDED)

    def test_it_is_not_forced_when_it_is_running_or_excluded(self):
        running = self.plan([gate(status="in_progress"), run("12-backend-jacoco", "failure")], which=rpc.WHICH_FAILED)
        self.assertEqual(actions(running)[GATE], rpc.LEFT_RUNNING)
        excluded = self.plan(
            [gate("success"), run("12-backend-jacoco", "failure")], which=rpc.WHICH_FAILED, exclude="all checks"
        )
        self.assertEqual(actions(excluded)[GATE], rpc.EXCLUDED)

    def test_an_unknown_value_of_which_is_a_usage_error(self):
        with self.assertRaises(rpc.UsageError):
            self.plan([run("12-backend-jacoco")], which="everything")

    def test_no_runs_gives_an_empty_plan(self):
        self.assertEqual(self.plan([]), [])


class FakeGitHub:
    """Stands in for rpc.GitHub: records the calls and answers from a script."""

    def __init__(self, refusals=None, states=None):
        self.refusals = refusals or {}  # run id -> message
        self.states = states or {}  # run id -> list of run dicts, one per call of run()
        self.calls = []

    def rerun(self, run_id):
        self.calls.append(("rerun", run_id))
        if run_id in self.refusals:
            return False, self.refusals[run_id]
        return True, ""

    def run(self, run_id):
        self.calls.append(("run", run_id))
        answers = self.states.get(run_id)
        if not answers:
            return {"status": "queued", "run_attempt": 2}
        return answers.pop(0) if len(answers) > 1 else answers[0]


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.slept = []

    def execute(self, decisions, github, dry_run=False, **kwargs):
        rpc.execute(decisions, github, dry_run, sleep=self.slept.append, **kwargs)

    def plan(self, runs, which=rpc.WHICH_ALL):
        return rpc.plan(runs, PR, which, rpc.compile_exclude("chromatic"), NOW)

    def test_a_dry_run_calls_nothing_and_says_would_re_run(self):
        decisions = self.plan([gate(), run("12-backend-jacoco"), run("55-chromatic-pr")])
        github = FakeGitHub()
        self.execute(decisions, github, dry_run=True)
        self.assertEqual(github.calls, [])
        self.assertEqual(
            actions(decisions),
            {"12-backend-jacoco": "would re-run", "55-chromatic-pr": rpc.EXCLUDED, GATE: "would re-run"},
        )

    def test_only_the_selected_runs_are_re_run_and_the_gate_goes_last(self):
        jacoco, chromatic, running, the_gate = (
            run("12-backend-jacoco", "failure"),
            run("55-chromatic-pr", "failure"),
            run("41-integration", status="in_progress"),
            gate("failure"),
        )
        decisions = self.plan([the_gate, chromatic, running, jacoco])
        github = FakeGitHub()
        self.execute(decisions, github)
        reruns = [run_id for call, run_id in github.calls if call == "rerun"]
        self.assertEqual(reruns, [jacoco["id"], the_gate["id"]])
        # before the gate is re-run, the script checked that the other re-run is under way
        self.assertLess(github.calls.index(("run", jacoco["id"])), github.calls.index(("rerun", the_gate["id"])))

    def test_it_waits_until_the_other_re_runs_have_started(self):
        jacoco, the_gate = run("12-backend-jacoco", "failure", attempt=1), gate("failure")
        decisions = self.plan([the_gate, jacoco])
        still_old = {"status": "completed", "run_attempt": 1}
        github = FakeGitHub(states={jacoco["id"]: [still_old, still_old, {"status": "queued", "run_attempt": 2}]})
        self.execute(decisions, github)
        self.assertEqual(self.slept, [5, 5, 10])
        self.assertEqual(github.calls[-1], ("rerun", the_gate["id"]))

    def test_a_re_run_that_already_finished_again_counts_as_started(self):
        jacoco, the_gate = run("12-backend-jacoco", "failure", attempt=1), gate("failure")
        decisions = self.plan([the_gate, jacoco])
        github = FakeGitHub(states={jacoco["id"]: [{"status": "completed", "run_attempt": 2}]})
        self.execute(decisions, github)
        self.assertEqual(self.slept, [10])

    def test_it_gives_up_waiting_after_the_limit_and_still_re_runs_the_gate(self):
        jacoco, the_gate = run("12-backend-jacoco", "failure", attempt=1), gate("failure")
        decisions = self.plan([the_gate, jacoco])
        github = FakeGitHub(states={jacoco["id"]: [{"status": "completed", "run_attempt": 1}]})
        self.execute(decisions, github, wait_seconds=15)
        self.assertEqual(self.slept, [5, 5, 5, 10])
        self.assertEqual(github.calls[-1], ("rerun", the_gate["id"]))

    def test_the_gate_is_not_delayed_when_nothing_else_was_re_run(self):
        the_gate = gate("failure")
        decisions = self.plan([the_gate, run("12-backend-jacoco", status="in_progress")])
        github = FakeGitHub()
        self.execute(decisions, github)
        self.assertEqual(github.calls, [("rerun", the_gate["id"])])
        self.assertEqual(self.slept, [])

    def test_a_run_that_started_again_in_the_meantime_is_reported_as_left_running(self):
        jacoco = run("12-backend-jacoco", "failure")
        decisions = self.plan([jacoco])
        self.execute(decisions, FakeGitHub(refusals={jacoco["id"]: "This workflow is already running"}))
        self.assertEqual(decisions[0].action, rpc.LEFT_RUNNING)

    def test_a_run_that_github_calls_too_old_is_reported_as_such(self):
        jacoco = run("12-backend-jacoco", "failure")
        decisions = self.plan([jacoco])
        message = "Unable to retry this workflow run because it was created over a month ago"
        self.execute(decisions, FakeGitHub(refusals={jacoco["id"]: message}))
        self.assertEqual(decisions[0].action, rpc.TOO_OLD)

    def test_any_other_refusal_is_reported_with_its_reason(self):
        jacoco = run("12-backend-jacoco", "failure")
        decisions = self.plan([jacoco])
        self.execute(decisions, FakeGitHub(refusals={jacoco["id"]: "Resource not accessible by personal access token"}))
        self.assertEqual(decisions[0].action, rpc.FAILED_TO_RERUN)
        self.assertIn("personal access token", decisions[0].note)


class SummaryTests(unittest.TestCase):
    URL = "https://github.com/ucsb-cs156/proj-dining/pull/194"
    PULL = {"title": "F26 08", "head": {"ref": "f26-08", "sha": "0123456789abcdef"}}

    def summary(self, runs, dry_run=False, which=rpc.WHICH_ALL):
        decisions = rpc.plan(runs, PR, which, rpc.compile_exclude("chromatic"), NOW)
        rpc.execute(decisions, FakeGitHub(), dry_run, sleep=lambda seconds: None)
        return rpc.summary(self.URL, self.PULL, decisions, which, "chromatic", dry_run)

    def test_it_has_one_row_per_workflow_with_the_previous_result_and_what_was_done(self):
        text = self.summary(
            [run("12-backend-jacoco", "failure"), run("55-chromatic-pr", "success"), run("41-integration", status="queued")]
        )
        self.assertIn("| Workflow | Previous result | What was done |", text)
        self.assertRegex(text, r"\| \[12-backend-jacoco\]\(https://[^)]+\) \| failure \| re-run \|")
        self.assertRegex(text, r"\| \[55-chromatic-pr\]\([^)]+\) \| success \| excluded \(its name matches 'chromatic'\) \|")
        self.assertRegex(text, r"\| \[41-integration\]\([^)]+\) \| queued \| left running \(it has not finished\) \|")
        self.assertIn("1 of 3 workflow runs were re-run.", text)
        self.assertIn("f26-08", text)
        self.assertIn("012345678", text)

    def test_a_dry_run_says_would(self):
        text = self.summary([run("12-backend-jacoco", "failure")], dry_run=True)
        self.assertIn("Dry run", text)
        self.assertIn("| failure | would re-run |", text)
        self.assertIn("1 of 1 workflow runs would be re-run.", text)

    def test_a_failed_request_is_not_counted_as_re_run(self):
        jacoco = run("12-backend-jacoco", "failure")
        decisions = rpc.plan([jacoco], PR, rpc.WHICH_ALL, None, NOW)
        rpc.execute(decisions, FakeGitHub(refusals={jacoco["id"]: "Forbidden"}), False, sleep=lambda s: None)
        text = rpc.summary(self.URL, self.PULL, decisions, rpc.WHICH_ALL, "", False)
        self.assertIn("could not be re-run (Forbidden)", text)
        self.assertIn("0 of 1 workflow runs were re-run.", text)
        self.assertIn("Excluded: nothing", text)

    def test_no_runs_at_all_is_said_in_words(self):
        self.assertIn("No workflow run was triggered", self.summary([]))


class MainTests(unittest.TestCase):
    """main() with a fake GitHub: the checks that stop it, and its exit codes."""

    def main(self, pull, runs=(), args=(), refusals=None):
        class Fake(FakeGitHub):
            def __init__(fake, owner, repo):
                super().__init__(refusals=refusals)
                self.github = fake

            def pull_request(fake, number):
                return pull

            def runs_for_commit(fake, sha):
                return list(runs)

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            summary_file = Path(folder) / "summary.md"
            old = os.environ.get("GITHUB_STEP_SUMMARY")
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary_file)
            try:
                with contextlib.redirect_stdout(output):
                    code = rpc.main(
                        ["--pr-url", "https://github.com/ucsb-cs156/proj-dining/pull/194", *args],
                        github_factory=Fake,
                    )
            finally:
                if old is None:
                    del os.environ["GITHUB_STEP_SUMMARY"]
                else:
                    os.environ["GITHUB_STEP_SUMMARY"] = old
            written = summary_file.read_text() if summary_file.exists() else ""
        return code, output.getvalue(), written

    OPEN = {"state": "open", "merged": False, "title": "F26 08", "head": {"ref": "f26-08", "sha": "abc"}}

    def test_a_closed_or_merged_pull_request_stops_it(self):
        for pull, word in (({"state": "closed", "merged": False}, "closed"), ({"state": "closed", "merged": True}, "merged")):
            code, output, written = self.main(pull, runs=[run("12-backend-jacoco", "failure")])
            self.assertEqual(code, 2)
            self.assertIn(f"is {word}", output)
            self.assertEqual(self.github.calls, [])
            self.assertEqual(written, "")

    def test_a_dry_run_re_runs_nothing_and_writes_the_summary(self):
        code, output, written = self.main(self.OPEN, runs=[run("12-backend-jacoco", "failure")], args=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.github.calls, [])
        self.assertIn("would re-run", written)
        self.assertIn("would re-run", output)

    def test_a_real_run_re_runs_and_exits_zero(self):
        jacoco = run("12-backend-jacoco", "failure")
        code, _, written = self.main(self.OPEN, runs=[jacoco, run("55-chromatic-pr", "failure")])
        self.assertEqual(code, 0)
        self.assertEqual(self.github.calls, [("rerun", jacoco["id"])])
        self.assertIn("| failure | re-run |", written)

    def test_a_request_that_github_refuses_makes_it_exit_one(self):
        jacoco = run("12-backend-jacoco", "failure")
        code, output, _ = self.main(self.OPEN, runs=[jacoco], refusals={jacoco["id"]: "Forbidden"})
        self.assertEqual(code, 1)
        self.assertIn("::error::12-backend-jacoco could not be re-run: Forbidden", output)

    def test_a_bad_exclude_pattern_exits_two_before_anything_is_looked_up(self):
        code, output, _ = self.main(self.OPEN, args=["--exclude", "("])
        self.assertEqual(code, 2)
        self.assertIn("not a valid regular expression", output)


if __name__ == "__main__":
    unittest.main()
