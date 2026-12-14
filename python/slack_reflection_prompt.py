#!/usr/bin/env python3
"""
Post the weekly reflection prompt to a team's Slack channel
(ucsb-cs156/workflows#124).  Used by 85-slack-reflection-prompt.yml.

    python3 slack_reflection_prompt.py --repo ucsb-cs156-f26/proj-courses-f26-01 \
      --start 2026-11-05 --end 2026-12-04

It posts only from the first to the last day, both included, in Pacific time.
Without dates it does nothing.  With only one of them, or with one that is not a
date, it does nothing either, and shows a warning.  It never posts for the
repositories of ucsb-cs156 itself, for STARTER repositories, or for a repository
whose name does not end in a quarter and a team.

The channel is team-<quarter>-<team>: the team of proj-courses-f26-01 reads
team-f26-01.  The message links to the reflection page of the quarter, which
comes from the name of the organization, if there is such a page.

The token of the Slack bot comes from SLACK_BOT_USER_OAUTH_ACCESS_TOKEN.  The bot
needs the scopes channels:read and chat:write, and groups:read when the channel is
private, and it has to be a member of the channel.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

SLACK = "https://slack.com/api/"
SITE = "https://ucsb-cs156.github.io"
TITLE = "Weekly Reflection Prompt"
TOKEN = "SLACK_BOT_USER_OAUTH_ACCESS_TOKEN"

_TEAM = re.compile(r"-([fwsm]\d\d-\w+)$", re.I)  # the end of proj-courses-f26-01
_QUARTER = re.compile(r"-([fwsm]\d\d)$", re.I)  # the end of ucsb-cs156-f26

QUESTIONS = (
    "What *factors* does the team think are important in evaluating individual contributions "
    "(e.g. size, complexity, scope of various tasks, individual circumstances, etc.)",
    "Is each of us contributing in a *fair and equitable* way to finishing the work that needs "
    "to be done? (including coding, code review and other contributions)?",
    "Are we holding each other *accountable*?",
    "Is each of us doing *high quality* work?",
)


class PromptError(Exception):
    """Something the person who looks at the run has to know; no traceback."""


class BadDates(PromptError):
    """The dates cannot be used."""


def parse_day(text: str) -> date | None:
    """The day that YYYY-MM-DD stands for, or None."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:  # such as 2026-02-30
        return None


def why_not_today(start: str, end: str, today: date) -> str:
    """Why there is no prompt today, or "" if there is one.  Raises BadDates."""
    start, end = start.strip(), end.strip()
    if not start and not end:
        return "No start date and no end date are set."
    for name, value in (("start", start), ("end", end)):
        if not value:
            raise BadDates(f"The {name} date is not set, but the other one is.")
        if parse_day(value) is None:
            raise BadDates(f"The {name} date '{value}' is not a date of the form YYYY-MM-DD.")
    if today < parse_day(start):
        return f"Today, {today}, is before the first day, {start}."
    if today > parse_day(end):
        return f"Today, {today}, is after the last day, {end}."
    return ""


def why_not_here(repo: str) -> str:
    """Why this repository gets no prompt, or "" if it does."""
    owner, name = repo.split("/")
    if owner.lower() == "ucsb-cs156":
        return "Repositories of ucsb-cs156 itself have no team."
    if name.startswith("STARTER"):
        return "STARTER repositories have no team."
    if not _TEAM.search(name):
        return f"The name {name} does not end in a quarter and a team, such as f26-01."
    return ""


def channel_of(repo: str) -> str:
    """The name of the Slack channel of the repository's team."""
    return "team-" + _TEAM.search(repo).group(1).lower()


def reflection_page(repo: str) -> str:
    """The address of the reflection page of the quarter, or "" if there is none."""
    quarter = _QUARTER.search(repo.split("/")[0])
    if not quarter:
        return ""
    url = f"{SITE}/{quarter.group(1).lower()}/info/reflection.html"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30):
            return url
    except OSError as e:  # also an HTTP error, and no answer in time
        print(f"The message gets no link, because {url} cannot be read: {e}")
        return ""


def blocks(page: str) -> list[dict]:
    """The message, in Slack's blocks."""
    def section(text: str) -> dict:
        return {"type": "section", "text": {"type": "mrkdwn", "text": text}}

    def context(text: str) -> dict:
        return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}

    divider = {"type": "divider"}
    message = [
        section(f"⚖️🤝💭 *{TITLE}* 💭🤝⚖️"),
        divider,
        section("Hey team! It's time for our weekly reflection on contributions and team dynamics. "
                "Consider the following things:"),
        *(context(f"> ({n}) {question}") for n, question in enumerate(QUESTIONS, 1)),
        section("To earn credit for this graded participation activity, each team member is required "
                "to respond to this post (by *replying on this thread*; click the `Reply in thread` "
                "button) with a few sentences that address these points, and then participate in a "
                "brief group discussion on this thread (responding to what others have said)."),
        divider,
    ]
    if page:
        message += [context(f"For more info and an example, see: <{page}>"), divider]
    return message


def slack(method: str, token: str, data: bytes, content_type: str) -> dict:
    """Call a method of Slack's Web API, and return its answer."""
    request = urllib.request.Request(SLACK + method, data=data, headers={
        "Authorization": f"Bearer {token}", "Content-Type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            answer = json.load(response)
    except (OSError, ValueError) as e:
        raise PromptError(f"Slack did not answer {method}: {e}") from e
    if not answer.get("ok"):
        raise PromptError(f"Slack refused {method}: {answer.get('error', 'no reason given')}")
    return answer


def list_channels(token: str, types: str) -> dict[str, str]:
    """The names and the ids of the channels that the bot can see."""
    channels: dict[str, str] = {}
    cursor = ""
    while True:
        query = {"types": types, "limit": 1000, "exclude_archived": "true", "cursor": cursor}
        answer = slack("conversations.list", token, urlencode(query).encode(),
                       "application/x-www-form-urlencoded")
        channels.update((c["name"], c["id"]) for c in answer["channels"])
        cursor = answer.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            return channels


def find_channel(token: str, name: str) -> str:
    """The id of the channel with this name."""
    try:
        channels = list_channels(token, "public_channel,private_channel")
    except PromptError as e:
        # A bot without the scope groups:read may not ask for private channels.
        if "missing_scope" not in str(e):
            raise
        channels = list_channels(token, "public_channel")
    if name not in channels:
        team = name.removeprefix("team-")
        similar = ", ".join(sorted(c for c in channels if team in c)) or "none"
        raise PromptError(f"The bot sees no Slack channel {name}. Channels with {team} in their name: {similar}.")
    return channels[name]


def post(token: str, channel: str, page: str) -> None:
    body = {"channel": channel, "text": TITLE, "blocks": blocks(page)}  # the text is for notifications
    slack("chat.postMessage", token, json.dumps(body).encode(), "application/json; charset=utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post the weekly reflection prompt to a team's Slack channel.")
    parser.add_argument("--repo", required=True, help="owner/name of the team's repository")
    parser.add_argument("--start", default="", help="first day, YYYY-MM-DD")
    parser.add_argument("--end", default="", help="last day, YYYY-MM-DD")
    args = parser.parse_args(argv)

    try:
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
        reason = why_not_today(args.start, args.end, today) or why_not_here(args.repo)
        if reason:
            print(f"Nothing to post. {reason}")
            return 0
        token = os.environ.get(TOKEN, "")
        if not token:
            raise PromptError(f"The secret {TOKEN} is not set for this repository.")
        channel = channel_of(args.repo)
        post(token, find_channel(token, channel), reflection_page(args.repo))
        print(f"Posted the prompt to #{channel}.")
        return 0
    except BadDates as e:
        print(f"::warning title=No reflection prompt::{e} Nothing is posted until both dates are right.")
        return 0
    except PromptError as e:
        print(f"::error title=No reflection prompt::{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
