"""
Unit tests for gh_pages_smoke_test.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_gh_pages_smoke_test.py

The tests do not use the network.  The pages come from
python/fixtures/gh_pages_smoke_test/ (see the README there).
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gh_pages_smoke_test as smoke  # noqa: E402

PAGES = Path(__file__).resolve().parent / "fixtures" / "gh_pages_smoke_test"
SITE = smoke.Site("ucsb-cs156", "proj-example")

# Which saved page is behind a link that ends like this.
REPORTS = {
    "chromatic/build.html": "chromatic-build.html",
    "stryker/mutation.html": "stryker.html",
    "storybook-coverage": "storybook-coverage.html",
    "accessibility": "accessibility.html",
    "storybook": "storybook.html",
    "javadoc": "javadoc.html",
    "jacoco": "jacoco.html",
    "pitest": "pitest.html",
    "coverage": "coverage.html",
    "chromatic": "chromatic.html",
}


def saved(name: str) -> str:
    return (PAGES / name).read_text(encoding="utf-8")


def page(name: str, status: int = 200) -> smoke.Page:
    return smoke.Page(status, saved(name))


NOT_FOUND = page("not-found.html", 404)


class FakeSite:
    """
    Stands in for the network: a healthy copy of the saved site, in which single
    pages can be replaced.  Use it as the `fetch` of audit() and main().
    """

    def __init__(self, replace=None, index="index.html", site=SITE):
        self.site = site
        self.index = index
        self.replace = dict(replace or {})
        self.fetched = []

    def __call__(self, url: str) -> smoke.Page:
        self.fetched.append(url)
        if not url.startswith(self.site.url):
            raise AssertionError(f"the test fetched a page outside the site: {url}")
        path = url[len(self.site.url):]
        if path in self.replace:
            return self.replace[path]
        if path == "":
            return page(self.index) if isinstance(self.index, str) else self.index
        for ending, name in REPORTS.items():
            if path == ending or path.endswith("/" + ending):
                return page(name)
        return NOT_FOUND


def run_main(argv, fetch):
    """Run main() with GITHUB_STEP_SUMMARY set; returns (exit status, output, summary)."""
    out = io.StringIO()
    with tempfile.TemporaryDirectory() as folder:
        summary_file = os.path.join(folder, "summary.md")
        old = os.environ.get("GITHUB_STEP_SUMMARY")
        os.environ["GITHUB_STEP_SUMMARY"] = summary_file
        try:
            with contextlib.redirect_stdout(out):
                status = smoke.main(argv, fetch=fetch)
        finally:
            if old is None:
                del os.environ["GITHUB_STEP_SUMMARY"]
            else:
                os.environ["GITHUB_STEP_SUMMARY"] = old
        summary = Path(summary_file).read_text(encoding="utf-8") if os.path.exists(summary_file) else ""
    return status, out.getvalue(), summary


class ParseSiteUrlTest(unittest.TestCase):
    def test_the_address_of_a_site(self):
        for typed in (
            "https://ucsb-cs156.github.io/proj-dining",
            "https://ucsb-cs156.github.io/proj-dining/",
            "https://ucsb-cs156.github.io/proj-dining/index.html",
            "http://ucsb-cs156.github.io/proj-dining",
            "ucsb-cs156.github.io/proj-dining",
            "  https://ucsb-cs156.github.io/proj-dining/#notes \n",
        ):
            with self.subTest(typed=typed):
                site = smoke.parse_site_url(typed)
                self.assertEqual(site, smoke.Site("ucsb-cs156", "proj-dining"))
                self.assertEqual(site.url, "https://ucsb-cs156.github.io/proj-dining/")
                self.assertEqual(site.slug, "ucsb-cs156/proj-dining")

    def test_the_site_of_a_team_repo(self):
        site = smoke.parse_site_url("https://ucsb-cs156-f26.github.io/proj-courses-f26-01")
        self.assertEqual(site, smoke.Site("ucsb-cs156-f26", "proj-courses-f26-01"))
        self.assertEqual(site.url, "https://ucsb-cs156-f26.github.io/proj-courses-f26-01/")

    def test_the_host_may_be_typed_in_capitals(self):
        site = smoke.parse_site_url("https://UCSB-CS156-F26.github.io/proj-courses-f26-01")
        self.assertEqual(site.owner, "ucsb-cs156-f26")

    def test_the_address_of_the_repository_is_accepted_too(self):
        for typed in (
            "https://github.com/ucsb-cs156-f26/proj-courses-f26-01",
            "https://github.com/ucsb-cs156-f26/proj-courses-f26-01/",
            "github.com/ucsb-cs156-f26/proj-courses-f26-01",
        ):
            with self.subTest(typed=typed):
                self.assertEqual(
                    smoke.parse_site_url(typed), smoke.Site("ucsb-cs156-f26", "proj-courses-f26-01")
                )

    def test_other_organizations_are_refused(self):
        for typed in (
            "https://octocat.github.io/proj-dining",
            "https://ucsb-cs156x.github.io/proj-dining",
            "https://ucsb-cs.github.io/proj-dining",
            "https://notucsb-cs156.github.io/proj-dining",
            "https://github.com/octocat/proj-dining",
        ):
            with self.subTest(typed=typed):
                with self.assertRaisesRegex(ValueError, "not a course organization"):
                    smoke.parse_site_url(typed)

    def test_other_hosts_are_refused(self):
        for typed in (
            "https://example.com/proj-dining",
            "https://ucsb-cs156.github.io.example.com/proj-dining",
            "https://example.com/?x=ucsb-cs156.github.io/proj-dining",
            "ftp://ucsb-cs156.github.io/proj-dining",
            "https://someone@ucsb-cs156.github.io/proj-dining",
            "https://ucsb-cs156.github.io:8080/proj-dining",
            "https://github.io/proj-dining",
        ):
            with self.subTest(typed=typed):
                with self.assertRaises(ValueError):
                    smoke.parse_site_url(typed)

    def test_a_page_inside_the_site_is_refused(self):
        for typed in (
            "https://ucsb-cs156.github.io/proj-dining/prs/212/coverage",
            "https://ucsb-cs156.github.io/proj-dining/javadoc/",
            "https://ucsb-cs156.github.io/",
            "https://github.com/ucsb-cs156/proj-dining/pull/212",
            "https://github.com/ucsb-cs156",
        ):
            with self.subTest(typed=typed):
                with self.assertRaises(ValueError) as caught:
                    smoke.parse_site_url(typed)
                self.assertIn("for example https://ucsb-cs156.github.io/proj-dining", str(caught.exception))

    def test_nothing_typed(self):
        with self.assertRaisesRegex(ValueError, "No address was given"):
            smoke.parse_site_url("   ")

    def test_a_strange_repository_name_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not the name of a repository"):
            smoke.parse_site_url("https://ucsb-cs156.github.io/proj%20dining")


class KindOfTest(unittest.TestCase):
    def names(self, path):
        kind = smoke.kind_of(path)
        return kind.name if kind else None

    def test_each_link_of_the_index_page(self):
        expected = {
            "javadoc": "javadoc",
            "jacoco": "jacoco",
            "pitest": "pitest",
            "coverage": "coverage",
            "stryker/mutation.html": "stryker",
            "storybook-coverage": "storybook coverage",
            "accessibility": "accessibility",
            "storybook": "storybook",
            "chromatic": "chromatic storybook",
            "chromatic/build.html": "chromatic build info",
        }
        for path, name in expected.items():
            with self.subTest(path=path):
                self.assertEqual(self.names(path), name)
                self.assertEqual(self.names(f"prs/212/{path}"), name)

    def test_storybook_coverage_is_not_taken_for_coverage(self):
        self.assertEqual(self.names("prs/7/storybook-coverage"), "storybook coverage")
        self.assertEqual(self.names("prs/7/coverage"), "coverage")

    def test_a_trailing_slash_or_index_html_does_not_matter(self):
        self.assertEqual(self.names("javadoc/"), "javadoc")
        self.assertEqual(self.names("prs/7/jacoco/index.html"), "jacoco")
        self.assertEqual(self.names("chromatic/"), "chromatic storybook")

    def test_links_that_fit_no_kind(self):
        for path in ("", "prs/7", "prs/7/", "lighthouse", "stryker", "mutation.html", "build.html",
                     "javadoc/overview-tree.html", "prs/javadoc/x"):
            with self.subTest(path=path):
                self.assertIsNone(smoke.kind_of(path))

    def test_every_kind_has_a_saved_page_that_passes(self):
        for kind in smoke.KINDS:
            with self.subTest(kind=kind.name):
                name = REPORTS["/".join(kind.path)]
                self.assertIsNone(smoke.found_instead(kind, page(name)))


class ReportLinksTest(unittest.TestCase):
    def setUp(self):
        self.links = smoke.report_links(saved("index.html"), SITE.url)

    def test_the_links_of_the_saved_index_page(self):
        self.assertEqual(
            [link.path for link in self.links],
            [
                "javadoc", "chromatic", "chromatic/build.html",
                "jacoco", "pitest", "coverage", "stryker/mutation.html", "storybook-coverage",
                "prs/101/javadoc", "prs/101/chromatic", "prs/101/chromatic/build.html",
                "prs/102/chromatic", "prs/102/chromatic/build.html",
                "prs/101/jacoco", "prs/101/pitest", "prs/101/coverage",
                "prs/101/stryker/mutation.html", "prs/101/storybook-coverage",
                "prs/102/coverage",
            ],
        )

    def test_links_to_github_are_left_out(self):
        self.assertFalse([link for link in self.links if "github.com" in link.url])

    def test_addresses_text_and_rows(self):
        by_path = {link.path: link for link in self.links}
        self.assertEqual(
            by_path["prs/101/coverage"].url,
            "https://ucsb-cs156.github.io/proj-example/prs/101/coverage",
        )
        self.assertEqual(by_path["storybook-coverage"].text, "Storybook Coverage")
        self.assertIsNone(by_path["coverage"].pull_request)
        self.assertEqual(by_path["prs/102/chromatic/build.html"].pull_request, 102)

    def test_how_a_link_is_written_does_not_matter(self):
        html = """
            <a href="javadoc">one</a>
            <a href="./javadoc">the same page</a>
            <a href="/proj-example/jacoco/">from the root of the host</a>
            <a href="https://ucsb-cs156.github.io/proj-example/pitest">in full</a>
            <a href="coverage#top">with a fragment</a>
            <a href=" stryker/mutation.html ">with spaces</a>
        """
        self.assertEqual(
            [link.path for link in smoke.report_links(html, SITE.url)],
            ["javadoc", "jacoco/", "pitest", "coverage", "stryker/mutation.html"],
        )

    def test_what_is_not_a_report_link(self):
        html = """
            <a href="#notes">on the same page</a>
            <a href="">empty</a>
            <a href="index.html">the index page itself</a>
            <a href="/proj-example/">the index page itself</a>
            <a href="/proj-example-two/javadoc">a site whose name starts the same</a>
            <a href="../proj-other/javadoc">another site</a>
            <a href="https://ucsb-cs156-f26.github.io/proj-example/javadoc">another organization</a>
            <a href="mailto:someone@example.org">mail</a>
            <a name="anchor">no address</a>
            <link rel="stylesheet" href="style.css">
        """
        self.assertEqual(smoke.report_links(html, SITE.url), [])

    def test_the_text_of_a_link_is_tidied(self):
        html = '<a href="coverage">\n  Frontend <b>coverage</b>\n  report </a>'
        self.assertEqual(smoke.report_links(html, SITE.url)[0].text, "Frontend coverage report")


class FoundInsteadTest(unittest.TestCase):
    def kind(self, path):
        return smoke.kind_of(path)

    def test_the_placeholder_of_proj_courses_is_not_a_coverage_report(self):
        found = smoke.found_instead(self.kind("coverage"), page("coverage-placeholder.html"))
        self.assertEqual(found, 'a page that says "Coverage artifacts were not generated"')

    def test_a_page_of_another_kind(self):
        found = smoke.found_instead(self.kind("javadoc"), page("coverage.html"))
        self.assertEqual(
            found,
            'a page without "Generated by javadoc" (its title is "Code coverage report for All files")',
        )

    def test_a_page_of_another_kind_without_a_title(self):
        found = smoke.found_instead(self.kind("pitest"), page("chromatic.html"))
        self.assertEqual(found, 'a page without "Pit Test Coverage Report"')

    def test_a_long_title_is_cut(self):
        body = f"<title>{'x' * 200}</title>"
        found = smoke.found_instead(self.kind("jacoco"), smoke.Page(200, body))
        self.assertEqual(found, f'a page without "JaCoCo" (its title is "{"x" * 57}...")')

    def test_a_storybook_coverage_report_is_not_a_frontend_coverage_report(self):
        self.assertIsNotNone(smoke.found_instead(self.kind("coverage"), page("storybook-coverage.html")))
        self.assertIsNotNone(smoke.found_instead(self.kind("storybook-coverage"), page("coverage.html")))

    def test_jacoco_is_recognised_by_either_marker(self):
        kind = self.kind("jacoco")
        self.assertIsNone(smoke.found_instead(kind, smoke.Page(200, '<link href="jacoco-resources/report.css">')))
        self.assertIsNone(smoke.found_instead(kind, smoke.Page(200, "Created with JaCoCo")))

    def test_not_found(self):
        for path in ("pitest", "chromatic", "stryker/mutation.html"):
            with self.subTest(path=path):
                self.assertEqual(smoke.found_instead(self.kind(path), NOT_FOUND), "HTTP 404 (not found)")

    def test_other_answers(self):
        kind = self.kind("javadoc")
        self.assertEqual(smoke.found_instead(kind, smoke.Page(503)), "HTTP 503")
        self.assertEqual(smoke.found_instead(kind, smoke.Page(0, error="timed out")), "no answer (timed out)")
        self.assertEqual(smoke.found_instead(kind, smoke.Page(0)), "no answer")

    def test_a_link_of_an_unknown_kind_only_has_to_answer(self):
        self.assertIsNone(smoke.found_instead(None, smoke.Page(200, "anything")))
        self.assertEqual(smoke.found_instead(None, NOT_FOUND), "HTTP 404 (not found)")

    def test_chromatic_pages_that_forward_to_chromatic(self):
        for path, body in (
            ("chromatic", saved("chromatic.html")),
            ("chromatic/build.html", saved("chromatic-build.html")),
            ("chromatic", '<meta http-equiv="refresh" content="0; url=https://www.chromatic.com/library?appId=1">'),
            ("chromatic", "<META HTTP-EQUIV='Refresh' CONTENT='0;URL=https://abc-def.chromatic.com'>"),
            ("chromatic", "<meta content=0;url=https://chromatic.com/ http-equiv=refresh>"),
        ):
            with self.subTest(body=body):
                self.assertIsNone(smoke.found_instead(self.kind(path), smoke.Page(200, body)))

    def test_a_chromatic_page_that_forwards_to_undefined(self):
        for path in ("chromatic", "chromatic/build.html"):
            with self.subTest(path=path):
                found = smoke.found_instead(self.kind(path), page("chromatic-undefined.html"))
                self.assertEqual(found, "a page that forwards to `undefined`")

    def test_a_chromatic_page_that_forwards_nowhere_or_elsewhere(self):
        kind = self.kind("chromatic")
        for body, found in (
            ("<meta http-equiv=refresh content=0;url=>", "a page that forwards to an empty address"),
            ('<meta http-equiv="refresh" content="0; url=">', "a page that forwards to an empty address"),
            ('<meta http-equiv="refresh" content="30">', "a page that forwards to an empty address"),
            ("<meta http-equiv=refresh content=0;url=https://example.com/chromatic.com/>",
             "a page that forwards to `https://example.com/chromatic.com/`"),
            ("<meta http-equiv=refresh content=0;url=https://notchromatic.com/>",
             "a page that forwards to `https://notchromatic.com/`"),
            ("<meta http-equiv=refresh content=0;url=https://www.chromatic.com.example.org/>",
             "a page that forwards to `https://www.chromatic.com.example.org/`"),
            ("<meta http-equiv=refresh content=0;url=http://www.chromatic.com/>",
             "a page that forwards to `http://www.chromatic.com/`"),
            (saved("storybook-coverage.html"),
             'a page that does not forward anywhere (its title is "Storybook coverage report for '
             'ucsb-cs156/proj-example (main)")'),
            (saved("not-found.html"),
             'a page that does not forward anywhere (its title is "Page not found &middot; GitHub Pages")'),
        ):
            with self.subTest(body=body[:60]):
                self.assertEqual(smoke.found_instead(kind, smoke.Page(200, body)), found)


class FetchTest(unittest.TestCase):
    """fetch() with a stand-in for urllib.request.urlopen."""

    class Response:
        def __init__(self, body=b"hello", status=200):
            self.body, self.status = body, status

        def read(self, size):
            return self.body[:size]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def http_error(self, code):
        return urllib.error.HTTPError("https://example.org/", code, "an error", {}, io.BytesIO(b""))

    def fetch(self, *answers):
        """Call fetch(); each answer is returned, or raised when it is an exception."""
        self.requests, self.pauses = [], []
        remaining = list(answers)

        def urlopen(request, timeout):
            self.requests.append(request)
            answer = remaining.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        return smoke.fetch("https://example.org/page", sleep=self.pauses.append, urlopen=urlopen)

    def test_a_page(self):
        self.assertEqual(self.fetch(self.Response(b"<p>caf\xc3\xa9</p>")), smoke.Page(200, "<p>café</p>"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].get_header("User-agent"), "gh-pages-smoke-test")
        self.assertEqual(self.pauses, [])

    def test_only_the_start_of_a_big_page_is_read(self):
        got = self.fetch(self.Response(b"x" * (smoke.MAX_BYTES + 5)))
        self.assertEqual(len(got.body), smoke.MAX_BYTES)

    def test_bytes_that_are_not_text_do_not_stop_the_test(self):
        self.assertEqual(self.fetch(self.Response(b"\xff\xfeok")).status, 200)

    def test_not_found_is_final(self):
        self.assertEqual(self.fetch(self.http_error(404)), smoke.Page(404))
        self.assertEqual(len(self.requests), 1)

    def test_a_server_error_is_tried_again(self):
        self.assertEqual(self.fetch(self.http_error(503), self.http_error(429), self.Response()).status, 200)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.pauses, [2, 4])

    def test_a_server_error_that_stays(self):
        self.assertEqual(self.fetch(*[self.http_error(502)] * 3), smoke.Page(502))
        self.assertEqual(self.pauses, [2, 4])

    def test_no_answer(self):
        got = self.fetch(
            urllib.error.URLError("name not known"), TimeoutError("timed out"), ConnectionResetError("reset")
        )
        self.assertEqual(got.status, 0)
        self.assertEqual(got.error, "reset")
        self.assertEqual(len(self.requests), 3)

    def test_no_answer_at_first(self):
        self.assertEqual(self.fetch(urllib.error.URLError("name not known"), self.Response()).status, 200)


class AuditTest(unittest.TestCase):
    def test_a_healthy_site(self):
        site = FakeSite()
        result = smoke.audit(SITE, site)
        self.assertIsNone(result.problem)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.results), 19)
        self.assertEqual([item.verdict for item in result.results], [smoke.RIGHT] * 19)
        self.assertEqual(site.fetched[0], SITE.url)
        self.assertEqual(len(site.fetched), 20)

    def test_findings(self):
        site = FakeSite({
            "coverage": page("coverage-placeholder.html"),
            "chromatic": NOT_FOUND,
            "prs/101/chromatic/build.html": page("chromatic-undefined.html"),
            "prs/102/coverage": page("javadoc.html"),
        })
        result = smoke.audit(SITE, site)
        self.assertFalse(result.ok)
        self.assertEqual(
            {item.link.path: item.found for item in result.having(smoke.NOT_RIGHT)},
            {
                "coverage": 'a page that says "Coverage artifacts were not generated"',
                "chromatic": "HTTP 404 (not found)",
                "prs/101/chromatic/build.html": "a page that forwards to `undefined`",
                "prs/102/coverage": 'a page without "Code coverage report for" '
                                    '(its title is "Overview (proj-example 1.0.0 API)")',
            },
        )
        self.assertEqual(len(result.having(smoke.RIGHT)), 15)

    def test_the_index_page_is_missing(self):
        result = smoke.audit(SITE, FakeSite(index=NOT_FOUND))
        self.assertFalse(result.ok)
        self.assertEqual(
            result.problem,
            "The index page https://ucsb-cs156.github.io/proj-example/ could not be read: HTTP 404 (not found).",
        )
        self.assertEqual(result.results, ())

    def test_the_index_page_has_no_report_links(self):
        index = smoke.Page(200, '<h1>Hello</h1><a href="https://github.com/ucsb-cs156/proj-example">repo</a>')
        result = smoke.audit(SITE, FakeSite(index=index))
        self.assertFalse(result.ok)
        self.assertEqual(
            result.problem, "The index page https://ucsb-cs156.github.io/proj-example/ has no links to reports."
        )

    def test_a_link_of_an_unknown_kind_is_reported_but_is_not_a_failure(self):
        index = smoke.Page(200, '<a href="javadoc">javadoc</a> <a href="lighthouse">Lighthouse</a>')
        result = smoke.audit(SITE, FakeSite({"lighthouse": smoke.Page(200, "a new report")}, index=index))
        self.assertTrue(result.ok)
        self.assertEqual([item.link.path for item in result.having(smoke.UNKNOWN)], ["lighthouse"])
        self.assertEqual([item.link.path for item in result.having(smoke.RIGHT)], ["javadoc"])

    def test_a_link_of_an_unknown_kind_that_is_dead_is_a_failure(self):
        index = smoke.Page(200, '<a href="javadoc">javadoc</a> <a href="lighthouse">Lighthouse</a>')
        result = smoke.audit(SITE, FakeSite(index=index))
        self.assertFalse(result.ok)
        self.assertEqual([item.link.path for item in result.having(smoke.NOT_RIGHT)], ["lighthouse"])
        self.assertEqual(result.having(smoke.UNKNOWN), [])


class SummaryTest(unittest.TestCase):
    def test_a_healthy_site(self):
        text = smoke.summary(smoke.audit(SITE, FakeSite()))
        self.assertIn(
            "## Smoke test of the site of [ucsb-cs156/proj-example](https://ucsb-cs156.github.io/proj-example/)",
            text,
        )
        self.assertIn("Checked 19 report links on the index page: all right.", text)
        self.assertNotIn("| Row | Link | Expected | Found |", text)
        self.assertNotIn("unknown kind", text)
        self.assertIn("<details><summary>All 19 report links</summary>", text)
        self.assertIn(
            "| main | [`javadoc`](https://ucsb-cs156.github.io/proj-example/javadoc) | javadoc | right |", text
        )
        self.assertIn(
            "| [PR 102](https://github.com/ucsb-cs156/proj-example/pull/102) "
            "| [`prs/102/chromatic/build.html`](https://ucsb-cs156.github.io/proj-example/prs/102/chromatic/build.html) "
            "| chromatic build info | right |",
            text,
        )

    def test_findings(self):
        site = FakeSite({"coverage": page("coverage-placeholder.html"), "prs/101/pitest": NOT_FOUND})
        text = smoke.summary(smoke.audit(SITE, site))
        self.assertIn("Checked 19 report links on the index page: **2 not right**, 17 right.", text)
        self.assertIn(
            "| main | [`coverage`](https://ucsb-cs156.github.io/proj-example/coverage) | a frontend coverage report "
            '| a page that says "Coverage artifacts were not generated" |',
            text,
        )
        self.assertIn(
            "| [PR 101](https://github.com/ucsb-cs156/proj-example/pull/101) "
            "| [`prs/101/pitest`](https://ucsb-cs156.github.io/proj-example/prs/101/pitest) "
            "| a Pitest mutation testing report | HTTP 404 (not found) |",
            text,
        )
        self.assertIn("| pitest | **not right**: HTTP 404 (not found) |", text)

    def test_one_link(self):
        index = smoke.Page(200, '<a href="javadoc">javadoc</a>')
        text = smoke.summary(smoke.audit(SITE, FakeSite(index=index)))
        self.assertIn("Checked 1 report link on the index page: all right.", text)
        self.assertIn("<details><summary>All 1 report link</summary>", text)

    def test_links_of_an_unknown_kind(self):
        index = smoke.Page(200, '<a href="javadoc">javadoc</a> <a href="lighthouse">Light|house</a>')
        site = FakeSite({"lighthouse": smoke.Page(200, "a new report")}, index=index)
        text = smoke.summary(smoke.audit(SITE, site))
        self.assertIn("Checked 2 report links on the index page: all right.", text)
        self.assertIn("### Links of an unknown kind: 1", text)
        self.assertIn(
            "| main | [`lighthouse`](https://ucsb-cs156.github.io/proj-example/lighthouse) | Light\\|house |", text
        )
        self.assertIn("| ? | unknown kind |", text)

    def test_a_site_that_could_not_be_checked(self):
        text = smoke.summary(smoke.audit(SITE, FakeSite(index=NOT_FOUND)))
        self.assertIn(
            "**The index page https://ucsb-cs156.github.io/proj-example/ could not be read: HTTP 404 (not found).** "
            "No link was checked.",
            text,
        )
        self.assertNotIn("<details>", text)


class MainTest(unittest.TestCase):
    URL = "https://ucsb-cs156.github.io/proj-example"

    def test_a_healthy_site(self):
        status, out, summary = run_main(["--site-url", self.URL], FakeSite())
        self.assertEqual(status, 0)
        self.assertIn("all right", out)
        self.assertIn("all right", summary)
        self.assertNotIn("::error", out)
        self.assertNotIn("::warning", out)

    def test_a_team_site_given_by_the_address_of_its_repository(self):
        team = smoke.Site("ucsb-cs156-f26", "proj-courses-f26-01")
        site = FakeSite(site=team)
        status, out, _ = run_main(["--site-url", "https://github.com/ucsb-cs156-f26/proj-courses-f26-01"], site)
        self.assertEqual(status, 0)
        self.assertEqual(site.fetched[0], "https://ucsb-cs156-f26.github.io/proj-courses-f26-01/")
        self.assertIn("[ucsb-cs156-f26/proj-courses-f26-01]", out)

    def test_findings_fail_the_run(self):
        site = FakeSite({"chromatic": NOT_FOUND, "prs/102/coverage": page("coverage-placeholder.html")})
        status, out, summary = run_main(["--site-url", self.URL], site)
        self.assertEqual(status, 1)
        self.assertIn("**2 not right**", summary)
        self.assertIn(
            "::error title=ucsb-cs156/proj-example%3A chromatic::Expected a page that forwards to a Storybook on "
            "chromatic.com, found HTTP 404 (not found). https://ucsb-cs156.github.io/proj-example/chromatic",
            out,
        )
        self.assertEqual(out.count("::error"), 2)

    def test_report_only_reports_the_same_but_passes(self):
        site = FakeSite({"chromatic": NOT_FOUND})
        status, out, summary = run_main(["--site-url", self.URL, "--report-only"], site)
        self.assertEqual(status, 0)
        self.assertIn("**1 not right**", summary)
        self.assertIn("::warning title=ucsb-cs156/proj-example%3A chromatic::", out)
        self.assertNotIn("::error", out)

    def test_report_only_still_fails_when_the_site_cannot_be_read(self):
        status, out, summary = run_main(["--site-url", self.URL, "--report-only"], FakeSite(index=NOT_FOUND))
        self.assertEqual(status, 1)
        self.assertIn("could not be read", summary)
        self.assertIn("::error title=ucsb-cs156/proj-example%3A the site could not be checked::", out)

    def test_a_link_of_an_unknown_kind_gives_a_warning(self):
        index = smoke.Page(200, '<a href="javadoc">javadoc</a> <a href="lighthouse">Lighthouse</a>')
        site = FakeSite({"lighthouse": smoke.Page(200, "a new report")}, index=index)
        status, out, _ = run_main(["--site-url", self.URL], site)
        self.assertEqual(status, 0)
        self.assertIn("::warning title=ucsb-cs156/proj-example%3A lighthouse::This link is of an unknown kind", out)

    def test_an_address_that_is_not_a_course_site(self):
        site = FakeSite()
        status, out, summary = run_main(["--site-url", "https://example.com/proj-dining"], site)
        self.assertEqual(status, 2)
        self.assertIn("::error title=Not the address of a course site::", out)
        self.assertEqual(site.fetched, [])
        self.assertEqual(summary, "")

    def test_an_address_with_line_breaks_cannot_write_other_commands(self):
        status, out, _ = run_main(["--site-url", "https://example.com/x\n::error::made up"], FakeSite())
        self.assertEqual(status, 2)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("%0A", out)


if __name__ == "__main__":
    unittest.main()
