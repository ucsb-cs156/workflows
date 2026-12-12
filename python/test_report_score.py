"""
Unit tests for report_score.py.

The reports here are cut down from real ones (proj-frontiers, December 2026):
the parts that the script reads are as the tools write them.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_report_score.py
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_score as rs  # noqa: E402
import storybook_coverage as sc  # noqa: E402

JACOCO_CSV = """\
GROUP,PACKAGE,CLASS,INSTRUCTION_MISSED,INSTRUCTION_COVERED,BRANCH_MISSED,BRANCH_COVERED,LINE_MISSED,LINE_COVERED,COMPLEXITY_MISSED,COMPLEXITY_COVERED,METHOD_MISSED,METHOD_COVERED
frontiers,edu.ucsb.cs156.frontiers.errors,DuplicateGroupException,0,4,0,0,0,2,0,1,0,1
frontiers,edu.ucsb.cs156.frontiers.services,CourseService,{missed},{covered},2,20,1,90,2,30,0,20
"""

PITEST_INDEX = """\
<h1>Pit Test Coverage Report</h1>
<h3>Project Summary</h3>
<table>
    <tbody>
        <tr>
            <td>101</td>
 <td>99% <div class="coverage_bar"><div class="coverage_complete width-99"></div><div class="coverage_legend">6117/6123</div></div></td>
            <td>99% <div class="coverage_bar"><div class="coverage_complete width-99"></div><div class="coverage_legend">{killed}/{total}</div></div></td>
            <td>100% <div class="coverage_bar"><div class="coverage_complete width-100"></div><div class="coverage_legend">2405/2405</div></div></td>
        </tr>
    </tbody>
</table>
<h3>Breakdown by Package</h3>
<table><tbody><tr><td>x</td><td>1</td>
 <td><div class="coverage_legend">1/2</div></td><td><div class="coverage_legend">1/3</div></td></tr></tbody></table>
"""

COVERAGE_INDEX = """\
<h1>All files</h1>
<div class='clearfix'>
    <div class='fl pad1y space-right2'>
        <span class="strong">99.95% </span>
        <span class="quiet">Statements</span>
        <span class='fraction'>{covered}/{total}</span>
    </div>
    <div class='fl pad1y space-right2'>
        <span class="strong">100% </span>
        <span class="quiet">Branches</span>
        <span class='fraction'>901/901</span>
    </div>
</div>
"""


def stryker_page(statuses):
    mutants = [{"id": str(i), "mutatorName": "x", "status": s, "location": {}} for i, s in enumerate(statuses)]
    report = {"schemaVersion": "1.0", "thresholds": {"high": 100, "low": 100, "break": 100},
              "files": {"src/main/a.jsx": {"language": "javascript", "source": "<div>a</div>", "mutants": mutants[:2]},
                        "src/main/b.js": {"language": "javascript", "source": "x < y", "mutants": mutants[2:]}}}
    text = json.dumps(report).replace("<", '<"+"')
    return ("<html><body><mutation-test-report-app></mutation-test-report-app>\n<script>\n"
            "      const app = document.querySelector('mutation-test-report-app');\n"
            f"      app.report = {text};\n"
            "      function updateTheme() {}\n</script></body></html>")


class PercentTest(unittest.TestCase):
    def test_rounds_to_one_decimal(self):
        self.assertEqual(rs.percent(5323, 5350), "99.5")  # 99.495, as Stryker shows it: 99.50
        self.assertEqual(rs.percent(1, 3), "33.3")
        self.assertEqual(rs.percent(2, 3), "66.7")
        self.assertEqual(rs.percent(1, 8), "12.5")  # 12.5 exactly
        self.assertEqual(rs.percent(1, 16), "6.3")  # 6.25: half up

    def test_short_of_100_is_never_100(self):
        self.assertEqual(rs.percent(9996, 10000), "99.9")
        self.assertEqual(rs.percent(2114, 2115), "99.9")

    def test_whole_numbers_without_a_decimal(self):
        self.assertEqual(rs.percent(10, 10), "100")
        self.assertEqual(rs.percent(1, 2), "50")
        self.assertEqual(rs.percent(0, 5), "0")

    def test_nothing_to_count(self):
        self.assertIsNone(rs.percent(0, 0))

    def test_whole_numbers(self):
        # decimals=0, for Storybook coverage (ucsb-cs156/workflows#114)
        self.assertEqual(rs.percent(2, 3, decimals=0), "67")
        self.assertEqual(rs.percent(1, 3, decimals=0), "33")
        self.assertEqual(rs.percent(7, 8, decimals=0), "88")  # 87.5: half up
        self.assertEqual(rs.percent(1, 8, decimals=0), "13")  # 12.5: half up
        self.assertEqual(rs.percent(149, 1000, decimals=0), "15")  # 14.9
        self.assertEqual(rs.percent(144, 1000, decimals=0), "14")  # 14.4
        self.assertEqual(rs.percent(0, 7, decimals=0), "0")
        self.assertEqual(rs.percent(7, 7, decimals=0), "100")

    def test_whole_numbers_short_of_100_are_never_100(self):
        self.assertEqual(rs.percent(199, 200, decimals=0), "99")  # 99.5
        self.assertEqual(rs.percent(999, 1000, decimals=0), "99")  # 99.9


class ReportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        (self.folder / name).write_text(text, encoding="utf-8")

    def test_jacoco_counts_instructions_of_all_classes(self):
        self.write("jacoco.csv", JACOCO_CSV.format(missed=3, covered=993))
        self.assertEqual(rs.score("jacoco", self.folder), "99.7")  # 997 / 1000
        self.write("jacoco.csv", JACOCO_CSV.format(missed=0, covered=996))
        self.assertEqual(rs.score("jacoco", self.folder), "100")

    def test_pitest_reads_the_mutation_column_of_the_summary(self):
        self.write("index.html", PITEST_INDEX.format(killed=2400, total=2405))
        self.assertEqual(rs.score("pitest", self.folder), "99.8")
        self.write("index.html", PITEST_INDEX.format(killed=2405, total=2405))
        self.assertEqual(rs.score("pitest", self.folder), "100")

    def test_pitest_without_a_summary(self):
        self.write("index.html", "<h1>Pit Test Coverage Report</h1>")
        self.assertIsNone(rs.score("pitest", self.folder))

    def test_coverage_reads_the_statements(self):
        self.write("index.html", COVERAGE_INDEX.format(covered=2114, total=2115))
        self.assertEqual(rs.score("coverage", self.folder), "99.9")
        self.write("index.html", COVERAGE_INDEX.format(covered=2115, total=2115))
        self.assertEqual(rs.score("coverage", self.folder), "100")

    def test_coverage_of_a_page_that_is_not_a_report(self):
        self.write("index.html", "<p>Coverage artifacts were not generated</p>")
        self.assertIsNone(rs.score("coverage", self.folder))

    def test_stryker_score(self):
        # 3 detected (2 killed, 1 timeout), 2 undetected; the others do not count
        self.write("mutation.html", stryker_page(
            ["Killed", "Survived", "Killed", "Timeout", "NoCoverage", "Ignored", "RuntimeError", "CompileError"]))
        self.assertEqual(rs.score("stryker", self.folder), "60")

    def test_stryker_all_killed(self):
        self.write("mutation.html", stryker_page(["Killed", "Killed", "Ignored"]))
        self.assertEqual(rs.score("stryker", self.folder), "100")

    def test_stryker_with_no_valid_mutant(self):
        self.write("mutation.html", stryker_page(["Ignored"]))
        self.assertIsNone(rs.score("stryker", self.folder))

    def test_stryker_page_without_a_report(self):
        self.write("mutation.html", "<html>an older page</html>")
        self.assertIsNone(rs.score("stryker", self.folder))

    def storybook_page(self, covered, missing):
        """A report as python/storybook_coverage.py writes it."""
        results = [sc.PairResult("main/components", "stories/components",
                                 covered=[f"C{i}.jsx" for i in range(covered)],
                                 missing=[f"M{i}.jsx" for i in range(missing)])]
        self.write("index.html", sc.render_html(results, Path("frontend/src"), label="main", min_coverage=50))

    def test_storybook_reads_the_overall_line_as_a_whole_number(self):
        self.storybook_page(7, 1)  # 87.5%
        self.assertEqual(rs.score("storybook", self.folder), "88")
        self.storybook_page(2, 1)  # 66.7%
        self.assertEqual(rs.score("storybook", self.folder), "67")
        self.storybook_page(0, 3)
        self.assertEqual(rs.score("storybook", self.folder), "0")

    def test_storybook_short_of_100_is_never_100(self):
        self.storybook_page(249, 1)  # 99.6%
        self.assertEqual(rs.score("storybook", self.folder), "99")
        self.storybook_page(250, 0)
        self.assertEqual(rs.score("storybook", self.folder), "100")

    def test_storybook_with_no_component(self):
        self.storybook_page(0, 0)  # the report says 100%, but there is nothing to count
        self.assertIsNone(rs.score("storybook", self.folder))

    def test_storybook_page_that_is_not_a_report(self):
        self.write("index.html", "<html>something else</html>")
        self.assertIsNone(rs.score("storybook", self.folder))

    def test_accessibility_is_the_share_of_stories_that_passed(self):
        self.write("summary.json", '{"total": 129, "passes": 99, "notChecked": 0, "rules": []}')  # 76.7%
        self.assertEqual(rs.score("accessibility", self.folder), "77")
        self.write("summary.json", '{"total": 472, "passes": 471}')  # 99.8%
        self.assertEqual(rs.score("accessibility", self.folder), "99")
        self.write("summary.json", '{"total": 3, "passes": 3}')
        self.assertEqual(rs.score("accessibility", self.folder), "100")

    def test_accessibility_without_stories_or_numbers(self):
        for text in ('{"total": 0, "passes": 0}', '{"total": 3}', "[]", "not json"):
            with self.subTest(text=text):
                self.write("summary.json", text)
                self.assertIsNone(rs.score("accessibility", self.folder))

    def test_broken_files_give_no_number(self):
        self.write("jacoco.csv", "not,a,jacoco,file\n1,2,3,4\n")
        self.assertIsNone(rs.score("jacoco", self.folder))
        self.write("mutation.html", "app.report = {broken")
        self.assertIsNone(rs.score("stryker", self.folder))

    def test_missing_files_and_kinds(self):
        for kind in rs.KINDS:
            self.assertIsNone(rs.score(kind, self.folder))
        self.assertIsNone(rs.score("other", self.folder))


class MainTest(unittest.TestCase):
    def run_main(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rs.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_prints_the_number(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "index.html").write_text(COVERAGE_INDEX.format(covered=1, total=4))
            self.assertEqual(self.run_main(["coverage", folder]), (0, "25\n", ""))

    def test_prints_nothing_and_exits_0_without_a_report(self):
        self.assertEqual(self.run_main(["pitest", "/nonexistent"]), (0, "", ""))

    def test_wrong_arguments_exit_0_with_a_usage_line(self):
        code, out, err = self.run_main(["nonsense"])
        self.assertEqual((code, out), (0, ""))
        self.assertIn("usage", err)


if __name__ == "__main__":
    unittest.main()
