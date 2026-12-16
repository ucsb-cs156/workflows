#!/usr/bin/env python3
"""
Print the main number of a coverage or mutation testing report, for the index
page of a project repo's GitHub Pages site (ucsb-cs156/workflows#96).

The page shows the number between a report's link and its check or cross, for
example "stryker 99.5% ❌": the cross says that the run failed, the number says
by how much.  The step of each workflow that writes the report's
report-result.json runs this script and puts the number into the file's
header as report_score.

    jacoco    instruction coverage, from jacoco.csv.  The project repos check
              instructions and branches (jacoco:check in pom.xml), and
              instructions are the first number of the report's page.
    pitest    mutation coverage (killed / all mutations, what pitest's
              mutationThreshold checks), from the "Project Summary" of index.html.
    coverage  statement coverage, from the summary at the top of index.html
              (Vitest's HTML report, made by Istanbul).
    stryker   mutation score (killed and timed out / all valid mutants, what
              Stryker's break threshold checks), from the report that
              mutation.html carries inside it.
    storybook the share of components that have a story, from the "Overall"
              line of index.html (python/storybook_coverage.py, workflow 37;
              ucsb-cs156/workflows#114).
    accessibility  the share of stories in which no violation of WCAG 2.1 AA was
              found, from summary.json (accessibility/scan.sh, workflow 38;
              ucsb-cs156/workflows#120).

The number is a percentage rounded to one decimal, as the reports round it,
except that a run that fell short of 100% never shows as 100: 99.96% is
printed as 99.9.  A whole number is printed without the decimal (100, not
100.0).  Storybook coverage and accessibility are rounded to a whole number
instead (half up, and again never up to 100): 87.5% is printed as 88, and
99.6% as 99.

Usage:

    python3 report_score.py <jacoco|pitest|coverage|stryker|storybook|accessibility> <report folder>

Prints the number, or nothing when the report is not there, has nothing to
count, or cannot be read; it exits 0 either way, so that a missing number
never fails the step that calls it.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path


def percent(covered: int, total: int, decimals: int = 1) -> str | None:
    """
    covered/total as a percentage, rounded half up to one decimal (or to a
    whole number, with decimals=0), but below 100 unless it is 100.
    """
    if total <= 0 or covered < 0:
        return None
    scale = 10 ** decimals
    units = (covered * 200 * scale + total) // (2 * total)
    if units >= 100 * scale and covered < total:
        units = 100 * scale - 1
    whole, fraction = divmod(units, scale)
    return str(whole) if fraction == 0 else f"{whole}.{fraction:0{decimals}d}"


def jacoco(folder: Path) -> str | None:
    covered = missed = 0
    with open(folder / "jacoco.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            covered += int(row["INSTRUCTION_COVERED"])
            missed += int(row["INSTRUCTION_MISSED"])
    return percent(covered, covered + missed)


def pitest(folder: Path) -> str | None:
    page = (folder / "index.html").read_text(encoding="utf-8")
    start = page.find("Project Summary")
    if start < 0:
        return None
    # The summary's columns: classes, line coverage, mutation coverage, (test strength).
    legends = re.findall(r'class="coverage_legend">(\d+)/(\d+)<', page[start:])
    if len(legends) < 2:
        return None
    killed, total = map(int, legends[1])
    return percent(killed, total)


def coverage(folder: Path) -> str | None:
    page = (folder / "index.html").read_text(encoding="utf-8")
    match = re.search(r"Statements</span>\s*<span class=['\"]fraction['\"]>(\d+)/(\d+)</span>", page)
    if not match:
        return None
    covered, total = map(int, match.groups())
    return percent(covered, total)


DETECTED = ("Killed", "Timeout")
UNDETECTED = ("Survived", "NoCoverage")


def stryker(folder: Path) -> str | None:
    page = (folder / "mutation.html").read_text(encoding="utf-8")
    start = page.find("app.report = ")
    if start < 0:
        return None
    # Stryker writes every "<" inside the report as <"+" (a joined JavaScript
    # string), so that the page cannot contain "</script>" too early.
    text = page[start + len("app.report = "):].replace('<"+"', "<")
    report, _ = json.JSONDecoder().raw_decode(text)
    statuses = [m.get("status") for f in report.get("files", {}).values() for m in f.get("mutants", [])]
    detected = sum(statuses.count(s) for s in DETECTED)
    undetected = sum(statuses.count(s) for s in UNDETECTED)
    return percent(detected, detected + undetected)


def storybook(folder: Path) -> str | None:
    page = (folder / "index.html").read_text(encoding="utf-8")
    match = re.search(r"Overall: (\d+) of (\d+) components have a story", page)
    if not match:
        return None
    covered, total = map(int, match.groups())
    return percent(covered, total, decimals=0)


def accessibility(folder: Path) -> str | None:
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    return percent(int(summary["passes"]), int(summary["total"]), decimals=0)


KINDS = {"jacoco": jacoco, "pitest": pitest, "coverage": coverage, "stryker": stryker,
         "storybook": storybook, "accessibility": accessibility}


def score(kind: str, folder: Path) -> str | None:
    """The number, or None when there is none to show."""
    reader = KINDS.get(kind)
    if reader is None:
        return None
    try:
        return reader(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in KINDS:
        print(f"usage: report_score.py <{'|'.join(KINDS)}> <report folder>", file=sys.stderr)
        return 0
    result = score(args[0], Path(args[1]))
    if result is not None:
        print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
