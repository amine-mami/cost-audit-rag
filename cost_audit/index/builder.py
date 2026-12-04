"""Incremental index build: chunk and embed new manifest records, drop gone ones, refresh chunk validity.

Changing the embedding model or INDEX_VERSION rebuilds everything."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import numpy as np

from cost_audit.index import store, versions
from cost_audit.index.chunking import MAX_CHARS, Chunk, chunk_markdown
from cost_audit.index.context import context_line, embedding_text
from cost_audit.index.embedder import Embedder

INDEX_VERSION = "4"  # bump when chunking, context lines or embedding input change: forces a rebuild
EMBED_BATCH = 256


class _Pending(NamedTuple):
    doc_key: str
    ordinal: int
    chunk: Chunk
    context: str
    embedded_text: str  # what the vector model sees


def _doc_key(record: dict) -> str:
    return hashlib.sha1(f"{record['source_id']}\n{record['url']}\n{record['sha256']}".encode()).hexdigest()[:16]


def _context_sig(record: dict) -> str:
    fields = ("title", "publisher", "scheme", "doc_type", "region", "country_hint", "effective_date_hint")
    return hashlib.sha1(json.dumps([record.get(f) for f in fields]).encode()).hexdigest()[:16]


def _document_row(key: str, record: dict, override: versions.Override | None) -> store.DocumentRow:
    snapshot = record.get("archived_since") or record.get("wayback_snapshot")
    return store.DocumentRow(
        doc_key=key, source_id=record["source_id"], publisher=record.get("publisher"), scheme=record.get("scheme"),
        region=record.get("region"), doc_type=record.get("doc_type"), title=record.get("title"), url=record["url"],
        via=record.get("via"), country_hint=list(record.get("country_hint") or []),
        effective_date_hint=record.get("effective_date_hint"), content_type=record.get("content_type"),
        pages=record.get("pages"), sha256=record["sha256"], text_path=record["text_path"],
        first_seen_at=record.get("first_seen_at"), last_seen_at=record.get("last_seen_at"),
        context_sig=_context_sig(record),
        family_key=(override.family_key if override else None) or versions.family_key(record),
        snapshot_at=datetime.strptime(snapshot, "%Y%m%d%H%M%S") if snapshot else None,
        confidential=(override.confidential if override and override.confidential is not None
                      else record.get("doc_type") == "acquirer_fee"),
    )


def _refresh_validity(con, wanted: dict[str, dict], overrides: dict[tuple[str, str, str | None], versions.Override]) -> None:
    """Set every chunk's valid_from from its text (or the document's override) without re-embedding."""
    for key, record in wanted.items():
        rows = store.document_chunk_texts(con, key)
        override = versions.override_for(overrides, record)
        if override and override.valid_from:
            target = [(override.valid_from, "override")] * len(rows)
        else:
            target = [(d, "table" if d else None) for d in versions.assign_valid_from([row[1] for row in rows])]
        store.set_chunk_validity(con, [
            (chunk_id, valid_from, basis)
            for (chunk_id, _, current_from, current_basis), (valid_from, basis) in zip(rows, target, strict=True)
            if (current_from, current_basis) != (valid_from, basis)
        ])


def _reset_if_settings_changed(con, signature: dict[str, str]) -> None:
    stored = store.get_meta(con)
    if stored and any(stored.get(k) != v for k, v in signature.items()):
        print(f"index settings changed ({ {k: stored.get(k) for k in signature} } → {signature}): rebuilding from scratch")
        con.execute("TRUNCATE chunks, documents, meta")


def _pending_chunks(corpus: Path, wanted: dict[str, dict], keys: list[str]) -> list[_Pending]:
    pending = []
    for key in keys:
        record = wanted[key]
        markdown = (corpus / record["text_path"]).read_text().split("\n---\n", 1)[1]
        for ordinal, chunk in enumerate(chunk_markdown(markdown)):
            context = context_line({**record, "country_hint": record.get("country_hint") or []}, chunk)
            pending.append(_Pending(key, ordinal, chunk, context, embedding_text(context, chunk.text)))
    return pending


def _embed(pending: list[_Pending], embedder: Embedder) -> list[np.ndarray]:
    started = time.monotonic()
    vectors: list[np.ndarray] = []
    for start in range(0, len(pending), EMBED_BATCH):
        batch = pending[start : start + EMBED_BATCH]
        vectors.extend(embedder.passages([item.embedded_text for item in batch]))
        print(f"  {start + len(batch)}/{len(pending)} chunks, {time.monotonic() - started:.0f}s", flush=True)
    return vectors


def _store_chunks(con, keys: list[str], pending: list[_Pending], vectors: list[np.ndarray]) -> None:
    rows: dict[str, list[store.ChunkRow]] = {key: [] for key in keys}
    for item, vector in zip(pending, vectors, strict=True):
        rows[item.doc_key].append(store.ChunkRow(
            ordinal=item.ordinal, page_start=item.chunk.page_start, page_end=item.chunk.page_end,
            heading=item.chunk.heading, context=item.context, text=item.chunk.text, embedding=vector,
        ))
    for key, chunk_rows in rows.items():
        store.replace_chunks(con, key, chunk_rows)


def build(corpus: Path, dsn: str | None, model: str, embedder: Embedder | None = None) -> None:
    records = [json.loads(line) for line in (corpus / "manifest.jsonl").read_text().splitlines()]
    signature = {"model": model, "index_version": INDEX_VERSION, "max_chars": str(MAX_CHARS)}
    con = store.connect(dsn)
    store.init_schema(con)
    _reset_if_settings_changed(con, signature)

    wanted = {_doc_key(r): r for r in records}
    stored_sigs = store.document_signatures(con)
    removed = sorted(stored_sigs.keys() - wanted.keys())
    # A changed title, country or date hint changes the context lines baked into chunks and vectors.
    stale = sorted(k for k, sig in stored_sigs.items() if k in wanted and sig != _context_sig(wanted[k]))
    store.delete_documents(con, removed + stale)
    indexed = stored_sigs.keys() - set(removed) - set(stale)

    overrides = versions.load_overrides(corpus / "version_overrides.yaml")
    for key, record in wanted.items():
        store.upsert_document(con, _document_row(key, record, versions.override_for(overrides, record)))

    new_keys = sorted(wanted.keys() - indexed)
    pending = _pending_chunks(corpus, wanted, new_keys)
    if pending:
        print(f"embedding {len(pending)} chunks from {len(new_keys)} documents with {model} ...", flush=True)
        _store_chunks(con, new_keys, pending, _embed(pending, embedder or Embedder(model)))

    _refresh_validity(con, wanted, overrides)

    signature["built_at"] = datetime.now(UTC).replace(microsecond=0).isoformat()
    store.set_meta(con, signature)
    con.commit()
    document_count, chunk_count = con.execute(
        "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM chunks)").fetchone()
    print(f"{document_count} documents, {chunk_count} chunks; "
          f"{len(new_keys) - len(stale)} added, {len(stale)} re-indexed, {len(removed)} removed")
    con.close()
