"""
Unit tests for gh_pages_prune.py.

The tests of the git part make small repositories in a temporary folder and
use one of them as the "remote"; nothing touches the network.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_gh_pages_prune.py
"""

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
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


class GitTests(unittest.TestCase):
    """The part that changes the branch, against a local repository as the remote."""

    FILES = {
        "index.md": "the index page",
        "javadoc/index.html": "javadoc for main",
        "prs/7/javadoc/index.html": "javadoc of PR 7",
        "prs/7/coverage/index.html": "coverage of PR 7",
        "prs/8/jacoco/index.html": "jacoco of PR 8",
        "prs/9/pitest/index.html": "pitest of PR 9",
        "prs/javadoc/index.html": "made by mistake",
        "prs/notes/readme.txt": "somebody's notes",
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.remote = root / "remote.git"
        self.work = root / "work"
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
        self.scratch = root / "scratch"
        self.scratch.mkdir()
        self.branch = gpp.Branch(str(self.remote), "gh-pages", str(self.scratch))

    def tearDown(self):
        self.tmp.cleanup()

    def remote_files(self):
        listing = git(self.remote, "ls-tree", "-r", "--name-only", "gh-pages")
        return set(listing.splitlines())

    def remote_commits(self):
        return int(git(self.remote, "rev-list", "--count", "gh-pages"))

    def another_publisher_pushes(self, path="coverage/index.html"):
        file = self.work / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("published by another workflow")
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", "another publisher")
        git(self.work, "push", "--quiet", "origin", "gh-pages")

    def decide(self, remove):
        def decide(names):
            self.seen = names
            return [gpp.Folder(n, gpp.REMOVE if n in remove else gpp.KEEP_OPEN) for n in names]
        return decide

    def test_it_lists_the_folders_under_prs(self):
        tip = self.branch.fetch()
        self.assertEqual(sorted(self.branch.folders(tip)), ["7", "8", "9", "javadoc", "notes"])

    def test_it_removes_the_chosen_folders_in_one_commit_and_nothing_else(self):
        before = self.remote_files()
        folders, commit, rejected = gpp.prune(self.branch, self.decide({"7", "javadoc"}), dry_run=False)
        self.assertEqual(rejected, 0)
        self.assertEqual(self.remote_commits(), 2)
        self.assertEqual(git(self.remote, "rev-parse", "gh-pages"), commit)
        gone = {p for p in before if p.startswith("prs/7/") or p.startswith("prs/javadoc/")}
        self.assertEqual(len(gone), 3)
        self.assertEqual(self.remote_files(), before - gone)
        # what is left is byte for byte what was there
        self.assertEqual(git(self.remote, "show", "gh-pages:prs/8/jacoco/index.html"), "jacoco of PR 8")
        self.assertEqual(git(self.remote, "show", "gh-pages:index.md"), "the index page")
        message = git(self.remote, "log", "-1", "--format=%B", "gh-pages")
        self.assertIn("2 closed pull request(s): 7, javadoc", message)

    def test_a_dry_run_changes_nothing(self):
        tip = git(self.remote, "rev-parse", "gh-pages")
        folders, commit, _ = gpp.prune(self.branch, self.decide({"7", "8"}), dry_run=True)
        self.assertIsNone(commit)
        self.assertEqual(gpp.to_remove(folders), ["7", "8"])
        self.assertEqual(git(self.remote, "rev-parse", "gh-pages"), tip)

    def test_nothing_to_remove_makes_no_commit(self):
        folders, commit, _ = gpp.prune(self.branch, self.decide(set()), dry_run=False)
        self.assertIsNone(commit)
        self.assertEqual(self.remote_commits(), 1)

    def test_removing_every_folder_removes_prs_itself(self):
        everything = {"7", "8", "9", "javadoc", "notes"}
        gpp.prune(self.branch, self.decide(everything), dry_run=False)
        self.assertEqual(self.remote_files(), {"index.md", "javadoc/index.html"})

    def test_a_branch_without_prs_is_fine(self):
        git(self.work, "rm", "--quiet", "-r", "prs")
        git(self.work, "commit", "--quiet", "-m", "no prs")
        git(self.work, "push", "--quiet", "origin", "gh-pages")
        folders, commit, _ = gpp.prune(self.branch, self.decide({"7"}), dry_run=False)
        self.assertEqual((folders, commit), ([], None))

    def test_a_rejected_push_is_tried_again_from_the_new_tip_and_loses_nothing(self):
        slept = []

        class Racing(gpp.Branch):
            """Lets another publisher push between our fetch and our first push."""
            raced = False

            def push(racing, commit):
                if not racing.raced:
                    racing.raced = True
                    self.another_publisher_pushes()
                return super().push(commit)

        branch = Racing(str(self.remote), "gh-pages", str(self.scratch / "racing"))
        folders, commit, rejected = gpp.prune(branch, self.decide({"8"}), dry_run=False, sleep=slept.append)
        self.assertEqual(rejected, 1)
        self.assertEqual(slept, [5])
        files = self.remote_files()
        self.assertIn("coverage/index.html", files)  # the other publisher's work is still there
        self.assertNotIn("prs/8/jacoco/index.html", files)
        self.assertIn("prs/7/javadoc/index.html", files)
        self.assertEqual(self.remote_commits(), 3)  # the site, the other publisher, our one commit

    def test_it_gives_up_after_the_allowed_attempts_without_forcing(self):
        class AlwaysRacing(gpp.Branch):
            count = 0

            def push(racing, commit):
                racing.count += 1
                self.another_publisher_pushes(f"coverage/file{racing.count}.html")
                return super().push(commit)

        branch = AlwaysRacing(str(self.remote), "gh-pages", str(self.scratch / "always"))
        with self.assertRaises(RuntimeError) as caught:
            gpp.prune(branch, self.decide({"8"}), dry_run=False, attempts=3, sleep=lambda seconds: None)
        self.assertIn("rejected 3 times", str(caught.exception))
        self.assertIn("prs/8/jacoco/index.html", self.remote_files())  # nothing was removed
        self.assertEqual(self.remote_commits(), 4)  # only the other publisher's commits were added

    def test_a_folder_that_someone_else_removed_meanwhile_is_not_an_error(self):
        class Racing(gpp.Branch):
            raced = False

            def push(racing, commit):
                if not racing.raced:
                    racing.raced = True
                    git(self.work, "rm", "--quiet", "-r", "prs/8")
                    git(self.work, "commit", "--quiet", "-m", "someone else removed it")
                    git(self.work, "push", "--quiet", "origin", "gh-pages")
                return super().push(commit)

        branch = Racing(str(self.remote), "gh-pages", str(self.scratch / "meanwhile"))
        folders, commit, rejected = gpp.prune(branch, self.decide({"8"}), dry_run=False, sleep=lambda s: None)
        self.assertIsNone(commit)
        self.assertEqual(rejected, 1)
        self.assertEqual(self.remote_commits(), 2)

    def test_a_missing_branch_is_reported(self):
        branch = gpp.Branch(str(self.remote), "no-such-branch", str(self.scratch / "missing"))
        with self.assertRaises(RuntimeError):
            gpp.prune(branch, self.decide(set()), dry_run=False)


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

    def test_a_real_run_says_what_was_removed_and_in_which_commit(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", self.folders(), False, "0123456789abcdef", 7, 50)
        self.assertIn("- 6 folders under `prs/`", text)
        self.assertIn("- 2 removed, in commit `012345678`", text)
        self.assertIn("- 1 kept, because their pull requests are open", text)
        self.assertIn("less than 7 days ago", text)
        self.assertIn("- 1 not looked at yet: the limit of 50 per run was reached", text)
        self.assertIn("| `prs/7/` | removed | merged on 2026-11-01 |", text)
        self.assertIn("| `prs/notes/` | left alone: not a pull request number |", text)
        self.assertNotIn("Dry run", text)
        self.assertNotIn("`prs/8/`", text)  # open pull requests are counted, not listed

    def test_a_dry_run_says_would_be_removed(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", self.folders(), True, None, 7, 50)
        self.assertIn("Dry run: nothing was changed.", text)
        self.assertIn("- 2 would be removed", text)
        self.assertIn("| `prs/7/` | would be removed |", text)

    def test_no_prs_folder_is_said_in_words(self):
        text = gpp.summary("ucsb-cs156/proj-dining", "gh-pages", [], False, None, 7, 50)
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
