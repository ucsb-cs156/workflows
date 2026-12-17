"""
Unit tests for running_times.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_running_times.py
"""

import contextlib
import datetime as dt
import io
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import running_times as rt  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
WORKFLOW_FILES = REPO / ".github" / "workflows"
USES = "ucsb-cs156/workflows/.github/workflows/"


def job(name, minutes=1.0, conclusion="SUCCESS", notes=(), status="COMPLETED"):
    start = dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt.timezone.utc)
    done = status == "COMPLETED"
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion if done else None,
        "startedAt": start.isoformat().replace("+00:00", "Z"),
        "completedAt": (start + dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z") if done else None,
        "annotations": {"nodes": [{"message": note} for note in notes]},
    }


def run(*jobs, created="2026-12-01T10:00:00Z"):
    return {"createdAt": created, "checkSuite": {"checkRuns": {"nodes": list(jobs)}}}


class ClientListTests(unittest.TestCase):
    """The list of client repos is in three files."""

    def test_same_as_in_claude_md(self):
        text = (REPO / "CLAUDE.md").read_text()
        listed = re.findall(r"^- <https://github\.com/ucsb-cs156/([\w-]+)>$", text, re.MULTILINE)
        self.assertEqual(sorted(listed), sorted(rt.CLIENTS))

    def test_same_as_in_workflow_124(self):
        text = (WORKFLOW_FILES / "124-smoke-test-gh-pages-sites.yml").read_text()
        dropdown = re.findall(r"^ +- (proj-[\w-]+)$", text, re.MULTILINE)
        matrix = re.findall(r'"(proj-[\w-]+)"', text)
        self.assertEqual(sorted(dropdown), sorted(rt.CLIENTS))
        self.assertEqual(sorted(matrix), sorted(rt.CLIENTS))


class SharedWorkflowTests(unittest.TestCase):
    def test_the_real_files_all_have_a_default(self):
        found = rt.shared_workflows(rt.read_workflows(WORKFLOW_FILES))
        self.assertEqual(sorted(found), sorted(rt.WORKFLOWS))
        for shared in found.values():
            self.assertIsInstance(shared.limit, int, shared.file)

    def test_a_workflow_without_the_input_has_no_default(self):
        parsed = [{"file": "41-integration.yml", "workflow": {"on": {"workflow_call": None}, "jobs": {}}}]
        self.assertIsNone(rt.shared_workflows(parsed)["41"].limit)

    def test_other_workflows_and_unreadable_files_are_left_out(self):
        parsed = [
            {"file": "121-python-unit-tests.yml", "workflow": {"on": "push", "jobs": {}}},
            {"file": "12-backend-jacoco.yml", "error": "bad"},
        ]
        self.assertEqual(rt.shared_workflows(parsed), {})


class WrapperTests(unittest.TestCase):
    def test_limit_of_the_client(self):
        jobs = {"call": {"uses": USES + "34-frontend-main-mutation-testing.yml@main", "with": {"TIMEOUT": 240}}}
        found = rt.wrappers([{"file": "34-main.yml", "workflow": {"jobs": jobs}}])
        self.assertEqual((found["34"].file, found["34"].limit, found["34"].own_copy), ("34-main.yml", 240, False))

    def test_no_limit_means_the_default(self):
        jobs = {"call": {"uses": USES + "32-frontend-coverage.yml@main"}}
        self.assertIsNone(rt.wrappers([{"file": "32-x.yml", "workflow": {"jobs": jobs}}])["32"].limit)

    def test_one_file_can_call_two_workflows(self):
        jobs = {
            "call-incremental": {"uses": USES + "13-backend-incremental-pitest.yml@main", "with": {"TIMEOUT": 40}},
            "call-full": {"name": "Full", "uses": USES + "14-backend-pitest.yml@main", "with": {"TIMEOUT": 80}},
        }
        found = rt.wrappers([{"file": "13-backend-incremental-pitest.yml", "workflow": {"jobs": jobs}}])
        self.assertEqual({number: wrapper.limit for number, wrapper in found.items()}, {"13": 40, "14": 80})
        self.assertEqual(found["14"].file, "13-backend-incremental-pitest.yml")
        self.assertEqual(found["13"].calls, {"call-incremental": "13", "Full": "14"})

    def test_own_copy_has_the_longest_limit_of_its_jobs(self):
        jobs = {"build": {"timeout-minutes": 5, "steps": []}, "test": {"timeout-minutes": 15, "steps": []}, "x": {"steps": []}}
        wrapper = rt.wrappers([{"file": "41-integration.yml", "workflow": {"jobs": jobs}}])["41"]
        self.assertEqual((wrapper.limit, wrapper.own_copy), (15, True))

    def test_own_copy_with_an_expression_as_limit(self):
        jobs = {"build": {"timeout-minutes": "${{ vars.LIMIT }}", "steps": []}}
        self.assertEqual(rt.wrappers([{"file": "41-x.yml", "workflow": {"jobs": jobs}}])["41"].limit, "${{ vars.LIMIT }}")


class MeasureTests(unittest.TestCase):
    CALLS = {"call-13": "13", "call-14": "14"}

    def seconds(self, *runs, file="13-x.yml", calls=None):
        return {n: times.seconds for n, times in rt.measure(list(runs), file, self.CALLS if calls is None else calls).items()}

    def test_jobs_go_to_the_workflow_that_they_call(self):
        self.assertEqual(
            self.seconds(run(job("call-13 / build", 2), job("call-14 / build", 5))), {"13": [120.0], "14": [300.0]}
        )

    def test_a_job_from_before_the_shared_workflow_belongs_to_the_file(self):
        self.assertEqual(self.seconds(run(job("build", 3))), {"13": [180.0]})

    def test_publishing_and_skipped_jobs_do_not_count(self):
        jobs = [job("call-13 / build", 2), job("call-13 / publish / Publish to gh-pages", 9), job("call-13 / other", 9, "SKIPPED")]
        self.assertEqual(self.seconds(run(*jobs)), {"13": [120.0]})

    def test_the_longest_of_several_jobs_counts(self):
        self.assertEqual(self.seconds(run(job("a", 2), job("b", 7), job("c", 4))), {"13": [420.0]})

    def test_failed_runs_count(self):
        self.assertEqual(self.seconds(run(job("a", 2, "FAILURE"))), {"13": [120.0]})

    def test_cancelled_runs_do_not_count(self):
        self.assertEqual(self.seconds(run(job("a", 2, "CANCELLED", ["The operation was canceled."]))), {})

    def test_runs_that_ran_out_of_time_count_and_are_marked(self):
        late = job("a", 90, "CANCELLED", ["The job has exceeded the maximum execution time of 1h30m0s"])
        times = rt.measure([run(late), run(job("a", 10))], "34-x.yml", {})["34"]
        self.assertEqual((times.count, times.out_of_time, max(times.seconds)), (2, 1, 5400.0))

    def test_runs_in_progress_do_not_count(self):
        self.assertEqual(self.seconds(run(job("a", 2), job("b", status="IN_PROGRESS"))), {})


class RecentRunsTests(unittest.TestCase):
    SINCE = dt.datetime(2026, 11, 16, tzinfo=dt.timezone.utc)

    def fetch(self, *pages):
        answers = [
            {"data": {"node": {"runs": {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": f"c{i}"}}}}}
            for i, (nodes, more) in enumerate(pages)
        ]
        with mock.patch.object(rt, "gh", side_effect=answers) as gh:
            return rt.recent_runs("W_1", self.SINCE), gh

    def test_reads_pages_until_a_run_is_too_old(self):
        new, newer, old = (run(created=f"2026-{day}T00:00:00Z") for day in ("12-01", "12-02", "11-01"))
        runs, gh = self.fetch(([newer], True), ([new, old], True))
        self.assertEqual(runs, [newer, new])
        self.assertEqual(gh.call_count, 2)
        self.assertIn("after=c0", gh.call_args.args)

    def test_a_workflow_without_runs(self):
        self.assertEqual(self.fetch(([], False))[0], [])


class GhTests(unittest.TestCase):
    def call(self, *codes):
        results = [subprocess.CompletedProcess([], code, '{"ok": 1}' if code == 0 else "", "HTTP 502") for code in codes]
        waits = []
        with mock.patch.object(rt.subprocess, "run", side_effect=results), contextlib.redirect_stderr(io.StringIO()):
            return rt.gh("x", attempts=2, sleep=waits.append), waits

    def test_asks_again(self):
        self.assertEqual(self.call(1, 0), ({"ok": 1}, [5]))

    def test_gives_up(self):
        with self.assertRaisesRegex(RuntimeError, "502"):
            self.call(1, 1)


class PageTests(unittest.TestCase):
    SHARED = rt.Shared("34-frontend-main-mutation-testing.yml", 90)

    def row(self, wrapper, *seconds, late=0):
        return rt.table_row(rt.Row("proj-courses", "34", self.SHARED, wrapper, rt.Times(list(seconds), late)))

    def test_clock(self):
        self.assertEqual([rt.clock(s) for s in (5, 60, 245.4, 5385)], ["0:05", "1:00", "4:05", "89:45"])

    def test_a_row(self):
        text = self.row(rt.Wrapper("34-main.yml", 180), 60, 120, 5400, late=1)
        self.assertIn('<a href="https://github.com/ucsb-cs156/proj-courses">proj-courses</a>', text)
        self.assertIn(
            '<a href="https://github.com/ucsb-cs156/proj-courses/actions/workflows/34-main.yml">34-frontend-main-mutation-testing</a>', text
        )
        for cell in ('data-key="180">180<', ">1:00<", '90:00 <span class="late">1 out of time</span>', ">31:00<", ">3<"):
            self.assertIn(cell, text)

    def test_no_runs_and_no_limit_are_dashes_and_sort_last(self):
        self.assertEqual(self.row(rt.Wrapper("34-main.yml")).count('data-key=""><span class="none">–</span>'), 4)

    def test_own_copy_and_missing_workflow_are_marked(self):
        self.assertIn("own copy", self.row(rt.Wrapper("34-main.yml", 10, own_copy=True)))
        self.assertIn("not in this repo", self.row(None))

    def test_text_from_a_client_repo_is_escaped(self):
        self.assertNotIn("<script>", self.row(rt.Wrapper("34-<script>.yml", "<script>")))

    def test_the_whole_page(self):
        rows = [rt.Row("proj-courses", "34", self.SHARED, rt.Wrapper("34-main.yml"), rt.Times([61]))]
        text = rt.page(rows, dt.datetime(2026, 12, 17, 6, 5, tzinfo=dt.timezone.utc), "https://example.org/run")
        self.assertIn('<a href="https://example.org/run">Wednesday, December 16, 2026, at 22:05 Pacific time</a>', text)
        self.assertEqual(text.count('<th scope="col"'), len(rt.COLUMNS))
        self.assertEqual(len(re.findall(r"<t[hd][ >]", rt.table_row(rows[0]))), len(rt.COLUMNS))


if __name__ == "__main__":
    unittest.main()
