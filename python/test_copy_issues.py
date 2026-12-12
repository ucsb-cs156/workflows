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


def issue(number, title, labels=("F26",), state="open", body="text"):
    return {"number": number, "title": title, "body": body, "state": state, "labels": list(labels),
            "html_url": f"https://github.com/{SOURCE}/issues/{number}"}


class FakeGh:
    """Answers the calls that the script makes, and remembers what was created."""

    def __init__(self, source, target=(), refuse=()):
        self.repos = {SOURCE: list(source), TEAM: list(target)}
        self.refuse = set(refuse)  # titles that cannot be created
        self.created, self.comments = [], []

    def __call__(self, *args, stdin=None):
        path = next(a for a in args if a.startswith("repos/"))
        repo, rest = "/".join(path.split("/")[1:3]), path.split("/", 3)[3]
        if "POST" in args:
            data = json.loads(stdin)
            if rest.endswith("/comments"):
                self.comments.append((int(rest.split("/")[1]), data["body"]))
                return "{}"
            if data["title"] in self.refuse:
                raise ci.CopyError("gh: was submitted too quickly (HTTP 403)")
            self.created.append(data)
            number = 100 + len(self.created)
            return json.dumps({"number": number, "html_url": f"https://github.com/{repo}/issues/{number}"})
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
        self.assertEqual(self.sleep.call_count, 2)  # between the three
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
        gh = FakeGh([issue(1, "a")])
        status, out = self.run_main(gh, "--label", "F26", "--dry-run")
        self.assertEqual((status, gh.created), (0, []))
        self.assertIn("would be copied", out)


if __name__ == "__main__":
    unittest.main()
