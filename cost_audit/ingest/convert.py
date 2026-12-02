"""Turn a fetched PDF or HTML page into Markdown, and read metadata hints from it.

The hints (effective date, country, card type) help a reviewer find a document; they are never the rate of record."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pycountry
import pymupdf
import pymupdf4llm
from bs4 import BeautifulSoup
from markdownify import markdownify


def pdf_to_markdown(path: Path) -> tuple[str, int, str | None]:
    """Markdown with a `<!-- page N -->` marker before each page, page count, PDF title."""
    with pymupdf.open(path) as doc:
        pages = doc.page_count
        title = (doc.metadata or {}).get("title") or None
        chunks = pymupdf4llm.to_markdown(doc, page_chunks=True, use_ocr=False, show_progress=False)
    parts = []
    for index, chunk in enumerate(chunks, start=1):
        number = chunk.get("metadata", {}).get("page_number") or index
        parts.append(f"<!-- page {number} -->\n\n{chunk['text'].strip()}\n")
    return "\n".join(parts), pages, title


def html_to_markdown(content: bytes) -> tuple[str, str | None]:
    soup = BeautifulSoup(content, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else None
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer", "form", "iframe"]):
        tag.decompose()
    # Layout tables wrapping the real ones (visa.com.br) would collapse into one
    # unreadable row: turn every table that contains a table into plain blocks.
    for outer in soup.find_all("table"):
        if outer.find("table") is not None:
            for part in outer.find_all(["caption", "thead", "tbody", "tfoot", "tr", "th", "td"]):
                if part.find_parent("table") is outer:
                    part.name = "div"
            outer.name = "div"
    root = soup.find("main") or soup.body or soup
    markdown = markdownify(str(root), heading_style="ATX", strip=["img", "button"])
    return re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n", title


# ── Effective date ───────────────────────────────────────────────────────────

MONTHS = {
    "jan": 1, "ene": 1, "feb": 2, "fev": 2, "mar": 3, "apr": 4, "abr": 4, "may": 5, "mai": 5,
    "jun": 6, "jul": 7, "aug": 8, "ago": 8, "sep": 9, "set": 9, "oct": 10, "out": 10,
    "nov": 11, "dec": 12, "dic": 12, "dez": 12,
}
_DATE_PATTERNS = [  # (regex, group order) on lowercased text
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s\-/.]+(?:de\s+)?([a-zçé]{3,10})\.?[\s\-/.,]+(?:de\s+|del\s+)?(\d{4}|\d{2})\b"), "dmy"),
    (re.compile(r"\b([a-zçé]{3,10})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"), "mdy"),
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b"), "dmy"),
    (re.compile(r"\b([a-zçé]{3,10})\.?\s+(?:de\s+)?(\d{4})\b"), "my"),
]
_EFFECTIVE = re.compile(
    r"effective|valid from|valid as of|in force from|vigente|vigencia|a partir d|"
    r"válid[oa]s? (?:desde|a partir)|publicad[oa]|atualizad[oa]"
)


def _to_date(groups: tuple[str, ...], order: str) -> date | None:
    values = dict(zip(order, groups, strict=True)) if order != "my" else {"m": groups[0], "y": groups[1], "d": "1"}
    month = values["m"]
    month_number = int(month) if month.isdigit() else MONTHS.get(month[:3])
    year = int(values["y"]) + (2000 if len(values["y"]) == 2 else 0)
    try:
        return date(year, month_number or 0, int(values["d"]))
    except ValueError:
        return None


def _first_date(text: str, patterns=_DATE_PATTERNS) -> tuple[int, date] | None:
    found = []
    for pattern, order in patterns:
        for match in pattern.finditer(text):
            parsed = _to_date(match.groups(), order)
            if parsed and 1990 <= parsed.year <= 2100:
                found.append((match.start(), parsed))
                break
    return min(found) if found else None


def effective_date_hint(markdown: str) -> tuple[str | None, str | None]:
    """(ISO date, how it was found) from the document head: the latest date that
    follows an 'effective / valid from / vigente' keyword, else the first full date.
    Latest, because tables restate old section dates (Mastercard Europe keeps
    'Valid From 09-Apr-20' above a section updated 01-Oct-25)."""
    head = re.sub(r"[*_#|<>]", " ", markdown[:6000]).lower()
    found = []
    for keyword in _EFFECTIVE.finditer(head):
        hit = _first_date(head[keyword.end() : keyword.end() + 90])
        if hit:
            found.append((hit[1], keyword.group(0)))
    if found:
        latest, keyword = max(found)
        return latest.isoformat(), f"latest date after '{keyword}'"
    hit = _first_date(head[:2000], _DATE_PATTERNS[:4])
    return (hit[1].isoformat(), "first date in document") if hit else (None, None)


# ── Country and card type ────────────────────────────────────────────────────


def _words(text: str) -> str:
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # FinlandIntracountry → Finland Intracountry
    return " ".join(re.sub(r"[^a-z]+", " ", text.lower()).split())


def _country_names() -> dict[str, str]:
    names: dict[str, str] = {}
    for country in pycountry.countries:
        for attr in ("name", "common_name", "official_name"):
            value = getattr(country, attr, None)
            if value:
                names[_words(value)] = country.alpha_2
                names[_words(value.split(",")[0])] = country.alpha_2
    names.update({
        "united kingdom": "GB", "uk": "GB", "usa": "US", "czech": "CZ", "turkey": "TR",
        "russia": "RU", "macedonia": "MK", "moldova": "MD", "kosovo": "XK", "vatican": "VA",
        "bosnia": "BA", "kazhakstan": "KZ", "korea": "KR", "faroe islands": "FO",
    })
    return dict(sorted(names.items(), key=lambda item: -len(item[0])))


COUNTRY_NAMES = _country_names()
CARD_TYPES = {
    "credit": r"credit|cr[eé]dito", "debit": r"debit|d[eé]bito|maestro", "prepaid": r"prepaid|prepago|pr[eé]-?pago",
    "commercial": r"commercial|corporate|business|purchasing|comercial|empresarial",
}


def country_hint(link_text: str, filename: str) -> list[str]:
    """ISO codes named in the link text, else in the file name. Two-letter aliases
    only count in link text: Visa prefixes French and German file names with 'uk-'."""
    for text, allow_short in ((link_text, True), (filename, False)):
        haystack = f" {_words(text)} "
        codes = []
        for name, code in COUNTRY_NAMES.items():
            if (allow_short or len(name) > 3) and f" {name} " in haystack:
                codes.append(code)
                haystack = haystack.replace(f" {name} ", " ")
        if codes:
            return sorted(set(codes))
    return []


def card_type_hint(link_text: str, filename: str) -> list[str]:
    text = f"{link_text} {filename}".lower()
    return [name for name, pattern in CARD_TYPES.items() if re.search(pattern, text)]
