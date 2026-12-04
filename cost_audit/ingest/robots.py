"""Reading what a server says about automated clients: its robots.txt policy and bot challenges."""

from __future__ import annotations

from urllib.robotparser import RobotFileParser

import httpx


def block_reason(response: httpx.Response) -> str | None:
    """Why the server refused an automated client, or None. AWS WAF answers its
    JavaScript challenge with HTTP 202 and an empty body (EUR-Lex)."""
    waf_action = response.headers.get("x-amzn-waf-action")
    if waf_action:
        return f"AWS WAF {waf_action} (HTTP {response.status_code})"
    if response.status_code in (401, 403):
        return f"HTTP {response.status_code}"
    return None


def robots_policy(response: httpx.Response | None, failure: str = "") -> tuple[RobotFileParser, str | None]:
    """An origin's policy from its robots.txt `response` (None, with the `failure`, when the request failed) and
    why it could not be read, or None. Following urllib: 401/403 forbid everything, other 4xx mean no rules. A
    robots.txt that could not be read (bot challenge, 5xx, network) forbids everything too."""
    parser = RobotFileParser()
    if response is None:
        unreadable = failure
    elif block := block_reason(response):
        unreadable = f"robots.txt: {block}"
    elif response.status_code == 200:
        parser.parse(response.text.splitlines())
        return parser, None
    elif 400 <= response.status_code < 500:
        parser.allow_all = True
        return parser, None
    else:
        unreadable = f"robots.txt: HTTP {response.status_code}"
    parser.disallow_all = True
    return parser, unreadable
