"""Builders shared by the database tests."""

from __future__ import annotations

import zlib

import numpy as np
import pymupdf

from cost_audit.index import store
from cost_audit.index.store import ChunkRow, DocumentRow


def document(doc_key: str = "d1", **overrides) -> DocumentRow:
    fields = {
        "doc_key": doc_key, "source_id": "visa-europe", "publisher": "Visa Europe", "scheme": "visa", "region": "Europe",
        "doc_type": "interchange", "title": "Interchange fees by country: Finland", "url": "https://example.org/fi.pdf",
        "via": "live", "country_hint": ["FI"], "effective_date_hint": "2026-01-24", "content_type": "pdf", "pages": 2,
        "sha256": "abc", "text_path": "text/visa-europe/fi.md", "first_seen_at": "2026-11-22T14:19:26+00:00",
        "last_seen_at": "2026-11-22T14:19:26+00:00", "context_sig": "sig1",
    }
    fields.update(overrides)
    return DocumentRow(**fields)


def chunk(ordinal: int = 0, text: str = "Interchange fees", seed: int = 0, **overrides) -> ChunkRow:
    vector = np.random.default_rng(seed).random(768).astype(np.float32)
    fields = {
        "ordinal": ordinal, "page_start": 1, "page_end": 1, "heading": "Consumer", "context": "ctx",
        "text": text, "embedding": vector,
    }
    fields.update(overrides)
    return ChunkRow(**fields)


def unit(index: int) -> np.ndarray:
    """A unit vector along one axis: orthogonal to every other `unit`."""
    vector = np.zeros(768, dtype=np.float32)
    vector[index] = 1.0
    return vector


def seed(con, doc_key: str, *, text: str, vector: np.ndarray, doc: dict | None = None, **chunk_fields) -> None:
    """One document with one chunk."""
    store.upsert_document(con, document(doc_key, **(doc or {})))
    store.replace_chunks(con, doc_key, [chunk(0, text=text, embedding=vector, **chunk_fields)])


def pseudo_vector(text: str) -> np.ndarray:
    rng = np.random.default_rng(zlib.crc32(text.encode()))
    vector = rng.random(768).astype(np.float32)
    return vector / np.linalg.norm(vector)


class FakeEmbedder:
    """Stands in for embedder.Embedder: deterministic vectors, counts what it embedded."""

    def __init__(self) -> None:
        self.embedded = 0

    def passages(self, texts: list[str]) -> np.ndarray:
        self.embedded += len(texts)
        return np.array([pseudo_vector(t) for t in texts])

    def query(self, text: str) -> np.ndarray:
        return pseudo_vector(text)


def hit(**overrides):
    """A search.Hit with neutral defaults, for tests that need no database."""
    from cost_audit.index.search import Hit

    fields = {
        "chunk_id": 1, "score": 0.03, "bm25_rank": 1, "vector_rank": 1, "doc_key": "d1", "source_id": "mastercard-europe",
        "title": "Belgium intra-location POS interchange fees", "publisher": "Mastercard Europe", "scheme": "mastercard",
        "doc_type": "interchange", "country_hint": ["BE"], "effective_date_hint": None, "url": "https://example.org/be.pdf",
        "citation_url": "https://example.org/be.pdf#page=1", "page_start": 1, "page_end": 1,
        "heading": "Belgium - Domestic Interchange Fees > Consumer Card Interchange Fees", "text": "| Credit | 0,30% |",
        "text_path": "text/be.md", "valid_from": None, "valid_from_basis": None, "snapshot_at": None,
        "family_key": "mastercard:mastercard-europe:domestic:BE", "confidential": False,
    }
    fields.update(overrides)
    return Hit(**fields)


class FakeClient:
    def __init__(self, *answers: dict) -> None:
        self.answers = list(answers)
        self.prompts: list[tuple[str, str]] = []

    def answer(self, system: str, user: str) -> dict:
        self.prompts.append((system, user))
        return self.answers.pop(0)


def pdf_bytes(text: str) -> bytes:
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data
