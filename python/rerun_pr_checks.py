#!/usr/bin/env python3
"""
Re-run the finished GitHub Actions workflow runs of a pull request.

Used by .github/workflows/08-rerun-pr-checks.yml; see that file for the use
case and the caveats (ucsb-cs156/workflows#60).

Given the URL of a pull request in a course repository, this script

  1. looks up the pull request and stops if it is closed or merged,
  2. lists the workflow runs for its head commit, keeps the ones that the pull
     request triggered, and of those the most recent run of each workflow,
  3. decides for each run what to do (the rules are in decide()),
  4. re-runs ALL jobs of the selected runs, and the "all checks pass" workflow
     last, after the others have started,
  5. writes a table of what it did to the job summary.

Only a full re-run picks up the current @main version of a reusable workflow,
so this never uses "re-run failed jobs".

The script talks to GitHub through the gh command, which reads its token from
the GH_TOKEN environment variable.

Usage:

    GH_TOKEN=... python3 python/rerun_pr_checks.py \\
        --pr-url https://github.com/ucsb-cs156/proj-dining/pull/194 \\
        --which "all finished" --exclude chromatic --dry-run
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Iterable

# Owners this script may act on: the course organization and the per-term ones.
ALLOWED_OWNER = re.compile(r"^ucsb-cs156(-[A-Za-z0-9-]+)?$", re.IGNORECASE)

PR_URL = re.compile(
    r"^https://github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+)/pull/(?P<number>\d+)(?:[/?#].*)?$"
)

WHICH_ALL = "all finished"
WHICH_FAILED = "failed or cancelled only"
WHICH_CHOICES = (WHICH_ALL, WHICH_FAILED)

# Events that mean "this run was triggered by the pull request".  A run on
# main for the same commit (a push, a deployment) must never be picked up.
PR_EVENTS = ("pull_request", "pull_request_target")

# Conclusions that count as "it succeeded" for WHICH_FAILED.
SUCCEEDED = ("success", "skipped", "neutral")

# GitHub refuses to re-run a workflow run older than this.
MAX_AGE = dt.timedelta(days=30)

RERUN = "re-run"
LEFT_RUNNING = "left running"
EXCLUDED = "excluded"
SKIPPED_SUCCEEDED = "skipped, because it succeeded"
TOO_OLD = "cannot be re-run: older than 30 days"
FAILED_TO_RERUN = "could not be re-run"


class UsageError(Exception):
    """A problem with the request itself; reported without a traceback."""


@dataclass
class Decision:
    run: dict
    action: str
    note: str = ""

    @property
    def name(self) -> str:
        return workflow_name(self.run)

    @property
    def previous(self) -> str:
        if self.run.get("status") != "completed":
            return self.run.get("status") or "unknown"
        return self.run.get("conclusion") or "unknown"


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Return (owner, repo, number) for a pull request URL.

    Raises UsageError if the URL is not one, or if the owner is not one of the
    course organizations."""
    match = PR_URL.match((url or "").strip())
    if not match:
        raise UsageError(
            f"Not a pull request URL: <{url}>. Expected the form "
            "https://github.com/ucsb-cs156/proj-dining/pull/194"
        )
    owner, repo, number = match["owner"], match["repo"], int(match["number"])
    if not ALLOWED_OWNER.match(owner):
        raise UsageError(
            f"This workflow only acts on repositories of ucsb-cs156 and ucsb-cs156-*, not of '{owner}'."
        )
    return owner, repo, number


def workflow_name(run: dict) -> str:
    return run.get("name") or workflow_file(run) or f"run {run.get('id')}"


def workflow_file(run: dict) -> str:
    """File name of the run's workflow, e.g. 55-chromatic-pr.yml."""
    return (run.get("path") or "").split("@")[0].rsplit("/", 1)[-1]


def is_gate(run: dict) -> bool:
    """True for the workflow that waits for all other checks and reports on them."""
    return workflow_file(run).startswith("00-all-checks-pass") or bool(
        re.search(r"all[ -]checks[ -]pass", run.get("name") or "", re.IGNORECASE)
    )


def select_runs(runs: Iterable[dict], pr_number: int) -> list[dict]:
    """Keep the runs that the pull request triggered, and of those the most
    recent run of each workflow."""
    latest: dict[object, dict] = {}
    for run in runs:
        if run.get("event") not in PR_EVENTS:
            continue
        # Runs for pull requests from forks list no pull requests; keep those.
        numbers = [pr.get("number") for pr in run.get("pull_requests") or []]
        if numbers and pr_number not in numbers:
            continue
        key = run.get("workflow_id") or run.get("path") or run.get("name")
        seen = latest.get(key)
        if seen is None or _newer(run, seen):
            latest[key] = run
    return sorted(latest.values(), key=lambda run: workflow_name(run).lower())


def _newer(run: dict, other: dict) -> bool:
    return (run.get("created_at") or "", run.get("id") or 0) > (
        other.get("created_at") or "",
        other.get("id") or 0,
    )


def compile_exclude(pattern: str) -> re.Pattern | None:
    pattern = (pattern or "").strip()
    if not pattern:
        return None
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as error:
        raise UsageError(f"The exclude pattern '{pattern}' is not a valid regular expression: {error}")


def decide(run: dict, which: str, exclude: re.Pattern | None, now: dt.datetime) -> Decision:
    """What to do with one run.  The order of the rules matters."""
    if run.get("status") != "completed":
        return Decision(run, LEFT_RUNNING, "it has not finished")
    if exclude is not None and (exclude.search(workflow_name(run)) or exclude.search(workflow_file(run))):
        return Decision(run, EXCLUDED, f"its name matches '{exclude.pattern}'")
    if which == WHICH_FAILED and run.get("conclusion") in SUCCEEDED:
        return Decision(run, SKIPPED_SUCCEEDED)
    created = _parse_time(run.get("created_at"))
    if created is not None and now - created > MAX_AGE:
        return Decision(run, TOO_OLD, f"it is from {created.date().isoformat()}")
    return Decision(run, RERUN)


def _parse_time(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def plan(
    runs: Iterable[dict],
    pr_number: int,
    which: str,
    exclude: re.Pattern | None,
    now: dt.datetime,
) -> list[Decision]:
    """Decide for every run of the pull request, in the order in which to act:
    the "all checks pass" workflow comes last.

    That workflow reads the results of the others.  When any other run is
    re-run, its verdict is out of date, so it is re-run as well even if it
    succeeded, unless it is excluded, still running, or too old."""
    if which not in WHICH_CHOICES:
        raise UsageError(f"'which' must be one of: {', '.join(WHICH_CHOICES)}")
    selected = select_runs(runs, pr_number)
    others = [decide(run, which, exclude, now) for run in selected if not is_gate(run)]
    gates = [decide(run, which, exclude, now) for run in selected if is_gate(run)]
    if any(decision.action == RERUN for decision in others):
        for decision in gates:
            if decision.action == SKIPPED_SUCCEEDED:
                decision.action = RERUN
                decision.note = "its verdict depends on the runs that are re-run"
    return others + gates


class GitHub:
    """The few GitHub API calls this script needs, through the gh command."""

    def __init__(self, owner: str, repo: str):
        self.base = f"repos/{owner}/{repo}"

    def _gh(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["gh", "api", *args], capture_output=True, text=True)

    def pull_request(self, number: int) -> dict:
        result = self._gh(f"{self.base}/pulls/{number}")
        if result.returncode != 0:
            raise UsageError(
                f"Could not read pull request {number} of {self.base[6:]}: {_message(result)}. "
                "Check the URL, and that the PAT secret can read that repository."
            )
        return json.loads(result.stdout)

    def runs_for_commit(self, sha: str) -> list[dict]:
        result = self._gh(
            "--paginate",
            f"{self.base}/actions/runs?head_sha={sha}&per_page=100",
            "--jq",
            ".workflow_runs[]",
        )
        if result.returncode != 0:
            raise UsageError(f"Could not list the workflow runs for commit {sha}: {_message(result)}")
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    def rerun(self, run_id: int) -> tuple[bool, str]:
        """Re-run all jobs of a run.  Returns (ok, message)."""
        result = self._gh("--method", "POST", f"{self.base}/actions/runs/{run_id}/rerun")
        return result.returncode == 0, "" if result.returncode == 0 else _message(result)

    def run(self, run_id: int) -> dict:
        result = self._gh(f"{self.base}/actions/runs/{run_id}")
        return json.loads(result.stdout) if result.returncode == 0 else {}


def _message(result: subprocess.CompletedProcess) -> str:
    """The reason gh or GitHub gave for a failed call."""
    try:
        return json.loads(result.stdout).get("message") or result.stderr.strip()
    except (ValueError, AttributeError):
        return (result.stderr or result.stdout).strip() or f"gh exited with {result.returncode}"


def already_running(message: str) -> bool:
    """True if GitHub refused a re-run because the run has started again."""
    return bool(re.search(r"already running|in progress|has not (yet )?completed", message, re.IGNORECASE))


def too_old(message: str) -> bool:
    """True if GitHub refused a re-run because of the run's age."""
    return bool(re.search(r"over a month ago|more than 30 days|too old", message, re.IGNORECASE))


def execute(
    decisions: list[Decision],
    github,
    dry_run: bool,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: int = 90,
) -> None:
    """Carry out the plan, changing each decision to say what happened."""
    if dry_run:
        for decision in decisions:
            if decision.action == RERUN:
                decision.action = f"would {RERUN}"
        return

    started: list[Decision] = []
    for decision in decisions:
        if decision.action != RERUN:
            continue
        if is_gate(decision.run) and started:
            _wait_until_started(started, github, sleep, wait_seconds)
        ok, message = github.rerun(decision.run["id"])
        if ok:
            started.append(decision)
        elif already_running(message):
            decision.action, decision.note = LEFT_RUNNING, "it started again in the meantime"
        elif too_old(message):
            decision.action, decision.note = TOO_OLD, ""
        else:
            decision.action, decision.note = FAILED_TO_RERUN, message


def _wait_until_started(started: list[Decision], github, sleep, wait_seconds: int) -> None:
    """Wait until the re-runs that were requested are under way, so that the
    "all checks pass" workflow does not read the results of the earlier attempt."""
    waited = 0
    pending = list(started)
    while pending and waited < wait_seconds:
        still = []
        for decision in pending:
            now = github.run(decision.run["id"])
            under_way = now.get("status") not in (None, "completed") or (
                now.get("run_attempt") or 0
            ) > (decision.run.get("run_attempt") or 0)
            if not under_way:
                still.append(decision)
        pending = still
        if pending:
            sleep(5)
            waited += 5
    # GitHub resets the check runs of a commit a moment after the run itself.
    sleep(10)


def summary(pr_url: str, pr: dict, decisions: list[Decision], which: str, exclude: str, dry_run: bool) -> str:
    """The job summary, as Markdown."""
    lines = [
        f"## {'Dry run: what would be re-run' if dry_run else 'Re-run of the checks'} for [{pr_url}]({pr_url})",
        "",
        f"- Pull request: {pr.get('title', '')} (branch `{(pr.get('head') or {}).get('ref', '?')}`, "
        f"commit `{((pr.get('head') or {}).get('sha') or '?')[:9]}`)",
        f"- Which runs: {which}",
        f"- Excluded: {'`' + exclude + '`' if exclude else 'nothing'}",
        "",
    ]
    if not decisions:
        lines.append("No workflow run was triggered by this pull request for its current commit.")
        return "\n".join(lines) + "\n"
    lines += ["| Workflow | Previous result | What was done |", "|---|---|---|"]
    for decision in decisions:
        done = decision.action + (f" ({decision.note})" if decision.note else "")
        link = decision.run.get("html_url")
        name = f"[{decision.name}]({link})" if link else decision.name
        lines.append(f"| {name} | {decision.previous} | {done} |")
    counted = sum(decision.action in (RERUN, f"would {RERUN}") for decision in decisions)
    lines += ["", f"{counted} of {len(decisions)} workflow runs {'would be' if dry_run else 'were'} re-run."]
    if not dry_run and counted:
        lines.append(
            "A re-run uses the same commit as before; it does not include what has been merged to main since."
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, github_factory=GitHub) -> int:
    parser = argparse.ArgumentParser(description="Re-run the finished workflow runs of a pull request.")
    parser.add_argument("--pr-url", required=True)
    parser.add_argument("--which", default=WHICH_ALL, choices=WHICH_CHOICES)
    parser.add_argument("--exclude", default="chromatic", help="regular expression; empty excludes nothing")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    try:
        owner, repo, number = parse_pr_url(args.pr_url)
        exclude = compile_exclude(args.exclude)
        github = github_factory(owner, repo)
        pr = github.pull_request(number)
        if pr.get("state") != "open":
            raise UsageError(
                f"Pull request {number} is {'merged' if pr.get('merged') else 'closed'}; "
                "only the checks of an open pull request are re-run."
            )
        runs = github.runs_for_commit(pr["head"]["sha"])
        decisions = plan(runs, number, args.which, exclude, dt.datetime.now(dt.timezone.utc))
        execute(decisions, github, args.dry_run)
    except UsageError as error:
        print(f"::error::{error}")
        return 2

    text = summary(args.pr_url, pr, decisions, args.which, (args.exclude or "").strip(), args.dry_run)
    print(text)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(text)

    failed = [decision for decision in decisions if decision.action == FAILED_TO_RERUN]
    for decision in failed:
        print(f"::error::{decision.name} could not be re-run: {decision.note}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
