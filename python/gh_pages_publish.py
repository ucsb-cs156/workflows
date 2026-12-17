#!/usr/bin/env python3
"""
Publish a folder to a gh-pages branch, in one commit, without checking it out.

Workflow 05 (05-gh-pages-publish.yml) runs this script.  It is meant to be the
only thing in this repository that writes to gh-pages (ucsb-cs156/workflows#50).

What it does:

  1. fetches the tip of the branch: its commit and its trees, no files.  The
     gh-pages branch of a project can have tens of thousands of files, and none
     of them is needed to add a report next to them;
  2. writes a new tree, in which the target folder is the given folder.  With
     --keep, files that are only on the branch stay there.  With --remove, the
     report folders of closed pull requests that it names go;
  3. checks that nothing else is different;
  4. pushes one commit on top of the tip.  The push is never forced.  If another
     publisher got there first, it starts over from the new tip, after a short
     random wait.

There is no rebase and no merge: for a generated report, the last one wins.

When the folder is missing or empty, nothing is published, and that is not an
error: a run that has no report (Stryker on a pull request that changes no
source file, for example) has nothing to publish, and workflow 00 would count a
skipped job as a failed one.  With --remove-if-empty, the report of an earlier run
is then taken off the site, for a report that would no longer be true.

The folder comes from a job that ran the code of a pull request, so it is
treated as data.  A symbolic link in it is refused, because following one could
publish a file of this machine.

The script talks to GitHub through git, with the token in GH_TOKEN.

Usage:

    GH_TOKEN=... python3 gh_pages_publish.py --repo ucsb-cs156/proj-dining \\
        --folder report --target prs/12/jacoco
"""

from __future__ import annotations

import argparse
import os
import random
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote

from gh_pages_prune import KNOWN_LEFTOVERS, Branch

ROOT = "."  # the target that means the whole site

# A clean publish of the whole site does not remove these, as they are settings
# of the site and not part of any report.
KEEP_AT_ROOT = (b"CNAME", b".nojekyll")

# Reasons for a failed push that a new attempt cannot change.
HOPELESS = re.compile(
    r"Permission to \S+ denied|returned error: 40[13]|Authentication failed|could not read Username"
    r"|hook declined|protected branch|repository rule violations",
    re.IGNORECASE,
)


# What --remove may name: the reports of one pull request, or a known mistake of
# old workflows.  Nothing else can be taken off the site with it.
REMOVABLE = re.compile(rf"prs/(?:[0-9]+|{'|'.join(KNOWN_LEFTOVERS)})")


class PublishError(Exception):
    """Nothing was published, and somebody should know why."""


@dataclass
class Result:
    commit: str | None  # None: the branch had exactly this content already
    files: int  # 0: there was no report, and an older one was to be removed
    rejected: int = 0
    removed: tuple[str, ...] = ()  # folders of closed pull requests, such as prs/12


# --- what is published, and where ---------------------------------------------


def parse_target(text: str) -> list[bytes]:
    """The folders that lead to the target; an empty list for the whole site.

    The whole site has to be asked for with a dot.  An empty target is refused,
    because it is what an expression in a workflow gives when something is
    missing, and a clean publish to the whole site removes everything else."""
    if text == ROOT:
        return []
    parts = text.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.lower() == ".git" or re.search(r"[\x00-\x1f\\]", part):
            raise PublishError(f"'{text}' is not a folder of the site. Use a path like prs/12/jacoco, or . for the whole site.")
    return [part.encode() for part in parts]


def parse_remove(text: str) -> list[str]:
    """The folders in the text, which has spaces between them.  They are folders of
    closed pull requests, as gh_pages_prune.py lists them."""
    folders = text.split()
    for folder in folders:
        if not REMOVABLE.fullmatch(folder):
            raise PublishError(f"'{folder}' is not the folder of a pull request, such as prs/12, so it cannot be removed.")
    return folders


def scan(folder: str) -> dict:
    """The files of a folder, as nested dictionaries: name -> path, or -> dict.
    Folders without files are left out, as git does not keep them."""
    found: dict = {}
    with os.scandir(os.fsencode(folder)) as entries:
        for entry in entries:
            mode = entry.stat(follow_symlinks=False).st_mode
            shown = os.fsdecode(entry.path)
            if entry.name.lower() == b".git" or b"\n" in entry.name:
                raise PublishError(f"The report has a file that cannot be published: {shown!r}")
            if stat.S_ISDIR(mode):
                inside = scan(shown)
                if inside:
                    found[entry.name] = inside
            elif stat.S_ISREG(mode):
                found[entry.name] = entry.path
            else:
                raise PublishError(f"The report has a symbolic link or a special file, which is not published: {shown!r}")
    return found


def _paths(files: dict) -> list[bytes]:
    paths: list[bytes] = []
    for value in files.values():
        paths += _paths(value) if isinstance(value, dict) else [value]
    return paths


def _with_blobs(files: dict, blobs: dict[bytes, str]) -> dict:
    return {
        name: _with_blobs(value, blobs) if isinstance(value, dict) else blobs[value] for name, value in files.items()
    }


# --- the branch -----------------------------------------------------------------


class Site(Branch):
    """The branch that the site is served from."""

    def push(self, commit: str) -> tuple[bool, str]:
        """Push the commit as the new tip, never forced.  Not a "thin" push: for
        that, git would first download the old version of every file that is
        replaced, only to send a smaller difference."""
        result = self._git("push", "--quiet", "--no-thin", "origin", f"{commit}:refs/heads/{self.branch}", check=False)
        return result.returncode == 0, result.stderr.decode(errors="replace").strip()

    def _mktree(self, entries: list[tuple[bytes, bytes]]) -> str:
        data = b"".join(head + b"\t" + name + b"\0" for head, name in entries)
        return self._git("mktree", "-z", "--missing", stdin=data).stdout.decode().strip()

    def store(self, files: dict) -> dict:
        """Add the files to the repository; the same dictionaries, with blobs for paths."""
        paths = _paths(files)
        result = self._git("hash-object", "-w", "--no-filters", "--stdin-paths", stdin=b"".join(p + b"\n" for p in paths))
        return _with_blobs(files, dict(zip(paths, result.stdout.decode().split(), strict=True)))

    def _list(self, tree: str | None) -> dict[bytes, bytes]:
        """name -> the part before the name, for each entry of a tree.  A tree
        that cannot be read is an error here: taking it for an empty one would
        remove what is in it from the site."""
        if tree is None:
            return {}
        entries = {}
        for record in self._git("ls-tree", "-z", tree).stdout.split(b"\0"):
            if record:
                head, name = record.split(b"\t", 1)
                entries[name] = head
        return entries

    def _put(self, tree: str | None, path: list[bytes], blobs: dict, clean: bool) -> str | None:
        """A copy of the tree with the files at the given path below it, or None
        if nothing is left: git has no empty folders."""
        entries = self._list(tree)
        if path:
            old = _subtree(entries, path[0])
            new = self._put(old, path[1:], blobs, clean)
            if new:
                entries[path[0]] = _tree(new)
            elif old:
                del entries[path[0]]
        else:
            if clean:
                entries = {}
            for name, value in blobs.items():
                if isinstance(value, dict):
                    entries[name] = _tree(self._put(_subtree(entries, name), [], value, False))
                else:
                    entries[name] = b"100644 blob " + value.encode()
        return self._mktree([(head, name) for name, head in entries.items()]) if entries else None

    def commit_with(self, tip: str | None, path: list[bytes], blobs: dict, clean: bool, message: str,
                    remove: list[str] | tuple[str, ...] = ()) -> str | None:
        """A new commit on top of tip with the files at the path, and without the
        folders to remove, or None if the branch is like that already.  Without
        files, a clean commit removes the folder at the path."""
        old = self._git("rev-parse", f"{tip}^{{tree}}").stdout.decode().strip() if tip else None
        if clean and not path:
            settings = {name: head for name, head in self._list(old).items() if name in KEEP_AT_ROOT}
            blobs = {**{name: head.split()[2].decode() for name, head in settings.items()}, **blobs}
        new = old
        for folder in remove:
            new = self._put(new, folder.encode().split(b"/"), {}, True)
        new = self._put(new, path, blobs, clean)
        if new is None and old:
            new = self._mktree([])  # the folder was all there was on the branch
        if new == old:
            return None
        if old:
            self._check_only_changes(old, new, path, clean, remove)
        parent = ["-p", tip] if tip else []
        return self._git("commit-tree", new, *parent, "-m", message).stdout.decode().strip()

    def _check_only_changes(self, old: str, new: str, path: list[bytes], clean: bool, remove: list[str] | tuple[str, ...]) -> None:
        """Stop before the push if anything else has changed than what was asked for.
        When the target is the whole site, any file can change, but with --keep no
        other file may be gone than those in the folders to remove."""
        if clean and not path:
            return
        target = b"/".join(path) + b"/"
        going = tuple(folder.encode() + b"/" for folder in remove)
        kind = [] if path else ["--diff-filter=D"]
        changed = self._git("diff-tree", "-r", "-z", "--no-renames", "--name-only", *kind, old, new).stdout.split(b"\0")
        for name in filter(None, changed):
            if name.startswith(going):
                continue
            # A file that stood where a folder has to be is replaced by it.
            if path and (name.startswith(target) or target.startswith(name + b"/")):
                continue
            if not path and self._git("cat-file", "-e", f"{new}:{os.fsdecode(name)}", check=False).returncode == 0:
                continue
            where = f"outside of {target[:-1]!r}" if path else "not part of what is published"
            raise PublishError(f"This would change {name!r}, which is {where}. Nothing was published.")


def _tree(oid: str) -> bytes:
    return b"040000 tree " + oid.encode()


def _subtree(entries: dict[bytes, bytes], name: bytes) -> str | None:
    """The tree with that name, or None if there is none, or it is a file."""
    head = entries.get(name, b"").split()
    return head[2].decode() if len(head) == 3 and head[1] == b"tree" else None


def publish(
    site: Site,
    folder: str,
    target: str,
    message: str,
    clean: bool = True,
    remove_if_empty: bool = False,
    remove: list[str] | tuple[str, ...] = (),
    attempts: int = 10,
    sleep: Callable[[float], None] = time.sleep,
    wait: Callable[[], float] = lambda: random.uniform(1, 6),
) -> Result | None:
    """Publish the folder; None if there is nothing in it, and nothing was removed.
    The folders to remove go in the same commit; without one, they stay for the next run."""
    path = parse_target(target)
    if remove_if_empty and not (path and clean):
        raise PublishError("Only a folder of the site can be removed when there is no report, and not together with --keep.")
    folder = os.path.abspath(folder)  # git runs in the folder of the site, not in this one
    files = scan(folder) if os.path.isdir(folder) else {}
    if not files and not remove_if_empty:
        return None
    count = len(_paths(files))
    blobs = site.store(files) if files else {}
    for attempt in range(1, attempts + 1):
        reason = ""
        try:
            tip = site.tip()
            there = {f"prs/{name}" for name in site.folders(tip)} if tip and remove else set()
            going = tuple(folder for folder in remove if folder in there)
            commit = site.commit_with(tip, path, blobs, clean, message, going)
            if commit is None:
                return Result(None, count, attempt - 1) if files else None
            pushed, reason = site.push(commit)
            if pushed:
                return Result(commit, count, attempt - 1, going)
        except RuntimeError as error:  # git failed, for example because GitHub did not answer
            reason = str(error)
        if HOPELESS.search(reason):
            raise PublishError(f"GitHub refused the push, and trying again would not help: {_why(reason)}")
        print(f"Attempt {attempt} of {attempts} did not work ({_why(reason)}).", flush=True)
        if attempt < attempts:
            sleep(wait())
    raise PublishError(f"None of the {attempts} attempts worked. Nothing was published.")


def _why(stderr: str) -> str:
    """The line of git's output that says why it failed."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in lines:
        if "rejected" in line or line.startswith(("error:", "fatal:")):
            return line
    return lines[-1] if lines else "no reason given"


# --- the summary ----------------------------------------------------------------
#
# GitHub shows it on the page of the run, under the jobs.  Its readers are
# students, for many of whom this is the first CI/CD pipeline they see, so it
# also explains how the workflows work together.  Keep it short and in plain words.

HOW_IT_WORKS = """
<details>
<summary><b>New here? How this got onto the website, and how the workflows fit together</b></summary>

```text
 a push, or a       one workflow for       result saved as        branch            website
 pull request  -->  each task         -->  an "artifact"     -->  gh-pages     -->  (GitHub Pages)
                    (all at once)          (the first job)        (this job)
```

1. **Something changed.** GitHub looks in the folder `.github/workflows` and starts each workflow whose `on:` part matches, for example a push that changes files in `src`. Each workflow has one task, and they run at the same time, each on a computer of its own.
2. **The first job did the work**, and saved the result as an *artifact*: files that GitHub keeps with the run, so that another job can use them.
3. **This job published it.** It added the files to the branch `gh-pages`, which holds the project's website and not its source code.
4. **GitHub Pages turns that branch into a website.** {index}
5. **On a pull request, `00 - All Checks Pass` comes last.** It waits for all the other checks, and is green only when all of them are.

**Why two jobs, and not one?** In most workflows, the first job runs the code of the pull request, and of every package that the project uses. If one of those packages were malicious, it could do anything that the job is allowed to do. So that job is only allowed to *read* the repository. This job is allowed to write to it, but runs none of that code. This is called the *principle of least privilege*.

**Why does this job sometimes wait?** Many workflows finish at about the same time, and all of them write to the one branch `gh-pages`. They take turns, so that they don't get in each other's way.

</details>
"""


INDEX = "index.html"  # what a web server shows for the address of a folder


def site_url(repo: str, target: str = ROOT) -> str:
    owner, name = repo.split("/", 1)
    path = "" if target == ROOT else quote(target) + "/"
    return f"https://{owner.lower()}.github.io/{name}/{path}"


def summary(repo: str, branch: str, target: str, result: Result | None, error: str = "",
            name: str = "", about: str = "", build_result: str = "", page: str = INDEX, has_page: bool = True) -> str:
    """What happened, for the page of the run.  has_page is false when the report
    does not have the page that a reader would open first."""
    name = name or ("the site" if target == ROOT else target)
    live = branch == "gh-pages"  # the tests of this repository publish to other branches
    where = site_url(repo, target) + ("" if page == INDEX else quote(page)) if live else f"https://github.com/{repo}/tree/{branch}"
    red = build_result == "failure"
    readable = bool(result and result.files and has_page)
    if error:
        lines = [
            f"## ⚠️ Not published: {name}", "",
            "The report was made, but it could not be put on the website. **This is a problem with the publishing, "
            "not with your code.**", "",
            f"> {error}", "",
            "Try *Re-run jobs* → *Re-run failed jobs*, at the top right of this page. If it fails again, tell the course staff.",
        ]
    elif result is None or not result.files:
        lines = [
            f"## Nothing to publish: {name}", "",
            "This run made nothing to publish, so the website was left as it was." if result is None else
            "This run made no report. The report of an earlier run was taken off the website, because it no longer "
            "fits the code.",
        ]
        if not red:
            lines[-1] += " That is normal when the change has nothing that this workflow looks at."
    elif not has_page:
        lines = [
            f"## No report: {name}", "",
            "This run stopped before it wrote a report, so there is nothing to read. The website's "
            f"[index page]({site_url(repo)}) shows that too.",
        ]
    else:
        whole = target == ROOT
        lines = [f"## {'🌐' if whole else '📄'} {name}", "", f"**{'Open the website' if whole else 'Read the report'}: <{where}>**", ""]
        if result.commit is None:
            lines.append(f"The {'website' if whole else 'report'} is the same as the one that was there already, "
                         "so nothing had to be changed.")
        else:
            lines.append(f"{result.files} files were published, in [this commit](https://github.com/{repo}/commit/{result.commit}). "
                         "It can take a minute or two until the website shows them.")
        if result.removed:
            lines += ["", "The same commit took the reports of closed pull requests off the website: "
                      + ", ".join(f"`{folder}`" for folder in result.removed) + "."]
        if about:
            lines += ["", about]
    if red:
        lines += [
            "", "**❌ The job before this one failed, and that is why this run is red.** "
            + ("The report is published anyway, because it can help you to find out why. " if readable else "")
            + "To see what went wrong, click that job at the left of this page, and open the step with the red cross.",
        ]
    index = f"Its [index page]({site_url(repo)}) has links to the reports of `main` and of every open pull request."
    return "\n".join(lines) + "\n" + HOW_IT_WORKS.replace("{index}", index)


def _commit_message(target: str, environ: dict, remove: list[str] | tuple[str, ...] = ()) -> str:
    what = "the site" if target == ROOT else target
    lines = [f"Publish {what}"]
    if remove:
        lines += ["", f"Removes the reports of closed pull requests: {', '.join(remove)}"]
    if environ.get("GITHUB_RUN_ID"):
        lines += ["", f"Run: {environ['GITHUB_SERVER_URL']}/{environ['GITHUB_REPOSITORY']}/actions/runs/{environ['GITHUB_RUN_ID']}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish a folder to gh-pages, in one commit.")
    parser.add_argument("--repo", required=True, help="owner/name, e.g. ucsb-cs156/proj-dining")
    parser.add_argument("--branch", default="gh-pages")
    parser.add_argument("--folder", required=True, help="the folder on this machine")
    parser.add_argument("--target", required=True, help="where it goes on the site, e.g. prs/12/jacoco; . for the whole site")
    parser.add_argument("--keep", action="store_true", help="do not remove files that are only on the branch")
    parser.add_argument("--remove-if-empty", action="store_true", help="when there is no report, remove the old one")
    parser.add_argument("--remove", default="", help="folders of closed pull requests to take off the site in the same "
                        "commit, with spaces between them, e.g. 'prs/12 prs/13'")
    parser.add_argument("--attempts", type=int, default=10)
    parser.add_argument("--name", default="", help="what the summary calls the report")
    parser.add_argument("--about", default="", help="a sentence for the summary: what the report shows")
    parser.add_argument("--page", default=INDEX, help="the page of the report that a reader opens first")
    parser.add_argument("--build-result", default="", help="how the job that made the report ended: success, failure, ...")
    parser.add_argument("--remote-url", help="default: https://github.com/<repo>.git")
    args = parser.parse_args(argv)

    remote = args.remote_url or f"https://github.com/{args.repo}.git"
    started = time.monotonic()
    result, problem = None, ""
    try:
        with tempfile.TemporaryDirectory() as scratch:
            site = Site(remote, args.branch, scratch, os.environ.get("GH_TOKEN"))
            remove = parse_remove(args.remove)
            result = publish(site, args.folder, args.target, _commit_message(args.target, dict(os.environ), remove),
                             clean=not args.keep, remove_if_empty=args.remove_if_empty, remove=remove, attempts=args.attempts)
    except (PublishError, RuntimeError) as error:
        problem = str(error)

    took = f"{time.monotonic() - started:.1f} s"
    if problem:
        print(f"::error title=Not published::{problem}")
    elif result is None:
        print(f"::notice title=Nothing to publish::This run has no files for {args.target}; {args.branch} was left as it is.")
    elif not result.files:
        print(f"::notice title=No report::This run has no files for {args.target}; the older ones were removed from {args.branch}.")
    elif result.commit is None:
        print(f"{args.target} on {args.branch} has these {result.files} files already ({took}).")
    else:
        print(f"Published {result.files} files to {args.target} on {args.branch} in commit {result.commit} "
              f"({took}, {result.rejected} attempt(s) had to be repeated).")
        if result.removed:
            print(f"Removed in the same commit: {' '.join(result.removed)}")

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(summary(args.repo, args.branch, args.target, result, problem,
                                 args.name, args.about, args.build_result, args.page,
                                 args.target == ROOT or os.path.isfile(os.path.join(args.folder, args.page))))
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
