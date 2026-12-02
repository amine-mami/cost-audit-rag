"""Postgres + pgvector storage for the interchange index.

    documents   one row per manifest record (source_id, url, sha256), with the metadata search filters use
    chunks      Markdown chunks with page range, heading path, validity date, e5 vector and a full-text vector
    meta        index settings (model, index_version, ...)

Writes never commit: callers own the transaction.
"""

from __future__ import annotations

import os
from dataclasses import astuple, dataclass, fields
from datetime import date, datetime

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

DEFAULT_DSN = "postgresql://cost_audit:cost_audit@127.0.0.1:54329/cost_audit"
EMBEDDING_DIM = 768

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    doc_key TEXT PRIMARY KEY,           -- one manifest record: (source_id, url, sha256)
    source_id TEXT NOT NULL, publisher TEXT, scheme TEXT, region TEXT, doc_type TEXT,
    title TEXT, url TEXT NOT NULL, via TEXT,
    country_hint TEXT[] NOT NULL DEFAULT '{{}}',
    effective_date_hint TEXT, content_type TEXT, pages INTEGER, sha256 TEXT NOT NULL,
    text_path TEXT NOT NULL, first_seen_at TEXT, last_seen_at TEXT,
    context_sig TEXT NOT NULL,          -- hash of the metadata baked into chunk context lines
    family_key TEXT,                    -- one table across versions and renamed files
    snapshot_at TIMESTAMP,              -- Wayback snapshot the bytes came from, if any
    confidential BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS chunks (
    id BIGSERIAL PRIMARY KEY,
    doc_key TEXT NOT NULL REFERENCES documents(doc_key) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL, page_start INTEGER, page_end INTEGER,
    heading TEXT NOT NULL, context TEXT NOT NULL, text TEXT NOT NULL,
    valid_from DATE, valid_from_basis TEXT,
    embedding vector({EMBEDDING_DIM}) NOT NULL,
    fts tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('cost_audit_fts', context), 'A') || setweight(to_tsvector('cost_audit_fts', text), 'B')
    ) STORED,
    UNIQUE (doc_key, ordinal)
);
CREATE INDEX IF NOT EXISTS chunks_fts ON chunks USING GIN (fts);
CREATE INDEX IF NOT EXISTS documents_country ON documents USING GIN (country_hint);
CREATE INDEX IF NOT EXISTS documents_source ON documents (source_id);
CREATE INDEX IF NOT EXISTS documents_scheme ON documents (scheme);
CREATE INDEX IF NOT EXISTS documents_doc_type ON documents (doc_type);
CREATE INDEX IF NOT EXISTS documents_family ON documents (family_key);
"""

TEXT_SEARCH_CONFIG = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_ts_config WHERE cfgname = 'cost_audit_fts') THEN
        CREATE TEXT SEARCH CONFIGURATION cost_audit_fts (COPY = simple);
        ALTER TEXT SEARCH CONFIGURATION cost_audit_fts
            ALTER MAPPING FOR hword, hword_part, word WITH unaccent, simple;
    END IF;
END
$$;
"""


@dataclass(frozen=True)
class DocumentRow:
    doc_key: str
    source_id: str
    publisher: str | None
    scheme: str | None
    region: str | None
    doc_type: str | None
    title: str | None
    url: str
    via: str | None
    country_hint: list[str]
    effective_date_hint: str | None
    content_type: str | None
    pages: int | None
    sha256: str
    text_path: str
    first_seen_at: str | None
    last_seen_at: str | None
    context_sig: str
    family_key: str | None = None
    snapshot_at: datetime | None = None
    confidential: bool = False


@dataclass(frozen=True)
class ChunkRow:
    ordinal: int
    page_start: int | None
    page_end: int | None
    heading: str
    context: str
    text: str
    embedding: np.ndarray
    valid_from: date | None = None
    valid_from_basis: str | None = None


def _ensure_extensions(con: psycopg.Connection) -> None:
    con.execute("CREATE EXTENSION IF NOT EXISTS vector")
    con.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    con.commit()


def connect(dsn: str | None = None) -> psycopg.Connection:
    """Connection to `dsn`, else $DATABASE_URL, else the local compose service. Types registered."""
    con = psycopg.connect(dsn or os.environ.get("DATABASE_URL") or DEFAULT_DSN)
    _ensure_extensions(con)
    register_vector(con)
    return con


def init_schema(con: psycopg.Connection) -> None:
    _ensure_extensions(con)
    con.execute(TEXT_SEARCH_CONFIG)
    con.execute(SCHEMA)
    con.commit()


_DOCUMENT_COLUMNS = tuple(f.name for f in fields(DocumentRow))
_CHUNK_COLUMNS = tuple(f.name for f in fields(ChunkRow))


def upsert_document(con: psycopg.Connection, doc: DocumentRow) -> None:
    columns = ", ".join(_DOCUMENT_COLUMNS)
    placeholders = ", ".join(["%s"] * len(_DOCUMENT_COLUMNS))
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in _DOCUMENT_COLUMNS if c != "doc_key")
    con.execute(
        f"INSERT INTO documents ({columns}) VALUES ({placeholders}) ON CONFLICT (doc_key) DO UPDATE SET {updates}",
        astuple(doc),
    )


def replace_chunks(con: psycopg.Connection, doc_key: str, chunks: list[ChunkRow]) -> None:
    con.execute("DELETE FROM chunks WHERE doc_key = %s", (doc_key,))
    columns = ", ".join(("doc_key", *_CHUNK_COLUMNS))
    placeholders = ", ".join(["%s"] * (len(_CHUNK_COLUMNS) + 1))
    with con.cursor() as cursor:
        cursor.executemany(
            f"INSERT INTO chunks ({columns}) VALUES ({placeholders})",
            [(doc_key, *(getattr(chunk, name) for name in _CHUNK_COLUMNS)) for chunk in chunks],
        )


def delete_documents(con: psycopg.Connection, doc_keys: list[str]) -> None:
    con.execute("DELETE FROM documents WHERE doc_key = ANY(%s)", (doc_keys,))  # cascades to chunks


def document_signatures(con: psycopg.Connection) -> dict[str, str]:
    return dict(con.execute("SELECT doc_key, context_sig FROM documents").fetchall())


def get_meta(con: psycopg.Connection) -> dict[str, str]:
    return dict(con.execute("SELECT key, value FROM meta").fetchall())


def set_meta(con: psycopg.Connection, values: dict[str, str]) -> None:
    with con.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            list(values.items()),
        )


def document_chunk_texts(con: psycopg.Connection, doc_key: str) -> list[tuple[int, str, date | None, str | None]]:
    """(chunk id, text, valid_from, valid_from_basis) of one document, in reading order."""
    return con.execute(
        "SELECT id, text, valid_from, valid_from_basis FROM chunks WHERE doc_key = %s ORDER BY ordinal", (doc_key,)
    ).fetchall()


def set_chunk_validity(con: psycopg.Connection, rows: list[tuple[int, date | None, str | None]]) -> None:
    """Update (chunk id, valid_from, valid_from_basis) without touching vectors."""
    with con.cursor() as cursor:
        cursor.executemany(
            "UPDATE chunks SET valid_from = %s, valid_from_basis = %s WHERE id = %s",
            [(valid_from, basis, chunk_id) for chunk_id, valid_from, basis in rows],
        )
