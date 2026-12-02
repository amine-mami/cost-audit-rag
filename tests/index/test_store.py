from __future__ import annotations

from datetime import date, datetime

import numpy as np
from helpers import chunk as make_chunk
from helpers import document as make_document

from cost_audit.index import store


def test_init_schema_is_idempotent(pg):
    store.init_schema(pg)
    store.init_schema(pg)
    tables = {row[0] for row in pg.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"meta", "documents", "chunks"} <= tables


def test_replace_chunks_roundtrip(pg):
    store.upsert_document(pg, make_document(snapshot_at=datetime(2026, 3, 1), family_key="visa:visa-europe:domestic:FI"))
    first = make_chunk(0, valid_from=date(2024, 4, 1), valid_from_basis="table")
    store.replace_chunks(pg, "d1", [first, make_chunk(1, seed=1)])
    row = pg.execute("SELECT embedding, valid_from, valid_from_basis, page_start FROM chunks WHERE ordinal = 0").fetchone()
    assert np.allclose(row[0].to_numpy(), first.embedding)
    assert (row[1], row[2], row[3]) == (date(2024, 4, 1), "table", 1)
    doc = pg.execute("SELECT country_hint, snapshot_at, family_key, confidential FROM documents").fetchone()
    assert doc == (["FI"], datetime(2026, 3, 1), "visa:visa-europe:domestic:FI", False)


def test_replace_chunks_replaces_instead_of_appending(pg):
    store.upsert_document(pg, make_document())
    store.replace_chunks(pg, "d1", [make_chunk(0), make_chunk(1, seed=1)])
    store.replace_chunks(pg, "d1", [make_chunk(0, text="only one", seed=2)])
    assert pg.execute("SELECT count(*) FROM chunks").fetchone()[0] == 1


def test_fts_matches_accent_insensitively(pg):
    store.upsert_document(pg, make_document())
    store.replace_chunks(pg, "d1", [make_chunk(0, text="Tarifas de intercambio para aerolíneas")])
    hit = pg.execute(
        "SELECT count(*) FROM chunks WHERE fts @@ to_tsquery('cost_audit_fts', 'aerolineas')"
    ).fetchone()[0]
    assert hit == 1


def test_delete_documents_cascades_to_chunks(pg):
    store.upsert_document(pg, make_document())
    store.replace_chunks(pg, "d1", [make_chunk(0)])
    store.delete_documents(pg, ["d1"])
    assert pg.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
    assert pg.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_document_signatures_and_meta(pg):
    store.upsert_document(pg, make_document())
    store.upsert_document(pg, make_document(context_sig="sig2"))
    assert store.document_signatures(pg) == {"d1": "sig2"}
    store.set_meta(pg, {"model": "m", "index_version": "4"})
    store.set_meta(pg, {"model": "m2"})
    assert store.get_meta(pg) == {"model": "m2", "index_version": "4"}
