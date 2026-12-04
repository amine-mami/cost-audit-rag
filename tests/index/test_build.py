from __future__ import annotations

import json
from datetime import date, datetime

import pytest
from helpers import FakeEmbedder

from cost_audit.index import builder

MODEL = "intfloat/multilingual-e5-base"
BODY = "---\ndoc_id: x\n---\n\n<!-- page 1 -->\n\n# {title}\n\n| Product | Fee |\n|---|---|\n| Credit | 0.30% |\n\nSome prose about {title}.\n"


def _record(name: str, title: str, **overrides) -> dict:
    record = {
        "source_id": f"src-{name}", "publisher": "P", "scheme": "visa", "region": "Europe", "doc_type": "interchange",
        "title": title, "url": f"https://example.org/{name}.pdf", "via": "live", "country_hint": ["FI"],
        "effective_date_hint": None, "content_type": "pdf", "pages": 1, "sha256": f"sha-{name}",
        "text_path": f"text/{name}.md", "first_seen_at": "t0", "last_seen_at": "t1",
    }
    record.update(overrides)
    return record


def _write_corpus(corpus, records: list[dict]) -> None:
    (corpus / "text").mkdir(parents=True, exist_ok=True)
    for record in records:
        (corpus / record["text_path"]).write_text(BODY.format(title=record["title"]))
    (corpus / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))


@pytest.fixture
def corpus(tmp_path):
    root = tmp_path / "corpus"
    _write_corpus(root, [_record("a", "Finland table"), _record("b", "Sweden table")])
    return root


def _counts(pg) -> tuple[int, int]:
    return pg.execute("SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM chunks)").fetchone()


def test_build_is_incremental_and_idempotent(pg, pg_dsn, corpus):
    embedder = FakeEmbedder()
    builder.build(corpus, pg_dsn, MODEL, embedder)
    first = _counts(pg)
    assert first[0] == 2 and first[1] >= 2 and embedder.embedded == first[1]
    builder.build(corpus, pg_dsn, MODEL, embedder)
    assert _counts(pg) == first and embedder.embedded == first[1]


def test_build_stores_model_and_index_version(pg, pg_dsn, corpus):
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    meta = pg.execute("SELECT key, value FROM meta").fetchall()
    assert dict(meta)["model"] == MODEL and dict(meta)["index_version"] == builder.INDEX_VERSION


def test_build_reindexes_only_documents_whose_context_changed(pg, pg_dsn, corpus):
    embedder = FakeEmbedder()
    builder.build(corpus, pg_dsn, MODEL, embedder)
    before = embedder.embedded
    chunks_of_a = pg.execute(
        "SELECT count(*) FROM chunks JOIN documents USING (doc_key) WHERE source_id = 'src-a'").fetchone()[0]
    _write_corpus(corpus, [_record("a", "Finland table (revised)"), _record("b", "Sweden table")])
    builder.build(corpus, pg_dsn, MODEL, embedder)
    assert embedder.embedded - before == chunks_of_a
    assert pg.execute("SELECT title FROM documents WHERE source_id = 'src-a'").fetchone()[0] == "Finland table (revised)"


def test_build_drops_records_gone_from_manifest(pg, pg_dsn, corpus):
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    _write_corpus(corpus, [_record("a", "Finland table")])
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    assert [r[0] for r in pg.execute("SELECT source_id FROM documents")] == ["src-a"]
    assert pg.execute("SELECT count(*) FROM chunks JOIN documents USING (doc_key)").fetchone()[0] >= 1


def test_build_keeps_page_and_heading_of_chunks(pg, pg_dsn, corpus):
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    page, heading = pg.execute(
        "SELECT page_start, heading FROM chunks JOIN documents USING (doc_key) WHERE source_id = 'src-a' ORDER BY ordinal"
    ).fetchone()
    assert page == 1 and heading == "Finland table"


DATED_BODY = (
    "---\ndoc_id: x\n---\n\n<!-- page 1 -->\n\nValid From: 01-Apr-24\n\n# Belgium\n\n"
    "| Product | Fee |\n|---|---|\n| Credit | 0.30% |\n"
)


def _write_dated(corpus, record: dict) -> None:
    (corpus / "text").mkdir(parents=True, exist_ok=True)
    (corpus / record["text_path"]).write_text(DATED_BODY)
    (corpus / "manifest.jsonl").write_text(json.dumps(record) + "\n")


def _validity(pg):
    return pg.execute("SELECT valid_from, valid_from_basis FROM chunks ORDER BY ordinal").fetchall()


def test_build_sets_validity_family_key_and_snapshot(pg, pg_dsn, tmp_path):
    corpus = tmp_path / "corpus"
    _write_dated(corpus, _record("a", "Belgium intra-location POS interchange fees", scheme="mastercard",
                                 source_id="mastercard-europe", country_hint=["BE"], wayback_snapshot="20260301123000"))
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    assert set(_validity(pg)) == {(date(2024, 4, 1), "table")}
    family, snapshot, confidential = pg.execute("SELECT family_key, snapshot_at, confidential FROM documents").fetchone()
    assert (family, snapshot, confidential) == ("mastercard:mastercard-europe:domestic:BE", datetime(2026, 3, 1, 12, 30), False)


def test_build_marks_acquirer_fee_documents_confidential(pg, pg_dsn, tmp_path):
    corpus = tmp_path / "corpus"
    _write_dated(corpus, _record("a", "Fee schedule", doc_type="acquirer_fee"))
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    assert pg.execute("SELECT confidential FROM documents").fetchone()[0] is True


def test_build_applies_overrides_without_reembedding(pg, pg_dsn, tmp_path):
    corpus = tmp_path / "corpus"
    record = _record("a", "Belgium intra-location POS interchange fees", scheme="mastercard",
                     source_id="mastercard-europe", country_hint=["BE"])
    _write_dated(corpus, record)
    embedder = FakeEmbedder()
    builder.build(corpus, pg_dsn, MODEL, embedder)
    embedded = embedder.embedded
    (corpus / "version_overrides.yaml").write_text(
        f"overrides:\n  - source_id: {record['source_id']}\n    url: {record['url']}\n"
        "    valid_from: 2026-08-01\n    family_key: custom:key\n    confidential: true\n")
    builder.build(corpus, pg_dsn, MODEL, embedder)
    assert embedder.embedded == embedded
    assert set(_validity(pg)) == {(date(2026, 8, 1), "override")}
    assert pg.execute("SELECT family_key, confidential FROM documents").fetchone() == ("custom:key", True)


def test_build_dates_a_document_by_archived_since_not_by_the_recrawl_stamp(pg, pg_dsn, tmp_path):
    corpus = tmp_path / "corpus"
    _write_dated(corpus, _record("a", "Belgium table", wayback_snapshot="20261120000000", archived_since="20250614165358"))
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    assert pg.execute("SELECT snapshot_at FROM documents").fetchone()[0] == datetime(2025, 6, 14, 16, 53, 58)


def test_a_sha256_override_applies_to_that_version_only(pg, pg_dsn, tmp_path):
    corpus = tmp_path / "corpus"
    record = _record("a", "Belgium table")
    _write_dated(corpus, record)
    (corpus / "version_overrides.yaml").write_text(
        f"overrides:\n  - source_id: {record['source_id']}\n    url: {record['url']}\n    sha256: other-version\n"
        "    valid_from: 2030-01-01\n")
    builder.build(corpus, pg_dsn, MODEL, FakeEmbedder())
    assert set(_validity(pg)) == {(date(2024, 4, 1), "table")}  # the override targets another sha256
