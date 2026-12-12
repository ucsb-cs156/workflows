#!/usr/bin/env python3
"""
Copy issues from a project's source repository to a team's repository
(ucsb-cs156/workflows#124, #131).  Used by 99-copy-issues.yml.

    python3 copy_issues.py --target ucsb-cs156-f26/proj-courses-f26-01 --label F26
    python3 copy_issues.py --target ucsb-cs156-f26/proj-courses-f26-01 --number 34

With --label, copies every open issue of the source that has the label, in the
order of their numbers.  An issue whose title the target has already, open or
closed, is left out, so that the script can be run again.

With --number, copies that one open issue, also when the target has its title
already.  Each new issue gets a comment with a link to its original.

Both copy the open sub-issues too, at every level and with or without the label,
and make each copy a sub-issue of the copy of its parent.  A sub-issue that the
target has already is not copied again, but it is put under its parent, unless
the team has given it another one.  Left out are closed sub-issues, and those
that belong to another repository.

The source is ucsb-cs156/<name of the target without the quarter and the team>,
unless --source names another repository.

The issues are created and linked one at a time, a second apart, as GitHub asks
for in its guidance on rate limits.  When one of them fails, the others are still
done, and the exit status is 1.

Uses the gh command, which takes its token from GH_TOKEN.  --dry-run lists what
would be copied, and creates nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import quote

SOURCE_OWNER = "ucsb-cs156"
PAUSE = 1.0  # seconds between two requests that create something

_TEAM = re.compile(r"-[fwsm]\d\d-\w+$", re.I)  # the end of proj-courses-f26-01
_FIELDS = ("{id, number, title, body, html_url, state, labels: [.labels[].name], "
           "repository_url, parent_issue_url, sub_issues: (.sub_issues_summary.total // 0)}")


class CopyError(Exception):
    """Something the person who started the workflow has to know; no traceback."""


def gh(*args: str, stdin: str | None = None) -> str:
    """Run gh, and return what it prints."""
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if done.returncode != 0:
        raise CopyError(done.stderr.strip() or f"gh ended with status {done.returncode}")
    return done.stdout


def source_of(target: str) -> str:
    """The repository that a team's repository was made from."""
    name = target.split("/")[-1]
    return f"{SOURCE_OWNER}/{_TEAM.sub('', name)}"


def list_issues(repo: str, state: str, label: str = "") -> list[dict]:
    """The issues of a repository (not its pull requests), oldest first."""
    query = f"state={state}&per_page=100" + (f"&labels={quote(label, safe='')}" if label else "")
    lines = gh("api", "--paginate", f"repos/{repo}/issues?{query}",
               "--jq", f".[] | select(.pull_request | not) | {_FIELDS}")
    return sorted((json.loads(line) for line in lines.splitlines() if line), key=lambda i: i["number"])


def get_issue(repo: str, number: int) -> dict:
    issue = json.loads(gh("api", f"repos/{repo}/issues/{number}", "--jq",
                          f"if .pull_request then {{pull_request: true}} else {_FIELDS} end"))
    if issue.get("pull_request"):
        raise CopyError(f"#{number} of {repo} is a pull request, not an issue.")
    if issue["state"] != "open":
        raise CopyError(f"Issue #{number} of {repo} is closed. Only open issues are copied.")
    return issue


def open_sub_issues(repo: str, number: int) -> list[dict]:
    """The open sub-issues of an issue that are in the same repository, in the order of its list."""
    lines = gh("api", "--paginate", f"repos/{repo}/issues/{number}/sub_issues?per_page=100",
               "--jq", f".[] | {_FIELDS}")
    issues = [json.loads(line) for line in lines.splitlines() if line]
    return [i for i in issues
            if i["state"] == "open" and i["repository_url"].lower().endswith(f"/repos/{repo}".lower())]


def with_sub_issues(repo: str, issues: list[dict]) -> tuple[dict[int, dict], dict[int, int]]:
    """The issues and their open sub-issues at every level, by number, and the parent of each
    sub-issue, by number, in the order in which the sub-issues are listed."""
    found: dict[int, dict] = {}
    parents: dict[int, int] = {}
    todo = list(issues)
    while todo:
        issue = todo.pop(0)
        number = issue["number"]
        if number in found:
            continue
        found[number] = issue
        if issue["sub_issues"]:
            for sub_issue in open_sub_issues(repo, number):
                parents[sub_issue["number"]] = number
                todo.append(sub_issue)
    return found, parents


def create(repo: str, issue: dict) -> dict:
    new = {"title": issue["title"], "body": issue["body"] or "", "labels": issue["labels"]}
    return json.loads(gh("api", "--method", "POST", f"repos/{repo}/issues", "--input", "-",
                         "--jq", "{id, number, html_url, parent_issue_url}", stdin=json.dumps(new)))


def add_sub_issue(repo: str, parent: int, issue_id: int) -> None:
    """GitHub wants the id of the sub-issue here, not its number."""
    gh("api", "--method", "POST", f"repos/{repo}/issues/{parent}/sub_issues", "--input", "-",
       stdin=json.dumps({"sub_issue_id": issue_id}))


def comment(repo: str, number: int, text: str) -> None:
    gh("api", "--method", "POST", f"repos/{repo}/issues/{number}/comments", "--input", "-",
       stdin=json.dumps({"body": text}))


def report(line: str) -> None:
    print(line, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(line + "\n")


def copy(source: str, target: str, label: str, number: int, dry_run: bool) -> int:
    """Copy the issues; returns the exit status."""
    if source.lower() == target.lower():
        raise CopyError(f"{target} is the source repository itself, so there is nothing to copy. "
                        "Run this in a team's repository.")
    if number:
        wanted = [get_issue(source, number)]
    elif label:
        wanted = list_issues(source, "open", label)
        if not wanted:
            raise CopyError(f"{source} has no open issue with the label {label}.")
    else:
        raise CopyError("Nothing to copy: give the number of an issue, or a label. For workflow 99, the "
                        "label is the variable QXX of the repository or its organization, for example F26.")
    issues, parents = with_sub_issues(source, wanted)
    # The issues of the target by title; two with the same title stand for two of the source.
    present: dict[str, list[dict]] = {}
    for issue in list_issues(target, "all"):
        present.setdefault(issue["title"], []).append(issue)

    report(f"### Issues of {source}{' (dry run: nothing is created)' if dry_run else ''}\n")
    again = "" if number else " Run this again to copy what is missing."
    copies: dict[int, dict] = {}  # by the number of the original
    failed = 0
    for original in sorted(issues):
        issue = issues[original]
        name = f"[{source}#{original}]({issue['html_url']}) {issue['title']}"
        if original in parents:
            name += f" (sub-issue of #{parents[original]})"
        if present.get(issue["title"]) and original != number:
            copies[original] = present[issue["title"]].pop(0)
            report(f"* already there: {name}")
            continue
        if dry_run:
            report(f"* would be copied: {name}")
            continue
        try:
            new = copies[original] = create(target, issue)
            if number:
                comment(target, new["number"], f"Copied from {issue['html_url']}")
            report(f"* copied to [#{new['number']}]({new['html_url']}): {name}")
        except CopyError as error:
            failed += 1
            report(f"* **failed**: {name}: {error}")
        time.sleep(PAUSE)
    if failed:
        print(f"::error::{failed} of {len(issues)} issues could not be copied; the summary of the run "
              f"lists them.{again}")

    # All of them exist now, so the order of the numbers does not matter: a parent is often newer
    # than its sub-issues.
    linked = not_linked = 0
    for original, original_parent in parents.items():
        issue, parent = copies.get(original), copies.get(original_parent)
        if dry_run or not issue or not parent:
            continue
        if issue["parent_issue_url"]:
            if not issue["parent_issue_url"].endswith(f"/issues/{parent['number']}"):
                report(f"* #{issue['number']} stays a sub-issue of another issue, not of #{parent['number']}")
            continue
        try:
            add_sub_issue(target, parent["number"], issue["id"])
            linked += 1
        except CopyError as error:
            not_linked += 1
            report(f"* **failed**: #{issue['number']} is not a sub-issue of #{parent['number']} yet: {error}")
        time.sleep(PAUSE)
    if linked:
        report(f"* sub-issues put under their parents: {linked}")
    if not_linked:
        print(f"::error::{not_linked} sub-issues could not be put under their parents; the summary of the run "
              f"lists them.{again}")
    return 1 if failed or not_linked else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy issues from a project's source repository.")
    parser.add_argument("--target", required=True, help="owner/name of the repository to copy to")
    parser.add_argument("--source", default="", help="owner/name of the repository to copy from")
    parser.add_argument("--label", default="")
    parser.add_argument("--number", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        return copy(args.source or source_of(args.target), args.target, args.label.strip(),
                    args.number, args.dry_run)
    except CopyError as error:
        print(f"::error::{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
