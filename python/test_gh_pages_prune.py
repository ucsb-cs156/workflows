"""
Unit tests for gh_pages_prune.py.

The tests of the git part make small repositories in a temporary folder and
use one of them as the "remote"; nothing touches the network.  How the folders are
removed is tested in test_gh_pages_publish.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_gh_pages_prune.py
"""

import contextlib
import datetime as dt
import io
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gh_pages_prune as gpp  # noqa: E402

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)


def closed(days_ago, merged=True):
    when = (NOW - dt.timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    return {"state": "closed", "closed_at": when, "merged_at": when if merged else None}


class Lookup:
    """Stands in for the GitHub lookup of one pull request, and counts its calls."""

    def __init__(self, known):
        self.known = known
        self.calls = []

    def __call__(self, number):
        self.calls.append(number)
        answer = self.known.get(number)
        if isinstance(answer, Exception):
            raise answer
        return answer


def actions(folders):
    return {folder.name: folder.action for folder in folders}


class ClassifyTests(unittest.TestCase):
    def classify(self, names, open_prs=(), known=None, **kwargs):
        self.lookup = Lookup(known or {})
        return gpp.classify(names, open_prs, self.lookup, NOW, **kwargs)

    def test_the_folder_of_a_long_closed_pull_request_is_removed(self):
        folders = self.classify(["12"], known={12: closed(30)})
        self.assertEqual(actions(folders), {"12": gpp.REMOVE})
        self.assertIn("merged on 2026-11-01", folders[0].note)

    def test_closed_without_merging_counts_too(self):
        folders = self.classify(["12"], known={12: closed(30, merged=False)})
        self.assertEqual(folders[0].action, gpp.REMOVE)
        self.assertIn("closed on", folders[0].note)

    def test_the_folder_of_an_open_pull_request_is_kept_without_a_lookup(self):
        folders = self.classify(["12"], open_prs=[12], known={12: closed(30)})
        self.assertEqual(actions(folders), {"12": gpp.KEEP_OPEN})
        self.assertEqual(self.lookup.calls, [])

    def test_a_pull_request_that_the_lookup_says_is_open_is_kept(self):
        # the listing of open pull requests was empty or failed; the lookup still protects it
        folders = self.classify(["12"], open_prs=[], known={12: {"state": "open", "closed_at": None}})
        self.assertEqual(actions(folders), {"12": gpp.KEEP_OPEN})

    def test_an_empty_listing_of_open_pull_requests_removes_nothing_by_itself(self):
        known = {1: {"state": "open"}, 2: {"state": "open"}, 3: closed(30)}
        folders = self.classify(["1", "2", "3"], open_prs=[], known=known)
        self.assertEqual(actions(folders), {"1": gpp.KEEP_OPEN, "2": gpp.KEEP_OPEN, "3": gpp.REMOVE})

    def test_a_recently_closed_pull_request_keeps_its_folder_for_the_grace_period(self):
        folders = self.classify(["12", "13"], known={12: closed(6.9), 13: closed(7.1)})
        self.assertEqual(actions(folders), {"12": gpp.KEEP_GRACE, "13": gpp.REMOVE})
        self.assertIn("6.9 days ago", folders[0].note)

    def test_the_grace_period_can_be_changed_or_switched_off(self):
        self.assertEqual(self.classify(["12"], known={12: closed(2)}, grace_days=1)[0].action, gpp.REMOVE)
        self.assertEqual(self.classify(["12"], known={12: closed(0.01)}, grace_days=0)[0].action, gpp.REMOVE)
        self.assertEqual(self.classify(["12"], known={12: closed(20)}, grace_days=30)[0].action, gpp.KEEP_GRACE)

    def test_a_number_that_is_not_a_pull_request_is_left_alone(self):
        # GitHub answers 404 for an issue number and for a number that was never used
        folders = self.classify(["99999"], known={})
        self.assertEqual(actions(folders), {"99999": gpp.KEEP_NO_PR})

    def test_a_failed_lookup_leaves_the_folder_alone(self):
        folders = self.classify(["12"], known={12: gpp.LookupFailed("HTTP 502")})
        self.assertEqual(folders[0].action, gpp.KEEP_LOOKUP_FAILED)
        self.assertIn("502", folders[0].note)

    def test_a_closed_pull_request_without_a_closing_date_is_left_alone(self):
        folders = self.classify(["12"], known={12: {"state": "closed", "closed_at": None}})
        self.assertEqual(folders[0].action, gpp.KEEP_LOOKUP_FAILED)

    def test_the_two_known_leftovers_are_removed_without_a_lookup(self):
        folders = self.classify(["javadoc", "null"])
        self.assertEqual(actions(folders), {"javadoc": gpp.REMOVE, "null": gpp.REMOVE})
        self.assertEqual(self.lookup.calls, [])

    def test_any_other_name_is_left_alone(self):
        for name in ("notes", "12a", "a12", "-12", "12.5", "1 2", "main", "Javadoc"):
            folders = self.classify([name], known={12: closed(30)})
            self.assertEqual(folders[0].action, gpp.KEEP_UNKNOWN, name)
        self.assertEqual(self.lookup.calls, [])

    def test_at_most_the_limit_is_removed_and_the_oldest_numbers_go_first(self):
        known = {number: closed(30) for number in range(1, 11)}
        folders = self.classify([str(n) for n in range(10, 0, -1)], known=known, limit=3)
        self.assertEqual(gpp.to_remove(folders), ["1", "2", "3"])
        self.assertEqual([f.name for f in folders if f.action == gpp.OVER_LIMIT], [str(n) for n in range(4, 11)])
        # no lookup is spent on folders that cannot be removed in this run
        self.assertEqual(self.lookup.calls, [1, 2, 3])

    def test_folders_that_are_kept_do_not_count_towards_the_limit(self):
        known = {1: closed(1), 2: closed(30), 3: closed(30), 4: closed(30)}
        folders = self.classify(["1", "2", "3", "4", "5"], open_prs=[5], known=known, limit=2)
        self.assertEqual(
            actions(folders),
            {"1": gpp.KEEP_GRACE, "2": gpp.REMOVE, "3": gpp.REMOVE, "4": gpp.OVER_LIMIT, "5": gpp.KEEP_OPEN},
        )

    def test_the_leftovers_count_towards_the_limit_too(self):
        folders = self.classify(["1", "javadoc", "null"], known={1: closed(30)}, limit=2)
        self.assertEqual(actions(folders), {"1": gpp.REMOVE, "javadoc": gpp.REMOVE, "null": gpp.OVER_LIMIT})

    def test_numbers_are_ordered_as_numbers(self):
        known = {number: closed(30) for number in (2, 10, 100)}
        folders = self.classify(["100", "10", "2"], known=known)
        self.assertEqual([f.name for f in folders], ["2", "10", "100"])

    def test_nothing_under_prs_gives_nothing(self):
        self.assertEqual(self.classify([]), [])


def git(folder, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main", *args],
        cwd=folder, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


class BranchCase(unittest.TestCase):
    """A local repository that stands in for the one on GitHub."""

    FILES = {
        "index.md": "the index page",
        "javadoc/index.html": "javadoc for main",
        "prs/7/javadoc/index.html": "javadoc of PR 7",
        "prs/7/coverage/index.html": "coverage of PR 7",
        "prs/8/jacoco/index.html": "jacoco of PR 8",
        "prs/javadoc/index.html": "made by mistake",
        "prs/notes/readme.txt": "somebody's notes",
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "remote.git"
        self.work = self.root / "work"
        self.remote.mkdir()
        git(self.remote, "init", "--bare", "--quiet", ".")
        self.work.mkdir()
        git(self.work, "init", "--quiet", ".")
        git(self.work, "checkout", "--quiet", "-b", "gh-pages")
        for path, text in self.FILES.items():
            file = self.work / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", "the site")
        git(self.work, "remote", "add", "origin", str(self.remote))
        git(self.work, "push", "--quiet", "origin", "gh-pages")


class BranchTests(BranchCase):
    def branch(self, name="gh-pages", url=None):
        return gpp.Branch(url or str(self.remote), name, str(self.root / "scratch"))

    def test_it_lists_the_folders_under_prs(self):
        branch = self.branch()
        self.assertEqual(sorted(branch.folders(branch.tip())), ["7", "8", "javadoc", "notes"])

    def test_a_branch_without_prs_has_none(self):
        git(self.work, "rm", "--quiet", "-r", "prs")
        git(self.work, "commit", "--quiet", "-m", "no prs")
        git(self.work, "push", "--quiet", "origin", "gh-pages")
        branch = self.branch()
        self.assertEqual(branch.folders(branch.tip()), [])

    def test_a_missing_branch_has_no_tip(self):
        self.assertIsNone(self.branch("no-such-branch").tip())

    def test_any_other_problem_is_not_taken_for_a_missing_branch(self):
        with self.assertRaises(RuntimeError):
            self.branch(url=str(self.root / "no-such-repository")).tip()


class MainTests(BranchCase):
    def run_main(self, *args, remote=None):
        out = io.StringIO()
        long_ago = {"state": "closed", "closed_at": "2020-01-01T00:00:00Z", "merged_at": None}
        with contextlib.redirect_stdout(out), \
                unittest.mock.patch.object(gpp, "open_pull_requests", lambda repo: [8]), \
                unittest.mock.patch.object(gpp, "lookup_pull_request", lambda repo: Lookup({7: long_ago})), \
                unittest.mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.root / "summary.md")}):
            code = gpp.main(["--repo", "o/r", "--remote-url", remote or str(self.remote), *args])
        return code, out.getvalue()

    def test_it_passes_the_folders_on_and_changes_nothing(self):
        before = git(self.remote, "rev-parse", "gh-pages")
        output = self.root / "output"
        output.write_text("other=1\n")
        code, out = self.run_main("--output", str(output))
        self.assertEqual(code, 0)
        self.assertEqual(output.read_text(), "other=1\nremove=prs/7 prs/javadoc\n")
        self.assertIn("- 2 will be removed, by the job that publishes", out)
        self.assertIn("- 2 will be removed", (self.root / "summary.md").read_text())
        self.assertEqual(git(self.remote, "rev-parse", "gh-pages"), before)

    def test_without_an_output_file_it_is_a_dry_run(self):
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("Dry run", out)
        self.assertIn("- 2 would be removed\n", out)

    def test_a_site_that_does_not_exist_yet_is_not_an_error(self):
        output = self.root / "output"
        code, out = self.run_main("--branch", "no-such-branch", "--output", str(output))
        self.assertEqual(code, 0)
        self.assertIn("nothing to look at", out)
        self.assertEqual(output.read_text(), "remove=\n")

    def test_when_the_branch_cannot_be_read_nothing_is_passed_on(self):
        output = self.root / "output"
        code, out = self.run_main("--output", str(output), remote=str(self.root / "no-such-repository"))
        self.assertEqual(code, 1)
        self.assertIn("::error::", out)
        self.assertFalse(output.exists())


class SummaryTests(unittest.TestCase):
    def folders(self):
        return [
            gpp.Folder("7", gpp.REMOVE, "merged on 2026-11-01"),
            gpp.Folder("8", gpp.KEEP_OPEN),
            gpp.Folder("9", gpp.KEEP_GRACE, "closed 2.0 days ago; folders stay for 7 days"),
            gpp.Folder("10", gpp.OVER_LIMIT),
            gpp.Folder("javadoc", gpp.REMOVE, "a leftover of an old workflow"),
            gpp.Folder("notes", gpp.KEEP_UNKNOWN),
        ]

    def test_it_says_what_will_be_removed_and_why(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", self.folders(), False, 7, 50)
        self.assertIn("stays there for 7 days after the pull request is closed", text)
        self.assertIn("- 6 folders under `prs/`", text)
        self.assertIn("- 2 will be removed, by the job that publishes", text)
        self.assertIn("- 1 stay, because their pull requests are open", text)
        self.assertIn("less than 7 days ago", text)
        self.assertIn("- 1 not looked at yet: the limit of 50 per run was reached", text)
        self.assertIn("| `prs/7/` | will be removed | merged on 2026-11-01 |", text)
        self.assertIn("| `prs/notes/` | left alone: not a pull request number |", text)
        self.assertNotIn("Dry run", text)
        self.assertNotIn("`prs/8/`", text)  # open pull requests are counted, not listed

    def test_a_dry_run_says_would_be_removed(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", self.folders(), True, 7, 50)
        self.assertIn("Dry run: nothing is changed.", text)
        self.assertIn("- 2 would be removed\n", text)
        self.assertIn("| `prs/7/` | would be removed |", text)

    def test_no_prs_folder_is_said_in_words(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", [], False, 7, 50)
        self.assertIn("no `prs/` folder", text)


class LookupTests(unittest.TestCase):
    """How answers of the gh command are read."""

    def with_gh(self, returncode, stdout="", stderr=""):
        original = gpp._gh
        gpp._gh = lambda *args: subprocess.CompletedProcess(args, returncode, stdout, stderr)
        self.addCleanup(setattr, gpp, "_gh", original)

    def test_a_pull_request_is_returned_as_github_gives_it(self):
        self.with_gh(0, '{"state": "closed", "closed_at": "2026-11-01T00:00:00Z"}')
        self.assertEqual(gpp.lookup_pull_request("o/r")(12)["state"], "closed")

    def test_not_found_means_no_such_pull_request(self):
        self.with_gh(1, '{"message":"Not Found","status":"404"}', "gh: Not Found (HTTP 404)")
        self.assertIsNone(gpp.lookup_pull_request("o/r")(12))

    def test_any_other_failure_is_a_failed_lookup(self):
        self.with_gh(1, "", "gh: Server Error (HTTP 502)")
        with self.assertRaises(gpp.LookupFailed):
            gpp.lookup_pull_request("o/r")(12)

    def test_open_pull_requests_are_listed_as_numbers(self):
        self.with_gh(0, "194\n193\n12\n")
        self.assertEqual(gpp.open_pull_requests("o/r"), [194, 193, 12])

    def test_a_failed_listing_gives_an_empty_list(self):
        self.with_gh(1, "", "gh: Server Error (HTTP 502)")
        self.assertEqual(gpp.open_pull_requests("o/r"), [])


if __name__ == "__main__":
    unittest.main()
