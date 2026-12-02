"""Which table was in force on a given date.

Validity belongs to a table, not to a document: one PDF can carry a table "Valid From: 01-Apr-24"
and another "Valid From: 01-Nov-26", and a renamed file is the same table. So:

    extract_valid_from / assign_valid_from   the "Valid from" date of each chunk
    family_key                               one table family across versions and renamed files
    load_overrides                           human corrections (corpus/version_overrides.yaml)
    select_in_force                          the sections valid on a transaction's date
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from cost_audit.index.search import Hit

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11,
    "dec": 12, "mai": 5, "okt": 10, "mrz": 3, "dez": 12,  # German abbreviations appear in some Mastercard tables
}
_DATE = (
    r"\d{4}-\d{2}-\d{2}"                                  # 2026-03-02
    r"|\d{1,2}/\d{1,2}/\d{2,4}"                           # 19/10/19, 4/1/2020
    r"|\d{1,2}[-\s]?[A-Za-z]{3,9}\.?[-\s]?\d{2,4}"        # 01-Nov-26, 01-Sept-26, 24 January 2026
)
_VALID_FROM = re.compile(rf"valid\s*from\W{{0,40}}?(?P<date>{_DATE})", re.IGNORECASE)


def _parse_date(raw: str) -> date | None:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw)
        if "/" in raw:
            first, second, year = (int(part) for part in raw.split("/"))
            day, month = (second, first) if second > 12 else (first, second)  # day first unless impossible
        else:
            parsed = re.fullmatch(r"(\d{1,2})[-\s]?([A-Za-z]+)\.?[-\s]?(\d{2,4})", raw)
            if not parsed:
                return None
            day, month, year = int(parsed.group(1)), _MONTHS.get(parsed.group(2)[:3].lower()), int(parsed.group(3))
            if month is None:
                return None
        return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None


def _date_in(lines: list[str]) -> date | None:
    plain = re.sub(r"<[^>]*>|[*_`]", " ", "\n".join(lines).replace("<br>", " "))
    dates = [_parse_date(m.group("date")) for m in _VALID_FROM.finditer(plain)]
    return next((d for d in reversed(dates) if d), None)


_SEPARATOR = re.compile(r"^\s*\|?[\s:|]*-{3,}[\s:|-]*\|?\s*$")


def _first_separator(lines: list[str]) -> int | None:
    """Index of the first Markdown table separator row (`|---|---|`): the header rows are above it."""
    return next((i for i, line in enumerate(lines) if _SEPARATOR.match(line)), None)


def extract_valid_from(text: str) -> date | None:
    """The last "Valid from <date>" above the first table's body, header rows included: Mastercard PDFs put it in a
    table's first row (`|**Commercial Card Interchange F**|**ees**|||Valid From:<br>01-Oct-25|`). The date may sit
    on a later line than the label. Dates not preceded by "valid from" never count."""
    lines = text.splitlines()
    separator = _first_separator(lines)
    if separator is None:  # no table: before the first row that looks like one, else the whole text
        rows = [i for i, line in enumerate(lines) if line.strip().startswith("|")]
        return _date_in(lines[: rows[0]] if rows else lines)
    return _date_in(lines[:separator])


def _carried_valid_from(text: str) -> date | None:
    """A "Valid from" below the first table's header: in a later table's header row or after the last row.
    It starts the next table, which may begin in this chunk or in the next one."""
    lines = text.splitlines()
    separator = _first_separator(lines)
    return _date_in(lines[separator + 1 :]) if separator is not None else None


def assign_valid_from(chunk_texts: list[str]) -> list[date | None]:
    """Per chunk of one document version, in order: its own leading "Valid from", else the date in force at
    the end of the previous chunk. The chunker packs a small "Valid From" line onto the end of the previous chunk
    when the next heading arrives, and a chunk can hold the start of a second table, so a label below the first
    table's header carries on to the next chunk."""
    current: date | None = None
    assigned = []
    for text in chunk_texts:
        own = extract_valid_from(text) or current
        assigned.append(own)
        current = _carried_valid_from(text) or own
    return assigned


def family_key(record: dict) -> str:
    """`scheme:source_id:kind:countries`, e.g. `visa:visa-europe:domestic:FI`, from the title and
    country hint, so the key survives renamed files."""
    title = (record.get("title") or "").lower()
    if "undertaking" in title:
        kind = "undertaking"
    elif "inbound" in title and re.search(r"inter-?regional", title):
        kind = "inbound_interregional"
    elif re.search(r"\bintra[\s-]?eea\b", title):
        kind = "intra_eea"
    elif re.search(r"\binter[\s-]?eea\b", title):
        kind = "inter_eea"
    elif re.search(r"intra-?location|interchange fees by country|intra-?country|domestic", title):
        kind = "domestic"
    else:
        kind = "other"
    countries = "+".join(sorted(record.get("country_hint") or [])) or "-"
    return f"{record['scheme']}:{record['source_id']}:{kind}:{countries}"


@dataclass(frozen=True)
class Override:
    family_key: str | None
    valid_from: date | None
    confidential: bool | None


def load_overrides(path: Path) -> dict[tuple[str, str, str | None], Override]:
    """`overrides: [{source_id, url, sha256?, family_key?, valid_from?, confidential?}]`, keyed
    (source_id, url, sha256). Without `sha256` an entry applies to every version of the URL; with it, to that one."""
    if not path.exists():
        return {}
    entries = (yaml.safe_load(path.read_text()) or {}).get("overrides") or []
    result = {}
    for entry in entries:
        valid_from = entry.get("valid_from")
        if isinstance(valid_from, str):
            valid_from = date.fromisoformat(valid_from)
        result[(entry["source_id"], entry["url"], entry.get("sha256"))] = Override(entry.get("family_key"), valid_from, entry.get("confidential"))
    return result


@dataclass(frozen=True)
class Selected:
    hit: Hit
    valid_from: date | None
    version_basis: str  # override | table_valid_from | document_snapshot | undated


def override_for(overrides: dict[tuple[str, str, str | None], Override], record: dict) -> Override | None:
    """The entry for this exact version, else the one for its URL."""
    key = (record["source_id"], record["url"])
    return overrides.get((*key, record["sha256"])) or overrides.get((*key, None))


def _validity(hit: Hit) -> tuple[date | None, str]:
    if hit.valid_from is not None:
        return hit.valid_from, "override" if hit.valid_from_basis == "override" else "table_valid_from"
    if hit.snapshot_at is not None:
        return hit.snapshot_at.date(), "document_snapshot"
    return None, "undated"


def select_in_force(hits: list[Hit], rate_date: date) -> list[Selected]:
    """The hits whose table was in force on `rate_date`, in the order given (most relevant first),
    then hits with an empty heading newest first, then undated hits.

    Hits are grouped by (family_key, heading). In a group the document version holding the newest validity
    <= `rate_date` wins and keeps every one of its chunks valid on that date (one version can hold a consumer
    table valid since 2022 and a commercial table valid since 2026 under one heading); copies of the same table in
    other versions collapse. A hit with an empty heading has no group: only the date test applies to it.
    Hits valid only after `rate_date` are dropped. An undated hit is dropped when its family has dated hits and
    all of them come after `rate_date`: the undated document is the newest version, so it is later still."""
    selected = [Selected(hit, *_validity(hit)) for hit in hits]
    dated = [s for s in selected if s.valid_from is not None and s.valid_from <= rate_date]
    later_only = {s.hit.family_key for s in selected if s.valid_from is not None and s.valid_from > rate_date} - {
        s.hit.family_key for s in dated}
    undated = [s for s in selected if s.valid_from is None and s.hit.family_key not in later_only]

    grouped: dict[tuple, list[Selected]] = {}
    for s in dated:
        if s.hit.heading:
            grouped.setdefault((s.hit.family_key, s.hit.heading), []).append(s)

    winners: set[int] = set()
    for members in grouped.values():
        newest = max(s.valid_from for s in members)
        winning_doc = next(s.hit.doc_key for s in members if s.valid_from == newest)
        winners.update(id(s) for s in members if s.hit.doc_key == winning_doc)

    in_groups = [s for s in dated if id(s) in winners]
    ungrouped = sorted((s for s in dated if not s.hit.heading), key=lambda s: s.valid_from, reverse=True)
    return in_groups + ungrouped + undated
