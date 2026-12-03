"""
Unit tests for stryker_retest_static_survivors.py.

The mutants here are cut down from a real incremental report (proj-courses,
PR 379, December 2026): the fields the script reads are as Stryker writes them.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_stryker_retest_static_survivors.py
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stryker_retest_static_survivors as sr  # noqa: E402


def mutant(mid, status, line, static=False, covered_by=(), killed_by=None,
           replacement="1000 * 60 / 60"):
    m = {
        "id": mid,
        "mutatorName": "ArithmeticOperator",
        "replacement": replacement,
        "location": {"start": {"line": line, "column": 30},
                     "end": {"line": line, "column": 47}},
        "status": status,
        "static": static,
        "coveredBy": list(covered_by),
        "testsCompleted": 0,
    }
    if killed_by is not None:
        m["killedBy"] = list(killed_by)
    return m


def report():
    """systemInfo.jsx as in the rebuild of proj-courses PR 379, and one more file."""
    return {
        "schemaVersion": "1.0",
        "files": {
            "src/main/utils/systemInfo.jsx": {
                "language": "javascript",
                "source": "...",
                "mutants": [
                    # the three stale survivors: static, no covering tests
                    mutant("1", "Survived", 4, static=True, replacement="1000 * 60 * 60 / 24"),
                    mutant("2", "Survived", 4, static=True, replacement="1000 * 60 / 60"),
                    mutant("3", "Survived", 4, static=True, replacement="1000 / 60"),
                    # a static mutant that was killed: its result is fine
                    mutant("4", "Killed", 4, static=True, killed_by=["t1"]),
                    # an ignored one, with no coverage either
                    mutant("5", "Ignored", 14),
                ],
            },
            "src/main/components/OurTable.jsx": {
                "language": "javascript",
                "source": "...",
                "mutants": [
                    # a survivor that tests cover: Stryker notices new tests itself
                    mutant("6", "Survived", 120, covered_by=["t2", "t3"]),
                    mutant("7", "Killed", 121, covered_by=["t2"], killed_by=["t2"]),
                    # never reached by any test: not a survivor, kept
                    mutant("8", "NoCoverage", 130),
                ],
            },
        },
        "testFiles": {"src/tests/utils/systemInfo.test.jsx": {"tests": []}},
    }


def ids(rep):
    return {name: [m["id"] for m in f["mutants"]] for name, f in rep["files"].items()}


class TestIsStaticSurvivor(unittest.TestCase):
    def test_static_survivor(self):
        self.assertTrue(sr.is_static_survivor(mutant("1", "Survived", 4, static=True)))

    def test_survivor_without_covering_tests_counts_even_if_not_marked_static(self):
        m = mutant("1", "Survived", 4)
        del m["static"]
        del m["coveredBy"]
        self.assertTrue(sr.is_static_survivor(m))

    def test_covered_survivor_is_not(self):
        self.assertFalse(sr.is_static_survivor(mutant("1", "Survived", 4, covered_by=["t1"])))

    def test_other_statuses_are_not(self):
        for status in ("Killed", "Timeout", "NoCoverage", "Ignored", "RuntimeError", "CompileError"):
            with self.subTest(status=status):
                self.assertFalse(sr.is_static_survivor(mutant("1", status, 4, static=True)))


class TestRemoveStaticSurvivors(unittest.TestCase):
    def test_removes_only_the_static_survivors(self):
        rep = report()
        removed = sr.remove_static_survivors(rep)
        self.assertEqual(ids(rep), {
            "src/main/utils/systemInfo.jsx": ["4", "5"],
            "src/main/components/OurTable.jsx": ["6", "7", "8"],
        })
        self.assertEqual(removed, [
            "src/main/utils/systemInfo.jsx:4 ArithmeticOperator: 1000 * 60 * 60 / 24",
            "src/main/utils/systemInfo.jsx:4 ArithmeticOperator: 1000 * 60 / 60",
            "src/main/utils/systemInfo.jsx:4 ArithmeticOperator: 1000 / 60",
        ])

    def test_keeps_everything_else_in_the_report(self):
        rep = report()
        sr.remove_static_survivors(rep)
        self.assertEqual(rep["schemaVersion"], "1.0")
        self.assertIn("testFiles", rep)
        self.assertEqual(rep["files"]["src/main/utils/systemInfo.jsx"]["source"], "...")

    def test_nothing_to_remove(self):
        rep = report()
        rep["files"].pop("src/main/utils/systemInfo.jsx")
        self.assertEqual(sr.remove_static_survivors(rep), [])
        self.assertEqual(ids(rep), {"src/main/components/OurTable.jsx": ["6", "7", "8"]})

    def test_odd_shapes_are_left_alone(self):
        for rep in ({}, {"files": []}, {"files": {"a.js": None}}, {"files": {"a.js": {"mutants": "x"}}}):
            with self.subTest(rep=rep):
                self.assertEqual(sr.remove_static_survivors(rep), [])


class TestMain(unittest.TestCase):
    def run_main(self, path):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = sr.main(["stryker_retest_static_survivors.py", str(path)])
        return status, out.getvalue()

    def test_rewrites_the_file_and_says_what_it_removed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stryker-incremental-main.json"
            path.write_text(json.dumps(report()), encoding="utf-8")
            status, out = self.run_main(path)
            self.assertEqual(status, 0)
            self.assertIn("3 surviving mutant(s) with no covering tests removed", out)
            self.assertIn("src/main/utils/systemInfo.jsx:4 ArithmeticOperator: 1000 / 60", out)
            self.assertEqual(ids(json.loads(path.read_text(encoding="utf-8"))), {
                "src/main/utils/systemInfo.jsx": ["4", "5"],
                "src/main/components/OurTable.jsx": ["6", "7", "8"],
            })
            self.assertEqual([p.name for p in Path(d).iterdir()], [path.name])  # no temporary file left

    def test_file_is_not_touched_when_there_is_nothing_to_remove(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            rep = report()
            rep["files"].pop("src/main/utils/systemInfo.jsx")
            text = json.dumps(rep, indent=2)
            path.write_text(text, encoding="utf-8")
            status, out = self.run_main(path)
            self.assertEqual(status, 0)
            self.assertIn("no surviving mutant without covering tests", out)
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            status, out = self.run_main(Path(d) / "absent.json")
            self.assertEqual(status, 0)
            self.assertIn("No incremental report", out)

    def test_unreadable_file_is_left_as_it_is(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            path.write_text("{not json", encoding="utf-8")
            status, out = self.run_main(path)
            self.assertEqual(status, 0)
            self.assertIn("::warning::Could not read", out)
            self.assertEqual(path.read_text(encoding="utf-8"), "{not json")

    def test_json_that_is_not_a_report(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            path.write_text("[1, 2]", encoding="utf-8")
            status, out = self.run_main(path)
            self.assertEqual(status, 0)
            self.assertIn("is not a Stryker report", out)

    def test_wrong_number_of_arguments(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sr.main(["x"]), 0)
        self.assertIn("usage", out.getvalue())


if __name__ == "__main__":
    unittest.main()
