# Interchange Source Finder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Given one card transaction, an HTTP API returns the interchange table section in force on its date, with a page citation, or an explicit `no_source`; the store is Postgres + pgvector.

**Architecture:** Existing chunking and e5 embeddings stay. Storage and hybrid search move from SQLite to Postgres (`store.py`, `search.py`). Code classifies the transaction's geography, filters and date-selects candidate sections (`routing.py`, `versions.py`), and an LLM picks and quotes from them (`judge.py`), assembled by `pipeline.py` and served by `api.py`. `crawl.py` gains Wayback history capture; `coverage.py` reports gaps.

**Tech Stack:** Python >= 3.12 (uv, ruff, pytest), psycopg 3, pgvector, FastAPI/uvicorn, Anthropic SDK, fastembed (existing), Docker Compose.

**Spec:** `docs/specs/2026-12-01-interchange-source-finder-design.md`

## Global Constraints

- Python `>=3.12`; dependencies through `uv add`; code passes `uv run ruff check .`.
- Postgres image `pgvector/pgvector:pg16`, host port bound to `127.0.0.1:54329`; embeddings column `vector(768)`; no vector index in v1.
- Embedding model `intfloat/multilingual-e5-base`, `INDEX_VERSION = "4"` unchanged; chunker, `context_line` and `embedding_text` unchanged.
- Hybrid search: reciprocal rank fusion with `RRF_K = 60` and `CANDIDATES = 50` per ranking; keyword side is Postgres full-text (`simple` + `unaccent`, `ts_rank_cd`, context weight A, text weight B).
- API: `POST /v1/interchange/sources`, `GET /healthz`; binds `127.0.0.1`; `fee_layer` accepts only `interchange`; malformed request 422; database or LLM unavailable 503.
- Judge: at most 3 sections, at most 10 candidates (7 `rate_table` + 3 `regulatory_cap`); a section's role comes from the routing search that produced it; quotes must be verbatim substrings of the cited chunk; never send `transaction_id`, card numbers, merchant IDs, confidential or `acquirer_fee` documents to the LLM.
- `no_source` reasons are exactly: `no_rule`, `no_candidates`, `no_version_in_force`, `not_in_candidates`, `judge_failed`.
- `version_basis` values are exactly: `override`, `table_valid_from`, `document_snapshot`, `undated`.
- History capture window starts `2025-01-01`. `corpus/` is written only by `crawl.py`.
- Environment: `DATABASE_URL` (default `postgresql://cost_audit:cost_audit@127.0.0.1:54329/cost_audit`), `ANTHROPIC_API_KEY`, `LLM_MODEL` (no default for the last two).
- Real airline data (`data/`, `~/cost-audit/data/`) is never copied into committed fixtures beyond 3 to 5 rows of the GGH sample.

## Review Focus

1. `rate_date` earlier than every table of the family: `no_version_in_force`, never the newest table (T4, T5).
2. Judge quotes a row that is not in the chunk: dropped, retried once, then `judge_failed` (T6).
3. `issuer_country` null: `no_rule`, warning, no LLM call (T5, T7).
4. UK issuer at an EEA merchant is `inbound_inter_regional`, not `intra_eea` (T5).
5. Database down or LLM down: 503, not a 500 or an empty 200 (T7).

## File Structure

| File | Responsibility |
|---|---|
| `docker-compose.yml` | pgvector Postgres service |
| `store.py` | schema, connection, document/chunk writes, SQLite migration (T1) |
| `search.py` | `Filters`, `Hit`, hybrid `search` (T3) |
| `rag.py` | chunking, `Embedder`, `build`, CLI (SQLite parts removed in T3) |
| `models.py` | `Transaction`, later `Section`, `SourcesResponse` |
| `adapters.py` | GGH and Adyen loaders |
| `eval.py` | retrieval gate and end-to-end report |
| `versions.py` | `valid_from`, `family_key`, overrides, in-force selection |
| `routing.py`, `routing_rules.yaml` | geography classes, search plans, candidate finding |
| `judge.py` | LLM client, prompt, verification |
| `pipeline.py`, `api.py` | orchestration and HTTP |
| `coverage.py` | coverage matrix |
| `tests/` | pytest; `conftest.py` provides the `pg` fixture |

Task order: T1 and T2 are independent. T3 needs T1 and T2. T4 needs T3. T5 needs T3 and T4. T6 needs T2 (and `routing.Candidate` from T5 for its types, so it follows T5). T7 needs T5 and T6. T8 touches only `crawl.py` and can run any time. T9 needs T5, T7 and T8. T10 needs all.

---

### Task 1: Postgres store and SQLite migration

**Review:** per-task — data migration (persisted format)

**Files:**
- Create: `docker-compose.yml`, `store.py`, `tests/conftest.py`, `tests/test_store.py`
- Modify: `pyproject.toml` (via `uv add psycopg[binary] pgvector`, `uv add --dev pytest`)

**Interfaces:**
- Produces (`store.py`):
  - `DEFAULT_DSN: str`; `connect(dsn: str | None = None) -> psycopg.Connection` (dsn, else `$DATABASE_URL`, else default; registers pgvector types)
  - `init_schema(con) -> None` (idempotent: extensions `vector` and `unaccent`, text search config `cost_audit_fts`, tables `meta(key,value)`, `documents`, `chunks`)
  - `DocumentRow(doc_key, source_id, publisher, scheme, region, doc_type, title, url, via, country_hint: list[str], effective_date_hint, content_type, pages, sha256, text_path, first_seen_at, last_seen_at, context_sig, family_key=None, snapshot_at: datetime | None = None, confidential=False)` frozen dataclass
  - `ChunkRow(ordinal, page_start, page_end, heading, context, text, embedding: np.ndarray, valid_from: date | None = None, valid_from_basis: str | None = None)` frozen dataclass
  - `upsert_document(con, doc: DocumentRow) -> None`; `replace_chunks(con, doc_key: str, chunks: list[ChunkRow]) -> None`; `delete_documents(con, doc_keys: list[str]) -> None`; `document_signatures(con) -> dict[str, str]` (doc_key to context_sig); `get_meta(con) -> dict[str, str]`; `set_meta(con, values: dict[str, str]) -> None`
  - `migrate_sqlite(con, sqlite_path: Path) -> tuple[int, int]` (documents, chunks copied); raises `SystemExit` when the SQLite `meta` model or `index_version` differs from `rag.DEFAULT_MODEL` / `rag.INDEX_VERSION`
- Schema: `chunks` has `id bigserial` primary key, `doc_key`, every `ChunkRow` field as a column (`embedding vector(768) NOT NULL`, `valid_from date`, `valid_from_basis text`) and `fts`; `documents` has one column per `DocumentRow` field. `chunks.fts` is a generated stored `tsvector` (`setweight(to_tsvector('cost_audit_fts', context),'A') || setweight(to_tsvector('cost_audit_fts', text),'B')`) with a GIN index; `documents.country_hint` is `text[]` with a GIN index; btree on `documents(source_id)`, `(scheme)`, `(doc_type)`, `(family_key)` and `chunks(doc_key)`; `chunks.doc_key` references `documents` with `ON DELETE CASCADE`.

- [ ] **Step 1: Write `docker-compose.yml`** — service `db`, image `pgvector/pgvector:pg16`, env user/password/db all `cost_audit`, ports `127.0.0.1:54329:5432`, named volume. Run `docker compose up -d db` and wait for `pg_isready`.
- [ ] **Step 2: Write the failing tests** in `tests/test_store.py` and the `pg` fixture in `tests/conftest.py` (creates database `cost_audit_test` through the server's `postgres` database if missing, runs `init_schema`, truncates all tables before each test, yields the connection):

```python
def test_init_schema_is_idempotent(pg): init_schema(pg); init_schema(pg)
def test_replace_chunks_roundtrip(pg):
    # 1 doc, 2 chunks with random float32 embeddings
    assert np.allclose(read_back_embedding, original)
def test_replace_chunks_replaces_instead_of_appending(pg):
    # call twice with different chunk sets
    assert count(chunks) == len(second_set)
def test_fts_matches_accent_insensitively(pg):
    # chunk text "Tarifas de intercambio para aerolíneas"
    assert matches(pg, "aerolineas")
def test_delete_documents_cascades_to_chunks(pg): ...
def test_migrate_sqlite_copies_documents_chunks_vectors(pg, tmp_path):
    # tmp SQLite file built with inline DDL: meta, documents, chunks, embeddings; 1 doc, 2 chunks
    assert migrate_sqlite(pg, path) == (1, 2)
    assert country_hint_is_list and vectors_equal
def test_migrate_sqlite_refuses_other_model(pg, tmp_path):
    with pytest.raises(SystemExit): migrate_sqlite(pg, path_with_other_model)
```

- [ ] **Step 3: Run `uv run pytest tests/test_store.py -v`** — expect FAIL (`ModuleNotFoundError: store`).
- [ ] **Step 4: Implement `store.py`** per the interfaces. `migrate_sqlite` reads the old tables with `sqlite3`, decodes `embeddings.vector` blobs with `np.frombuffer(..., dtype=np.float32)`, drops the `current` flag, sets `family_key=None`, `confidential=False`, `valid_from=None`, and copies `meta` rows `model` and `index_version`.
- [ ] **Step 5: Run `uv run pytest tests/test_store.py -v`** — expect all PASS.
- [ ] **Step 6: Commit** `store.py`, `docker-compose.yml`, `tests/`, `pyproject.toml`, `uv.lock` with message `feat: add Postgres pgvector store and SQLite migration`.

---

### Task 2: Transaction model, GGH adapter, retrieval gate, SQLite baseline

**Files:**
- Create: `models.py`, `adapters.py`, `eval.py`, `tests/test_adapters.py`, `tests/test_eval.py`, `tests/fixtures/ggh_sample.csv` (header plus 3 real rows in the original encoding and quoting: a Mastercard consumer-credit row with cardholder IRL, a Visa commercial row, a refund row), `eval/baseline_sqlite.json` (generated)
- Modify: `pyproject.toml` (`uv add pydantic`)

**Interfaces:**
- Produces:
  - `models.Transaction` (pydantic v2): `transaction_id: str | None`, `rate_date: date`, `amount: Decimal` (>= 0), `currency: str` (3 uppercase letters), `scheme: Literal["visa","mastercard"]`, `segment: Literal["consumer","commercial","unknown"] = "unknown"`, `funding: Literal["credit","debit","prepaid","unknown"] = "unknown"`, `product_label: str | None`, `merchant_country: str` (2 uppercase letters), `issuer_country: str | None` (2 uppercase letters or None), `channel: Literal["card_present","card_not_present","unknown"] = "unknown"`, `mcc: str | None` (4 digits), `transaction_type: Literal["sale","refund"] = "sale"`, `fee_layer: Literal["interchange"] = "interchange"`
  - `adapters.LabeledTransaction(transaction: Transaction, charged_rate_pct: float | None, source_row: int)`; `adapters.load_ggh(path: Path) -> list[LabeledTransaction]`
  - `eval.GateFilters(scheme: str, country: str, doc_types: tuple[str, ...])`; `eval.gate_filters(txn) -> GateFilters` (scheme, merchant country, `("interchange",)`); `eval.gate_query(txn) -> str`; `eval.rate_in_text(text: str, rate_pct: float) -> bool`; `eval.SearchFn = Callable[[str, GateFilters], list[str]]` (texts of the top 10 chunks); `eval.GateResult(hits: int, total: int, missed_rows: list[int])`; `eval.run_gate(labeled, search: SearchFn) -> GateResult`; `eval.sqlite_search_fn(db_path: Path) -> SearchFn` (temporary, uses `rag.Retriever(...).search(query, 10, scheme=..., country=..., doc_types=[...], all_versions=True)`; removed in T3)
- GGH mapping: `Card Brand` VISA/MasterCard to scheme; `Merchant Country` / `Cardholder Country` three-letter prefix via `pycountry` to alpha-2; `Consumer Type` Consumer / Non Consumer / undefined to consumer / commercial / unknown; `Funding Source` Credit / Debit / Deferred Debit to credit / debit / debit; `Payment Product` to `product_label`; `POS Entry Type` ECommerce to `card_not_present`; `Trx Type` Refund transactions to `refund`; `Effective Date` to `rate_date`; `Trx Amount` and `Trx Ccy` to amount and currency; `Merchant MCC` to `mcc`; `ICF MCM Rate Pct` to `charged_rate_pct`. The file is cp1252, and each line is wrapped in one outer pair of quotes with inner quotes doubled.

- [ ] **Step 1: Write the failing tests**:

```python
def test_load_ggh_parses_wrapped_cp1252_rows():
    first = load_ggh(FIXTURE)[0]
    assert first.transaction.scheme == "mastercard" and first.transaction.merchant_country == "GB"
    assert first.transaction.issuer_country == "IE" and first.transaction.segment == "consumer"
    assert first.transaction.funding == "credit" and first.transaction.channel == "card_not_present"
    assert first.transaction.rate_date == date(2025, 3, 22) and first.transaction.amount == Decimal("436.5")
    assert first.charged_rate_pct == 1.5
def test_load_ggh_maps_commercial_and_refund(): ...   # Non Consumer -> commercial; Refund -> refund
def test_transaction_rejects_three_letter_country(): pytest.raises(ValidationError)
def test_transaction_rejects_scheme_fee_layer(): pytest.raises(ValidationError)
def test_rate_in_text():
    assert rate_in_text("| Consumer Credit | Contactless | 0,30% |", 0.30)
    assert rate_in_text("| Credit | 1.50% |", 1.5)
    assert not rate_in_text("| Credit | 11.50% |", 1.5)
    assert not rate_in_text("| Credit | 1.55% |", 1.5)
def test_run_gate_counts_hits_with_fake_search():   # fake search returns a text containing the rate for 1 of 2 rows
    assert (result.hits, result.total, result.missed_rows) == (1, 2, [second_row])
```

- [ ] **Step 2: Run `uv run pytest tests/test_adapters.py tests/test_eval.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `models.py`, `adapters.py`, `eval.py`** with the interfaces above (`gate_query`: scheme, segment, funding, product label, `ecommerce` or `point of sale`, `interchange fee`, issuer country name or code, joined by spaces). `eval.py` has a CLI `uv run python eval.py gate --store sqlite --ggh <csv> --out <json>` writing `{hits, total, missed_rows}`.
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Record the baseline:** `uv run python eval.py gate --store sqlite --ggh "data/ggh_output/Cost Modelling Data Extract - GGH Data Solutions - 2026-01-08 to 2026-01-26.csv" --out eval/baseline_sqlite.json`; print the file.
- [ ] **Step 6: Commit** `feat: add transaction model, GGH adapter and retrieval gate` including `eval/baseline_sqlite.json`.

---

### Task 3: Postgres search, build and CLI port, gate, SQLite removal

**Files:**
- Create: `search.py`, `tests/test_search.py`, `tests/test_build.py`
- Modify: `rag.py` (build, CLI; remove `SCHEMA`, `connect`, `_current_keys`, `_delete_documents`, `Hit`, `Retriever`, `sqlite3` import), `eval.py` (add `postgres_search_fn`; at the end remove `sqlite_search_fn` and the `--store sqlite` option), `store.py` (at the end remove `migrate_sqlite`), `tests/test_store.py` (remove the two migration tests)

**Interfaces:**
- Consumes: `store.*` (T1), `eval.SearchFn` (T2)
- Produces:
  - `search.Filters(schemes: tuple[str, ...] | None = None, source_ids: tuple[str, ...] | None = None, doc_types: tuple[str, ...] | None = None, country: str | None = None, family_keys: tuple[str, ...] | None = None, title_like: tuple[str, ...] | None = None, include_confidential: bool = False)` frozen dataclass. `schemes` is exact `IN`; `country` keeps documents whose `country_hint` contains it plus documents with an empty `country_hint`; `title_like` is any-of `ILIKE`.
  - `search.Hit(chunk_id: int, score: float, bm25_rank: int | None, vector_rank: int | None, doc_key, source_id, title, publisher, scheme, doc_type, country_hint: list[str], effective_date_hint, url, citation_url, page_start, page_end, heading, text, text_path, valid_from: date | None, valid_from_basis: str | None, snapshot_at: datetime | None, family_key: str | None, confidential: bool)`; `citation_url` is `url` plus `#page=N` for PDFs with an http URL.
  - `search.search(con, query: str, query_vector: np.ndarray, filters: Filters, k: int = 10) -> list[Hit]`
  - `rag.build(corpus: Path, dsn: str | None, model: str, embedder: Embedder | None = None) -> None` (incremental as today; `embedder` injectable for tests); CLI `build`, `search` (same filters minus `--all-versions`), `migrate-sqlite --sqlite index/rag.db` (removed at the end of this task)
  - `eval.postgres_search_fn(con, embedder) -> SearchFn`

- [ ] **Step 1: Write the failing tests.** `tests/test_search.py` seeds `pg` with three chunks and hand-made 768-dim vectors:

```python
def test_search_fuses_keyword_and_vector_rankings(pg):
    # chunk A matches the query term only, B is nearest by vector only, C neither
    hits = search(pg, "interchange", vec_near_B, Filters(), k=3)
    assert {hits[0].source_id, hits[1].source_id} == {"a", "b"}
    assert hits[0].bm25_rank is not None or hits[0].vector_rank is not None
def test_country_filter_keeps_multi_country_documents(pg): ...
def test_scheme_filter_is_exact(pg): ...          # schemes=("visa",) excludes scheme "multi"
def test_confidential_documents_excluded_by_default(pg): ...
def test_citation_url_has_page_fragment_for_pdf(pg): assert hit.citation_url.endswith("#page=2")
```

`tests/test_build.py` builds a tmp corpus (manifest with 2 records plus 2 small Markdown files) with an injected fake `Embedder` (deterministic vectors, counts calls):

```python
def test_build_is_incremental_and_idempotent(pg, tmp_corpus):
    build(...); first = counts(pg); build(...)
    assert counts(pg) == first and fake.embedded_after_first_run == 0
def test_build_reindexes_when_context_changes(pg, tmp_corpus): ...   # change a title in the manifest, rebuild: that document re-embedded, others not
def test_build_drops_records_gone_from_manifest(pg, tmp_corpus): ...
```

- [ ] **Step 2: Run both files** — expect FAIL.
- [ ] **Step 3: Implement `search.search`:** one SQL for the keyword ranking (OR of query terms through `to_tsquery('cost_audit_fts', ...)`, `ts_rank_cd`, filters applied, `LIMIT 50`), one for the vector ranking (`ORDER BY embedding <=> %s`, same filters, `LIMIT 50`), fused in Python with `1 / (60 + rank)`.
- [ ] **Step 4: Port `rag.build`** to `store` (same incremental and `context_sig` logic, same chunker and `embedding_text`; `set_meta` with `model`, `index_version`, `max_chars`, `built_at`; chunk `valid_from` stays `None` for now). Port the CLI `search` to `search.search` with `Embedder.query`. Add `migrate-sqlite`.
- [ ] **Step 5: Run `uv run pytest tests/test_search.py tests/test_build.py -v`** — expect PASS.
- [ ] **Step 6: Migrate and measure the gate.** `uv run python rag.py migrate-sqlite --sqlite index/rag.db`, then `uv run python eval.py gate --store postgres --ggh <csv> --out eval/baseline_postgres.json`. Expected: `hits` >= `eval/baseline_sqlite.json` `hits`. If lower, adjust the keyword query construction or ranking weights and repeat; do not continue to Step 7 until the gate passes, and report the numbers if it cannot.
- [ ] **Step 7: Remove the SQLite code** listed under Files, run `uv run ruff check .` and `uv run pytest -q`.
- [ ] **Step 8: Commit** `feat: serve retrieval from Postgres pgvector` with both gate numbers in the body.

---

### Task 4: Version in force

**Files:**
- Create: `versions.py`, `corpus/version_overrides.yaml` (content `overrides: []`), `tests/test_versions.py`, `tests/fixtures/mc_belgium_two_tables.md` (the two "Valid From" lines and the first table row under each, from `corpus/text/mastercard-europe/1a76d78ef201-Website_Belgium_Intracountry_Interchange_Fees_01_Nov_2026.md`)
- Modify: `rag.py` (`build`: set `valid_from`, `valid_from_basis`, `family_key`, `snapshot_at`, `confidential` per document and chunk), `tests/test_build.py`

**Interfaces:**
- Consumes: `search.Hit` (T3)
- Produces (`versions.py`):
  - `extract_valid_from(text: str) -> date | None` (last `Valid from` date in the text before its first table row; formats `23-Apr-22`, `01-Nov-26`, `24 January 2026`, also when the date is on a later line than the label; ignores dates not preceded by "valid from")
  - `assign_valid_from(chunk_texts: list[str]) -> list[date | None]` (a chunk with no date inherits the previous chunk's; leading chunks stay `None`)
  - `family_key(record: dict) -> str` (`"{scheme}:{source_id}:{kind}:{country or '-'}"`, `kind` in `domestic`, `intra_eea`, `inter_eea`, `inbound_interregional`, `undertaking`, `other`, from the title; `country` from a single-valued `country_hint`)
  - `Override(family_key: str | None, valid_from: date | None, confidential: bool | None)`; `load_overrides(path: Path) -> dict[tuple[str, str], Override]` keyed `(source_id, url)`; YAML shape `overrides: [{source_id, url, family_key?, valid_from?, confidential?}]`
  - `Selected(hit: Hit, valid_from: date | None, version_basis: str)`; `select_in_force(hits: list[Hit], rate_date: date) -> list[Selected]`
- Build rules: an override `valid_from` sets every chunk of that document with basis `override`; otherwise `assign_valid_from` with basis `table`; `confidential` is true for `doc_type == "acquirer_fee"` or an override; `snapshot_at` parses the manifest `wayback_snapshot` (`YYYYMMDDhhmmss`).
- `select_in_force`: effective validity is the hit's `valid_from`, else `snapshot_at.date()`, else none. Group by (`family_key`, heading path); within a group keep the greatest validity <= `rate_date`, collapsing identical tables from several document versions; hits with no validity are kept after dated ones with basis `undated`; hits with an empty heading are not grouped (only the date test applies; ordered newest first); `version_basis` is `override` when `valid_from_basis == "override"`, `table_valid_from` when the hit has `valid_from`, `document_snapshot` when only `snapshot_at` is set.

- [ ] **Step 1: Write the failing tests:**

```python
def test_extract_valid_from_formats():
    assert extract_valid_from("Valid From: 01-Nov-26 \n| a | b |") == date(2026, 11, 1)
    assert extract_valid_from("Valid from 24 January 2026") == date(2026, 1, 24)
    assert extract_valid_from("Valid from: \n\n23-Apr-22 \n\n# Consumer") == date(2022, 4, 23)
    assert extract_valid_from("Rates effective 01-Jan-20") is None
def test_assign_valid_from_inherits_until_next_date():
    assert assign_valid_from([A_text, "x", B_text, "y"]) == [dA, dA, dB, dB]
    assert assign_valid_from(["no date", A_text]) == [None, dA]
def test_family_key_is_stable_across_renamed_files():
    assert family_key(finland_visa_record) == "visa:visa-europe:domestic:FI"
    assert family_key(mc_intra_eea_record_url1) == family_key(mc_intra_eea_record_url2) == "mastercard:mastercard-europe:intra_eea:-"
def test_belgium_picks_table_in_force_by_date():           # two Hits, same family and heading, valid 2024-04-01 and 2026-11-01
    assert [s.valid_from for s in select_in_force(hits, date(2026, 5, 1))] == [date(2024, 4, 1)]
    assert [s.valid_from for s in select_in_force(hits, date(2026, 11, 1))] == [date(2026, 11, 1)]
def test_date_before_all_tables_returns_nothing():          # Review Focus 1
    assert select_in_force(hits, date(2023, 1, 1)) == []
def test_duplicate_table_across_versions_collapses(): ...
def test_undated_hit_kept_after_dated_and_marked(): ...
def test_snapshot_date_used_when_no_table_date(): ...      # basis document_snapshot; rate_date before the snapshot drops it
def test_empty_heading_hits_are_not_grouped(): ...
def test_override_wins_and_sets_basis(): ...
def test_load_overrides_keyed_by_source_and_url(tmp_path): ...
```

and in `tests/test_build.py`: `test_build_sets_valid_from_family_key_and_snapshot` (a fixture record with `wayback_snapshot: "20260301000000"` and a chunk with "Valid from: 01-Apr-24" yields stored `valid_from == 2024-04-01`, `snapshot_at == 2026-03-01 00:00:00`, expected `family_key`).

- [ ] **Step 2: Run `uv run pytest tests/test_versions.py tests/test_build.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `versions.py` and wire `rag.build`** (read overrides from `corpus/version_overrides.yaml` when present). Documents whose `family_key` or validity changed are rewritten without re-embedding: `context_sig` covers only the fields baked into context lines.
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Rebuild the real index** with `uv run python rag.py build`; then print the count of chunks per `valid_from_basis` and the number of documents with null `family_key` (expect 0).
- [ ] **Step 6: Commit** `feat: date-select the table in force per transaction`.

---

### Task 5: Geography routing and candidate finding

**Files:**
- Create: `routing.py`, `routing_rules.yaml`, `tests/test_routing.py`

**Interfaces:**
- Consumes: `search.Filters`, `search.search`, `versions.select_in_force`, `versions.Selected`, `models.Transaction`, `rag.Embedder`
- Produces (`routing.py`):
  - `GeographyClass(StrEnum)`: `DOMESTIC="domestic"`, `INTRA_EEA="intra_eea"`, `INBOUND_INTER_REGIONAL="inbound_inter_regional"`, `UK_EEA="uk_eea"`, `UNKNOWN="unknown"`
  - `classify(merchant_country: str, issuer_country: str | None) -> GeographyClass`: `None` issuer is `UNKNOWN`; same country `DOMESTIC`; both EEA `INTRA_EEA`; one UK and the other EEA `UK_EEA`; merchant EEA with issuer outside the EEA (UK counts as outside) `INBOUND_INTER_REGIONAL`; anything else `UNKNOWN`. EEA membership comes from the rules file.
  - `Rules` (parsed `routing_rules.yaml`); `load_rules(path: Path = Path("routing_rules.yaml")) -> Rules`
  - `Plan(role: Literal["rate_table","regulatory_cap"], filters: Filters, limit: int)`; `plan_searches(txn, geo: GeographyClass, rules: Rules) -> list[Plan]` (empty list means `no_rule`); `rate_table` plans have `limit=7`, `regulatory_cap` plans `limit=3`
  - `build_query(txn, geo) -> str`
  - `Candidate(role: str, selected: Selected)`; `CandidateResult(geography_class: GeographyClass, plans: list[Plan], candidates: list[Candidate], reason: str | None, warnings: list[str])`
  - `find_candidates(con, embedder, txn, rules: Rules | None = None) -> CandidateResult`: classify; no plans gives reason `no_rule` (with a warning `issuer_country missing` when it was null); per plan search `limit * 3` hits, apply `select_in_force(hits, txn.rate_date)`, truncate to `limit`; no hits at all gives `no_candidates`; hits but none in force gives `no_version_in_force`.
- Rules content (data): EEA and UK membership lists; per class and scheme the `Filters` fields to use. `domestic`: scheme documents of the merchant country via `country` plus `schemes=(scheme, "multi")` and `doc_types=("interchange",)`, with `fed-regulation-ii` as the `regulatory_cap` for US; `intra_eea`: visa-europe Intra EEA / mastercard-europe Intra-EEA by `source_ids` + `title_like`, cap `eu-ifr`; `inbound_inter_regional`: visa-europe Inter EEA, mastercard-europe EEA inbound interregional and Undertaking; `uk_eea`: established in Step 4.

- [ ] **Step 1: Write the failing tests:**

```python
@pytest.mark.parametrize("merchant,issuer,expected", [
    ("FI","FI","domestic"), ("FI","DE","intra_eea"), ("FI","US","inbound_inter_regional"),
    ("FI","GB","inbound_inter_regional"),   # Review Focus 4: UK issuer is outside the EEA
    ("GB","IE","uk_eea"), ("IE","GB","uk_eea"), ("GB","GB","domestic"),
    ("GB","US","unknown"), ("US","FI","unknown"), ("FI",None,"unknown")])
def test_classify(merchant, issuer, expected): assert classify(merchant, issuer) == expected
def test_plan_searches_empty_for_unknown_class(): assert plan_searches(txn, GeographyClass.UNKNOWN, rules) == []
def test_us_domestic_has_regulation_ii_cap_plan(): assert "fed-regulation-ii" in plan.filters.source_ids
def test_rules_reference_only_sources_in_manifest():   # reads corpus/manifest.jsonl, skipped if absent
    assert every_source_id_in_rules <= manifest_source_ids
def test_find_candidates_domestic_visa_fi_returns_finland_table(pg, fake_embedder): ...
def test_find_candidates_no_version_in_force(pg, fake_embedder):    # Review Focus 1
    assert (r.reason, r.candidates) == ("no_version_in_force", [])
def test_find_candidates_null_issuer_is_no_rule_with_warning(pg, fake_embedder):   # Review Focus 3
    assert r.reason == "no_rule" and "issuer_country missing" in r.warnings
def test_find_candidates_no_candidates_when_filters_match_nothing(pg, fake_embedder): ...
def test_find_candidates_respects_limits(pg, fake_embedder): ...   # at most 7 rate_table + 3 regulatory_cap
```

- [ ] **Step 2: Run `uv run pytest tests/test_routing.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `routing.py` and a first `routing_rules.yaml`** for the classes with known sources.
- [ ] **Step 4: Establish the open cells.** With the Postgres index, run `uv run python rag.py search "<query>" --country GB` and `--country IE` for UK-EEA CNP consumer credit and for UK merchant with US card, read the cited pages, and record in `routing_rules.yaml` which sources define each `uk_eea` cell (expected: `uk-psr-cross-border-review` and `uk-psr-cross-border-cap-consultation` as `regulatory_cap`, scheme tables only if the corpus holds one). Mark cells with no source `null`; do not guess.
- [ ] **Step 5: Run the tests** — expect PASS (`test_rules_reference_only_sources_in_manifest` included).
- [ ] **Step 6: Commit** `feat: route transactions to interchange document families`.

---

### Task 6: LLM judge

**Review:** per-task — security (transaction and document data leave the machine for a third-party API)

**Files:**
- Create: `judge.py`, `tests/test_judge.py`
- Modify: `pyproject.toml` (`uv add anthropic`)

**Interfaces:**
- Consumes: `routing.Candidate`, `routing.GeographyClass`, `models.Transaction`
- Produces (`judge.py`):
  - `LLMUnavailable(Exception)`
  - `LLMClient` Protocol: `answer(system: str, user: str) -> dict` (the forced tool call's input: `{"status": "found"|"no_source", "sections": [{"chunk_id": int, "quoted_rows": [str], "rationale": str}], "reason": str | None}`)
  - `AnthropicClient(model: str | None = None, api_key: str | None = None)`: reads `LLM_MODEL` / `ANTHROPIC_API_KEY` when not given, raises `RuntimeError` naming the missing variable; calls the Messages API with one forced tool whose input schema is the dict above (max 3 sections); wraps SDK connection, rate-limit and 5xx errors in `LLMUnavailable`
  - `JudgedSection(chunk_id: int, quoted_rows: list[str], rationale: str)`; `JudgeResult(status: Literal["found","no_source"], sections: list[JudgedSection], reason: str | None)` with `reason` in `not_in_candidates`, `judge_failed`, `no_candidates`
  - `sendable(candidates: list[Candidate]) -> list[Candidate]` (drops confidential and `doc_type == "acquirer_fee"`)
  - `render_user_prompt(txn, geo, candidates) -> str` (rate date, amount, currency, scheme, segment, funding, product label, merchant and issuer country, channel, MCC, transaction type, geography class; each candidate with `chunk_id`, title, publisher, doc type, valid-from and basis, page, heading, text)
  - `verify(payload: dict, candidates: list[Candidate]) -> list[str]` (error messages; empty when valid)
  - `judge(txn, geo, candidates, client: LLMClient) -> JudgeResult`
- The system prompt states: choose only from the given chunk ids, quote cells verbatim, never compute a fee, abstain when no candidate has a row for the product, funding, segment and channel.

- [ ] **Step 1: Write the failing tests** (a `FakeClient` returns queued payloads and counts calls):

```python
def test_prompt_contains_only_allowlisted_fields():
    prompt = render_user_prompt(txn_with_id("TX-SECRET-1"), geo, candidates)
    assert "TX-SECRET-1" not in prompt and "436.50" in prompt and "GBP" in prompt and "3022" in prompt
def test_confidential_and_acquirer_fee_candidates_never_sent(): ...
def test_verify_accepts_quote_with_different_whitespace(): assert verify(payload, cands) == []
def test_verify_rejects_quote_not_in_chunk():            # Review Focus 2
    assert verify(payload_with_invented_row, cands) != []
def test_verify_rejects_unknown_chunk_id(): ...
def test_judge_retries_once_then_judge_failed():
    result = judge(txn, geo, cands, FakeClient([bad, bad]))
    assert (result.status, result.reason, fake.calls) == ("no_source", "judge_failed", 2)
def test_judge_succeeds_on_retry(): ...
def test_judge_maps_no_source_to_not_in_candidates(): ...
def test_judge_without_sendable_candidates_makes_no_call():
    assert result.reason == "no_candidates" and fake.calls == 0
def test_anthropic_client_requires_environment(monkeypatch): pytest.raises(RuntimeError)
```

- [ ] **Step 2: Run `uv run pytest tests/test_judge.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `judge.py`.**
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Commit** `feat: add LLM judge with verbatim-quote verification`.

---

### Task 7: Pipeline and API

**Files:**
- Create: `pipeline.py`, `api.py`, `tests/test_pipeline.py`, `tests/test_api.py`
- Modify: `models.py` (add `Section`, `SourcesResponse`), `pyproject.toml` (`uv add fastapi uvicorn`)

**Interfaces:**
- Consumes: `routing.find_candidates`, `judge.judge`, `judge.LLMClient`, `judge.LLMUnavailable`, `store.connect`
- Produces:
  - `models.Section(role, source_id, title, publisher, scheme, citation_url, page_start, page_end, heading, valid_from: date | None, version_basis, quoted_rows: list[str], rationale: str)`; `models.SourcesResponse(transaction_id: str | None, status, reason: str | None, geography_class: str, sections: list[Section], warnings: list[str], candidates_considered: int)` per spec 5.1
  - `pipeline.sources_for(txn: Transaction, *, con, embedder, client: LLMClient, rules: Rules | None = None) -> SourcesResponse` (a `CandidateResult` with a reason returns `no_source` without calling the judge; `undated` sections add a warning naming the heading)
  - `api.create_app(*, connect: Callable[[], psycopg.Connection], embedder, client: LLMClient) -> FastAPI`; `api.main() -> None` (reads env, builds `AnthropicClient`, loads `Embedder` for the `model` stored in `meta`, runs uvicorn on `127.0.0.1:8000`)

- [ ] **Step 1: Write the failing tests** (`pg` DB seeded with a Finland Visa table chunk on page 2; fake client; FastAPI `TestClient`):

```python
def test_found_response_cites_selected_chunk(...):
    body = client.post("/v1/interchange/sources", json=FI_VISA_TXN).json()
    assert body["status"] == "found" and body["sections"][0]["citation_url"].endswith("#page=2")
    assert body["sections"][0]["quoted_rows"] == [quoted] and body["sections"][0]["role"] == "rate_table"
def test_transaction_id_is_echoed_but_not_sent_to_llm(...): ...
def test_null_issuer_is_no_rule_and_makes_no_llm_call(...):          # Review Focus 3
    assert (body["status"], body["reason"]) == ("no_source", "no_rule") and fake.calls == 0
def test_rate_date_before_every_table_is_no_version_in_force(...): ...   # Review Focus 1
def test_undated_section_adds_warning(...): ...
def test_422_for_three_letter_country_and_scheme_fee_layer(...): ...
def test_503_when_database_is_down(...):                             # Review Focus 5
    assert status_code == 503      # connect raises psycopg.OperationalError
def test_503_when_llm_unavailable(...): assert status_code == 503      # client raises LLMUnavailable
def test_healthz_checks_database(...): ...                           # 200 ok; 503 when connect fails
```

- [ ] **Step 2: Run `uv run pytest tests/test_pipeline.py tests/test_api.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `models.py` additions, `pipeline.py`, `api.py`.** Per-request connection from `connect()`, closed after the request; `OperationalError` and `LLMUnavailable` map to 503 with `{"detail": "..."}`.
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Smoke run:** with the migrated index and a real `ANTHROPIC_API_KEY` and `LLM_MODEL` set, start `uv run python api.py`, `curl -s -X POST localhost:8000/v1/interchange/sources` with a Finland Visa consumer-credit example, and print the response. If no key is available in the environment, run the same request with a stub client through `TestClient` against the real index and say that the live LLM call was not exercised.
- [ ] **Step 6: Commit** `feat: serve interchange source lookup over HTTP`.

---

### Task 8: Wayback history capture

**Files:**
- Modify: `crawl.py`
- Create: `tests/test_crawl_history.py`

**Interfaces:**
- Produces:
  - `Fetcher.snapshots(self, url: str, since: str) -> list[str]` (Wayback CDX query with `from=<since as YYYYMMDD>`, `filter=statuscode:200`, `collapse=digest`, `fl=timestamp`; timestamps oldest first)
  - `Fetcher.get_snapshot(self, url: str, timestamp: str) -> Fetched`
  - `crawl_history(corpus: Corpus, sources: list[Source], fetcher: Fetcher, since: str, now: str) -> list[SourceReport]`: for every distinct HTTP(S) URL in `corpus.records` belonging to a listed source (any `via`; skips `inbox:` and manual sources), fetches each snapshot version and stores it with `via="wayback"` and the snapshot timestamp, reusing the stored record's `link_text` and `discovered_from`. An existing `(source_id, url, sha256)` record is left completely untouched (its `via`, `fetched_url` and `wayback_snapshot` do not change). A `FetchError` is reported through `SourceReport.fail`.
  - CLI: `uv run python crawl.py --history --since 2025-01-01 [--only ID ...]`

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport` swapped into `fetcher.client` (robots.txt answers 404; PDFs generated with PyMuPDF in the test):

```python
def test_snapshots_query_uses_digest_collapse_and_since():
    assert params == {"url": URL, "fl": "timestamp", "filter": "statuscode:200", "collapse": "digest", "from": "20250101"}
def test_history_stores_each_distinct_version_once():
    assert new_records_after_first_run == 2 and new_records_after_second_run == 0
def test_history_leaves_existing_record_untouched():
    assert (rec["via"], rec["wayback_snapshot"]) == ("live", None)    # older snapshot has identical bytes
def test_history_reports_not_archived_without_raising():
    assert report.failures[0]["status"] == "not_archived"
```

- [ ] **Step 2: Run `uv run pytest tests/test_crawl_history.py -v`** — expect FAIL.
- [ ] **Step 3: Implement** the three functions and the CLI flag; honour the existing spacing and robots rules (Wayback requests are spaced at twice the normal delay).
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Run the real capture** in the background with `timeout: 0`: `uv run python crawl.py --history --since 2025-01-01`. When it ends, run `uv run python rag.py build` and print the manifest record count, the count of records per `source_id`, and `corpus/runs/<latest>.json` failures by status.
- [ ] **Step 6: Commit** `feat: capture dated Wayback versions of interchange tables`. The new `corpus/` files are left for the user to commit; list their size.

---

### Task 9: Coverage matrix and gap list

**Files:**
- Create: `coverage.py`, `tests/test_coverage.py`, `docs/manual-downloads.md`
- Modify: `sources/seeds.yaml` (only for proven gaps)

**Interfaces:**
- Consumes: `routing.classify`, `routing.plan_searches`, `routing.load_rules`, `search.Filters`
- Produces (`coverage.py`):
  - `covered(con, filters: Filters, on: date) -> bool` (some non-confidential chunk matching `filters` has validity <= `on`: its `valid_from`, else its document's `snapshot_at`)
  - `CoverageRow(scheme: str, geography_class: str, merchant_country: str, months: dict[str, str])`; cell values `ok`, `GAP`, `GAP (rule)`, `no_public_source`
  - `coverage_matrix(con, rules: Rules, months: list[str]) -> list[CoverageRow]`: rows for each scheme and each class that applies to a merchant country (`domestic` always, `intra_eea` and `inbound_inter_regional` for EEA merchants, `uk_eea` for GB and EEA merchants, each with a representative issuer country); merchant countries are the EEA, GB, CH, US plus every other country with at least one interchange document; a class with no plan is `GAP (rule)`; a merchant country with no interchange document at all is `no_public_source`
  - CLI `uv run python coverage.py [--from 2025-01] [--to 2026-12] [--csv PATH]`

- [ ] **Step 1: Write the failing tests** (seeded `pg`):

```python
def test_covered_uses_table_date_then_snapshot(pg): ...
def test_matrix_marks_gap_before_first_table_date(pg):
    assert row.months["2025-01"] == "GAP" and row.months["2026-12"] == "ok"
def test_matrix_marks_class_without_plan_as_rule_gap(pg): ...
def test_matrix_marks_country_without_documents_no_public_source(pg): ...
```

- [ ] **Step 2: Run `uv run pytest tests/test_coverage.py -v`** — expect FAIL.
- [ ] **Step 3: Implement `coverage.py`.**
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Run the matrix on the real index** and save `docs/coverage.csv`. For every `GAP` row of a Visa or Mastercard interchange document: look for a public URL (web search for the scheme's page); if one exists, add a seed to `sources/seeds.yaml` with the existing field conventions, then `uv run python crawl.py --only <id>`, `crawl.py --history --since 2025-01-01 --only <id>`, `rag.py build` and rerun the matrix. For gaps no public URL closes, add a row to `docs/manual-downloads.md` (what the file is, exact URL if known, the `corpus/inbox/<source id>/` target). `GAP (rule)` rows are listed in the document under their own heading.
- [ ] **Step 6: Commit** `feat: add interchange coverage matrix and manual download list`.

---

### Task 10: End-to-end evaluation and README

**Files:**
- Modify: `adapters.py` (`load_adyen`), `eval.py` (`report` subcommand), `README.md`, `tests/test_adapters.py`, `tests/test_eval.py`
- Create: `tests/fixtures/adyen_sample.csv` (5 synthetic rows with the real header)

**Interfaces:**
- Consumes: `pipeline.sources_for`, `coverage.covered`, `adapters.LabeledTransaction`
- Produces:
  - `adapters.load_adyen(path: Path, merchant_country: str, limit: int | None = None) -> tuple[list[LabeledTransaction], dict[str, int]]`: `Global Card Brand` visa/mc to scheme (other brands skipped); `Issuer Country`; `Booking Date` to `rate_date`; amount from `Gross Debit (GC)` or `Gross Credit (GC)`; `Gross Currency`; `Payment Method Variant` to `product_label`, funding from the substrings `credit`, `debit`, `prepaid`, segment `commercial` when it contains `corporate`/`commercial`/`business`; `charged_rate_pct = Interchange (NC) / amount * 100`, rows skipped when `Gross Currency != Net Currency`. The second return value counts skipped rows by reason.
  - `eval.Report` and `eval.run_report(labeled, con, embedder, client: LLMClient | None) -> Report`; CLI `uv run python eval.py report --ggh <csv> | --adyen <csv> --merchant-country FI [--judge] [--limit N]`. Per (scheme, geography class): total rows, `no_source` counts by reason, retrieval hits (charged rate found in any candidate chunk text after routing and date selection), judged hits (rate found in a section's `quoted_rows`, only with `--judge`), and the same counts restricted to covered rows.

- [ ] **Step 1: Write the failing tests:**

```python
def test_load_adyen_skips_other_brands_and_currency_mismatch():
    txns, skipped = load_adyen(FIXTURE, "FI")
    assert skipped == {"brand": 1, "currency_mismatch": 1} and len(txns) == 3
def test_load_adyen_computes_charged_rate():   # Interchange 0.6000 on 300.00 -> 0.2
    assert txns[0].charged_rate_pct == pytest.approx(0.2)
def test_report_counts_hits_and_reasons(pg, fake_embedder): ...      # seeded DB, 3 labeled rows: 1 hit, 1 no_rule, 1 no_version_in_force
def test_report_restricts_to_covered_rows(pg, fake_embedder): ...
```

- [ ] **Step 2: Run `uv run pytest tests/test_adapters.py tests/test_eval.py -v`** — expect FAIL.
- [ ] **Step 3: Implement** `load_adyen`, `run_report` and the CLI.
- [ ] **Step 4: Run the tests** — expect PASS.
- [ ] **Step 5: Run the reports on the real data:** GGH without `--judge`, then with `--judge` if `ANTHROPIC_API_KEY` and `LLM_MODEL` are set; Adyen with `--adyen ~/cost-audit/data/ay_with_card_details_clean.csv --merchant-country FI --limit 2000`. Save the printed tables to `eval/report-2026-12-01.md`.
- [ ] **Step 6: Update `README.md`:** replace the Index and search section and the Layout entries for `index/rag.db` with the Postgres setup (`docker compose up -d db`, `rag.py build`, `rag.py search`), the API (`uv run python api.py`, request and response example from the spec), environment variables, the coverage command, history capture, and a link to `docs/manual-downloads.md`. Remove every statement that says the index is SQLite.
- [ ] **Step 7: Final check:** `uv run ruff check . && uv run pytest -q`; expect no ruff findings and all tests passing.
- [ ] **Step 8: Commit** `docs: document the API, Postgres index and evaluation`.
