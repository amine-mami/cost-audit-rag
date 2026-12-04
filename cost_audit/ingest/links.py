"""Finding the documents a listing page links to."""

from __future__ import annotations

import re
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

from cost_audit.ingest.fetch import Fetched


def url_name(url: str) -> str:
    """The file name a URL ends with, decoded; the URL itself when it has none."""
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or url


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
