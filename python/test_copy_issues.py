"""
Unit tests for copy_issues.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_copy_issues.py

The tests do not use the network: a stand-in for the gh command keeps the issues.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import copy_issues as ci  # noqa: E402

SOURCE = "ucsb-cs156/proj-courses"
TEAM = "ucsb-cs156-f26/proj-courses-f26-01"


def issue(number, title, labels=("F26",), state="open", body="text", subs=(), parent=None, repo=SOURCE):
    """subs are the numbers of its sub-issues, and parent is the number of its parent."""
    return {"id": 5000 + number, "number": number, "title": title, "body": body, "state": state,
            "labels": list(labels), "html_url": f"https://github.com/{repo}/issues/{number}",
            "repository_url": f"https://api.github.com/repos/{repo}", "sub_issues": len(subs), "subs": list(subs),
            "parent_issue_url": f"https://api.github.com/repos/{repo}/issues/{parent}" if parent else None}


class FakeGh:
    """Answers the calls that the script makes, and remembers what was created."""

    def __init__(self, source, target=(), refuse=(), refuse_links=False):
        self.repos = {SOURCE: list(source), TEAM: list(target)}
        self.refuse = set(refuse)  # titles that cannot be created
        self.refuse_links = refuse_links
        self.created, self.comments = [], []
        self.links = []  # (number of the parent, id of the sub-issue)

    def __call__(self, *args, stdin=None):
        path = next(a for a in args if a.startswith("repos/"))
        repo, rest = "/".join(path.split("/")[1:3]), path.split("/", 3)[3]
        if "POST" in args:
            data = json.loads(stdin)
            if rest.endswith("/comments"):
                self.comments.append((int(rest.split("/")[1]), data["body"]))
                return "{}"
            if rest.endswith("/sub_issues"):
                if self.refuse_links:
                    raise ci.CopyError("gh: Validation Failed (HTTP 422)")
                self.links.append((int(rest.split("/")[1]), data["sub_issue_id"]))
                return "{}"
            if data["title"] in self.refuse:
                raise ci.CopyError("gh: was submitted too quickly (HTTP 403)")
            self.created.append(data)
            number = 100 + len(self.created)
            return json.dumps({"id": 5000 + number, "number": number, "parent_issue_url": None,
                               "html_url": f"https://github.com/{repo}/issues/{number}"})
        if "/sub_issues?" in rest:
            number = int(rest.split("/")[1])
            subs = next(i["subs"] for i in self.repos[repo] if i["number"] == number)
            # a number that the repository does not have stands for an issue of another one
            found = [next((i for i in self.repos[repo] if i["number"] == sub),
                          issue(sub, "elsewhere", repo="ucsb-cs156/other")) for sub in subs]
            return "\n".join(json.dumps(i) for i in found)
        if "?" not in rest:
            number = int(rest.split("/")[1])
            found = [i for i in self.repos[repo] if i["number"] == number]
            if not found:
                raise ci.CopyError("gh: Not Found (HTTP 404)")
            return json.dumps(found[0])
        query = dict(part.split("=") for part in rest.split("?")[1].split("&"))
        found = [i for i in self.repos[repo]
                 if query["state"] in ("all", i["state"]) and ("labels" not in query or query["labels"] in i["labels"])]
        return "\n".join(json.dumps(i) for i in found)


class CopyIssuesTest(unittest.TestCase):
    def run_main(self, gh, *args, target=TEAM):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder, "summary.md")
            with mock.patch.object(ci, "gh", gh), mock.patch.object(ci.time, "sleep") as self.sleep, \
                    mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), \
                    contextlib.redirect_stdout(out):
                status = ci.main(["--target", target, *args])
            self.summary = summary.read_text(encoding="utf-8") if summary.exists() else ""
        return status, out.getvalue()

    def test_the_source_of_a_team_repo(self):
        for target, source in (
            ("ucsb-cs156-f26/proj-courses-f26-01", "ucsb-cs156/proj-courses"),
            ("ucsb-cs156-w27/proj-dining-caching-proxy-w27-16", "ucsb-cs156/proj-dining-caching-proxy"),
            ("ucsb-cs156-s27/proj-ta-apply-S27-03", "ucsb-cs156/proj-ta-apply"),
            ("ucsb-cs156/proj-courses", "ucsb-cs156/proj-courses"),
        ):
            with self.subTest(target=target):
                self.assertEqual(ci.source_of(target), source)

    def test_by_label_in_the_order_of_the_numbers(self):
        gh = FakeGh([issue(30, "third"), issue(4, "first", ("F26", "bug")), issue(5, "other", ("S26",)),
                     issue(12, "second", body=None), issue(6, "done", state="closed")])
        status, _ = self.run_main(gh, "--label", "F26", "--number", "0")
        self.assertEqual(status, 0)
        self.assertEqual([i["title"] for i in gh.created], ["first", "second", "third"])
        self.assertEqual(gh.created[0], {"title": "first", "body": "text", "labels": ["F26", "bug"]})
        self.assertEqual(gh.created[1]["body"], "")
        self.assertEqual(gh.comments, [])
        self.assertEqual(gh.links, [])
        self.assertEqual(self.sleep.call_count, 3)  # after each of the three
        self.assertIn(f"* copied to [#101](https://github.com/{TEAM}/issues/101): [{SOURCE}#4]", self.summary)

    def test_a_second_run_copies_only_what_is_missing(self):
        gh = FakeGh([issue(1, "a"), issue(2, "b"), issue(3, "c")], target=[issue(7, "a"), issue(8, "c", state="closed")])
        status, _ = self.run_main(gh, "--label", "F26")
        self.assertEqual(status, 0)
        self.assertEqual([i["title"] for i in gh.created], ["b"])
        self.assertIn("* already there: ", self.summary)

    def test_one_failure_does_not_stop_the_others(self):
        gh = FakeGh([issue(1, "a"), issue(2, "b"), issue(3, "c")], refuse=["b"])
        status, out = self.run_main(gh, "--label", "F26")
        self.assertEqual(status, 1)
        self.assertEqual([i["title"] for i in gh.created], ["a", "c"])
        self.assertIn("* **failed**: ", self.summary)
        self.assertIn("::error::1 of 3 issues could not be copied", out)

    def test_by_number_with_a_link_to_the_original(self):
        gh = FakeGh([issue(34, "caching", ())], target=[issue(2, "caching")])
        status, _ = self.run_main(gh, "--number", "34", "--label", "")
        self.assertEqual(status, 0)
        self.assertEqual([i["title"] for i in gh.created], ["caching"])  # also when the title is there
        self.assertEqual(gh.comments, [(101, f"Copied from https://github.com/{SOURCE}/issues/34")])

    def copied(self, gh):
        """The titles of the new issues, and the titles of parent and sub-issue of each new link."""
        titles = {101 + n: new["title"] for n, new in enumerate(gh.created)}
        titles.update({i["number"]: i["title"] for i in gh.repos[TEAM]})
        return [i["title"] for i in gh.created], [(titles[parent], titles[i - 5000]) for parent, i in gh.links]

    def test_sub_issues_by_label(self):
        # The parent is newer than its sub-issues, one of these has no label, and one has a sub-issue itself.
        gh = FakeGh([issue(10, "epic", subs=(4, 3)), issue(3, "backend", parent=10),
                     issue(4, "frontend", labels=(), subs=(12,), parent=10), issue(12, "modal", labels=(), parent=4),
                     issue(5, "alone")])
        status, _ = self.run_main(gh, "--label", "F26")
        self.assertEqual(status, 0)
        self.assertEqual(self.copied(gh), (["backend", "frontend", "alone", "epic", "modal"],
                                           [("epic", "frontend"), ("epic", "backend"), ("frontend", "modal")]))
        self.assertEqual(gh.comments, [])
        self.assertIn("backend (sub-issue of #10)", self.summary)
        self.assertIn("* sub-issues put under their parents: 3", self.summary)

    def test_sub_issues_by_number(self):
        gh = FakeGh([issue(10, "epic", subs=(3, 4)), issue(3, "backend", parent=10), issue(4, "frontend", parent=10),
                     issue(5, "alone")])
        status, _ = self.run_main(gh, "--number", "10")
        self.assertEqual(status, 0)
        self.assertEqual(self.copied(gh), (["backend", "frontend", "epic"], [("epic", "backend"), ("epic", "frontend")]))
        self.assertEqual([text.rsplit("/", 1)[1] for _, text in gh.comments], ["3", "4", "10"])

    def test_a_sub_issue_by_number_comes_without_its_parent(self):
        gh = FakeGh([issue(10, "epic", subs=(3,)), issue(3, "backend", parent=10)])
        status, _ = self.run_main(gh, "--number", "3")
        self.assertEqual((status, self.copied(gh)), (0, (["backend"], [])))

    def test_closed_sub_issues_and_those_of_another_repo_are_left_out(self):
        gh = FakeGh([issue(10, "epic", subs=(3, 4, 77)), issue(3, "done", state="closed", parent=10),
                     issue(4, "open", parent=10)])
        status, _ = self.run_main(gh, "--label", "F26")
        self.assertEqual((status, self.copied(gh)), (0, (["open", "epic"], [("epic", "open")])))

    def test_a_second_run_adds_only_the_missing_links(self):
        gh = FakeGh([issue(10, "epic", subs=(1, 2, 3, 4)), issue(1, "linked", parent=10), issue(2, "loose", parent=10),
                     issue(3, "moved", parent=10), issue(4, "new", parent=10)],
                    target=[issue(21, "epic", subs=(22,), repo=TEAM), issue(22, "linked", parent=21, repo=TEAM),
                            issue(23, "loose", repo=TEAM), issue(24, "ours", subs=(25,), repo=TEAM),
                            issue(25, "moved", parent=24, repo=TEAM)])
        status, _ = self.run_main(gh, "--label", "F26")
        self.assertEqual(status, 0)
        self.assertEqual(self.copied(gh), (["new"], [("epic", "loose"), ("epic", "new")]))
        self.assertIn("* #25 stays a sub-issue of another issue, not of #21", self.summary)

    def test_sub_issues_with_the_same_title(self):
        source = [issue(10, "epic A", subs=(1,)), issue(11, "epic B", subs=(2,)), issue(1, "tests", parent=10),
                  issue(2, "tests", parent=11)]
        gh = FakeGh(source)
        self.run_main(gh, "--label", "F26")
        self.assertEqual(self.copied(gh), (["tests", "tests", "epic A", "epic B"],
                                           [("epic A", "tests"), ("epic B", "tests")]))
        self.assertEqual([i for _, i in gh.links], [5101, 5102])
        # When only the first is there, the second is still missing.
        gh = FakeGh(source, target=[issue(21, "tests", parent=22, repo=TEAM), issue(22, "epic A", repo=TEAM)])
        self.run_main(gh, "--label", "F26")
        self.assertEqual(self.copied(gh), (["tests", "epic B"], [("epic B", "tests")]))

    def test_when_a_sub_issue_or_a_link_fails(self):
        source = [issue(10, "epic", subs=(1, 2)), issue(1, "a", parent=10), issue(2, "b", parent=10)]
        gh = FakeGh(source, refuse=["a"])
        status, out = self.run_main(gh, "--label", "F26")
        self.assertEqual((status, self.copied(gh)), (1, (["b", "epic"], [("epic", "b")])))
        self.assertIn("::error::1 of 3 issues could not be copied", out)
        gh = FakeGh(source, refuse_links=True)
        status, out = self.run_main(gh, "--label", "F26")
        self.assertEqual((status, self.copied(gh)), (1, (["a", "b", "epic"], [])))
        self.assertIn("::error::2 sub-issues could not be put under their parents", out)
        self.assertIn("Run this again", out)

    def test_what_cannot_be_copied(self):
        gh = FakeGh([issue(1, "a", state="closed")])
        gh.repos[SOURCE].append({**issue(2, "b", ("S26",)), "pull_request": True})
        for args, message in (
            (["--number", "1"], "is closed"),
            (["--number", "2"], "is a pull request"),
            (["--number", "3"], "Not Found"),
            (["--label", "F99"], "has no open issue with the label F99"),
            (["--label", " "], "the variable QXX"),
            ([], "the variable QXX"),
        ):
            with self.subTest(args=args):
                status, out = self.run_main(gh, *args)
                self.assertEqual(status, 1)
                self.assertIn("::error::", out)
                self.assertIn(message, out)
        self.assertEqual(gh.created, [])

    def test_the_source_repo_itself(self):
        status, out = self.run_main(FakeGh([issue(1, "a")]), "--label", "F26", target=SOURCE)
        self.assertEqual(status, 1)
        self.assertIn("is the source repository itself", out)

    def test_another_source(self):
        gh = FakeGh([issue(1, "a")])
        status, _ = self.run_main(gh, "--label", "F26", "--source", SOURCE, target=TEAM)
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.created), 1)

    def test_dry_run_creates_nothing(self):
        gh = FakeGh([issue(1, "a", subs=(2,)), issue(2, "b", labels=(), parent=1), issue(3, "c", subs=(4,)),
                     issue(4, "d", parent=3)], target=[issue(7, "c", repo=TEAM), issue(8, "d", repo=TEAM)])
        status, out = self.run_main(gh, "--label", "F26", "--dry-run")
        self.assertEqual((status, gh.created, gh.links), (0, [], []))
        self.assertIn("would be copied", out)
        self.assertIn("b (sub-issue of #1)", out)


if __name__ == "__main__":
    unittest.main()
