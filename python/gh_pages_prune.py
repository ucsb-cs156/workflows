#!/usr/bin/env python3
"""
Remove the report folders of closed pull requests from a gh-pages branch.

Every pull request of a project repo gets a folder prs/<number>/ on the
repo's gh-pages branch, with its javadoc, coverage and other reports.  Nothing
used to remove these folders, so they piled up for the life of the repo
(ucsb-cs156/workflows#63).  Workflow 01 runs this script on every pull request
event and on every push to main.

What is removed, in ONE commit:

  * prs/<number>/ when pull request <number> is closed or merged, and has been
    for at least --grace-days days;
  * prs/javadoc/ and prs/null/, which older versions of the workflows created
    by mistake.

What is never removed:

  * the folder of an open pull request;
  * a folder whose pull request could not be looked up.  Each folder is
    confirmed on its own (the pull request must exist and be closed) before it
    is removed, so a failed or empty listing of the open pull requests cannot
    make everything look closed;
  * anything else under prs/.  It is left alone and reported.

At most --max folders are removed per run; the rest go in later runs.

The branch is changed without checking it out: the script fetches only its
commit and trees, writes a new tree without the folders, and pushes one commit
on top of the tip.  The push is never forced.  If another publisher got there
first, the push is rejected and the script starts over from the new tip, as
the other publishers do (ucsb-cs156/workflows#51).

The script talks to GitHub through gh and git, with the token in GH_TOKEN.

Usage:

    GH_TOKEN=... python3 gh_pages_prune.py --repo ucsb-cs156/proj-dining --dry-run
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
import time
from dataclasses import dataclass
from typing import Callable, Iterable

# Folders under prs/ that are not pull request numbers but are known mistakes
# of older workflows, and can go without a lookup.
KNOWN_LEFTOVERS = ("javadoc", "null")

REMOVE = "removed"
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
    """A branch of a remote repository, read and changed through git plumbing
    in a bare repository of its own.  Blobs are never downloaded."""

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

    def _mktree(self, entries: list[tuple[bytes, bytes]]) -> str:
        data = b"".join(head + b"\t" + name + b"\0" for head, name in entries)
        return self._git("mktree", "-z", "--missing", stdin=data).stdout.decode().strip()

    def commit_without(self, tip: str, names: Iterable[str], message: str) -> str | None:
        """A new commit on top of tip whose prs/ lacks the named folders, or
        None if none of them is there any more."""
        unwanted = {name.encode() for name in names}
        before = self._entries(f"{tip}:prs")
        after = [(head, name) for head, name in before if name not in unwanted]
        if len(after) == len(before):
            return None
        root = [(head, name) for head, name in self._entries(tip) if name != b"prs"]
        if after:
            root.append((b"040000 tree " + self._mktree(after).encode(), b"prs"))
        tree = self._mktree(sorted(root, key=_git_tree_order))
        return self._git("commit-tree", tree, "-p", tip, "-m", message).stdout.decode().strip()

    def push(self, commit: str) -> tuple[bool, str]:
        """Push the commit as the new tip.  Never forced: if the branch has
        moved, the push is rejected and (False, reason) is returned."""
        result = self._git("push", "--quiet", "origin", f"{commit}:refs/heads/{self.branch}", check=False)
        return result.returncode == 0, result.stderr.decode(errors="replace").strip()


def _git_tree_order(entry: tuple[bytes, bytes]) -> bytes:
    """git sorts tree entries by name, with a "/" appended to names of trees."""
    head, name = entry
    return name + b"/" if head.split()[1] == b"tree" else name


def prune(
    branch: Branch,
    decide: Callable[[list[str]], list[Folder]],
    dry_run: bool,
    attempts: int = 10,
    sleep: Callable[[float], None] = time.sleep,
    delay: float = 5,
) -> tuple[list[Folder], str | None, int]:
    """Decide and remove.  Returns (folders, the new commit or None, number of
    pushes that were rejected because another publisher was faster)."""
    tip = branch.fetch()
    folders = decide(branch.folders(tip))
    names = to_remove(folders)
    if dry_run or not names:
        return folders, None, 0
    message = _commit_message(folders)
    rejected = 0
    for attempt in range(1, attempts + 1):
        commit = branch.commit_without(tip, names, message)
        if commit is None:  # someone else removed them in the meantime
            return folders, None, rejected
        ok, reason = branch.push(commit)
        if ok:
            return folders, commit, rejected
        rejected += 1
        print(f"Push {attempt} of {attempts} was rejected ({_why(reason)}).")
        if attempt < attempts:
            sleep(delay)
            tip = branch.fetch()
    raise RuntimeError(f"The push was rejected {attempts} times; nothing was removed.")


def _why(stderr: str) -> str:
    """The line of git's output that says why a push was rejected."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in lines:
        if "rejected" in line or line.startswith(("error:", "fatal:")):
            return line
    return lines[-1] if lines else "no reason given"


def _commit_message(folders: list[Folder]) -> str:
    names = to_remove(folders)
    shown = ", ".join(names[:20]) + (", ..." if len(names) > 20 else "")
    return (
        f"Remove the report folders of {len(names)} closed pull request(s): {shown}\n\n"
        "Removed by gh_pages_prune.py of ucsb-cs156/workflows (workflow 01).\n"
    )


# --- report -------------------------------------------------------------------


def summary(repo: str, branch: str, folders: list[Folder], dry_run: bool, commit: str | None,
            grace_days: float, limit: int) -> str:
    removed = [f for f in folders if f.action == REMOVE]
    open_count = sum(f.action == KEEP_OPEN for f in folders)
    grace = [f for f in folders if f.action == KEEP_GRACE]
    waiting = [f for f in folders if f.action == OVER_LIMIT]
    odd = [f for f in folders if f.action in (KEEP_NO_PR, KEEP_LOOKUP_FAILED, KEEP_UNKNOWN)]
    verb = "would be removed" if dry_run else "removed"
    lines = [f"## Report folders of closed pull requests on `{branch}` of {repo}", ""]
    if not folders:
        lines.append("There is no `prs/` folder on the branch, so there was nothing to look at.")
        return "\n".join(lines) + "\n"
    if dry_run:
        lines += ["**Dry run: nothing was changed.**", ""]
    lines += [
        f"- {len(folders)} folders under `prs/`",
        f"- {len(removed)} {verb}" + (f", in commit `{commit[:9]}`" if commit else ""),
        f"- {open_count} kept, because their pull requests are open",
        f"- {len(grace)} kept, because their pull requests closed less than {grace_days:g} days ago",
    ]
    if waiting:
        lines.append(
            f"- {len(waiting)} not looked at yet: the limit of {limit} per run was reached, "
            "and the rest follow in later runs"
        )
    if odd:
        lines.append(f"- {len(odd)} left alone, see below")
    rows = [(f, verb) for f in removed] + [(f, f.action) for f in odd] + [(f, f.action) for f in grace]
    if rows:
        lines += ["", "| Folder | What | Why |", "|---|---|---|"]
        lines += [f"| `prs/{f.name}/` | {what} | {f.note} |" for f, what in rows]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Remove the prs/<N> folders of closed pull requests from gh-pages.")
    parser.add_argument("--repo", required=True, help="owner/name, e.g. ucsb-cs156/proj-dining")
    parser.add_argument("--branch", default="gh-pages")
    parser.add_argument("--grace-days", type=float, default=7,
                        help="keep the folder of a closed pull request for this many days (default 7)")
    parser.add_argument("--max", type=int, default=50, dest="limit",
                        help="remove at most this many folders per run (default 50)")
    parser.add_argument("--dry-run", action="store_true", help="only report what would be removed")
    parser.add_argument("--remote-url", help="default: https://github.com/<repo>.git")
    args = parser.parse_args(argv)

    now = dt.datetime.now(dt.timezone.utc)
    open_prs = open_pull_requests(args.repo)
    lookup = lookup_pull_request(args.repo)

    def decide(names: list[str]) -> list[Folder]:
        return classify(names, open_prs, lookup, now, args.grace_days, args.limit)

    with tempfile.TemporaryDirectory() as folder:
        remote = args.remote_url or f"https://github.com/{args.repo}.git"
        branch = Branch(remote, args.branch, folder, os.environ.get("GH_TOKEN"))
        try:
            folders, commit, rejected = prune(branch, decide, args.dry_run)
        except RuntimeError as error:
            print(f"::error::{error}")
            return 1

    text = summary(args.repo, args.branch, folders, args.dry_run, commit, args.grace_days, args.limit)
    if rejected:
        text += f"\n{rejected} push(es) were rejected because another publisher was faster, and were tried again.\n"
    print(text)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
