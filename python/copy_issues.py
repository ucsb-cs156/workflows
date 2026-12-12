#!/usr/bin/env python3
"""
Copy issues from a project's source repository to a team's repository
(ucsb-cs156/workflows#124).  Used by 99-copy-issues.yml.

    python3 copy_issues.py --target ucsb-cs156-f26/proj-courses-f26-01 --label F26
    python3 copy_issues.py --target ucsb-cs156-f26/proj-courses-f26-01 --number 34

With --label, copies every open issue of the source that has the label, in the
order of their numbers.  An issue whose title the target has already, open or
closed, is left out, so that the script can be run again.

With --number, copies that one open issue, and adds a comment with a link to the
original.

The source is ucsb-cs156/<name of the target without the quarter and the team>,
unless --source names another repository.

The issues are created one at a time, a second apart, as GitHub asks for in its
guidance on rate limits.  When one of them cannot be created, the others still
are, and the exit status is 1.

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
PAUSE = 1.0  # seconds between two issues

_TEAM = re.compile(r"-[fwsm]\d\d-\w+$", re.I)  # the end of proj-courses-f26-01
_FIELDS = "{number, title, body, html_url, state, labels: [.labels[].name]}"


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


def create(repo: str, issue: dict) -> dict:
    new = {"title": issue["title"], "body": issue["body"] or "", "labels": issue["labels"]}
    return json.loads(gh("api", "--method", "POST", f"repos/{repo}/issues", "--input", "-",
                         "--jq", "{number, html_url}", stdin=json.dumps(new)))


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
        issues, present = [get_issue(source, number)], set()
    elif label:
        issues = list_issues(source, "open", label)
        if not issues:
            raise CopyError(f"{source} has no open issue with the label {label}.")
        present = {issue["title"] for issue in list_issues(target, "all")}
    else:
        raise CopyError("Nothing to copy: give the number of an issue, or a label. For workflow 99, the "
                        "label is the variable QXX of the repository or its organization, for example F26.")

    report(f"### Issues of {source}{' (dry run: nothing is created)' if dry_run else ''}\n")
    failed = created = 0
    for issue in issues:
        original = f"[{source}#{issue['number']}]({issue['html_url']}) {issue['title']}"
        if issue["title"] in present:
            report(f"* already there: {original}")
            continue
        if dry_run:
            report(f"* would be copied: {original}")
            continue
        if created or failed:
            time.sleep(PAUSE)
        try:
            new = create(target, issue)
            created += 1
            if number:
                comment(target, new["number"], f"Copied from {issue['html_url']}")
            report(f"* copied to [#{new['number']}]({new['html_url']}): {original}")
        except CopyError as error:
            failed += 1
            report(f"* **failed**: {original}: {error}")
    if failed:
        print(f"::error::{failed} of {len(issues)} issues could not be copied; the summary of the run lists them."
              + ("" if number else " Run this again to copy what is missing."))
    return 1 if failed else 0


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
