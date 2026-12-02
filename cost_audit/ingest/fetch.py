"""Polite HTTP for the crawler: robots.txt, spacing per host, retries, the Wayback Machine, link discovery."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import unquote, urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

USER_AGENT = "cost-audit-rag-crawler/0.1 (interchange fee research; honours robots.txt)"
WAYBACK = "web.archive.org"
ATTEMPTS = 4
RETRY_STATUSES = (429, 500, 502, 503, 504)


class FetchError(Exception):
    def __init__(self, status: str, detail: str = ""):
        super().__init__(f"{status}: {detail}" if detail else status)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class Fetched:
    url: str  # the publisher's URL
    fetched_url: str  # what was requested: equals url, or the Wayback snapshot
    content: bytes
    content_type: str
    last_modified: str | None
    snapshot: str | None  # Wayback timestamp, when fetched through the archive

    @property
    def kind(self) -> str:
        head = self.content[:512].lstrip().lower()
        if self.content.startswith(b"%PDF-"):
            return "pdf"
        if "html" in self.content_type or head.startswith((b"<!doctype html", b"<html")):
            return "html"
        return "other"

    def expect(self, kind: str) -> Fetched:
        """self, or FetchError when the server sent something else (a login page instead of a PDF)."""
        if self.kind != kind:
            raise FetchError("unexpected_content", f"expected {kind}, got {self.kind}")
        return self


class Fetcher:
    """HTTP client that honours robots.txt and its Crawl-delay per origin, spaces requests per host and retries."""

    def __init__(self, delay: float):
        self.client = httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=90)
        self.delay = delay
        self.last_hit: dict[str, float] = {}
        self.crawl_delay: dict[str, float] = {}
        self.robots: dict[str, RobotFileParser] = {}
        self.robots_unreadable: dict[str, str] = {}  # origin → why its robots.txt could not be read
        self.pages: dict[tuple[str, bool], Fetched] = {}

    def get(self, url: str, *, wayback: bool, timestamp: str | None = None) -> Fetched:
        """Fetch `url` live, or its Wayback snapshot (the latest unless `timestamp` is given). Raises FetchError."""
        snapshot = None
        target = url
        if wayback:
            snapshot = timestamp or self._latest_snapshot(url)
            target = f"https://{WAYBACK}/web/{snapshot}id_/{url}"
        if not self._allowed(target):
            raise self._robots_refusal(target)
        response = self._request(target)
        block = _block_reason(response)
        if block:
            raise FetchError("blocked", f"{block} from {urlsplit(target).netloc}")
        if response.status_code != 200:
            raise FetchError(f"http_{response.status_code}", target)
        headers = response.headers
        return Fetched(
            url=url if wayback else str(response.url),
            fetched_url=str(response.url),
            content=response.content,
            content_type=headers.get("content-type", "").lower(),
            last_modified=headers.get("x-archive-orig-last-modified" if wayback else "last-modified"),
            snapshot=snapshot,
        )

    def get_page(self, url: str, *, wayback: bool) -> Fetched:
        """Like get(), cached for the run: several sources can share one listing page."""
        key = (url, wayback)
        if key not in self.pages:
            self.pages[key] = self.get(url, wayback=wayback)
        return self.pages[key]

    def get_snapshot(self, url: str, timestamp: str) -> Fetched:
        return self.get(url, wayback=True, timestamp=timestamp)

    def versions(self, url: str, since: str) -> list[tuple[str, str]]:
        """(timestamp, digest) of each run of identical content the Wayback Machine captured for `url`: the
        run in force on `since` (YYYY-MM-DD) and every later one, oldest first. The timestamp is the FIRST
        capture of that content, however long ago, so it dates the version; the digest is the base32 SHA-1 of
        the payload, comparable with the bytes of a stored file."""
        response = self._request(
            f"https://{WAYBACK}/cdx/search/cdx",
            params={"url": url, "fl": "timestamp,digest", "filter": "statuscode:200", "collapse": "digest"},
        )
        if response.status_code != 200:
            raise FetchError(f"http_{response.status_code}", f"Wayback CDX listing of {url}")
        runs = sorted(tuple(line.split()[:2]) for line in response.text.splitlines() if line.strip())
        cutoff = since.replace("-", "") + "000000"
        return [run for run in runs if run[0] < cutoff][-1:] + [run for run in runs if run[0] >= cutoff]

    def _latest_snapshot(self, url: str) -> str:
        response = self._request(
            f"https://{WAYBACK}/cdx/search/cdx",
            params={"url": url, "fl": "timestamp", "filter": "statuscode:200", "limit": "-1"},
        )
        timestamps = response.text.split() if response.status_code == 200 else []
        if not timestamps:
            raise FetchError("not_archived", f"no Wayback snapshot of {url}")
        return timestamps[-1]

    def _robots_refusal(self, target: str) -> FetchError:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(target))
        if origin in self.robots_unreadable:
            return FetchError("robots_unreadable", self.robots_unreadable[origin])
        return FetchError("robots_disallowed", target)

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        parser = self.robots.get(origin)
        if parser is None:
            parser = self._read_robots(origin)
            parser.modified()
            self.crawl_delay[parts.netloc] = float(parser.crawl_delay(USER_AGENT) or 0)
            self.robots[origin] = parser
        return parser.can_fetch(USER_AGENT, url)

    def _read_robots(self, origin: str) -> RobotFileParser:
        """The origin's policy, following urllib: 401/403 forbid everything, other 4xx mean no rules. A robots.txt
        that could not be read (bot challenge, 5xx, network) forbids everything too and is recorded as unreadable."""
        parser = RobotFileParser()
        try:
            response = self._request(origin + "/robots.txt")
        except FetchError as error:
            return self._forbid_all(parser, origin, str(error))
        block = _block_reason(response)
        if block:
            return self._forbid_all(parser, origin, f"robots.txt: {block}")
        if response.status_code == 200:
            parser.parse(response.text.splitlines())
        elif 400 <= response.status_code < 500:
            parser.allow_all = True
        else:
            return self._forbid_all(parser, origin, f"robots.txt: HTTP {response.status_code}")
        return parser

    def _forbid_all(self, parser: RobotFileParser, origin: str, reason: str) -> RobotFileParser:
        parser.disallow_all = True
        self.robots_unreadable[origin] = reason
        return parser

    def _request(self, url: str, params: dict | None = None) -> httpx.Response:
        host = urlsplit(url).netloc
        for attempt in range(ATTEMPTS):
            self._wait_for_turn(host)
            final = attempt == ATTEMPTS - 1
            try:
                response = self.client.get(url, params=params)
            except httpx.TransportError as error:
                if final:
                    raise FetchError("network", f"{url}: {error}") from error
                time.sleep(_backoff(attempt))
                continue
            if response.status_code in RETRY_STATUSES and not final:
                retry_after = response.headers.get("retry-after", "")
                time.sleep(int(retry_after) if retry_after.isdigit() else _backoff(attempt))
                continue
            return response
        raise AssertionError("unreachable")

    def _wait_for_turn(self, host: str) -> None:
        gap = max(self.delay * (2 if host == WAYBACK else 1), self.crawl_delay.get(host, 0.0))
        wait = gap - (time.monotonic() - self.last_hit.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self.last_hit[host] = time.monotonic()


def _backoff(attempt: int) -> float:
    return 5 * 2**attempt


def _block_reason(response: httpx.Response) -> str | None:
    """Why the server refused an automated client, or None. AWS WAF answers its
    JavaScript challenge with HTTP 202 and an empty body (EUR-Lex)."""
    waf_action = response.headers.get("x-amzn-waf-action")
    if waf_action:
        return f"AWS WAF {waf_action} (HTTP {response.status_code})"
    if response.status_code in (401, 403):
        return f"HTTP {response.status_code}"
    return None


def discover_links(page: Fetched, pattern: re.Pattern[str]) -> dict[str, str]:
    """Absolute URL → label, for links on `page` whose decoded URL matches `pattern`.
    The label is the nearest preceding heading plus the link text, because link
    texts alone are often "Download pdf" or "See more" (mastercard.com)."""
    soup = BeautifulSoup(page.content, "lxml")
    links: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        url = urldefrag(urljoin(page.url, anchor["href"].strip()))[0]
        if not url.startswith("http") or not pattern.search(unquote(url)) or url in links:
            continue
        text = _clean_label(anchor.get_text(" ", strip=True) or anchor.get("aria-label") or anchor.get("title") or "")
        heading = anchor.find_previous(["h1", "h2", "h3", "h4", "h5", "h6"])
        context = _clean_label(heading.get_text(" ", strip=True)) if heading else ""
        if context and context.lower() not in text.lower():
            text = f"{context}: {text}" if text else context
        links[url] = text
    return links


def _clean_label(text: str) -> str:
    """Collapse whitespace and drop zero-width and direction marks."""
    return " ".join(re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", text).split())
