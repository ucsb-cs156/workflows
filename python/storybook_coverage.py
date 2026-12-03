#!/usr/bin/env python3
"""
Report which React components/pages do not have a matching Storybook story.

The frontend follows a one-to-one directory mirroring convention:

    frontend/src/main/components/Foo/Bar.jsx
      -> frontend/src/stories/components/Foo/Bar.stories.jsx

    frontend/src/main/pages/Foo/BarPage.jsx
      -> frontend/src/stories/pages/Foo/BarPage.stories.jsx

This script walks each (main, stories) directory pair, and for every component
file in the main tree checks whether a story file with the same relative path
(and a ``.stories.*`` extension) exists in the stories tree.

It prints a Markdown report to stdout.  When run inside GitHub Actions
(i.e. when ``GITHUB_STEP_SUMMARY`` is set) the same report is also appended to
the job summary so that it shows up on the workflow run page.  With
``--html-out PATH`` it also writes a standalone HTML version of the report,
suitable for publishing to a GitHub Pages site.

Exit status is 0 unless the check fails, which it does in two cases (the
reports are written either way):

- ``--min-coverage PERCENT`` is given and the share of components that have a
  story is below it (ucsb-cs156/workflows#114).  PERCENT is from 0 to 100: a
  value below 0 counts as 0, and one above 100 counts as 100.  The default, 0,
  never fails.
- ``--fail-on-missing`` is given (or the environment variable
  ``FAIL_ON_MISSING_STORIES`` is ``true``) and at least one component is
  missing a story; the same as ``--min-coverage 100``.

This script lives in the ucsb-cs156/workflows repository and is run by the
reusable workflow ``.github/workflows/37-frontend-storybook-coverage.yml``
against each calling project repo.

Usage (from the root of a project repo, with this repo checked out alongside):

    python3 path/to/workflows/python/storybook_coverage.py
    python3 path/to/workflows/python/storybook_coverage.py --fail-on-missing
    python3 path/to/workflows/python/storybook_coverage.py --min-coverage 80
    python3 path/to/workflows/python/storybook_coverage.py --dir main/layouts:stories/layouts
    python3 path/to/workflows/python/storybook_coverage.py --html-out site/index.html --label "PR 123"
"""

from __future__ import annotations

import argparse
import datetime
import html
import math
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

FRONTEND_SRC = Path("frontend") / "src"

# (main subtree, stories subtree) pairs, relative to frontend/src.
DEFAULT_DIR_PAIRS = [
    ("main/components", "stories/components"),
    ("main/pages", "stories/pages"),
]

# File extensions that count as a React component / page.
COMPONENT_EXTENSIONS = (".jsx", ".tsx")

# Plain .js/.ts files in the main tree are normally helpers/utilities
# (e.g. OurTableUtils.js) rather than React components, so they are not
# expected to have stories unless --include-js is given.
JS_EXTENSIONS = (".js", ".ts")

# Any of these counts as "a story exists" for a given component.
STORY_EXTENSIONS = (
    ".stories.jsx",
    ".stories.js",
    ".stories.tsx",
    ".stories.ts",
    ".stories.mjs",
    ".mdx",
)


@dataclass
class PairResult:
    """Coverage results for one (main dir, stories dir) pair."""

    main_dir: str
    stories_dir: str
    covered: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    orphan_stories: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.covered) + len(self.missing)

    @property
    def percent(self) -> float:
        return 100.0 if self.total == 0 else 100.0 * len(self.covered) / self.total


def _strip_story_suffix(rel_path: str) -> str | None:
    """Return the component stem for a story path, or None if not a story."""
    for ext in STORY_EXTENSIONS:
        if rel_path.endswith(ext):
            return rel_path[: -len(ext)]
    return None


def _strip_component_suffix(rel_path: str, extensions: tuple[str, ...]) -> str | None:
    for ext in extensions:
        if rel_path.endswith(ext):
            return rel_path[: -len(ext)]
    return None


def _relative_files(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def clamp_percent(value: float) -> float:
    """A minimum coverage, brought into 0 to 100."""
    return min(100.0, max(0.0, value))


def meets_minimum(covered: int, total: int, min_coverage: float) -> bool:
    """
    Whether covered out of total components reaches min_coverage percent.
    With no component at all, the coverage is 100%, as in the report.
    Compared without division, so that e.g. 4 of 5 meets a minimum of 80.
    """
    if total == 0:
        return True
    return covered * 100 >= min_coverage * total


def _format_minimum(min_coverage: float) -> str:
    """80 for 80.0, 80.5 for 80.5."""
    return f"{min_coverage:g}"


def _minimum_sentence(covered: int, total: int, min_coverage: float | None) -> tuple[str, bool] | None:
    """
    The sentence of the report about the minimum coverage, and whether the
    coverage meets it; None when there is no minimum (None or 0).
    """
    if not min_coverage:
        return None
    minimum = _format_minimum(min_coverage)
    if meets_minimum(covered, total, min_coverage):
        return f"The minimum coverage is {minimum}%, and this meets it.", True
    return (
        f"The minimum coverage is {minimum}%, and this is below it, "
        "so the check fails.",
        False,
    )


def analyze_pair(
    src_root: Path,
    main_dir: str,
    stories_dir: str,
    include_js: bool = False,
) -> PairResult:
    """Compare one main subtree against its stories subtree."""
    extensions = COMPONENT_EXTENSIONS + (JS_EXTENSIONS if include_js else ())

    result = PairResult(main_dir=main_dir, stories_dir=stories_dir)

    story_stems: set[str] = set()
    for rel in _relative_files(src_root / stories_dir):
        stem = _strip_story_suffix(rel)
        if stem is not None:
            story_stems.add(stem)

    component_stems: set[str] = set()
    for rel in _relative_files(src_root / main_dir):
        stem = _strip_component_suffix(rel, extensions)
        if stem is None:
            continue
        component_stems.add(stem)
        if stem in story_stems:
            result.covered.append(rel)
        else:
            result.missing.append(rel)

    result.orphan_stories = sorted(
        stem for stem in story_stems if stem not in component_stems
    )
    return result


def analyze(
    src_root: Path,
    dir_pairs: list[tuple[str, str]],
    include_js: bool = False,
) -> list[PairResult]:
    return [analyze_pair(src_root, m, s, include_js) for m, s in dir_pairs]


def render_markdown(
    results: list[PairResult], src_root: Path, min_coverage: float | None = None
) -> str:
    """
    Render the coverage report as GitHub-flavoured Markdown.  With a
    min_coverage above 0, the report also says whether the coverage meets it.
    """
    total = sum(r.total for r in results)
    covered = sum(len(r.covered) for r in results)
    missing = sum(len(r.missing) for r in results)
    percent = 100.0 if total == 0 else 100.0 * covered / total

    lines: list[str] = []
    lines.append("# Storybook coverage report")
    lines.append("")
    lines.append(
        f"**Overall: {covered} of {total} components have a story "
        f"({percent:.1f}%). Missing: {missing}.**"
    )
    lines.append("")
    minimum = _minimum_sentence(covered, total, min_coverage)
    if minimum is not None:
        sentence, met = minimum
        lines.append(f"{':white_check_mark:' if met else ':x:'} {sentence}")
        lines.append("")
    lines.append("| Directory | Covered | Missing | Coverage |")
    lines.append("|-----------|--------:|--------:|---------:|")
    for r in results:
        lines.append(
            f"| `{(src_root / r.main_dir).as_posix()}` "
            f"| {len(r.covered)} | {len(r.missing)} | {r.percent:.1f}% |"
        )
    lines.append("")

    for r in results:
        lines.append(f"## {r.main_dir}")
        lines.append("")
        if r.missing:
            lines.append(
                f"### Missing stories ({len(r.missing)})"
            )
            lines.append("")
            lines.append("| Component | Expected story |")
            lines.append("|-----------|----------------|")
            for rel in r.missing:
                stem = _strip_component_suffix(
                    rel, COMPONENT_EXTENSIONS + JS_EXTENSIONS
                )
                comp_path = (src_root / r.main_dir / rel).as_posix()
                story_path = (
                    src_root / r.stories_dir / f"{stem}.stories.jsx"
                ).as_posix()
                lines.append(f"| `{comp_path}` | `{story_path}` |")
            lines.append("")
        else:
            lines.append(":white_check_mark: Every component has a story.")
            lines.append("")

        if r.orphan_stories:
            lines.append(
                f"### Stories with no matching component ({len(r.orphan_stories)})"
            )
            lines.append("")
            lines.append(
                "These story files do not line up with a component file of the "
                "same name. This usually means a naming mismatch (e.g. the story "
                "is named `FooTable` but the component is `FoosTable`), or a "
                "component that was renamed or deleted."
            )
            lines.append("")
            for stem in r.orphan_stories:
                lines.append(f"- `{(src_root / r.stories_dir / stem).as_posix()}.stories.*`")
            lines.append("")

    return "\n".join(lines)


_HTML_STYLE = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
       margin: 2em; max-width: 70em; }
table { border-collapse: collapse; margin: 0.5em 0 1.5em 0; }
th, td { border: 1px solid #999; padding: 0.3em 0.6em; text-align: left; }
td.num { text-align: right; }
th { background: #eee; }
tbody tr:nth-child(even) { background: #f7f7f7; }
code { font-size: 0.95em; }
.ok { color: #1a7f37; }
.missing { color: #b35900; }
.below { color: #b30000; font-weight: bold; }
.meta { color: #555; font-size: 0.9em; }
"""


def _github_run_url() -> str | None:
    """URL of the current GitHub Actions run, if we are running in one."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return None


def render_html(
    results: list[PairResult],
    src_root: Path,
    label: str = "",
    generated_at: datetime.datetime | None = None,
    min_coverage: float | None = None,
) -> str:
    """Render the coverage report as a standalone HTML page.

    ``label`` (e.g. ``"main"`` or ``"PR 123"``) is shown in the title.  The
    page also records when it was generated and, when running in GitHub
    Actions, links back to the workflow run that produced it.  With a
    ``min_coverage`` above 0, it also says whether the coverage meets it.

    python/report_score.py reads the "Overall: <covered> of <total>
    components have a story" sentence, for the number on the index page of
    the site: change them together.
    """
    esc = html.escape
    total = sum(r.total for r in results)
    covered = sum(len(r.covered) for r in results)
    missing = sum(len(r.missing) for r in results)
    percent = 100.0 if total == 0 else 100.0 * covered / total
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    title = "Storybook coverage report"
    if repo:
        title += f" for {repo}"
    if label:
        title += f" ({label})"
    if generated_at is None:
        generated_at = datetime.datetime.now(datetime.timezone.utc)
    run_url = _github_run_url()

    out: list[str] = []
    out.append("<!DOCTYPE html>")
    out.append('<html lang="en">')
    out.append("<head>")
    out.append('<meta charset="utf-8">')
    out.append(f"<title>{esc(title)}</title>")
    out.append(f"<style>{_HTML_STYLE}</style>")
    out.append("</head>")
    out.append("<body>")
    out.append(f"<h1>{esc(title)}</h1>")
    out.append(
        f'<p class="meta">Generated {esc(generated_at.strftime("%Y-%m-%d %H:%M %Z"))}'
        + (f' by <a href="{esc(run_url)}">this GitHub Actions run</a>' if run_url else "")
        + ". A component is covered when a story with the same relative path "
        "exists under the stories directory (one-to-one mirroring convention).</p>"
    )
    out.append(
        f"<p><strong>Overall: {covered} of {total} components have a story "
        f"({percent:.1f}%). Missing: {missing}.</strong></p>"
    )
    minimum = _minimum_sentence(covered, total, min_coverage)
    if minimum is not None:
        sentence, met = minimum
        if met:
            out.append(f'<p class="ok">&#x2705; {esc(sentence)}</p>')
        else:
            out.append(f'<p class="below">&#x274C; {esc(sentence)}</p>')
    out.append("<table>")
    out.append(
        "<thead><tr><th>Directory</th><th>Covered</th><th>Missing</th>"
        "<th>Coverage</th></tr></thead>"
    )
    out.append("<tbody>")
    for r in results:
        out.append(
            f"<tr><td><code>{esc((src_root / r.main_dir).as_posix())}</code></td>"
            f'<td class="num">{len(r.covered)}</td>'
            f'<td class="num">{len(r.missing)}</td>'
            f'<td class="num">{r.percent:.1f}%</td></tr>'
        )
    out.append("</tbody></table>")

    for r in results:
        out.append(f"<h2>{esc(r.main_dir)}</h2>")
        if r.missing:
            out.append(f'<h3 class="missing">Missing stories ({len(r.missing)})</h3>')
            out.append("<table>")
            out.append(
                "<thead><tr><th>Component</th><th>Expected story</th></tr></thead>"
            )
            out.append("<tbody>")
            for rel in r.missing:
                stem = _strip_component_suffix(
                    rel, COMPONENT_EXTENSIONS + JS_EXTENSIONS
                )
                comp_path = (src_root / r.main_dir / rel).as_posix()
                story_path = (
                    src_root / r.stories_dir / f"{stem}.stories.jsx"
                ).as_posix()
                out.append(
                    f"<tr><td><code>{esc(comp_path)}</code></td>"
                    f"<td><code>{esc(story_path)}</code></td></tr>"
                )
            out.append("</tbody></table>")
        else:
            out.append('<p class="ok">&#x2705; Every component has a story.</p>')

        if r.orphan_stories:
            out.append(
                f"<h3>Stories with no matching component ({len(r.orphan_stories)})</h3>"
            )
            out.append(
                "<p>These story files do not line up with a component file of the "
                "same name. This usually means a naming mismatch (e.g. the story "
                "is named <code>FooTable</code> but the component is "
                "<code>FoosTable</code>), or a component that was renamed or "
                "deleted.</p>"
            )
            out.append("<ul>")
            for stem in r.orphan_stories:
                out.append(
                    f"<li><code>{esc((src_root / r.stories_dir / stem).as_posix())}"
                    ".stories.*</code></li>"
                )
            out.append("</ul>")

    out.append(
        '<p class="meta">Produced by '
        '<a href="https://github.com/ucsb-cs156/workflows/blob/main/python/storybook_coverage.py">'
        "storybook_coverage.py</a> in ucsb-cs156/workflows.</p>"
    )
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"


def _parse_dir_pair(value: str) -> tuple[str, str]:
    if ":" not in value:
        raise argparse.ArgumentTypeError(
            f"expected MAIN_DIR:STORIES_DIR, got {value!r}"
        )
    main_dir, stories_dir = value.split(":", 1)
    return main_dir.strip("/"), stories_dir.strip("/")


def _parse_percent(value: str) -> float:
    """A number for --min-coverage; brought into 0 to 100 later, in main."""
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a percentage, got {value!r}")
    if math.isnan(number):
        raise argparse.ArgumentTypeError(f"expected a percentage, got {value!r}")
    return number


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--src-root",
        type=Path,
        default=FRONTEND_SRC,
        help=f"Path to the frontend src directory (default: {FRONTEND_SRC})",
    )
    parser.add_argument(
        "--dir",
        dest="dir_pairs",
        action="append",
        type=_parse_dir_pair,
        metavar="MAIN_DIR:STORIES_DIR",
        help=(
            "A main:stories directory pair relative to --src-root. May be "
            "repeated. Defaults to "
            + " and ".join(f"{m}:{s}" for m, s in DEFAULT_DIR_PAIRS)
        ),
    )
    parser.add_argument(
        "--include-js",
        action="store_true",
        help="Also treat plain .js/.ts files as components that need stories",
    )
    parser.add_argument(
        "--fail-on-missing",
        action="store_true",
        default=_env_flag("FAIL_ON_MISSING_STORIES"),
        help=(
            "Exit with status 1 if any component is missing a story. "
            "Also enabled when env var FAIL_ON_MISSING_STORIES=true."
        ),
    )
    parser.add_argument(
        "--min-coverage",
        type=_parse_percent,
        default=0.0,
        metavar="PERCENT",
        help=(
            "Exit with status 1 if the share of components that have a story "
            "is below PERCENT, from 0 to 100 (a value below 0 counts as 0, and "
            "one above 100 as 100).  Default 0, which never fails."
        ),
    )
    parser.add_argument(
        "--no-summary",
        action="store_true",
        help="Do not append the report to $GITHUB_STEP_SUMMARY even if set",
    )
    parser.add_argument(
        "--html-out",
        type=Path,
        metavar="PATH",
        help=(
            "Also write a standalone HTML version of the report to PATH "
            "(parent directories are created as needed)"
        ),
    )
    parser.add_argument(
        "--label",
        default="",
        help=(
            "Label for the HTML report title, e.g. 'main' or 'PR 123' "
            "(only used with --html-out)"
        ),
    )
    args = parser.parse_args(argv)

    min_coverage = clamp_percent(args.min_coverage)
    if min_coverage != args.min_coverage:
        print(
            f"Note: a minimum coverage of {_format_minimum(args.min_coverage)}% "
            f"counts as {_format_minimum(min_coverage)}%.",
            file=sys.stderr,
        )

    dir_pairs = args.dir_pairs or DEFAULT_DIR_PAIRS
    results = analyze(args.src_root, dir_pairs, include_js=args.include_js)
    report = render_markdown(results, args.src_root, min_coverage=min_coverage)

    print(report)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path and not args.no_summary:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(report)
            f.write("\n")

    if args.html_out is not None:
        args.html_out.parent.mkdir(parents=True, exist_ok=True)
        args.html_out.write_text(
            render_html(
                results, args.src_root, label=args.label, min_coverage=min_coverage
            ),
            encoding="utf-8",
        )
        print(f"\nWrote HTML report to {args.html_out}", file=sys.stderr)

    missing = sum(len(r.missing) for r in results)
    covered = sum(len(r.covered) for r in results)
    total = covered + missing
    failed = False
    if args.fail_on_missing and missing > 0:
        print(
            f"\nFAIL: {missing} component(s) are missing stories "
            "(fail-on-missing is enabled).",
            file=sys.stderr,
        )
        failed = True
    if not meets_minimum(covered, total, min_coverage):
        print(
            f"\nFAIL: {covered} of {total} components have a story "
            f"({100.0 * covered / total:.1f}%), below the minimum coverage of "
            f"{_format_minimum(min_coverage)}%.",
            file=sys.stderr,
        )
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
