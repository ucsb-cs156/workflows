"""
Unit tests for stryker_changed_files.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_stryker_changed_files.py
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stryker_changed_files as scf  # noqa: E402


def touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")


class FilesToMutateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def select(self, changed, **kwargs):
        return scf.files_to_mutate(changed, root=self.root, **kwargs)

    # --- JavaScript: what the workflow has always done -------------------

    def test_changed_js_and_jsx_source_files_are_selected(self):
        touch(self.root / "frontend/src/main/components/Foo/Bar.jsx")
        touch(self.root / "frontend/src/main/utils/dateUtils.js")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/components/Foo/Bar.jsx",
                    "frontend/src/main/utils/dateUtils.js",
                ]
            ),
            ["src/main/components/Foo/Bar.jsx", "src/main/utils/dateUtils.js"],
        )

    def test_changed_test_selects_its_source_file(self):
        touch(self.root / "frontend/src/main/components/Foo/Bar.jsx")
        touch(self.root / "frontend/src/tests/components/Foo/Bar.test.jsx")
        self.assertEqual(
            self.select(["frontend/src/tests/components/Foo/Bar.test.jsx"]),
            ["src/main/components/Foo/Bar.jsx"],
        )

    def test_source_and_its_test_both_changed_give_one_entry(self):
        touch(self.root / "frontend/src/main/pages/HomePage.jsx")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/tests/pages/HomePage.test.jsx",
                    "frontend/src/main/pages/HomePage.jsx",
                ]
            ),
            ["src/main/pages/HomePage.jsx"],
        )

    # --- TypeScript: ucsb-cs156/workflows#56 -----------------------------

    def test_changed_ts_and_tsx_source_files_are_selected(self):
        touch(self.root / "frontend/src/main/components/Notices/NoticeEditorCard.tsx")
        touch(self.root / "frontend/src/main/utils/timeZone.ts")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/components/Notices/NoticeEditorCard.tsx",
                    "frontend/src/main/utils/timeZone.ts",
                ]
            ),
            [
                "src/main/components/Notices/NoticeEditorCard.tsx",
                "src/main/utils/timeZone.ts",
            ],
        )

    def test_jsx_test_selects_tsx_source(self):
        # The common case in the TypeScript repos: Foo.test.jsx tests Foo.tsx.
        touch(self.root / "frontend/src/main/components/Notices/NoticeEditorCard.tsx")
        self.assertEqual(
            self.select(
                ["frontend/src/tests/components/Notices/NoticeEditorCard.test.jsx"]
            ),
            ["src/main/components/Notices/NoticeEditorCard.tsx"],
        )

    def test_ts_test_selects_ts_source(self):
        touch(self.root / "frontend/src/main/utils/timeZone.ts")
        self.assertEqual(
            self.select(["frontend/src/tests/utils/timeZone.test.ts"]),
            ["src/main/utils/timeZone.ts"],
        )

    def test_tsx_test_selects_jsx_source(self):
        touch(self.root / "frontend/src/main/components/Old.jsx")
        self.assertEqual(
            self.select(["frontend/src/tests/components/Old.test.tsx"]),
            ["src/main/components/Old.jsx"],
        )

    def test_declaration_files_are_not_selected(self):
        touch(self.root / "frontend/src/main/types/api.d.ts")
        touch(self.root / "frontend/src/main/vite-env.d.ts")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/types/api.d.ts",
                    "frontend/src/main/vite-env.d.ts",
                ]
            ),
            [],
        )

    # --- things that are never mutated -----------------------------------

    def test_stories_are_not_selected(self):
        touch(self.root / "frontend/src/stories/components/Foo/Bar.stories.jsx")
        touch(self.root / "frontend/src/main/components/Foo/Bar.stories.tsx")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/stories/components/Foo/Bar.stories.jsx",
                    "frontend/src/main/components/Foo/Bar.stories.tsx",
                ]
            ),
            [],
        )

    def test_files_that_no_longer_exist_are_not_selected(self):
        # Deleted in the pull request: still in the diff, not on disk.
        self.assertEqual(
            self.select(["frontend/src/main/components/Deleted.tsx"]), []
        )

    def test_test_without_a_source_file_selects_nothing(self):
        touch(self.root / "frontend/src/tests/testutils/helpers.test.js")
        self.assertEqual(
            self.select(["frontend/src/tests/testutils/helpers.test.js"]), []
        )

    def test_non_source_files_and_other_directories_are_ignored(self):
        touch(self.root / "frontend/src/main/index.css")
        touch(self.root / "frontend/src/fixtures/fooFixtures.js")
        touch(self.root / "frontend/package.json")
        touch(self.root / "src/main/java/Foo.java")
        touch(self.root / "frontend/src/tests/components/Foo.jsx")  # not a .test. file
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/index.css",
                    "frontend/src/fixtures/fooFixtures.js",
                    "frontend/package.json",
                    "src/main/java/Foo.java",
                    "frontend/src/tests/components/Foo.jsx",
                ]
            ),
            [],
        )

    def test_no_stryker_files_are_not_selected(self):
        touch(self.root / "frontend/src/main/components/Chart_NoStryker.jsx")
        touch(self.root / "frontend/src/main/components/Map_NoStryker.tsx")
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/components/Chart_NoStryker.jsx",
                    "frontend/src/tests/components/Map_NoStryker.test.jsx",
                ]
            ),
            [],
        )

    def test_a_test_file_under_main_is_not_selected(self):
        touch(self.root / "frontend/src/main/components/Foo.test.tsx")
        self.assertEqual(
            self.select(["frontend/src/main/components/Foo.test.tsx"]), []
        )

    # --- shape of the result ---------------------------------------------

    def test_result_is_sorted_and_unique(self):
        for name in ("b.ts", "a.tsx", "c.jsx"):
            touch(self.root / "frontend/src/main" / name)
        self.assertEqual(
            self.select(
                [
                    "frontend/src/main/c.jsx",
                    "frontend/src/main/b.ts",
                    "frontend/src/main/a.tsx",
                    "frontend/src/main/b.ts",
                    "",
                    "   ",
                ]
            ),
            ["src/main/a.tsx", "src/main/b.ts", "src/main/c.jsx"],
        )

    def test_both_extensions_of_one_name_are_selected_for_its_test(self):
        touch(self.root / "frontend/src/main/utils/thing.ts")
        touch(self.root / "frontend/src/main/utils/thing.tsx")
        self.assertEqual(
            self.select(["frontend/src/tests/utils/thing.test.ts"]),
            ["src/main/utils/thing.ts", "src/main/utils/thing.tsx"],
        )

    def test_dotted_names_keep_their_stem(self):
        touch(self.root / "frontend/src/main/utils/api.client.ts")
        self.assertEqual(
            self.select(["frontend/src/tests/utils/api.client.test.ts"]),
            ["src/main/utils/api.client.ts"],
        )

    def test_other_frontend_directory(self):
        touch(self.root / "web/src/main/App.tsx")
        touch(self.root / "frontend/src/main/App.tsx")
        self.assertEqual(
            self.select(
                ["web/src/main/App.tsx", "frontend/src/main/App.tsx"],
                frontend_dir="web/",
            ),
            ["src/main/App.tsx"],
        )

    def test_log_explains_each_considered_path(self):
        touch(self.root / "frontend/src/main/A.tsx")
        log = io.StringIO()
        self.select(
            [
                "frontend/src/tests/A.test.jsx",
                "frontend/src/main/Gone.ts",
                "README.md",
            ],
            log=log,
        )
        text = log.getvalue()
        self.assertIn(
            "frontend/src/tests/A.test.jsx -> frontend/src/main/A.tsx", text
        )
        self.assertIn("frontend/src/main/Gone.ts -> nothing", text)
        self.assertNotIn("README.md", text)


class MainTests(unittest.TestCase):
    def run_main(self, stdin_text, argv):
        out, err = io.StringIO(), io.StringIO()
        old_stdin = sys.stdin
        sys.stdin = io.StringIO(stdin_text)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = scf.main(argv)
        finally:
            sys.stdin = old_stdin
        return code, out.getvalue(), err.getvalue()

    def test_prints_comma_separated_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            touch(root / "frontend/src/main/b.tsx")
            touch(root / "frontend/src/main/a.ts")
            code, out, err = self.run_main(
                "frontend/src/main/b.tsx\nfrontend/src/main/a.ts\nREADME.md\n",
                ["--root", tmp],
            )
        self.assertEqual(code, 0)
        self.assertEqual(out, "src/main/a.ts,src/main/b.tsx\n")
        self.assertIn("2 file(s) to mutate.", err)

    def test_prints_empty_line_when_nothing_to_mutate(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self.run_main("pom.xml\nREADME.md\n", ["--root", tmp])
        self.assertEqual(code, 0)
        self.assertEqual(out, "\n")
        self.assertIn("0 file(s) to mutate.", err)


if __name__ == "__main__":
    unittest.main()
