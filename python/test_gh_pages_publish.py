"""
Unit tests for gh_pages_publish.py.

They make small repositories in a temporary folder and use one of them as the
"remote"; nothing touches the network.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_gh_pages_publish.py
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gh_pages_publish as gpp  # noqa: E402


def git(cwd, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


def write(root, files):
    for path, text in files.items():
        file = Path(root) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)


class TargetTests(unittest.TestCase):
    def test_a_folder_of_the_site(self):
        self.assertEqual(gpp.parse_target("prs/12/jacoco"), [b"prs", b"12", b"jacoco"])
        self.assertEqual(gpp.parse_target("jacoco"), [b"jacoco"])

    def test_the_whole_site_is_asked_for_with_a_dot(self):
        self.assertEqual(gpp.parse_target("."), [])

    def test_an_empty_target_is_refused_and_does_not_mean_the_whole_site(self):
        with self.assertRaises(gpp.PublishError):
            gpp.parse_target("")

    def test_paths_that_lead_elsewhere_are_refused(self):
        for text in ("/jacoco", "prs//jacoco", "jacoco/", "../x", "prs/../x", "prs/./x", ".git/hooks", "a/.GIT", "a\\b", "a\nb"):
            with self.subTest(text), self.assertRaises(gpp.PublishError):
                gpp.parse_target(text)


class RemoveListTests(unittest.TestCase):
    def test_folders_of_pull_requests_and_the_known_leftovers(self):
        self.assertEqual(gpp.parse_remove("prs/12 prs/7\nprs/javadoc prs/null "), ["prs/12", "prs/7", "prs/javadoc", "prs/null"])
        self.assertEqual(gpp.parse_remove(""), [])

    def test_nothing_else_can_be_removed_with_it(self):
        for text in (".", "prs", "prs/", "jacoco", "prs/notes", "prs/12/jacoco", "prs/../jacoco", "/prs/12", "prs/12a", "prs/12 index.md"):
            with self.subTest(text), self.assertRaises(gpp.PublishError):
                gpp.parse_remove(text)


class SiteCase(unittest.TestCase):
    FILES = {
        "index.md": "the index page",
        "CNAME": "example.org",
        "jacoco/index.html": "jacoco for main",
        "prs/7/jacoco/index.html": "old jacoco of PR 7",
        "prs/7/jacoco/gone/old.html": "a page that the new report does not have",
        "prs/7/javadoc/index.html": "javadoc of PR 7",
        "prs/8/jacoco/index.html": "jacoco of PR 8",
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.remote = self.root / "remote.git"
        self.remote.mkdir()
        git(self.remote, "init", "--bare", "--quiet", ".")
        # as GitHub does: let a client fetch commits and trees without the files
        git(self.remote, "config", "uploadpack.allowFilter", "true")
        self.work = self.root / "work"
        self.work.mkdir()
        git(self.work, "init", "--quiet", ".")
        git(self.work, "checkout", "--quiet", "-b", "gh-pages")
        write(self.work, self.FILES)
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", "the site")
        git(self.work, "remote", "add", "origin", self.url)
        git(self.work, "push", "--quiet", "origin", "gh-pages")
        self.report = self.root / "report"
        self.report.mkdir()
        self.sites = 0

    @property
    def url(self):
        return self.remote.as_uri()

    def site(self, kind=gpp.Site, branch="gh-pages"):
        self.sites += 1
        return kind(self.url, branch, str(self.root / f"scratch{self.sites}"))

    def publish(self, target, files=None, site=None, **kwargs):
        if files is not None:
            write(self.report, files)
        kwargs.setdefault("sleep", lambda seconds: None)
        with contextlib.redirect_stdout(io.StringIO()):
            return gpp.publish(site or self.site(), str(self.report), target, "a message", **kwargs)

    def remote_files(self, branch="gh-pages"):
        names = git(self.remote, "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", branch).splitlines()
        return {name: git(self.remote, "show", f"{branch}:{name}") for name in names}

    def commits(self, branch="gh-pages"):
        return int(git(self.remote, "rev-list", "--count", branch))

    def another_publisher_pushes(self, path="coverage/index.html"):
        write(self.work, {path: "published by another workflow"})
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", "another publisher")
        git(self.work, "push", "--quiet", "origin", "gh-pages")


class PublishTests(SiteCase):
    def without(self, prefix):
        return {name: text for name, text in self.FILES.items() if not name.startswith(prefix)}

    def test_the_target_folder_is_replaced_and_nothing_else_changes(self):
        result = self.publish("prs/7/jacoco", {"index.html": "new", "css/report.css": "style"})
        self.assertEqual((result.files, result.rejected), (2, 0))
        self.assertEqual(self.remote_files(), {
            **self.without("prs/7/jacoco/"), "prs/7/jacoco/index.html": "new", "prs/7/jacoco/css/report.css": "style"})
        self.assertEqual(self.commits(), 2)
        self.assertEqual(git(self.remote, "rev-parse", "gh-pages"), result.commit)

    def test_keep_leaves_files_that_are_only_on_the_branch(self):
        self.publish("prs/7/jacoco", {"index.html": "new", "gone/more.html": "more"}, clean=False)
        self.assertEqual(self.remote_files(), {
            **self.FILES, "prs/7/jacoco/index.html": "new", "prs/7/jacoco/gone/more.html": "more"})

    def test_a_folder_that_does_not_exist_yet(self):
        self.publish("prs/99/jacoco", {"index.html": "new"})
        self.assertEqual(self.remote_files(), {**self.FILES, "prs/99/jacoco/index.html": "new"})

    def test_the_whole_site_with_keep(self):
        self.publish(".", {"index.md": "a new index page", "_layouts/x.html": "layout"}, clean=False)
        self.assertEqual(self.remote_files(), {**self.FILES, "index.md": "a new index page", "_layouts/x.html": "layout"})

    def test_a_clean_publish_of_the_whole_site_keeps_only_its_settings(self):
        self.publish(".", {"index.md": "a new site"})
        self.assertEqual(self.remote_files(), {"index.md": "a new site", "CNAME": "example.org"})

    def test_the_same_content_again_makes_no_commit(self):
        self.publish("prs/7/jacoco", {"index.html": "new"})
        again = self.publish("prs/7/jacoco")
        self.assertIsNone(again.commit)
        self.assertEqual(self.commits(), 2)

    def test_an_empty_or_missing_folder_publishes_nothing_and_removes_nothing(self):
        (self.report / "empty").mkdir()
        self.assertIsNone(self.publish("prs/7/jacoco"))
        (self.report / "empty").rmdir()
        self.report.rmdir()
        self.assertIsNone(self.publish("prs/7/jacoco"))
        self.assertEqual(self.remote_files(), self.FILES)
        self.assertEqual(self.commits(), 1)

    def test_without_a_report_the_old_one_can_be_removed(self):
        result = self.publish("prs/7/jacoco", remove_if_empty=True)
        self.assertEqual(result.files, 0)
        self.assertEqual(git(self.remote, "rev-parse", "gh-pages"), result.commit)
        self.assertEqual(self.remote_files(), self.without("prs/7/jacoco/"))

    def test_removing_the_only_report_leaves_no_empty_folders(self):
        self.publish("prs/8/jacoco", remove_if_empty=True)
        self.assertEqual(self.remote_files(), self.without("prs/8/"))
        self.assertEqual(git(self.remote, "ls-tree", "--name-only", "gh-pages:prs"), "7")

    def test_removing_a_report_that_is_not_there_makes_no_commit(self):
        for target in ("prs/99/jacoco", "prs/7/stryker", "stryker", "index.md/jacoco"):
            with self.subTest(target):
                self.assertIsNone(self.publish(target, remove_if_empty=True))
        self.assertIsNone(self.publish("jacoco", site=self.site(branch="no-such-branch"), remove_if_empty=True))
        self.assertEqual(self.remote_files(), self.FILES)
        self.assertEqual(self.commits(), 1)

    def test_removing_the_last_folder_of_the_branch(self):
        self.publish("jacoco", {"index.html": "first"}, site=self.site(branch="new-pages"))
        (self.report / "index.html").unlink()
        self.publish("jacoco", site=self.site(branch="new-pages"), remove_if_empty=True)
        self.assertEqual(self.remote_files("new-pages"), {})

    def test_with_a_report_remove_if_empty_changes_nothing(self):
        self.publish("prs/8/jacoco", {"index.html": "new"}, remove_if_empty=True)
        self.assertEqual(self.remote_files(), {**self.FILES, "prs/8/jacoco/index.html": "new"})

    def test_the_whole_site_is_never_removed(self):
        with self.assertRaises(gpp.PublishError):
            self.publish(".", remove_if_empty=True)
        with self.assertRaises(gpp.PublishError):
            self.publish("prs/7/jacoco", remove_if_empty=True, clean=False)
        self.assertEqual(self.remote_files(), self.FILES)

    def test_a_branch_that_does_not_exist_is_made(self):
        self.publish("jacoco", {"index.html": "first"}, site=self.site(branch="new-pages"))
        self.assertEqual(self.remote_files("new-pages"), {"jacoco/index.html": "first"})
        self.assertEqual(self.commits("new-pages"), 1)

    def test_a_file_in_the_way_of_the_target_is_replaced(self):
        self.publish("index.md/jacoco", {"index.html": "new"})
        self.assertIn("index.md/jacoco/index.html", self.remote_files())

    def test_names_with_spaces_quotes_and_other_alphabets(self):
        names = {"a b.html": "1", "it's \"q\".html": "2", "größe/日本.html": "3", "-x.html": "4", "tab\there.html": "5"}
        self.publish("odd", names)
        listing = subprocess.run(["git", "ls-tree", "-r", "-z", "--name-only", "gh-pages:odd"], cwd=self.remote,
                                 capture_output=True, check=True).stdout.decode()
        self.assertEqual(set(listing.split("\0")) - {""}, set(names))

    def test_binary_files_and_line_ends_are_not_changed(self):
        data = bytes(range(256)) + b"\r\n\r\n"
        (self.report / "image.png").write_bytes(data)
        (self.report / ".gitattributes").write_text("* text=auto\n")
        self.publish("odd")
        shown = subprocess.run(["git", "show", "gh-pages:odd/image.png"], cwd=self.remote, capture_output=True, check=True)
        self.assertEqual(shown.stdout, data)

    def test_the_files_of_the_branch_are_not_downloaded(self):
        site = self.site()
        self.publish("prs/7/jacoco", {"index.html": "new"}, site=site)
        listed = git(site.folder, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype)").splitlines()
        self.assertEqual(listed.count("blob"), 1)  # only the one that was published


class RemoveTests(SiteCase):
    """Workflow 01 publishes the index page, and takes the reports of closed pull
    requests off the site in the same commit."""

    PAGE = {"index.md": "a new index page"}

    def kept(self, *gone):
        return {**{name: text for name, text in self.FILES.items() if not name.startswith(gone)}, **self.PAGE}

    def test_the_folders_go_in_the_same_commit_and_nothing_else_does(self):
        result = self.publish(".", self.PAGE, clean=False, remove=["prs/7"])
        self.assertEqual(result.removed, ("prs/7",))
        self.assertEqual(self.remote_files(), self.kept("prs/7/"))
        self.assertEqual(self.commits(), 2)

    def test_without_the_last_folder_prs_itself_is_gone(self):
        self.publish(".", self.PAGE, clean=False, remove=["prs/7", "prs/8"])
        self.assertEqual(self.remote_files(), self.kept("prs/"))
        self.assertNotIn("prs", git(self.remote, "ls-tree", "--name-only", "gh-pages").splitlines())

    def test_a_folder_that_is_not_there_is_not_an_error(self):
        result = self.publish(".", self.PAGE, clean=False, remove=["prs/7", "prs/99", "prs/null"])
        self.assertEqual(result.removed, ("prs/7",))
        self.assertEqual(self.remote_files(), self.kept("prs/7/"))

    def test_a_branch_that_does_not_exist_yet(self):
        result = self.publish(".", self.PAGE, site=self.site(branch="new-pages"), clean=False, remove=["prs/7"])
        self.assertEqual(result.removed, ())
        self.assertEqual(self.remote_files("new-pages"), self.PAGE)

    def test_the_folders_go_even_if_the_page_is_the_same(self):
        result = self.publish(".", {"index.md": self.FILES["index.md"]}, clean=False, remove=["prs/8"])
        self.assertIsNotNone(result.commit)
        self.assertEqual(self.remote_files(), {name: text for name, text in self.FILES.items() if not name.startswith("prs/8/")})

    def test_without_anything_to_publish_they_stay_for_the_next_run(self):
        self.assertIsNone(self.publish(".", clean=False, remove=["prs/7"]))
        self.assertEqual(self.remote_files(), self.FILES)

    def test_a_report_published_to_such_a_folder_stays(self):
        self.publish("prs/7/stryker", {"index.html": "new"}, remove=["prs/7"])
        self.assertEqual(self.remote_files(), {
            **{name: text for name, text in self.FILES.items() if not name.startswith("prs/7/")}, "prs/7/stryker/index.html": "new"})

    def test_a_rejected_push_starts_over_and_loses_nothing(self):
        case = self

        class Racing(gpp.Site):
            raced = False

            def push(self, commit):
                if not self.raced:
                    self.raced = True
                    case.another_publisher_pushes()
                return super().push(commit)

        result = self.publish(".", self.PAGE, site=self.site(Racing), clean=False, remove=["prs/8"])
        self.assertEqual(result.rejected, 1)
        self.assertEqual(self.remote_files(), {**self.kept("prs/8/"), "coverage/index.html": "published by another workflow"})
        self.assertEqual(self.commits(), 3)

    def test_a_folder_that_someone_else_removed_meanwhile_is_not_an_error(self):
        case = self

        class Racing(gpp.Site):
            raced = False

            def push(self, commit):
                if not self.raced:
                    self.raced = True
                    git(case.work, "rm", "--quiet", "-r", "prs/8")
                    git(case.work, "commit", "--quiet", "-m", "someone else removed it")
                    git(case.work, "push", "--quiet", "origin", "gh-pages")
                return super().push(commit)

        result = self.publish(".", self.PAGE, site=self.site(Racing), clean=False, remove=["prs/8"])
        self.assertEqual((result.rejected, result.removed), (1, ()))
        self.assertEqual(self.remote_files(), self.kept("prs/8/"))


class UntrustedReportTests(SiteCase):
    """The report comes from a job that ran the code of a pull request."""

    def refused(self):
        with self.assertRaises(gpp.PublishError):
            self.publish("prs/7/jacoco")
        self.assertEqual(self.remote_files(), self.FILES)

    def test_a_link_to_a_file_is_refused(self):
        (self.root / "secret").write_text("a token")
        (self.report / "index.html").symlink_to(self.root / "secret")
        self.refused()

    def test_a_link_to_a_folder_is_refused(self):
        (self.report / "deep").mkdir()
        (self.report / "deep" / "link").symlink_to(self.root)
        self.refused()

    def test_a_special_file_is_refused(self):
        os.mkfifo(self.report / "pipe")
        self.refused()

    def test_a_git_folder_is_refused(self):
        write(self.report, {"sub/.git/config": "[core]"})
        self.refused()


class ContentionTests(SiteCase):
    def test_a_rejected_push_starts_over_from_the_new_tip_and_loses_nothing(self):
        case, slept = self, []

        class Racing(gpp.Site):
            raced = False

            def push(self, commit):
                if not self.raced:
                    self.raced = True
                    case.another_publisher_pushes()
                return super().push(commit)

        result = self.publish("prs/8/jacoco", {"index.html": "new"}, site=self.site(Racing), sleep=slept.append, wait=lambda: 3)
        self.assertEqual((result.rejected, slept), (1, [3]))
        self.assertEqual(self.remote_files(), {
            **self.FILES, "coverage/index.html": "published by another workflow", "prs/8/jacoco/index.html": "new"})
        self.assertEqual(self.commits(), 3)

    def test_a_branch_that_was_reset_by_a_forced_push_is_fine(self):
        case = self

        class Racing(gpp.Site):
            raced = False

            def push(self, commit):
                if not self.raced:
                    self.raced = True
                    git(case.work, "commit", "--quiet", "--amend", "-m", "history was rewritten")
                    git(case.work, "push", "--quiet", "--force", "origin", "gh-pages")
                return super().push(commit)

        self.publish("prs/8/jacoco", {"index.html": "new"}, site=self.site(Racing))
        self.assertEqual(self.remote_files(), {**self.FILES, "prs/8/jacoco/index.html": "new"})
        self.assertEqual(self.commits(), 2)

    def test_it_gives_up_without_forcing(self):
        case = self

        class AlwaysRacing(gpp.Site):
            count = 0

            def push(self, commit):
                self.count += 1
                case.another_publisher_pushes(f"coverage/{self.count}.html")
                return super().push(commit)

        with self.assertRaisesRegex(gpp.PublishError, "None of the 3 attempts"):
            self.publish("prs/8/jacoco", {"index.html": "new"}, site=self.site(AlwaysRacing), attempts=3)
        self.assertEqual(self.remote_files()["prs/8/jacoco/index.html"], "jacoco of PR 8")
        self.assertEqual(self.commits(), 4)

    def test_a_refused_token_is_not_tried_again(self):
        reason = ("remote: Permission to ucsb-cs156/proj-frontiers.git denied to github-actions[bot].\n"
                  "fatal: unable to access 'https://github.com/x.git/': The requested URL returned error: 403")

        class Refused(gpp.Site):
            count = 0

            def push(self, commit):
                self.count += 1
                return False, reason

        site = self.site(Refused)
        with self.assertRaisesRegex(gpp.PublishError, "403"):
            self.publish("prs/8/jacoco", {"index.html": "new"}, site=site)
        self.assertEqual(site.count, 1)

    def test_a_failed_fetch_is_tried_again_and_does_not_look_like_a_missing_branch(self):
        class Flaky(gpp.Site):
            count = 0

            def fetch(self):
                self.count += 1
                if self.count == 1:
                    raise RuntimeError("git fetch --quiet failed: fatal: unable to access: Could not resolve host")
                return super().fetch()

        result = self.publish("prs/8/jacoco", {"index.html": "new"}, site=self.site(Flaky))
        self.assertEqual(result.rejected, 1)
        self.assertEqual(self.remote_files(), {**self.FILES, "prs/8/jacoco/index.html": "new"})

    def test_eight_publishers_at_once_lose_nothing(self):
        errors = []

        def one(number, site):
            folder = self.root / f"report{number}"
            write(folder, {"index.html": f"from publisher {number}"})
            try:
                gpp.publish(site, str(folder), f"prs/{number}/jacoco", "a message", attempts=60,
                            wait=lambda: gpp.random.uniform(0.01, 0.2))
            except Exception as error:  # noqa: BLE001  # reported below, by the test's own thread
                errors.append(error)

        threads = [threading.Thread(target=one, args=(n, self.site())) for n in range(101, 109)]
        with contextlib.redirect_stdout(io.StringIO()):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        expected = {f"prs/{n}/jacoco/index.html": f"from publisher {n}" for n in range(101, 109)}
        self.assertEqual(self.remote_files(), {**self.FILES, **expected})
        self.assertEqual(self.commits(), 9)


class SafetyTests(SiteCase):
    def test_a_change_outside_of_the_target_is_caught_before_the_push(self):
        class Broken(gpp.Site):
            def _list(self, tree):
                return {name: head for name, head in super()._list(tree).items() if name != b"CNAME"}

        with self.assertRaisesRegex(gpp.PublishError, "CNAME"):
            self.publish("prs/8/jacoco", {"index.html": "new"}, site=self.site(Broken))
        self.assertEqual(self.remote_files(), self.FILES)

    def test_a_file_that_would_be_lost_from_the_site_is_caught_too(self):
        class Broken(gpp.Site):
            def _list(self, tree):
                return {name: head for name, head in super()._list(tree).items() if name != b"8"}

        with self.assertRaisesRegex(gpp.PublishError, "prs/8"):
            self.publish(".", {"index.md": "new"}, site=self.site(Broken), clean=False, remove=["prs/7"])
        self.assertEqual(self.remote_files(), self.FILES)

    def test_a_folder_may_take_the_place_of_a_file_of_the_site(self):
        self.publish(".", {"index.md/page.html": "new"}, clean=False)
        self.assertIn("index.md/page.html", self.remote_files())


class SummaryTests(unittest.TestCase):
    def summary(self, result=gpp.Result("abc123", 57), target="prs/943/jacoco", branch="gh-pages", **kwargs):
        return gpp.summary("ucsb-cs156/proj-frontiers", branch, target, result, name="Java test coverage", **kwargs)

    def test_it_links_to_the_report_and_explains_it(self):
        text = self.summary(about="It shows which lines the tests run.", build_result="success")
        self.assertIn("<https://ucsb-cs156.github.io/proj-frontiers/prs/943/jacoco/>", text)
        self.assertIn("It shows which lines the tests run.", text)
        self.assertIn("[index page](https://ucsb-cs156.github.io/proj-frontiers/)", text)
        self.assertIn("principle of least privilege", text)
        self.assertNotIn("❌", text)
        self.assertNotIn("{index}", text)

    def test_a_failed_check_is_told_apart_from_the_publishing(self):
        text = self.summary(build_result="failure")
        self.assertIn("The job before this one failed", text)
        self.assertIn("published anyway", text)

    def test_no_report_after_a_failed_check_does_not_claim_one(self):
        text = self.summary(result=None, build_result="failure")
        self.assertIn("Nothing to publish", text)
        self.assertIn("The job before this one failed", text)
        self.assertNotIn("published anyway", text)

    def test_nothing_to_publish_after_a_failed_check_is_not_called_normal(self):
        self.assertNotIn("That is normal", self.summary(result=None, build_result="failure"))
        self.assertIn("That is normal", self.summary(result=None, build_result="success"))

    def test_a_removed_report_is_mentioned(self):
        text = self.summary(result=gpp.Result("abc123", 0)).split("<details>")[0]
        self.assertIn("taken off the website", text)
        self.assertNotIn("Read the report", text)

    def test_the_website_is_not_called_a_report(self):
        text = self.summary(target=".").split("<details>")[0]
        self.assertIn("**Open the website: <https://ucsb-cs156.github.io/proj-frontiers/>**", text)
        self.assertNotIn("report", text)
        self.assertNotIn("closed pull requests", text)

    def test_removed_folders_are_named(self):
        text = self.summary(result=gpp.Result("abc123", 9, 0, ("prs/12", "prs/13")), target=".")
        self.assertIn("took the reports of closed pull requests off the website: `prs/12`, `prs/13`.", text)

    def test_a_report_with_another_first_page(self):
        text = self.summary(target="prs/943/stryker", page="mutation.html")
        self.assertIn("<https://ucsb-cs156.github.io/proj-frontiers/prs/943/stryker/mutation.html>", text)

    def test_no_link_to_a_page_that_is_not_there(self):
        # only report-result.json was published: the run failed before it wrote the report
        text = self.summary(result=gpp.Result("abc123", 1), build_result="failure", has_page=False).split("<details>")[0]
        self.assertIn("No report: Java test coverage", text)
        self.assertNotIn("Read the report", text)
        self.assertNotIn("published anyway", text)
        self.assertIn("The job before this one failed", text)

    def test_a_problem_with_publishing_is_not_blamed_on_the_code(self):
        text = self.summary(result=None, error="None of the 10 attempts worked.")
        self.assertIn("not with your code", text)
        self.assertIn("None of the 10 attempts worked.", text)

    def test_another_branch_than_gh_pages_is_not_on_the_website(self):
        text = self.summary(branch="scratch").split("<details>")[0]
        self.assertIn("https://github.com/ucsb-cs156/proj-frontiers/tree/scratch", text)
        self.assertNotIn("github.io", text)


class MainTests(SiteCase):
    def run_main(self, *args):
        out = io.StringIO()
        self.summary_file = self.root / "summary.md"
        environ = {"GITHUB_STEP_SUMMARY": str(self.summary_file)}
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, environ):
            os.environ.pop("GITHUB_RUN_ID", None)
            code = gpp.main(["--repo", "o/r", "--remote-url", self.url, "--folder", str(self.report), *args])
        return code, out.getvalue()

    def test_it_says_what_it_published(self):
        write(self.report, {"index.html": "new"})
        code, out = self.run_main("--target", "prs/7/jacoco")
        self.assertEqual(code, 0)
        self.assertIn("Published 1 files to prs/7/jacoco on gh-pages in commit", out)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", "gh-pages"), "Publish prs/7/jacoco")
        self.assertIn("Read the report", self.summary_file.read_text())

    def test_the_folder_can_be_a_relative_path(self):
        # as in workflow 05; git runs in another folder than the script
        write(self.report, {"index.html": "new", "css/report.css": "style"})
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.root)
        code, out = self.run_main("--target", "prs/7/jacoco", "--folder", "report")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.remote_files()["prs/7/jacoco/css/report.css"], "style")

    def test_nothing_to_publish_is_a_notice_and_not_a_failure(self):
        code, out = self.run_main("--target", "prs/7/jacoco")
        self.assertEqual(code, 0)
        self.assertIn("::notice title=Nothing to publish::", out)

    def test_the_old_report_is_removed_when_asked(self):
        code, out = self.run_main("--target", "prs/7/jacoco", "--remove-if-empty")
        self.assertEqual(code, 0)
        self.assertIn("::notice title=No report::", out)
        self.assertNotIn("prs/7/jacoco/index.html", self.remote_files())

    def test_the_summary_knows_whether_the_report_has_its_page(self):
        write(self.report, {"report-result.json": "{}"})
        self.run_main("--target", "prs/7/stryker", "--page", "mutation.html")
        self.assertIn("No report", self.summary_file.read_text())
        self.summary_file.unlink()
        write(self.report, {"mutation.html": "the report"})
        self.run_main("--target", "prs/7/stryker", "--page", "mutation.html")
        self.assertIn("/r/prs/7/stryker/mutation.html>", self.summary_file.read_text())

    def test_the_index_page_and_folders_to_remove(self):
        write(self.report, {"index.md": "a new index page"})
        code, out = self.run_main("--target", ".", "--keep", "--remove", "prs/7 prs/99")
        self.assertEqual(code, 0, out)
        self.assertIn("Removed in the same commit: prs/7\n", out)
        self.assertNotIn("prs/7/jacoco/index.html", self.remote_files())
        self.assertIn("prs/8/jacoco/index.html", self.remote_files())
        self.assertIn("closed pull requests: prs/7, prs/99", git(self.remote, "log", "-1", "--format=%b", "gh-pages"))
        self.assertIn("`prs/7`", self.summary_file.read_text())

    def test_a_folder_that_must_not_be_removed_is_an_error(self):
        write(self.report, {"index.md": "a new index page"})
        code, out = self.run_main("--target", ".", "--keep", "--remove", "prs/7 jacoco")
        self.assertEqual(code, 1)
        self.assertIn("::error title=Not published::", out)
        self.assertEqual(self.remote_files(), self.FILES)

    def test_an_empty_target_is_an_error(self):
        write(self.report, {"index.html": "new"})
        code, out = self.run_main("--target", "")
        self.assertEqual(code, 1)
        self.assertIn("::error title=Not published::", out)
        self.assertEqual(self.remote_files(), self.FILES)


if __name__ == "__main__":
    unittest.main()
