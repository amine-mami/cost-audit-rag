"""The on-disk corpus: raw files, Markdown conversions and the manifest, one record per (source, url, sha256).

    corpus/raw/<source>/<sha12>-<name>       original bytes, one file per distinct content
    corpus/text/<source>/<sha12>-<name>.md   Markdown conversion with a YAML header
    corpus/manifest.jsonl                    one record per (source, url, sha256)

A changed document gets a new sha256 and therefore a new record; the old record stays, so every rate table
version remains available for historical pricing."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from cost_audit.ingest.convert import (
    card_type_hint,
    country_hint,
    effective_date_hint,
    html_to_markdown,
    pdf_to_markdown,
)
from cost_audit.ingest.fetch import Fetched, FetchError

MANIFEST_FIELDS = (
    "doc_id", "source_id", "publisher", "scheme", "region", "doc_type", "title", "document_title",
    "url", "fetched_url", "via", "wayback_snapshot", "discovered_from", "link_text",
    "country_hint", "card_type_hint", "effective_date_hint", "effective_date_hint_from",
    "http_last_modified", "content_type", "pages", "bytes", "sha256", "raw_path", "text_path",
    "first_seen_at", "last_seen_at", "archived_since",
)


@dataclass(frozen=True)
class Source:
    """One entry of sources/seeds.yaml."""

    id: str
    publisher: str
    scheme: str
    region: str
    countries: list[str]
    doc_type: str
    url: str | None = None
    via: str = "live"
    follow: str | None = None
    save_page: bool = False
    title: str | None = None  # for the seed document itself, when its own title is unusable
    notes: str | None = None


@dataclass(frozen=True)
class Origin:
    """How a document was found: `via` (live, wayback, manual), the page that linked to it and the link's label."""

    via: str
    discovered_from: str | None = None
    link_text: str = ""


@dataclass(frozen=True)
class _Identity:
    sha: str
    markdown: str | None  # HTML only: converted to be identified
    title: str | None


def _identify(fetched: Fetched) -> _Identity:
    """PDFs are identified by the sha256 of their bytes, HTML pages by the sha256 of their Markdown: pages embed
    per-request values (visa.com.au rewrites a lastModifiedDate meta tag on every request) that are not content
    changes."""
    if fetched.kind == "html":
        markdown, title = html_to_markdown(fetched.content)
        return _Identity(hashlib.sha256(markdown.encode()).hexdigest(), markdown, title)
    return _Identity(hashlib.sha256(fetched.content).hexdigest(), None, None)


def safe_name(url: str, kind: str) -> str:
    parts = urlsplit(url)
    segments = [unquote(s) for s in parts.path.split("/") if s]
    name = segments[-1] if segments else parts.netloc
    if parts.query:
        name += "-" + unquote(parts.query)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:90] or "document"
    extension = {"pdf": ".pdf", "html": ".html"}.get(kind, "")
    return name if name.lower().endswith(extension) else name + extension


def mark_archived(record: dict, stamp: str | None) -> None:
    """Date a version by the first Wayback capture of its exact content. Set once: a later crawl never moves it."""
    if stamp and not record.get("archived_since"):
        record["archived_since"] = stamp


class Corpus:
    def __init__(self, root: Path):
        self.root = root
        self.manifest_path = root / "manifest.jsonl"
        self.records: dict[tuple[str, str, str], dict] = {}
        if self.manifest_path.exists():
            for line in self.manifest_path.read_text().splitlines():
                record = json.loads(line)
                self.records[(record["source_id"], record["url"], record["sha256"])] = record

    def store(
        self, source: Source, fetched: Fetched, origin: Origin, now: str, archived_since: str | None = None
    ) -> bool:
        """Save a document and its Markdown unless this content is already stored for the URL, then (re)derive
        its metadata from the current seeds and link label. True when the content is new.

        `archived_since` is the timestamp of the first Wayback capture of this exact content (see mark_archived)."""
        identity = _identify(fetched)
        key = (source.id, fetched.url, identity.sha)
        record = self.records.get(key)
        new = record is None
        if new:
            record, markdown = self._write(source, fetched, identity, now)
            self.records[key] = record
        else:
            markdown = (self.root / record["text_path"]).read_text().split("\n---\n", 1)[1]
        mark_archived(record, archived_since)
        record.update(_description(source, fetched, origin, markdown, record["document_title"]), last_seen_at=now)
        return new

    def find(self, source: Source, fetched: Fetched) -> dict | None:
        """The record `store` would find for this content at this URL, if any."""
        return self.records.get((source.id, fetched.url, _identify(fetched).sha))

    def archive_digests(self, source_id: str, url: str) -> dict[str, dict]:
        """CDX digest (base32 SHA-1 of the bytes) -> record, for the stored files of one URL."""
        digests = {}
        for record in self.records.values():
            raw = self.root / record["raw_path"]
            if record["source_id"] == source_id and record["url"] == url and raw.exists():
                digests.setdefault(base64.b32encode(hashlib.sha1(raw.read_bytes()).digest()).decode(), record)
        return digests

    def save_manifest(self) -> None:
        ordered = sorted(self.records.values(), key=lambda r: (r["source_id"], r["url"], r["first_seen_at"]))
        temporary = self.manifest_path.with_suffix(".tmp")
        temporary.write_text("".join(
            json.dumps({k: r.get(k) for k in MANIFEST_FIELDS}, ensure_ascii=False) + "\n" for r in ordered
        ))
        temporary.replace(self.manifest_path)

    def _write(self, source: Source, fetched: Fetched, identity: _Identity, now: str) -> tuple[dict, str]:
        """Write the raw file and its Markdown; the new record (immutable facts only) and the Markdown."""
        kind, sha = fetched.kind, identity.sha
        name = f"{sha[:12]}-{safe_name(fetched.url, kind)}"
        raw_path = self.root / "raw" / source.id / name
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        raw_path.write_bytes(fetched.content)
        markdown, pages, document_title = identity.markdown, None, identity.title
        if kind == "pdf":
            try:
                markdown, pages, document_title = pdf_to_markdown(raw_path)
            except Exception as error:  # an unreadable PDF must not leave an orphan file or stop a long run
                raw_path.unlink(missing_ok=True)
                raise FetchError("convert_failed", f"{fetched.url}: {error}") from error
        text_path = self.root / "text" / source.id / f"{name.rsplit('.', 1)[0]}.md"
        text_path.parent.mkdir(parents=True, exist_ok=True)
        # Only immutable facts go in the header; derived metadata lives in the manifest.
        header = {"doc_id": sha[:16], "source_id": source.id, "url": fetched.url, "sha256": sha}
        text_path.write_text(f"---\n{yaml.safe_dump(header, sort_keys=False)}---\n\n{markdown}")
        record = {
            "doc_id": sha[:16],
            "source_id": source.id,
            "url": fetched.url,
            "sha256": sha,
            "content_type": kind,
            "pages": pages,
            "bytes": len(fetched.content),
            "document_title": document_title,
            "raw_path": str(raw_path.relative_to(self.root)),
            "text_path": str(text_path.relative_to(self.root)),
            "first_seen_at": now,
            "archived_since": None,
        }
        return record, markdown


def _description(source: Source, fetched: Fetched, origin: Origin, markdown: str, document_title: str | None) -> dict:
    """The metadata derived from the current seeds, the link label and the text; refreshed on every crawl."""
    filename = unquote(urlsplit(fetched.url).path.rsplit("/", 1)[-1])
    effective, effective_how = effective_date_hint(markdown)
    seed_title = source.title if origin.discovered_from is None else None
    title = origin.link_text or seed_title or document_title or filename
    return {
        "publisher": source.publisher,
        "scheme": source.scheme,
        "region": source.region,
        "doc_type": source.doc_type,
        "title": " ".join(title.split()),
        "link_text": origin.link_text or None,
        "discovered_from": origin.discovered_from,
        "via": origin.via,
        "fetched_url": fetched.fetched_url,
        "wayback_snapshot": fetched.snapshot,
        "http_last_modified": fetched.last_modified,
        "country_hint": source.countries or country_hint(origin.link_text, filename),
        "card_type_hint": card_type_hint(origin.link_text, filename),
        "effective_date_hint": effective,
        "effective_date_hint_from": effective_how,
    }
