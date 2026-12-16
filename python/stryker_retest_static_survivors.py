#!/usr/bin/env python3
"""
Make Stryker test again the surviving mutants that no test covers
(ucsb-cs156/workflows#110).

Workflows 02 and 34 run Stryker with --incremental: it reads the results of
an earlier run and reuses them for whatever has not changed.  For a mutant
that survived, Stryker's rule is that the result is reused unless a test that
covers the mutant was added.  A static mutant, in code that runs once when a
module is loaded (for example `const DAY_MS = 1000 * 60 * 60 * 24;`), is
covered by no test in particular: the report gives it `"static": true` and no
`coveredBy`.  So a new test that kills it never counts as covering it, and
the old "Survived" is reused run after run until that line of code changes.

This script removes those mutants from the saved results, before Stryker
reads them: each mutant whose status is "Survived" and that is static or has
no covering tests.  Stryker then has no old result for it, and tests it again
like a new mutant (a static one against all the tests).  Every other result
stays, so the run is as fast as before plus those few mutants.

Usage:

    python3 stryker_retest_static_survivors.py <incremental report>

for example frontend/reports/stryker-incremental-main.json.  The file is
changed in place, and only when there is something to remove.  The script
prints what it removed, and it exits 0 whatever happens: a missing or
unreadable file is left as it is, and Stryker then runs as it would have.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile


def is_static_survivor(mutant: dict) -> bool:
    """A mutant that survived, and that Stryker does not link to any test."""
    return mutant.get("status") == "Survived" and (
        mutant.get("static") is True or not mutant.get("coveredBy")
    )


def remove_static_survivors(report: dict) -> list[str]:
    """
    Remove the static survivors from a Stryker report (a dict as read from
    the JSON file), in place.  Returns one line per mutant removed, such as
    "src/main/utils/systemInfo.jsx:4 ArithmeticOperator: 1000 * 60 / 60".
    """
    removed = []
    files = report.get("files")
    if not isinstance(files, dict):
        return removed
    for name, entry in files.items():
        mutants = entry.get("mutants") if isinstance(entry, dict) else None
        if not isinstance(mutants, list):
            continue
        kept = []
        for mutant in mutants:
            if isinstance(mutant, dict) and is_static_survivor(mutant):
                line = mutant.get("location", {}).get("start", {}).get("line", "?")
                removed.append(
                    f"{name}:{line} {mutant.get('mutatorName', '?')}: "
                    f"{mutant.get('replacement', '?')}"
                )
            else:
                kept.append(mutant)
        entry["mutants"] = kept
    return removed


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} <incremental report>")
        return 0
    path = argv[1]
    if not os.path.isfile(path):
        print(f"No incremental report at {path}: Stryker tests every mutant.")
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            report = json.load(f)
    except (OSError, ValueError) as e:
        print(f"::warning::Could not read {path} ({e}); it is left as it is.")
        return 0
    if not isinstance(report, dict):
        print(f"::warning::{path} is not a Stryker report; it is left as it is.")
        return 0

    removed = remove_static_survivors(report)
    if not removed:
        print(f"{path}: no surviving mutant without covering tests.")
        return 0

    # Write next to the file, then rename, so that a failure leaves the old
    # file whole.
    folder = os.path.dirname(os.path.abspath(path))
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=folder, delete=False, suffix=".tmp"
        ) as f:
            json.dump(report, f, ensure_ascii=False)
            temporary = f.name
        os.replace(temporary, path)
    except OSError as e:
        print(f"::warning::Could not write {path} ({e}); it is left as it is.")
        return 0

    print(
        f"{path}: {len(removed)} surviving mutant(s) with no covering tests "
        "removed, so that Stryker tests them again (ucsb-cs156/workflows#110):"
    )
    for line in removed:
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
