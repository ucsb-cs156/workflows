#!/usr/bin/env python3
"""
Make the report on the running times of the CI/CD workflows in the client repos.

Workflow 130 runs this script and publishes the page at
https://ucsb-cs156.github.io/workflows/ (ucsb-cs156/workflows#146).  The page has one
table, with a row for each workflow in each client repo: the time limits, and the
shortest, longest and average running time in the last 30 days.

Where the numbers come from:

  * The time limit in this repo is the default of the input TIMEOUT of the shared
    workflow, from the files next to this script.
  * The time limit in a client repo is the TIMEOUT that its wrapper passes to the
    shared workflow.  If the repo has a copy of the workflow of its own, it is the
    timeout-minutes of the jobs in that copy; the longest, if there are several.
  * The running time of a run is that of the job that does the work, which is the job
    that the limit applies to.  The job that publishes the report does not count.  When
    a workflow splits its work over several jobs, the longest of them counts.

Which runs count: every run that finished, whether it passed or failed.  A run that was
cancelled says nothing about how long the work takes, so it does not count, except when
GitHub stopped it because it reached the time limit.  When a run was started again, its
last attempt counts.

One wrapper can call several shared workflows: in the client repos, the file for 13 calls
14 too.  Their jobs are told apart by the first part of their names.

The script only reads public data, with gh and the token in GH_TOKEN.

Usage:

    GH_TOKEN=... python3 running_times.py --output site
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from main_workflows import read_workflows, triggers

ORG = "ucsb-cs156"
# The same list is in CLAUDE.md and in workflow 124; a unit test compares the three.
CLIENTS = (
    "proj-citelines",
    "proj-courses",
    "proj-dining",
    "proj-dining-caching-proxy",
    "proj-frontiers",
    "proj-happycows",
    "proj-scaffold",
    "proj-ta-apply",
)
WORKFLOWS = ("12", "13", "14", "32", "33", "34", "41")
DAYS = 30

SHARED = re.compile(rf"{ORG}/workflows/\.github/workflows/(\d+)-[^@]+@")
OUT_OF_TIME = "exceeded the maximum execution time"


def number_of(file: str) -> str:
    """The number at the start of the name of a workflow file, such as 12."""
    match = re.match(r"(\d+)-", file)
    return match.group(1) if match else ""


# --- time limits, from the workflow files ---------------------------------------


@dataclass
class Shared:
    """A workflow of this repo."""

    file: str
    limit: object  # minutes, or None if the file does not say


@dataclass
class Wrapper:
    """How a client repo runs one of the workflows."""

    file: str
    limit: object = None  # minutes, or None: the default of this repo applies
    own_copy: bool = False
    # Name of a job in this file -> the number of the shared workflow that it calls.
    calls: dict[str, str] = field(default_factory=dict)


def shared_workflows(parsed: list[dict]) -> dict[str, Shared]:
    """number -> the workflow of this repo with that number."""
    found = {}
    for entry in parsed:
        number = number_of(entry["file"])
        if number not in WORKFLOWS or "workflow" not in entry:
            continue
        on = triggers(entry["workflow"])
        call = on.get("workflow_call") if isinstance(on, dict) else None
        inputs = (call or {}).get("inputs") or {}
        found[number] = Shared(entry["file"], (inputs.get("TIMEOUT") or {}).get("default"))
    return found


def wrappers(parsed: list[dict]) -> dict[str, Wrapper]:
    """number -> how a client repo runs the workflow with that number."""
    found: dict[str, Wrapper] = {}
    for entry in parsed:
        own_number = number_of(entry["file"])
        jobs = (entry.get("workflow") or {}).get("jobs")
        if own_number not in WORKFLOWS or not isinstance(jobs, dict):
            continue
        calls: dict[str, str] = {}
        limits = []
        for key, job in jobs.items():
            call = SHARED.match(str(job.get("uses", "")))
            if call:
                calls[str(job.get("name") or key)] = call.group(1)
                found[call.group(1)] = Wrapper(entry["file"], (job.get("with") or {}).get("TIMEOUT"))
            elif job.get("timeout-minutes") is not None:
                limits.append(job["timeout-minutes"])
        if own_number not in calls.values():
            numbers = [limit for limit in limits if isinstance(limit, (int, float))]
            found[own_number] = Wrapper(entry["file"], max(numbers) if numbers else next(iter(limits), None), own_copy=True)
        for number in {own_number, *calls.values()} & found.keys():
            found[number].calls = calls
    return found


# --- running times, from the runs --------------------------------------------------


@dataclass
class Times:
    seconds: list[float] = field(default_factory=list)
    out_of_time: int = 0  # how many of them were stopped at the time limit

    @property
    def count(self) -> int:
        return len(self.seconds)


def _time(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def workflow_of_job(job: str, file: str, calls: dict[str, str]) -> str:
    """The number of the workflow that a job belongs to.  A job of a shared workflow is
    called "<job of the wrapper> / <job of the shared workflow>".  Any other job, for
    example one from before the repo used the shared workflow, belongs to the file."""
    return calls.get(job.split(" / ")[0], number_of(file))


def measure(runs: list[dict], file: str, calls: dict[str, str]) -> dict[str, Times]:
    """number of the workflow -> the times of its runs, for the runs of one file."""
    result: dict[str, Times] = {}
    for run in runs:
        jobs: dict[str, list[dict]] = {}
        for job in run["checkSuite"]["checkRuns"]["nodes"]:
            if job["conclusion"] != "SKIPPED" and "publish" not in job["name"].lower():
                jobs.setdefault(workflow_of_job(job["name"], file, calls), []).append(job)
        for number, group in jobs.items():
            if any(job["status"] != "COMPLETED" or not job["startedAt"] or not job["completedAt"] for job in group):
                continue  # still running
            late = any(OUT_OF_TIME in note["message"] for job in group for note in job["annotations"]["nodes"])
            if not late and any(job["conclusion"] not in ("SUCCESS", "FAILURE") for job in group):
                continue
            times = result.setdefault(number, Times())
            times.seconds.append(max((_time(job["completedAt"]) - _time(job["startedAt"])).total_seconds() for job in group))
            times.out_of_time += late
    return result


# --- GitHub ---------------------------------------------------------------------------


def gh(*args: str, attempts: int = 4, sleep=time.sleep) -> dict:
    """What "gh api" answers.  GitHub sometimes fails for a moment, so it is asked again."""
    for attempt in range(1, attempts + 1):
        result = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
        if result.returncode == 0:
            return json.loads(result.stdout)
        problem = (result.stderr or result.stdout).strip()
        print(f"gh api {args[0]}: attempt {attempt} of {attempts} failed: {problem}", file=sys.stderr)
        if attempt < attempts:
            sleep(5 * attempt)
    raise RuntimeError(f"GitHub did not answer: {problem}")


FILES_QUERY = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: "HEAD:.github/workflows") {
      ... on Tree { entries { name object { ... on Blob { text } } } }
    }
  }
}"""

RUNS_QUERY = """query($id: ID!, $after: String) {
  node(id: $id) {
    ... on Workflow {
      runs(first: 50, after: $after, orderBy: {field: CREATED_AT, direction: DESC}) {
        pageInfo { hasNextPage endCursor }
        nodes {
          createdAt
          checkSuite {
            checkRuns(first: 20, filterBy: {checkType: LATEST}) {
              nodes { name status conclusion startedAt completedAt annotations(first: 5) { nodes { message } } }
            }
          }
        }
      }
    }
  }
}"""


def client_files(repo: str) -> list[dict]:
    """The parsed workflow files of a client repo, for the workflows of this report."""
    data = gh("graphql", "-f", f"query={FILES_QUERY}", "-f", f"owner={ORG}", "-f", f"name={repo}")
    entries = data["data"]["repository"]["object"]["entries"]
    with tempfile.TemporaryDirectory() as folder:
        for entry in entries:
            if number_of(entry["name"]) in WORKFLOWS and "/" not in entry["name"]:
                (Path(folder) / entry["name"]).write_text(entry["object"]["text"])
        return read_workflows(Path(folder))


def workflow_ids(repo: str) -> dict[str, str]:
    """name of the file -> the id with which GitHub's GraphQL API knows the workflow."""
    data = gh(f"repos/{ORG}/{repo}/actions/workflows?per_page=100")
    return {workflow["path"].split("/")[-1]: workflow["node_id"] for workflow in data["workflows"]}


def recent_runs(workflow_id: str, since: dt.datetime) -> list[dict]:
    """The runs that were started since then, newest first."""
    runs: list[dict] = []
    after: list[str] = []
    while True:
        page = gh("graphql", "-f", f"query={RUNS_QUERY}", "-f", f"id={workflow_id}", *after)["data"]["node"]["runs"]
        fresh = [run for run in page["nodes"] if run["checkSuite"] and _time(run["createdAt"]) >= since]
        runs += fresh
        if not page["pageInfo"]["hasNextPage"] or _time(page["nodes"][-1]["createdAt"]) < since:
            return runs
        after = ["-f", f"after={page['pageInfo']['endCursor']}"]


# --- the report ---------------------------------------------------------------------------


@dataclass
class Row:
    repo: str
    number: str
    shared: Shared
    wrapper: Wrapper | None  # None: the repo does not have this workflow
    times: Times


def collect(shared: dict[str, Shared], since: dt.datetime) -> list[Row]:
    rows = []
    for repo in CLIENTS:
        found = wrappers(client_files(repo))
        ids = workflow_ids(repo)
        times: dict[str, Times] = {}
        for file, calls in sorted({wrapper.file: wrapper.calls for wrapper in found.values()}.items()):
            if file in ids:
                times.update(measure(recent_runs(ids[file], since), file, calls))
        for number in WORKFLOWS:
            rows.append(Row(repo, number, shared[number], found.get(number), times.get(number, Times())))
        print(f"{repo}: {sum(row.times.count for row in rows if row.repo == repo)} runs", flush=True)
    return rows


def clock(seconds: float) -> str:
    """Minutes and seconds, such as 4:05 or 89:45, to compare with limits in minutes."""
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02}"


def _cell(shown: str, key: object, number: bool = True) -> str:
    """A cell of the table.  The table is sorted by the key; an empty one goes last."""
    kind = ' class="n"' if number else ""
    return f'<td{kind} data-key="{html.escape(str(key))}">{shown}</td>'


def _limit(limit: object) -> tuple[str, object]:
    if limit is None:
        return '<span class="none">–</span>', ""
    return html.escape(str(limit)), limit if isinstance(limit, (int, float)) else ""


def table_row(row: Row) -> str:
    repo_url = f"https://github.com/{ORG}/{row.repo}"
    name = row.shared.file.removesuffix(".yml")
    if row.wrapper:
        link = f'<a href="{repo_url}/actions/workflows/{html.escape(row.wrapper.file)}">{html.escape(name)}</a>'
        shown, key = _limit(row.wrapper.limit)
        if row.wrapper.own_copy:
            shown += ' <span class="note">own copy</span>'
    else:
        link, shown, key = html.escape(name), '<span class="note">not in this repo</span>', ""
    ours, our_key = _limit(row.shared.limit)
    cells = [
        f'<th scope="row" data-key="{row.repo}"><a href="{repo_url}">{row.repo}</a></th>',
        _cell(link, row.number, number=False),
        _cell(f'<a href="https://github.com/{ORG}/workflows/blob/main/.github/workflows/{html.escape(row.shared.file)}">{ours}</a>', our_key),
        _cell(shown, key),
    ]
    seconds = row.times.seconds
    if seconds:
        longest = clock(max(seconds))
        if row.times.out_of_time:
            longest += f' <span class="late">{row.times.out_of_time} out of time</span>'
        cells += [
            _cell(clock(min(seconds)), min(seconds)),
            _cell(longest, max(seconds)),
            _cell(clock(sum(seconds) / len(seconds)), round(sum(seconds) / len(seconds), 1)),
        ]
    else:
        cells += [_cell('<span class="none">–</span>', "")] * 3
    cells.append(_cell(str(len(seconds)), len(seconds)))
    return "<tr>" + "".join(cells) + "</tr>"


COLUMNS = (
    ("Client repo", "", False),
    ("Workflow", "", False),
    ("Timeout in workflows repo", "minutes", True),
    ("Timeout in client repo", "minutes", True),
    ("Min running time", "min:sec", True),
    ("Max running time", "min:sec", True),
    ("Avg running time", "min:sec", True),
    ("Runs", "", True),
)


def page(rows: list[Row], now: dt.datetime, run_url: str = "") -> str:
    local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    made = f"{local:%A, %B} {local.day}, {local.year}, at {local:%H:%M} Pacific time"
    if run_url:
        made = f'<a href="{html.escape(run_url)}">{made}</a>'
    heads = "".join(
        f'<th scope="col"{" class=n" if number else ""}><button type="button"><span>{title}</span>'
        + (f" <small>{unit}</small>" if unit else "") + "</button></th>"
        for title, unit, number in COLUMNS
    )
    body = "\n".join(table_row(row) for row in rows)
    return TEMPLATE.format(days=DAYS, made=made, heads=heads, body=body, org=ORG)


TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Running times of the CI/CD workflows</title>
<style>
:root {{ color-scheme: light dark; --ink: #1f2328; --soft: #59636e; --line: #d1d9e0; --head: #f6f8fa; --link: #0969da; --late: #b3261e; --page: #ffffff; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --ink: #f0f6fc; --soft: #9198a1; --line: #3d444d; --head: #151b23; --link: #4493f8; --late: #ff9b92; --page: #0d1117; }}
}}
body {{ margin: 0 auto; max-width: 76rem; padding: 1.5rem 1rem 3rem; background: var(--page); color: var(--ink); font: 1rem/1.5 system-ui, sans-serif; }}
h1 {{ font-size: 1.6rem; line-height: 1.25; margin: 0 0 .5rem; }}
h2 {{ font-size: 1.1rem; margin: 2rem 0 .5rem; }}
p, ul {{ max-width: 46rem; }}
a {{ color: var(--link); }}
.scroll {{ overflow-x: auto; margin-top: 1.25rem; }}
table {{ border-collapse: collapse; width: 100%; font-size: .925rem; }}
th, td {{ border-bottom: 1px solid var(--line); padding: .4rem .6rem; text-align: left; vertical-align: baseline; white-space: nowrap; }}
tbody th {{ font-weight: normal; }}
thead th {{ background: var(--head); padding: 0; vertical-align: bottom; white-space: normal; }}
thead button {{ all: unset; box-sizing: border-box; cursor: pointer; display: block; width: 100%; padding: .5rem .6rem; font-weight: 600; line-height: 1.3; }}
thead button:focus-visible {{ outline: 2px solid var(--link); outline-offset: -2px; }}
thead span::after {{ content: "\\00a0\\2195"; color: var(--soft); font-weight: normal; }}
[aria-sort=ascending] span::after {{ content: "\\00a0\\2191"; color: inherit; }}
[aria-sort=descending] span::after {{ content: "\\00a0\\2193"; color: inherit; }}
.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
small, .note, .none {{ color: var(--soft); font-weight: normal; }}
small {{ display: block; }}
.note, .late {{ font-size: .85em; }}
.late {{ color: var(--late); }}
tr.first > * {{ border-top: 2px solid var(--soft); }}
</style>
</head>
<body>
<main>
<h1>Running times of the CI/CD workflows</h1>
<p>How long the slower workflows of <a href="https://github.com/{org}/workflows">{org}/workflows</a> took in each client repo in the last {days} days. Click on the head of a column to sort by it.</p>
<p>Made on {made}.</p>
<div class="scroll">
<table>
<thead><tr>{heads}</tr></thead>
<tbody>
{body}
</tbody>
</table>
</div>
<h2>How to read this table</h2>
<ul>
<li><b>Timeout in workflows repo</b> is the default. A client repo can set its own limit, which is then in the next column. A dash there means that the default applies.</li>
<li><b>Own copy</b> means that the repo has its own version of the workflow, so the default does not apply to it.</li>
<li><b>Running time</b> is the time of the job that does the work, which is the job that the limit applies to. Waiting for a computer and publishing the report do not count. When a workflow splits its work over several jobs, the longest one counts.</li>
<li><b>Every run that finished counts</b>, whether it passed or failed. Runs on pull requests count too. Some of those are short because there was nothing to test.</li>
<li><b>Out of time</b> runs were stopped because they reached the limit at that time, so the work would have taken longer. Other cancelled runs do not count.</li>
</ul>
</main>
<script>
// Sorting: by the column that is clicked, then by client repo, then by workflow.
const table = document.querySelector("table");
const body = table.tBodies[0];
const heads = [...table.tHead.rows[0].cells];
const key = (row, column) => row.cells[column].dataset.key;
function compare(a, b) {{
  return a === b ? 0 : isNaN(a) || isNaN(b) ? (a < b ? -1 : 1) : a - b;
}}
function sort(column, direction) {{
  const rows = [...body.rows].sort((a, b) => {{
    const x = key(a, column), y = key(b, column);
    if ((x === "") !== (y === "")) return x === "" ? 1 : -1; // nothing to compare: always last
    return direction * compare(x, y) || compare(key(a, 0), key(b, 0)) || compare(key(a, 1), key(b, 1));
  }});
  rows.forEach((row, i) => {{
    // a line between two client repos, or between two workflows
    row.classList.toggle("first", column < 2 && i > 0 && key(row, column) !== key(rows[i - 1], column));
  }});
  body.append(...rows);
  heads.forEach((head, i) => {{
    if (i === column) head.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
    else head.removeAttribute("aria-sort");
  }});
}}
heads.forEach((head, i) => head.querySelector("button").addEventListener("click", () => {{
  const now = head.getAttribute("aria-sort");
  // names start with A, numbers with the largest
  sort(i, now ? (now === "ascending" ? -1 : 1) : i < 2 ? 1 : -1);
}}));
sort(0, 1);
</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make the report on the running times of the CI/CD workflows.")
    parser.add_argument("--output", type=Path, required=True, help="the folder for index.html")
    args = parser.parse_args(argv)

    now = dt.datetime.now(dt.timezone.utc)
    shared = shared_workflows(read_workflows(Path(__file__).resolve().parent.parent / ".github" / "workflows"))
    missing = [number for number in WORKFLOWS if number not in shared]
    if missing:
        print(f"::error::This repository has no workflow with the number {', '.join(missing)}.")
        return 1
    try:
        rows = collect(shared, now - dt.timedelta(days=DAYS))
    except RuntimeError as error:
        print(f"::error::The report was not made. {error}")
        return 1

    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "index.html").write_text(page(rows, now, run_url), encoding="utf-8")

    late = [row for row in rows if row.times.out_of_time]
    lines = ["## Running times of the CI/CD workflows", "",
             f"{sum(row.times.count for row in rows)} runs of {len(WORKFLOWS)} workflows in {len(CLIENTS)} client repos, "
             f"in the last {DAYS} days."]
    if late:
        lines += ["", "Runs that were stopped because they reached the time limit:", ""]
        lines += [f"- {row.repo}, {row.shared.file}: {row.times.out_of_time}" for row in late]
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
