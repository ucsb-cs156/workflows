#!/usr/bin/env python3
"""
Decide which source files Stryker should mutate for a pull request.

Reads the paths that a pull request changed (one per line, relative to the
root of the repository, as printed by ``git diff --name-only``) from standard
input, and prints the source files that Stryker should mutate as one
comma-separated line, relative to the frontend directory, ready to be passed
to ``npx stryker run --mutate``.  It prints an empty line when there is
nothing to mutate.

A file is selected when it exists and is

  * a changed source file under ``<frontend>/src/main``, or
  * the source file that a changed test is for.  The frontend follows a
    one-to-one directory mirroring convention:

        frontend/src/tests/components/Foo/Bar.test.jsx
          -> frontend/src/main/components/Foo/Bar.{js,jsx,ts,tsx}

    The source file may have a different extension from its test (a
    ``Bar.test.jsx`` commonly tests ``Bar.tsx``), so all four are tried.

Source files are ``.js``, ``.jsx``, ``.ts`` and ``.tsx`` files.  TypeScript
declaration files (``.d.ts``), stories (``*.stories.*``) and files whose name
contains ``_NoStryker.`` are never selected.  (Repos that use the
``_NoStryker`` convention exclude those files in their Stryker config, but
``--mutate`` on the command line replaces that setting.)

A note for each changed path that was looked at, and why it was or was not
selected, goes to standard error so that it shows up in the workflow log.

This script lives in the ucsb-cs156/workflows repository and is run by the
reusable workflow ``.github/workflows/33-frontend-pr-mutation-testing.yml``
against each calling project repo.

Usage (from the root of a project repo, with this repo checked out alongside):

    git diff --name-only -r origin/main HEAD | \\
        python3 path/to/workflows/python/stryker_changed_files.py

    ... | python3 path/to/workflows/python/stryker_changed_files.py --root .. --frontend-dir frontend
"""

from __future__ import annotations

import argparse
import posixpath
import sys
from pathlib import Path
from typing import Iterable, TextIO

SOURCE_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx")
TEST_MARKER = ".test."


def is_source_file(path: str) -> bool:
    """True for .js/.jsx/.ts/.tsx files, except TypeScript declaration files."""
    return path.endswith(SOURCE_EXTENSIONS) and not path.endswith(".d.ts")


def candidates_for(path: str, frontend_dir: str) -> list[str]:
    """The source files (relative to the repository root) that a changed path
    could ask Stryker to mutate.  They are not checked for existence here.

    Returns an empty list for a path that is not a source file under
    src/main and not a test under src/tests."""
    main_prefix = posixpath.join(frontend_dir, "src", "main") + "/"
    tests_prefix = posixpath.join(frontend_dir, "src", "tests") + "/"
    name = posixpath.basename(path)

    if not is_source_file(path) or ".stories." in name or "_NoStryker." in name:
        return []

    if path.startswith(main_prefix):
        if TEST_MARKER in name:
            return []
        return [path]

    if path.startswith(tests_prefix) and TEST_MARKER in name:
        stem, _, extension = name.rpartition(TEST_MARKER)
        extension = "." + extension
        if not stem or extension not in SOURCE_EXTENSIONS or "_NoStryker" in stem:
            return []
        directory = posixpath.dirname(path[len(tests_prefix):])
        # The same extension as the test first, then the others.
        extensions = [extension] + [e for e in SOURCE_EXTENSIONS if e != extension]
        return [
            posixpath.join(main_prefix, directory, stem + e) for e in extensions
        ]

    return []


def files_to_mutate(
    changed_paths: Iterable[str],
    root: str | Path = ".",
    frontend_dir: str = "frontend",
    log: TextIO | None = None,
) -> list[str]:
    """Return the files Stryker should mutate, relative to ``frontend_dir``,
    sorted and without duplicates.

    ``changed_paths`` are relative to the repository root, which is ``root``
    on disk.  Only files that exist under ``root`` are returned."""
    root = Path(root)
    frontend_dir = frontend_dir.strip("/")
    selected: set[str] = set()

    for raw in changed_paths:
        path = raw.strip()
        if not path:
            continue
        candidates = candidates_for(path, frontend_dir)
        if not candidates:
            continue
        existing = [c for c in candidates if (root / c).is_file()]
        if log is not None:
            if existing:
                print(f"  {path} -> {', '.join(existing)}", file=log)
            else:
                print(f"  {path} -> nothing (no such source file)", file=log)
        for candidate in existing:
            selected.add(candidate[len(frontend_dir) + 1:])

    return sorted(selected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print the files Stryker should mutate for the changed paths read from standard input."
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Root of the repository on disk (default: the current directory).",
    )
    parser.add_argument(
        "--frontend-dir",
        default="frontend",
        help="Frontend directory, relative to the repository root (default: frontend).",
    )
    args = parser.parse_args(argv)

    print("Changed paths considered for mutation testing:", file=sys.stderr)
    files = files_to_mutate(
        sys.stdin.read().splitlines(),
        root=args.root,
        frontend_dir=args.frontend_dir,
        log=sys.stderr,
    )
    print(f"{len(files)} file(s) to mutate.", file=sys.stderr)
    print(",".join(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
