#!/usr/bin/env python3
"""
List the GitHub Actions workflows of a repo that run on pushes to main.

The index page of a project repo's GitHub Pages site has a section "Status of
main" with one badge per such workflow: the result of its last run on main
(ucsb-cs156/workflows#93).  A workflow that only runs for pull requests, by
hand, or for tags is left out, because its badge for main would only ever say
"no status".  Workflows 01 and 04 run this script on the .github/workflows
folder of main, and put its output into the site's _config.yml.

A workflow runs on a push to main when its "on:" has "push", and

  * "push" has no "branches", "branches-ignore", "tags" or "tags-ignore"
    (a "paths" filter alone still counts: the workflow runs for some pushes);
  * or "branches" has a pattern that matches main (and no later "!pattern"
    excludes it again);
  * or "branches-ignore" has no pattern that matches main.

A workflow whose jobs all call a reusable workflow in PULL_REQUEST_ONLY is
left out too: it starts on pushes to main, but its job is skipped there, and
GitHub's badge for a skipped run says "no status".

"push" with only "tags" or "tags-ignore" runs for tags only.  The patterns are
GitHub's: * matches anything but a slash, ** anything, ? and + make the
character before them optional or repeatable, and [...] is a character class.

The YAML is read by Ruby (Psych, Ruby 3 or later), which is on every GitHub
runner, so that the script needs nothing installed.  YAML 1.1 reads the key
"on" as true; that is taken care of.  If ruby fails, nothing is listed, with a
warning.

Usage:

    python3 main_workflows.py <folder with the workflow files> [--branch main]

Prints a JSON list of {"file": ..., "name": ...}, sorted by file name.  A file
that cannot be read is left out, with a warning for the log of the run.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# Reads each file given on the command line, and prints one JSON object
# {"file": <name>, "workflow": <the parsed YAML>} or {"file": ..., "error": ...}
# per line.  safe_load refuses anything but plain data; aliases are allowed,
# since GitHub Actions accepts YAML anchors.
RUBY_READER = r"""
ARGV.each do |path|
  begin
    data = YAML.safe_load(File.read(path), aliases: true)
    puts JSON.generate({ "file" => File.basename(path), "workflow" => data })
  rescue StandardError, Psych::Exception => e
    puts JSON.generate({ "file" => File.basename(path), "error" => e.message.lines.first.to_s.strip })
  end
end
"""


# Reusable workflows of ucsb-cs156/workflows whose jobs run for pull requests
# only.  00 is the gate "All Checks Pass": its wrappers also start it on pushes
# to main, where its job is skipped.
PULL_REQUEST_ONLY = ("ucsb-cs156/workflows/.github/workflows/00-all-checks-pass.yml",)


def read_workflows(folder: Path) -> list[dict]:
    """Parse every .yml and .yaml file of the folder; see RUBY_READER."""
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix in (".yml", ".yaml"))
    if not files:
        return []
    result = subprocess.run(
        ["ruby", "-ryaml", "-rjson", "-e", RUBY_READER, *map(str, files)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def triggers(workflow) -> object:
    """The "on:" of a parsed workflow.  JSON has turned YAML 1.1's true into "true"."""
    if not isinstance(workflow, dict):
        return None
    if "on" in workflow:
        return workflow["on"]
    return workflow.get("true")


def pattern_matches(pattern: str, branch: str) -> bool:
    """Whether one of GitHub's branch filter patterns (without a leading !) matches the branch."""
    regex = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            regex.append(".*")
            i += 2
        elif c == "*":
            regex.append("[^/]*")
            i += 1
        elif c in "?+":
            regex.append(c)  # applies to the character before it
            i += 1
        elif c == "[" and "]" in pattern[i + 1:]:
            end = pattern.index("]", i + 1)
            regex.append(pattern[i:end + 1])
            i = end + 1
        else:
            regex.append(re.escape(c))
            i += 1
    try:
        return re.fullmatch("".join(regex), branch) is not None
    except re.error:
        return False


def as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def branches_match(patterns: list[str], branch: str) -> bool:
    """GitHub reads the patterns in order; a later !pattern can exclude a branch again."""
    matched = False
    for pattern in patterns:
        if pattern.startswith("!"):
            if pattern_matches(pattern[1:], branch):
                matched = False
        elif pattern_matches(pattern, branch):
            matched = True
    return matched


def runs_on_push_to(on, branch: str = "main") -> bool:
    """Whether a workflow with this "on:" runs for (some) pushes to the branch."""
    if isinstance(on, str):
        return on == "push"
    if isinstance(on, list):
        return "push" in on
    if not isinstance(on, dict) or "push" not in on:
        return False
    push = on["push"]
    if push is None:
        return True
    if not isinstance(push, dict):
        return False
    if "branches" in push:
        return branches_match(as_list(push["branches"]), branch)
    if "branches-ignore" in push:
        return not any(pattern_matches(p, branch) for p in as_list(push["branches-ignore"]))
    if "tags" in push or "tags-ignore" in push:
        return False
    return True


def only_calls_pull_request_workflows(workflow: dict) -> bool:
    """Whether every job of the workflow calls a reusable workflow in PULL_REQUEST_ONLY."""
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return False
    return all(
        isinstance(job, dict) and str(job.get("uses", "")).split("@")[0] in PULL_REQUEST_ONLY
        for job in jobs.values()
    )


def main_workflows(parsed: list[dict], branch: str = "main", warn=print) -> list[dict]:
    """The {"file", "name"} of each parsed workflow that runs on pushes to the branch."""
    found = []
    for entry in parsed:
        if "error" in entry:
            warn(f"::warning::{entry['file']} could not be read, so it is not listed: {entry['error']}")
            continue
        workflow = entry.get("workflow")
        if not runs_on_push_to(triggers(workflow), branch) or only_calls_pull_request_workflows(workflow):
            continue
        name = workflow.get("name") if isinstance(workflow.get("name"), str) else None
        found.append({"file": entry["file"], "name": name or f".github/workflows/{entry['file']}"})
    return sorted(found, key=lambda w: w["file"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path, help="the .github/workflows folder")
    parser.add_argument("--branch", default="main")
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        print(f"::warning::{args.folder} is not a folder; no workflows are listed.", file=sys.stderr)
        print("[]")
        return 0
    try:
        parsed = read_workflows(args.folder)
    except (OSError, subprocess.CalledProcessError) as e:
        detail = getattr(e, "stderr", None) or str(e)
        print(f"::warning::The workflow files could not be read with ruby, so none are listed: {detail.strip()}",
              file=sys.stderr)
        print("[]")
        return 0
    found = main_workflows(parsed, args.branch, warn=lambda message: print(message, file=sys.stderr))
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
