"""
Unit tests for slack_reflection_prompt.py.

Run from the root of the ucsb-cs156/workflows repo with:

    python3 -m unittest python/test_slack_reflection_prompt.py

The tests do not use the network: a stand-in for urlopen plays Slack and the
course's website.
"""

import contextlib
import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))

import slack_reflection_prompt as srp  # noqa: E402

TEAM = "ucsb-cs156-f26/proj-courses-f26-01"
PAGE = "https://ucsb-cs156.github.io/f26/info/reflection.html"
DAY = date(2026, 11, 12)


class FakeWeb:
    """Answers the requests of the script, and remembers what was posted."""

    def __init__(self, channels=("general", "team-f26-01", "team-f26-11"), pages=(PAGE,), per_page=2,
                 private_allowed=True, refuse_post=""):
        self.channels, self.pages, self.per_page = list(channels), pages, per_page
        self.private_allowed, self.refuse_post = private_allowed, refuse_post
        self.posted, self.tokens, self.asked = [], set(), []

    def __call__(self, request, timeout=None):
        self.asked.append(request.full_url)
        if not request.full_url.startswith(srp.SLACK):
            if request.full_url not in self.pages:
                raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
            return contextlib.closing(io.BytesIO(b""))
        self.tokens.add(request.get_header("Authorization"))
        method = request.full_url.removeprefix(srp.SLACK)
        answer = {"conversations.list": self.list, "chat.postMessage": self.post}[method](request.data.decode())
        return contextlib.closing(io.BytesIO(json.dumps(answer).encode()))

    def list(self, data):
        query = parse_qs(data)
        if "private_channel" in query["types"][0] and not self.private_allowed:
            return {"ok": False, "error": "missing_scope"}
        start = int(query.get("cursor", ["0"])[0])
        end = start + self.per_page
        return {"ok": True, "channels": [{"name": c, "id": f"id of {c}"} for c in self.channels[start:end]],
                "response_metadata": {"next_cursor": str(end) if end < len(self.channels) else ""}}

    def post(self, data):
        if self.refuse_post:
            return {"ok": False, "error": self.refuse_post}
        self.posted.append(json.loads(data))
        return {"ok": True}


class Run(unittest.TestCase):
    def run_main(self, web, repo=TEAM, start="2026-11-05", end="2026-12-04", token="xoxb-test",
                 now="2026-11-12T16:10:00+00:00"):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(now).astimezone(tz)

        out = io.StringIO()
        with mock.patch.object(srp.urllib.request, "urlopen", web), mock.patch.object(srp, "datetime", Clock), \
                mock.patch.dict(os.environ, {srp.TOKEN: token}), contextlib.redirect_stdout(out):
            status = srp.main(["--repo", repo, "--start", start, "--end", end])
        return status, out.getvalue()

    def assert_silent(self, web, status, out, says):
        self.assertEqual(status, 0)
        self.assertIn(says, out)
        self.assertEqual(web.asked, [], "it must not ask Slack or the website for anything")

    def test_posts_to_the_channel_of_the_team(self):
        web = FakeWeb()
        status, out = self.run_main(web)
        self.assertEqual((status, len(web.posted)), (0, 1))
        self.assertEqual(web.posted[0]["channel"], "id of team-f26-01")
        self.assertEqual(web.posted[0]["text"], "Weekly Reflection Prompt")
        self.assertIn(f"<{PAGE}>", json.dumps(web.posted[0]["blocks"]))
        self.assertEqual(web.tokens, {"Bearer xoxb-test"})
        self.assertIn("Posted the prompt to #team-f26-01.", out)

    def test_without_dates_does_nothing_and_does_not_warn(self):
        web = FakeWeb()
        status, out = self.run_main(web, start="", end=" ")
        self.assert_silent(web, status, out, "Nothing to post. No start date and no end date are set.")
        self.assertNotIn("::", out)

    def test_with_one_date_or_a_bad_one_does_nothing_and_warns(self):
        for start, end, says in (("2026-11-05", "", "The end date is not set"),
                                 ("", "2026-12-04", "The start date is not set"),
                                 ("2026-11-05", "Dec 4", "The end date 'Dec 4' is not a date"),
                                 ("2026-02-30", "2026-12-04", "The start date '2026-02-30' is not a date"),
                                 ("20261105", "2026-12-04", "The start date '20261105' is not a date")):
            with self.subTest(start=start, end=end):
                web = FakeWeb()
                status, out = self.run_main(web, start=start, end=end)
                self.assert_silent(web, status, out, says)
                self.assertTrue(out.startswith("::warning "), out)

    def test_the_first_and_the_last_day_are_included(self):
        for day, posts in ((4, False), (5, True), (12, True), (13, False)):
            with self.subTest(day=day):
                web = FakeWeb()
                self.run_main(web, end="2026-11-12", now=f"2026-11-{day:02}T16:10:00+00:00")
                self.assertEqual(len(web.posted), int(posts))

    def test_the_day_is_the_one_in_california(self):
        web = FakeWeb()
        # 6 pm on the last day in California is the next day already in UTC
        self.run_main(web, end="2026-11-12", now="2026-11-13T02:00:00+00:00")
        self.assertEqual(len(web.posted), 1)

    def test_never_posts_for_a_repository_without_a_team(self):
        for repo, says in (("ucsb-cs156/proj-courses", "ucsb-cs156 itself"),
                           ("ucsb-cs156/proj-courses-f26-01", "ucsb-cs156 itself"),
                           ("ucsb-cs156-f26/STARTER-proj-f26-01", "STARTER"),
                           ("ucsb-cs156-f26/membership-scripts", "does not end in a quarter and a team")):
            with self.subTest(repo=repo):
                web = FakeWeb()
                status, out = self.run_main(web, repo=repo)
                self.assert_silent(web, status, out, says)

    def test_leaves_the_link_out_when_the_quarter_has_no_page(self):
        web = FakeWeb(pages=())
        status, _ = self.run_main(web)
        self.assertEqual((status, len(web.posted)), (0, 1))
        self.assertNotIn("For more info", json.dumps(web.posted[0]["blocks"]))

    def test_leaves_the_link_out_when_the_organization_names_no_quarter(self):
        web = FakeWeb()
        self.run_main(web, repo="some-org/proj-courses-f26-01")
        self.assertEqual(len(web.posted), 1)
        self.assertNotIn("For more info", json.dumps(web.posted[0]["blocks"]))

    def test_a_bot_that_may_not_list_private_channels_still_posts(self):
        web = FakeWeb(private_allowed=False)
        status, _ = self.run_main(web)
        self.assertEqual((status, len(web.posted)), (0, 1))

    def test_fails_when_the_channel_is_missing(self):
        web = FakeWeb(channels=("general", "old-f26-01"))
        status, out = self.run_main(web)
        self.assertEqual((status, web.posted), (1, []))
        self.assertIn("::error title=No reflection prompt::The bot sees no Slack channel team-f26-01.", out)
        self.assertIn("old-f26-01", out)

    def test_fails_when_slack_refuses_the_message(self):
        status, out = self.run_main(FakeWeb(refuse_post="not_in_channel"))
        self.assertEqual(status, 1)
        self.assertIn("Slack refused chat.postMessage: not_in_channel", out)

    def test_fails_without_a_token(self):
        web = FakeWeb()
        status, out = self.run_main(web, token="")
        self.assertEqual((status, web.asked), (1, []))
        self.assertIn("SLACK_BOT_USER_OAUTH_ACCESS_TOKEN is not set", out)


if __name__ == "__main__":
    unittest.main()
