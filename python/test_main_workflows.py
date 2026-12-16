"""
Unit tests for main_workflows.py.

The tests of read_workflows write workflow files into a temporary folder and
need ruby 3 or later, as the script does; it is on every GitHub runner.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_main_workflows.py
"""

import contextlib
import io
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import main_workflows as mw  # noqa: E402


class PatternTest(unittest.TestCase):
    def test_plain_name(self):
        self.assertTrue(mw.pattern_matches("main", "main"))
        self.assertFalse(mw.pattern_matches("main", "main2"))
        self.assertFalse(mw.pattern_matches("mai", "main"))

    def test_stars(self):
        self.assertTrue(mw.pattern_matches("*", "main"))
        self.assertTrue(mw.pattern_matches("**", "main"))
        self.assertTrue(mw.pattern_matches("ma*", "main"))
        self.assertFalse(mw.pattern_matches("releases/**", "main"))
        self.assertFalse(mw.pattern_matches("*", "feature/x"))
        self.assertTrue(mw.pattern_matches("**", "feature/x"))

    def test_question_mark_and_plus_apply_to_the_character_before(self):
        self.assertTrue(mw.pattern_matches("mains?", "main"))
        self.assertTrue(mw.pattern_matches("mai+n", "maiin"))
        self.assertFalse(mw.pattern_matches("ma?n", "main"))

    def test_character_class(self):
        self.assertTrue(mw.pattern_matches("[mx]ain", "main"))
        self.assertFalse(mw.pattern_matches("[xy]ain", "main"))

    def test_dots_are_literal(self):
        self.assertFalse(mw.pattern_matches("m.in", "main"))

    def test_a_broken_pattern_matches_nothing(self):
        self.assertFalse(mw.pattern_matches("?main", "main"))

    def test_negation_in_order(self):
        self.assertFalse(mw.branches_match(["**", "!main"], "main"))
        self.assertTrue(mw.branches_match(["!main", "**"], "main"))
        self.assertFalse(mw.branches_match(["!main"], "main"))


class RunsOnPushTest(unittest.TestCase):
    def test_short_forms(self):
        self.assertTrue(mw.runs_on_push_to("push"))
        self.assertFalse(mw.runs_on_push_to("pull_request"))
        self.assertTrue(mw.runs_on_push_to(["pull_request", "push"]))
        self.assertFalse(mw.runs_on_push_to(["pull_request", "workflow_dispatch"]))
        self.assertFalse(mw.runs_on_push_to(None))

    def test_push_without_filters(self):
        self.assertTrue(mw.runs_on_push_to({"push": None}))
        self.assertTrue(mw.runs_on_push_to({"push": {}}))
        self.assertTrue(mw.runs_on_push_to({"push": {"paths": ["frontend/**"]}}))

    def test_branches(self):
        self.assertTrue(mw.runs_on_push_to({"push": {"branches": ["main"]}}))
        self.assertTrue(mw.runs_on_push_to({"push": {"branches": "main"}}))
        self.assertFalse(mw.runs_on_push_to({"push": {"branches": ["develop"]}}))
        self.assertTrue(mw.runs_on_push_to({"push": {"branches": ["develop"]}}, branch="develop"))
        self.assertTrue(mw.runs_on_push_to({"push": {"branches": ["main"], "paths": ["src/**"]}}))

    def test_branches_ignore(self):
        self.assertFalse(mw.runs_on_push_to({"push": {"branches-ignore": ["main"]}}))
        self.assertTrue(mw.runs_on_push_to({"push": {"branches-ignore": ["gh-pages"]}}))

    def test_tags_only(self):
        self.assertFalse(mw.runs_on_push_to({"push": {"tags": ["v*"]}}))
        self.assertFalse(mw.runs_on_push_to({"push": {"tags-ignore": ["v*"]}}))
        self.assertTrue(mw.runs_on_push_to({"push": {"tags": ["v*"], "branches": ["main"]}}))

    def test_other_events(self):
        self.assertFalse(mw.runs_on_push_to({"pull_request": {"branches": ["main"]}}))
        self.assertFalse(mw.runs_on_push_to({"workflow_dispatch": None, "schedule": [{"cron": "0 0 * * *"}]}))
        self.assertFalse(mw.runs_on_push_to({"workflow_run": {"workflows": ["x"], "branches": ["main"]}}))


class MainWorkflowsTest(unittest.TestCase):
    def test_names_order_and_errors(self):
        warnings = []
        parsed = [
            {"file": "b.yml", "workflow": {"name": "B", "true": {"push": {"branches": ["main"]}}}},
            {"file": "a.yml", "workflow": {"on": "push"}},
            {"file": "c.yml", "workflow": {"name": "C", "true": ["pull_request"]}},
            {"file": "d.yml", "error": "did not find expected key"},
            {"file": "e.yml", "workflow": "not a mapping"},
        ]
        self.assertEqual(
            mw.main_workflows(parsed, warn=warnings.append),
            [{"file": "a.yml", "name": ".github/workflows/a.yml"}, {"file": "b.yml", "name": "B"}],
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn("d.yml", warnings[0])


class PullRequestOnlyTest(unittest.TestCase):
    GATE = "ucsb-cs156/workflows/.github/workflows/00-all-checks-pass.yml@main"

    def parsed(self, jobs):
        return [{"file": "x.yml", "workflow": {"name": "X", "true": {"push": {"branches": ["main"]}}, "jobs": jobs}}]

    def test_the_gate_is_left_out(self):
        self.assertEqual(mw.main_workflows(self.parsed({"enforce": {"uses": self.GATE}})), [])

    def test_a_workflow_with_another_job_stays(self):
        jobs = {"enforce": {"uses": self.GATE}, "build": {"runs-on": "ubuntu-latest"}}
        self.assertEqual(mw.main_workflows(self.parsed(jobs)), [{"file": "x.yml", "name": "X"}])

    def test_other_reusable_workflows_stay(self):
        jobs = {"call": {"uses": "ucsb-cs156/workflows/.github/workflows/01-gh-pages-pr-table.yml@main"}}
        self.assertEqual(mw.main_workflows(self.parsed(jobs)), [{"file": "x.yml", "name": "X"}])


class ReadWorkflowsTest(unittest.TestCase):
    """The whole script, with ruby reading real files."""

    def write(self, folder, name, text):
        (Path(folder) / name).write_text(textwrap.dedent(text))

    def test_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write(folder, "01-gh-pages-pr-table.yml", """\
                name: "01-gh-pages-pr-table: Rebuild table of PRs"
                on:
                  workflow_dispatch:
                  pull_request:
                    branches: [ main ]
                  push:
                    branches: [ main ]
                jobs: {}
                """)
            self.write(folder, "00-all-checks-pass.yml", """\
                name: "00 - All Checks Pass"
                on:
                  pull_request:
                jobs: {}
                """)
            self.write(folder, "34-stryker.yaml", """\
                name: 34 Stryker on main
                on:
                  push:
                    branches: main
                    paths: [ frontend/** ]
                jobs: {}
                """)
            self.write(folder, "99-release.yml", """\
                on:
                  push:
                    tags: [ "v*" ]
                jobs: {}
                """)
            self.write(folder, "50-anchors.yml", """\
                name: Anchors
                on:
                  push: &main_only
                    branches: [ main ]
                  pull_request: *main_only
                jobs: {}
                """)
            self.write(folder, "60-broken.yml", "name: [ unclosed\n")
            self.write(folder, "README.md", "not a workflow\n")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(mw.main([folder]), 0)
            result = json.loads(out.getvalue())
            warnings = err.getvalue()
        self.assertEqual(result, [
            {"file": "01-gh-pages-pr-table.yml", "name": "01-gh-pages-pr-table: Rebuild table of PRs"},
            {"file": "34-stryker.yaml", "name": "34 Stryker on main"},
            {"file": "50-anchors.yml", "name": "Anchors"},
        ])
        self.assertIn("60-broken.yml", warnings)

    def test_no_folder(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(mw.main(["/nonexistent/folder"]), 0)
        self.assertEqual(json.loads(out.getvalue()), [])


if __name__ == "__main__":
    unittest.main()
