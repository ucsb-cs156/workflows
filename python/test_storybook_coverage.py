"""
Unit tests for storybook_coverage.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_storybook_coverage.py
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import storybook_coverage as sc  # noqa: E402


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")


class AnalyzePairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_covered_and_missing_are_detected(self):
        touch(self.src / "main/components/Foo/Covered.jsx")
        touch(self.src / "stories/components/Foo/Covered.stories.jsx")
        touch(self.src / "main/components/Foo/Missing.jsx")
        touch(self.src / "main/components/TopLevel.jsx")
        touch(self.src / "stories/components/TopLevel.stories.jsx")

        r = sc.analyze_pair(self.src, "main/components", "stories/components")

        self.assertEqual(r.covered, ["Foo/Covered.jsx", "TopLevel.jsx"])
        self.assertEqual(r.missing, ["Foo/Missing.jsx"])
        self.assertEqual(r.total, 3)
        self.assertAlmostEqual(r.percent, 200 / 3)

    def test_js_helpers_are_ignored_unless_include_js(self):
        touch(self.src / "main/components/OurTableUtils.js")
        touch(self.src / "main/components/OurTable.jsx")
        touch(self.src / "stories/components/OurTable.stories.jsx")

        r = sc.analyze_pair(self.src, "main/components", "stories/components")
        self.assertEqual(r.missing, [])
        self.assertEqual(r.total, 1)

        r = sc.analyze_pair(
            self.src, "main/components", "stories/components", include_js=True
        )
        self.assertEqual(r.missing, ["OurTableUtils.js"])
        self.assertEqual(r.total, 2)

    def test_alternate_story_extensions_count(self):
        touch(self.src / "main/pages/A.jsx")
        touch(self.src / "stories/pages/A.stories.js")
        touch(self.src / "main/pages/B.tsx")
        touch(self.src / "stories/pages/B.stories.tsx")
        touch(self.src / "main/pages/C.jsx")
        touch(self.src / "stories/pages/C.mdx")

        r = sc.analyze_pair(self.src, "main/pages", "stories/pages")
        self.assertEqual(r.missing, [])
        self.assertEqual(r.covered, ["A.jsx", "B.tsx", "C.jsx"])

    def test_orphan_stories_are_reported(self):
        touch(self.src / "main/components/Sections/SectionsTable.jsx")
        touch(self.src / "stories/components/Sections/SectionTable.stories.jsx")

        r = sc.analyze_pair(self.src, "main/components", "stories/components")
        self.assertEqual(r.missing, ["Sections/SectionsTable.jsx"])
        self.assertEqual(r.orphan_stories, ["Sections/SectionTable"])

    def test_non_component_files_in_main_are_ignored(self):
        touch(self.src / "main/components/styles.css")
        touch(self.src / "main/components/README.md")

        r = sc.analyze_pair(self.src, "main/components", "stories/components")
        self.assertEqual(r.total, 0)
        self.assertEqual(r.percent, 100.0)

    def test_missing_directories_do_not_crash(self):
        r = sc.analyze_pair(self.src, "main/nonexistent", "stories/nonexistent")
        self.assertEqual(r.total, 0)
        self.assertEqual(r.missing, [])
        self.assertEqual(r.orphan_stories, [])


class RenderAndMainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name)
        touch(self.src / "main/components/Foo/Covered.jsx")
        touch(self.src / "stories/components/Foo/Covered.stories.jsx")
        touch(self.src / "main/components/Foo/Missing.jsx")
        touch(self.src / "main/pages/HomePage.jsx")
        touch(self.src / "stories/pages/HomePage.stories.jsx")

    def tearDown(self):
        self.tmp.cleanup()

    def test_render_markdown_includes_summary_and_missing(self):
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        md = sc.render_markdown(results, Path("frontend/src"))
        self.assertIn("2 of 3 components have a story (66.7%)", md)
        self.assertIn("frontend/src/main/components/Foo/Missing.jsx", md)
        self.assertIn(
            "frontend/src/stories/components/Foo/Missing.stories.jsx", md
        )
        self.assertIn("Every component has a story", md)  # pages section

    def test_main_exit_code_default_is_zero_even_with_missing(self):
        env = dict(os.environ)
        os.environ.pop("FAIL_ON_MISSING_STORIES", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = sc.main(["--src-root", str(self.src), "--no-summary"])
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 0)

    def test_main_fail_on_missing_flag(self):
        env = dict(os.environ)
        os.environ.pop("FAIL_ON_MISSING_STORIES", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = sc.main(
                ["--src-root", str(self.src), "--no-summary", "--fail-on-missing"]
            )
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 1)

    def test_main_fail_on_missing_env_var(self):
        env = dict(os.environ)
        os.environ["FAIL_ON_MISSING_STORIES"] = "true"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = sc.main(["--src-root", str(self.src), "--no-summary"])
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 1)

    def test_main_fail_on_missing_passes_with_full_coverage(self):
        touch(self.src / "stories/components/Foo/Missing.stories.jsx")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = sc.main(
            ["--src-root", str(self.src), "--no-summary", "--fail-on-missing"]
        )
        self.assertEqual(rc, 0)

    def test_render_html_includes_summary_missing_and_label(self):
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        env = dict(os.environ)
        os.environ["GITHUB_REPOSITORY"] = "ucsb-cs156/proj-example"
        os.environ["GITHUB_RUN_ID"] = "12345"
        os.environ.pop("GITHUB_SERVER_URL", None)
        try:
            page = sc.render_html(results, Path("frontend/src"), label="PR 42")
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertIn(
            "<title>Storybook coverage report for ucsb-cs156/proj-example (PR 42)</title>",
            page,
        )
        self.assertIn("2 of 3 components have a story (66.7%)", page)
        self.assertIn("frontend/src/main/components/Foo/Missing.jsx", page)
        self.assertIn(
            "frontend/src/stories/components/Foo/Missing.stories.jsx", page
        )
        self.assertIn("Every component has a story", page)  # pages section
        self.assertIn(
            "https://github.com/ucsb-cs156/proj-example/actions/runs/12345", page
        )

    def test_render_html_escapes_paths(self):
        touch(self.src / "main/components/Weird<Name>.jsx")
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        page = sc.render_html(results, Path("frontend/src"))
        self.assertIn("Weird&lt;Name&gt;.jsx", page)
        self.assertNotIn("Weird<Name>.jsx", page)

    def test_main_html_out_writes_file_and_creates_directories(self):
        out = self.src / "site" / "storybook-coverage" / "index.html"
        env = dict(os.environ)
        os.environ.pop("FAIL_ON_MISSING_STORIES", None)
        os.environ.pop("GITHUB_REPOSITORY", None)  # keep the title predictable in CI
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ):
                rc = sc.main(
                    [
                        "--src-root", str(self.src), "--no-summary",
                        "--html-out", str(out), "--label", "main",
                    ]
                )
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 0)
        page = out.read_text()
        self.assertIn("Storybook coverage report (main)", page)
        self.assertIn("2 of 3 components have a story", page)

    # --min-coverage (ucsb-cs156/workflows#114).  setUp makes 2 of 3 (66.7%).

    def run_main(self, *extra):
        """main() with the setUp tree, without a summary; returns (status, stderr)."""
        env = dict(os.environ)
        os.environ.pop("FAIL_ON_MISSING_STORIES", None)
        os.environ.pop("GITHUB_REPOSITORY", None)
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = sc.main(["--src-root", str(self.src), "--no-summary", *extra])
        finally:
            os.environ.clear()
            os.environ.update(env)
        return rc, err.getvalue()

    def test_min_coverage_below_the_coverage_passes(self):
        self.assertEqual(self.run_main("--min-coverage", "60")[0], 0)

    def test_min_coverage_above_the_coverage_fails(self):
        rc, err = self.run_main("--min-coverage", "70")
        self.assertEqual(rc, 1)
        self.assertIn("2 of 3 components have a story (66.7%), below the minimum coverage of 70%", err)

    def test_min_coverage_is_compared_exactly(self):
        # 2 of 3 is 66.666...%: 66.6 passes, 66.7 does not
        self.assertEqual(self.run_main("--min-coverage", "66.6")[0], 0)
        self.assertEqual(self.run_main("--min-coverage", "66.7")[0], 1)

    def test_min_coverage_equal_to_the_coverage_passes(self):
        touch(self.src / "main/components/Foo/Third.jsx")  # 2 of 4: exactly 50%
        self.assertEqual(self.run_main("--min-coverage", "50")[0], 0)
        self.assertEqual(self.run_main("--min-coverage", "50.01")[0], 1)

    def test_min_coverage_below_0_counts_as_0(self):
        rc, err = self.run_main("--min-coverage", "-5")
        self.assertEqual(rc, 0)
        self.assertIn("a minimum coverage of -5% counts as 0%", err)

    def test_min_coverage_above_100_counts_as_100(self):
        rc, err = self.run_main("--min-coverage", "150")
        self.assertEqual(rc, 1)
        self.assertIn("a minimum coverage of 150% counts as 100%", err)
        touch(self.src / "stories/components/Foo/Missing.stories.jsx")
        self.assertEqual(self.run_main("--min-coverage", "150")[0], 0)

    def test_min_coverage_default_never_fails(self):
        os.remove(self.src / "stories/pages/HomePage.stories.jsx")
        os.remove(self.src / "stories/components/Foo/Covered.stories.jsx")  # now 0 of 3
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main("--min-coverage", "0")[0], 0)
        self.assertEqual(self.run_main("--min-coverage", "1")[0], 1)

    def test_min_coverage_with_no_component_at_all_passes(self):
        empty = self.src / "empty"
        empty.mkdir()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = sc.main(["--src-root", str(empty), "--no-summary", "--min-coverage", "100"])
        self.assertEqual(rc, 0)

    def test_min_coverage_that_is_not_a_number_is_refused(self):
        for value in ("abc", "nan", ""):
            with self.subTest(value=value), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                sc.main(["--src-root", str(self.src), "--no-summary", "--min-coverage", value])

    def test_failing_on_the_minimum_still_writes_the_reports(self):
        out = self.src / "site" / "index.html"
        summary = self.src / "summary.md"
        env = dict(os.environ)
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        try:
            rc, _ = self.run_main("--html-out", str(out), "--min-coverage", "80")
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertEqual(rc, 1)
        page = out.read_text()
        self.assertIn("2 of 3 components have a story (66.7%)", page)
        self.assertIn('<p class="below">&#x274C; The minimum coverage is 80%, and this is below it, so the check fails.</p>', page)

    def test_reports_say_when_the_minimum_is_met(self):
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        md = sc.render_markdown(results, Path("frontend/src"), min_coverage=62.5)
        self.assertIn(":white_check_mark: The minimum coverage is 62.5%, and this meets it.", md)
        page = sc.render_html(results, Path("frontend/src"), min_coverage=62.5)
        self.assertIn('<p class="ok">&#x2705; The minimum coverage is 62.5%, and this meets it.</p>', page)

    def test_reports_say_when_the_minimum_is_not_met(self):
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        md = sc.render_markdown(results, Path("frontend/src"), min_coverage=80)
        self.assertIn(":x: The minimum coverage is 80%, and this is below it, so the check fails.", md)

    def test_reports_say_nothing_about_a_minimum_of_0(self):
        results = sc.analyze(self.src, sc.DEFAULT_DIR_PAIRS)
        for m in (None, 0, 0.0):
            with self.subTest(min_coverage=m):
                self.assertNotIn("minimum", sc.render_markdown(results, Path("frontend/src"), min_coverage=m))
                self.assertNotIn("minimum", sc.render_html(results, Path("frontend/src"), min_coverage=m))

    def test_fail_on_missing_and_min_coverage_together(self):
        rc, err = self.run_main("--fail-on-missing", "--min-coverage", "90")
        self.assertEqual(rc, 1)
        self.assertIn("fail-on-missing is enabled", err)
        self.assertIn("below the minimum coverage of 90%", err)

    def test_github_step_summary_is_written(self):
        summary = self.src / "summary.md"
        env = dict(os.environ)
        os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
        os.environ.pop("FAIL_ON_MISSING_STORIES", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                sc.main(["--src-root", str(self.src)])
        finally:
            os.environ.clear()
            os.environ.update(env)
        self.assertIn("# Storybook coverage report", summary.read_text())


if __name__ == "__main__":
    unittest.main()
