#!/usr/bin/env python3
"""
Find the report folders of closed pull requests on a gh-pages branch that can go.

Every pull request of a project repo gets a folder prs/<number>/ on the
repo's gh-pages branch, with its javadoc, coverage and other reports.  Nothing
used to remove these folders, so they piled up for the life of the repo
(ucsb-cs156/workflows#63).  Workflow 01 runs this script on every pull request
event and on every push to main.

The script only DECIDES, and changes nothing, so it runs in a job that can only
read the repository.  It writes the list of folders for the job that publishes,
where gh_pages_publish.py removes them in the same commit that publishes the
index page (ucsb-cs156/workflows#50).

What can go:

  * prs/<number>/ when pull request <number> is closed or merged, and has been
    for at least --grace-days days;
  * prs/javadoc/ and prs/null/, which older versions of the workflows created
    by mistake.

What always stays:

  * the folder of an open pull request;
  * a folder whose pull request could not be looked up.  Each folder is
    confirmed on its own (the pull request must exist and be closed) before it
    is listed, so a failed or empty listing of the open pull requests cannot
    make everything look closed;
  * anything else under prs/.  It is left alone and reported.

At most --max folders are listed per run; the rest go in later runs.

The branch is read without checking it out: the script fetches only its commit
and its trees.  It talks to GitHub through gh and git, with the token in GH_TOKEN.

Usage:

    GH_TOKEN=... python3 gh_pages_prune.py --repo ucsb-cs156/proj-dining

With --output FILE it also adds the line remove=prs/12 prs/13 ... to that file,
which is how a step of a workflow passes it on.  Without it, this is a dry run.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Callable, Iterable

# Folders under prs/ that are not pull request numbers but are known mistakes
# of older workflows, and can go without a lookup.
KNOWN_LEFTOVERS = ("javadoc", "null")

REMOVE = "can go"
KEEP_OPEN = "kept: its pull request is open"
KEEP_GRACE = "kept: closed too recently"
KEEP_NO_PR = "left alone: there is no pull request with this number"
KEEP_LOOKUP_FAILED = "left alone: its pull request could not be looked up"
KEEP_UNKNOWN = "left alone: not a pull request number"
OVER_LIMIT = "not yet: the limit per run was reached"


class LookupFailed(Exception):
    """The state of a pull request could not be determined."""


@dataclass
class Folder:
    name: str
    action: str
    note: str = ""


def _sort_key(name: str):
    return (0, int(name), "") if name.isdigit() else (1, 0, name)


def classify(
    names: Iterable[str],
    open_prs: Iterable[int],
    lookup: Callable[[int], dict | None],
    now: dt.datetime,
    grace_days: float = 7,
    limit: int = 50,
) -> list[Folder]:
    """Decide what happens to each folder under prs/.

    lookup(number) returns the pull request ({"state": ..., "closed_at": ...}),
    None if there is no pull request with that number, and raises LookupFailed
    if it could not find out.  It is not called for pull requests listed as
    open, nor once the limit has been reached."""
    open_set = set(open_prs)
    folders: list[Folder] = []
    removing = 0
    for name in sorted(set(names), key=_sort_key):
        if name in KNOWN_LEFTOVERS:
            candidate = Folder(name, REMOVE, "a leftover of an old workflow")
        elif not re.fullmatch(r"[0-9]+", name):
            folders.append(Folder(name, KEEP_UNKNOWN))
            continue
        elif int(name) in open_set:
            folders.append(Folder(name, KEEP_OPEN))
            continue
        elif removing >= limit:
            # Do not spend a lookup on a folder that cannot be removed in this run.
            folders.append(Folder(name, OVER_LIMIT))
            continue
        else:
            candidate = _check(name, lookup, now, grace_days)
        if candidate.action == REMOVE:
            if removing >= limit:
                candidate = Folder(name, OVER_LIMIT)
            else:
                removing += 1
        folders.append(candidate)
    return folders


def _check(name: str, lookup, now: dt.datetime, grace_days: float) -> Folder:
    try:
        pull = lookup(int(name))
    except LookupFailed as error:
        return Folder(name, KEEP_LOOKUP_FAILED, str(error))
    if pull is None:
        return Folder(name, KEEP_NO_PR)
    if pull.get("state") != "closed":
        return Folder(name, KEEP_OPEN)
    closed = _parse_time(pull.get("closed_at"))
    if closed is None:
        return Folder(name, KEEP_LOOKUP_FAILED, "it is closed, but GitHub gave no closing date")
    days = (now - closed).total_seconds() / 86400
    if days < grace_days:
        return Folder(name, KEEP_GRACE, f"closed {days:.1f} days ago; folders stay for {grace_days:g} days")
    kind = "merged" if pull.get("merged_at") else "closed"
    return Folder(name, REMOVE, f"{kind} on {closed.date().isoformat()}")


def _parse_time(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def to_remove(folders: Iterable[Folder]) -> list[str]:
    return [folder.name for folder in folders if folder.action == REMOVE]


# --- GitHub ---------------------------------------------------------------


def _gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", "api", *args], capture_output=True, text=True)


def open_pull_requests(repo: str) -> list[int]:
    """Numbers of the open pull requests; an empty list if they cannot be
    listed.  This only saves lookups: every other folder is still confirmed
    one by one."""
    result = _gh("--paginate", f"repos/{repo}/pulls?state=open&per_page=100", "--jq", ".[].number")
    if result.returncode != 0:
        print(f"::warning::Could not list the open pull requests of {repo}; each folder is looked up instead.")
        return []
    return [int(line) for line in result.stdout.split()]


def lookup_pull_request(repo: str) -> Callable[[int], dict | None]:
    def lookup(number: int) -> dict | None:
        result = _gh(f"repos/{repo}/pulls/{number}")
        if result.returncode == 0:
            return json.loads(result.stdout)
        if "HTTP 404" in result.stderr or '"status":"404"' in result.stdout.replace(" ", ""):
            return None
        raise LookupFailed((result.stderr or result.stdout).strip().splitlines()[-1][:200])

    return lookup


# --- git, without a working tree --------------------------------------------


class Branch:
    """A branch of a remote repository, read through git plumbing in a bare
    repository of its own.  Blobs are never downloaded.  gh_pages_publish.py
    adds what it needs to change the branch."""

    def __init__(self, remote_url: str, branch: str, folder: str, token: str | None = None):
        self.branch = branch
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self._git("init", "--bare", "--quiet", ".")
        self._git("remote", "add", "origin", remote_url)
        if token and remote_url.startswith("https://github.com/"):
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            self._git("config", "http.https://github.com/.extraheader", f"AUTHORIZATION: basic {basic}")

    def _git(self, *args: str, stdin: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
        env = dict(
            os.environ,
            GIT_AUTHOR_NAME="github-actions[bot]",
            GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
            GIT_COMMITTER_NAME="github-actions[bot]",
            GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
            GIT_TERMINAL_PROMPT="0",
        )
        result = subprocess.run(["git", *args], cwd=self.folder, input=stdin, capture_output=True, env=env)
        if check and result.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {result.stderr.decode(errors='replace').strip()}")
        return result

    def fetch(self) -> str:
        """Fetch the tip of the branch (commit and trees only) and return it."""
        self._git("fetch", "--quiet", "--no-tags", "--depth", "1", "--filter=blob:none", "origin",
                  f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}")
        return self._git("rev-parse", f"refs/remotes/origin/{self.branch}").stdout.decode().strip()

    def tip(self) -> str | None:
        """Fetch and return the newest commit, or None if there is no such branch."""
        try:
            return self.fetch()
        except RuntimeError as error:
            if "couldn't find remote ref" in str(error):
                return None
            raise

    def _entries(self, tree: str) -> list[tuple[bytes, bytes]]:
        """(the part before the name, name) for each entry of a tree."""
        result = self._git("ls-tree", "-z", tree, check=False)
        if result.returncode != 0:
            return []
        entries = []
        for record in result.stdout.split(b"\0"):
            if record:
                head, name = record.split(b"\t", 1)
                entries.append((head, name))
        return entries

    def folders(self, tip: str) -> list[str]:
        """Names of the entries of prs/ at the given commit."""
        return [name.decode(errors="replace") for _, name in self._entries(f"{tip}:prs")]


# --- report -------------------------------------------------------------------


def summary(repo: str, branch: str, folders: list[Folder], dry_run: bool, grace_days: float, limit: int) -> str:
    """For the page of the run, which students read too."""
    going = [f for f in folders if f.action == REMOVE]
    open_count = sum(f.action == KEEP_OPEN for f in folders)
    grace = [f for f in folders if f.action == KEEP_GRACE]
    waiting = [f for f in folders if f.action == OVER_LIMIT]
    odd = [f for f in folders if f.action in (KEEP_NO_PR, KEEP_LOOKUP_FAILED, KEEP_UNKNOWN)]
    verb = "would be removed" if dry_run else "will be removed"
    lines = [
        "## Reports of closed pull requests", "",
        "Every pull request has a folder with its reports on the website, `prs/` and then its number. It stays there "
        f"for {grace_days:g} days after the pull request is closed or merged. After that, this workflow removes it.", "",
    ]
    if not folders:
        lines.append(f"The branch `{branch}` of {repo} has no `prs/` folder, so there was nothing to look at.")
        return "\n".join(lines) + "\n"
    if dry_run:
        lines += ["**Dry run: nothing is changed.**", ""]
    lines += [
        f"- {len(folders)} folders under `prs/`",
        f"- {len(going)} {verb}" + (", by the job that publishes" if going and not dry_run else ""),
        f"- {open_count} stay, because their pull requests are open",
        f"- {len(grace)} stay for now, because their pull requests closed less than {grace_days:g} days ago",
    ]
    if waiting:
        lines.append(
            f"- {len(waiting)} not looked at yet: the limit of {limit} per run was reached, "
            "and the rest follow in later runs"
        )
    if odd:
        lines.append(f"- {len(odd)} left alone, see below")
    rows = [(f, verb) for f in going] + [(f, f.action) for f in odd] + [(f, f.action) for f in grace]
    if rows:
        lines += ["", "| Folder | What | Why |", "|---|---|---|"]
        lines += [f"| `prs/{f.name}/` | {what} | {f.note} |" for f, what in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List the prs/<N> folders of closed pull requests on gh-pages that can go.")
    parser.add_argument("--repo", required=True, help="owner/name, e.g. ucsb-cs156/proj-dining")
    parser.add_argument("--branch", default="gh-pages")
    parser.add_argument("--grace-days", type=float, default=7,
                        help="keep the folder of a closed pull request for this many days (default 7)")
    parser.add_argument("--max", type=int, default=50, dest="limit",
                        help="list at most this many folders per run (default 50)")
    parser.add_argument("--output", help="add the line remove=<folders> to this file; without it, this is a dry run")
    parser.add_argument("--remote-url", help="default: https://github.com/<repo>.git")
    args = parser.parse_args(argv)

    now = dt.datetime.now(dt.timezone.utc)
    with tempfile.TemporaryDirectory() as scratch:
        remote = args.remote_url or f"https://github.com/{args.repo}.git"
        try:
            branch = Branch(remote, args.branch, scratch, os.environ.get("GH_TOKEN"))
            tip = branch.tip()
            names = branch.folders(tip) if tip else []
        except RuntimeError as error:
            print(f"::error::{error}")
            return 1
    folders = classify(names, open_pull_requests(args.repo) if names else [], lookup_pull_request(args.repo),
                       now, args.grace_days, args.limit)

    text = summary(args.repo, args.branch, folders, not args.output, args.grace_days, args.limit)
    print(text)
    if args.output:
        with open(args.output, "a", encoding="utf-8") as handle:
            handle.write("remove=" + " ".join(f"prs/{name}" for name in to_remove(folders)) + "\n")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
