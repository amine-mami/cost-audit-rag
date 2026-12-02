"""Hybrid search over the Postgres index: full-text rank and vector distance, merged by
reciprocal rank fusion. Full-text catches exact terms (product names, "CNP", MCCs); vectors
catch paraphrases and Spanish or Portuguese wording."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import psycopg
from psycopg.rows import dict_row

RRF_K = 60
CANDIDATES = 50


@dataclass(frozen=True)
class Filters:
    """All fields optional; set fields combine with AND.

    schemes      exact match on the document's scheme ("visa", "mastercard", "multi")
    country      documents tagged with this ISO code plus multi-country documents (empty country_hint)
    countries    documents tagged with any of these ISO codes (multi-country documents do not match)
    title_like   any of these ILIKE patterns matches the title"""

    schemes: tuple[str, ...] | None = None
    source_ids: tuple[str, ...] | None = None
    doc_types: tuple[str, ...] | None = None
    country: str | None = None
    countries: tuple[str, ...] | None = None
    family_keys: tuple[str, ...] | None = None
    title_like: tuple[str, ...] | None = None
    include_confidential: bool = False


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    score: float
    bm25_rank: int | None
    vector_rank: int | None
    doc_key: str
    source_id: str
    title: str
    publisher: str
    scheme: str
    doc_type: str
    country_hint: list[str]
    effective_date_hint: str | None
    url: str
    citation_url: str
    page_start: int | None
    page_end: int | None
    heading: str
    text: str
    text_path: str
    valid_from: date | None
    valid_from_basis: str | None
    snapshot_at: datetime | None
    family_key: str | None
    confidential: bool


def where_clause(filters: Filters) -> tuple[str, list]:
    clauses, params = ["TRUE"], []
    if not filters.include_confidential:
        clauses.append("NOT d.confidential")
    for column, values in (("d.scheme", filters.schemes), ("d.source_id", filters.source_ids),
                           ("d.doc_type", filters.doc_types), ("d.family_key", filters.family_keys)):
        if values:
            clauses.append(f"{column} = ANY(%s)")
            params.append(list(values))
    if filters.country:
        clauses.append("(cardinality(d.country_hint) = 0 OR %s = ANY(d.country_hint))")
        params.append(filters.country.upper())
    if filters.countries:
        clauses.append("d.country_hint && %s")
        params.append([c.upper() for c in filters.countries])
    if filters.title_like:
        clauses.append("d.title ILIKE ANY(%s)")
        params.append(list(filters.title_like))
    return " AND ".join(clauses), params


def _keyword_ranking(con: psycopg.Connection, query: str, where: str, params: list) -> list[int]:
    terms = sorted({t for t in re.findall(r"\w+", query.lower()) if len(t) > 1})
    if not terms:
        return []
    rows = con.execute(
        f"WITH q AS (SELECT to_tsquery('cost_audit_fts', %s) AS query) "
        f"SELECT c.id FROM chunks c JOIN documents d USING (doc_key), q "
        f"WHERE {where} AND c.fts @@ q.query ORDER BY ts_rank_cd(c.fts, q.query) DESC, c.id LIMIT {CANDIDATES}",
        [" | ".join(terms), *params],
    ).fetchall()
    return [row[0] for row in rows]


def _vector_ranking(con: psycopg.Connection, vector: np.ndarray, where: str, params: list) -> list[int]:
    rows = con.execute(
        f"SELECT c.id FROM chunks c JOIN documents d USING (doc_key) WHERE {where} "
        f"ORDER BY c.embedding <=> %s, c.id LIMIT {CANDIDATES}",
        [*params, vector],
    ).fetchall()
    return [row[0] for row in rows]


def search(con: psycopg.Connection, query: str, query_vector: np.ndarray, filters: Filters, k: int = 10) -> list[Hit]:
    """Top `k` chunks for `query`, best first."""
    where, params = where_clause(filters)
    keyword = _keyword_ranking(con, query, where, params)
    vector = _vector_ranking(con, query_vector, where, params)

    scores: dict[int, float] = {}
    for ranking in (keyword, vector):
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)
    best = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:k]
    if not best:
        return []

    rows = _rows(con, best)
    return [_hit(rows[chunk_id], scores[chunk_id], keyword, vector) for chunk_id in best]


def _rows(con: psycopg.Connection, chunk_ids: list[int]) -> dict[int, dict]:
    with con.cursor(row_factory=dict_row) as cursor:
        return {
            row["id"]: row
            for row in cursor.execute(
                "SELECT c.id, c.doc_key, c.page_start, c.page_end, c.heading, c.text, c.valid_from, c.valid_from_basis, "
                "d.source_id, d.title, d.publisher, d.scheme, d.doc_type, d.country_hint, d.effective_date_hint, d.url, "
                "d.content_type, d.text_path, d.snapshot_at, d.family_key, d.confidential "
                "FROM chunks c JOIN documents d USING (doc_key) WHERE c.id = ANY(%s)",
                (chunk_ids,),
            )
        }


def get_chunk(con: psycopg.Connection, chunk_id: int) -> Hit | None:
    """One chunk by id, or None. Not a search result: the score and ranks are empty."""
    rows = _rows(con, [chunk_id])
    return _hit(rows[chunk_id], 0.0, [], []) if chunk_id in rows else None


def _hit(row: dict, score: float, keyword: list[int], vector: list[int]) -> Hit:
    chunk_id = row["id"]
    citation = row["url"]
    if row["content_type"] == "pdf" and row["page_start"] and row["url"].startswith("http"):
        citation += f"#page={row['page_start']}"
    return Hit(
        chunk_id=chunk_id, score=round(score, 5),
        bm25_rank=keyword.index(chunk_id) + 1 if chunk_id in keyword else None,
        vector_rank=vector.index(chunk_id) + 1 if chunk_id in vector else None,
        doc_key=row["doc_key"], source_id=row["source_id"], title=row["title"], publisher=row["publisher"],
        scheme=row["scheme"], doc_type=row["doc_type"], country_hint=row["country_hint"],
        effective_date_hint=row["effective_date_hint"], url=row["url"], citation_url=citation,
        page_start=row["page_start"], page_end=row["page_end"], heading=row["heading"], text=row["text"],
        text_path=row["text_path"], valid_from=row["valid_from"], valid_from_basis=row["valid_from_basis"],
        snapshot_at=row["snapshot_at"], family_key=row["family_key"], confidential=row["confidential"],
    )
