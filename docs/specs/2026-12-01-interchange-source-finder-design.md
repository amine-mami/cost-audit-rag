# Interchange source finder: design

Date: 2026-12-01. Repo: `cost-audit-rag`. Status: awaiting approval.

## 1. Intent

The airline payment cost audit (sibling repo `~/cost-audit`, PRD in `docs/`) must tell, per card transaction, whether the interchange charged is right or an overcharge. An analyst does that by computing the intended interchange from the scheme's published rate and comparing it with the amount charged.

This project's job is the first half: given one transaction, return the section of the right public document, in force on the transaction date, where its interchange rate is defined, with a citation the analyst can open and check. The analyst computes the intended fee from that section. The system does not compute fees.

Why this shape: a wrong section that looks plausible costs the analyst a wrong dispute. "No source found" is a good answer; a confident wrong citation is the failure.

## 2. Goals, non-goals, anti-goals

Goals
- Transaction in (JSON over HTTP), cited interchange section(s) out, or an explicit `no_source` with a reason code.
- The section returned is the one in force on the transaction's `rate_date`.
- Postgres with pgvector replaces the SQLite index as the store (user's decision).
- A coverage report that says, per scheme, geography class and month of 2026, whether a source exists. Missing sources get fetched; those that cannot be fetched go on a manual download list.
- An evaluation that compares retrieval against the interchange actually charged in real transaction extracts.

Non-goals (v1)
- Scheme fees and acquirer markup (no public formula; the user holds no files for them yet). The API has no fee-layer field: it only ever answers for interchange.
- Computing fees, rates or variances.
- Amex, Diners, and other closed-loop networks (their "interchange" is a contractual discount rate). Discover and UnionPay only where a published table exists in the corpus.
- Authentication, multi-user, deployment beyond a local Docker service.

Anti-goals (a technically working build that still fails)
- Citing the latest table for a transaction that predates it, without saying so.
- Returning a quoted rate that is not verbatim in the cited chunk.
- Sending confidential material (acquirer fee schedules saved under `corpus/inbox/`, doc_type `acquirer_fee`, documents marked confidential, card numbers, merchant IDs) to the LLM provider. Public scheme tables saved by hand in the inbox are not confidential.

## 3. Starting point (verified on 2026-12-01)

- `rag.py` already indexes 115 documents into 4,541 chunks in SQLite (`index/rag.db`): context line + Markdown-aware chunks, BM25 (FTS5), `intfloat/multilingual-e5-base` vectors (768-dim, fastembed ONNX, `passage:`/`query:` prefixes), reciprocal rank fusion, filters by scheme, country, doc type, source, `current`. `INDEX_VERSION = "4"`.
- `crawl.py` + `sources/seeds.yaml` collect the corpus. A record is `(source_id, url, sha256)`; changed content becomes a new record. Wayback fetching takes only the latest snapshot. Everything in the corpus was fetched on 2026-11-22, so there is exactly one version per URL.
- 43 of 115 documents have no `effective_date_hint`; the hint is the latest "effective / valid from" date in the first pages, so it can be a future date.
- **Validity belongs to the table, not the document.** One PDF can carry several tables: the Mastercard Belgium PDF holds a table "Valid From: 01-Apr-24" and one "Valid From: 01-Nov-26". The Mastercard UK PDF is named `..._01_08_26_bis.pdf` but its table says "Valid from: 23-Apr-22".
- Docs for Europe are per-country domestic tables for each scheme (Visa: "Interchange fees by country: X"; Mastercard: "X intra-location POS interchange fees"), plus Intra-EEA, Inter-EEA / EEA inbound interregional, the Mastercard Undertaking to the European Commission, EU IFR (caps), UK PSR cross-border review (UK-EEA CNP caps).
- Test data in this repo: `data/ggh_output/Cost Modelling Data Extract - GGH Data Solutions - 2026-01-08 to 2026-01-26.csv`. 269 UK-merchant (GBR), GBP, MCC 3022, e-commerce transactions, all with `Effective Date` in March 2025. Per row it holds merchant and cardholder country, card brand, card type, payment product, consumer/commercial type, funding source, `ICF MCM Rate Pct` (the modelled interchange rate) and `ICF Comparator Rate Pct`. Parsing quirks: cp1252 encoding; every line is wrapped in one outer pair of quotes with doubled inner quotes.
- Real 2026 data lives outside the repo in `~/cost-audit/data/` (Adyen: `ay_with_card_details_clean.csv` with `Interchange (NC)`, `Gross Debit/Credit (GC)`, `Issuer Country`, `Shopper Country`, `Global Card Brand`, `Payment Method Variant`; no merchant country; also Bambora, Elavon EU, Amex, Diners files). It is not copied into this repo.
- Tooling: `uv`, Python >= 3.12, `ruff`, no test framework yet. Docker (Rancher) works; no pgvector image is present locally. Existing Postgres containers belong to other projects and must not be reused.

## 4. Approaches considered

A. Code-first, LLM as judge (chosen). Code maps transaction fields to retrieval filters (scheme, document families, countries, version in force) and a query; hybrid retrieval returns about 10 candidate sections; the LLM picks the section(s), quotes the row, or abstains. Repeatable and testable; the LLM cannot cite outside the candidates. Cost: geography routing rules that must be maintained.

B. LLM-driven search with a search tool. Little routing code, but two similar transactions can reach different documents, and a dropped date filter would cite the wrong version silently. Rejected.

C. Similarity over the transaction rendered as text. Ranks by wording, not by which table applies. Rejected.

## 5. Design

### 5.1 Contract

`POST /v1/interchange/sources` takes one transaction:

| field | type | note |
|---|---|---|
| `transaction_id` | string, optional | echoed back; never sent to the LLM |
| `rate_date` | date | the date whose rates apply; the caller decides which date that is. Adapters send the settlement/clearing-style date of the dataset: GGH `Effective Date`, Adyen `Booking Date`. It only matters near a rate change date |
| `amount`, `currency` | decimal, ISO 4217 | sent to the LLM |
| `scheme` | `visa` \| `mastercard` | |
| `segment` | `consumer` \| `commercial` \| `unknown` | |
| `funding` | `credit` \| `debit` \| `prepaid` \| `unknown` | |
| `product_label` | string, optional | raw scheme product text, e.g. `Mastercard Corporate`; the LLM matches it to table rows |
| `merchant_country`, `issuer_country` | ISO 3166-1 alpha-2 | `merchant_country` required. `issuer_country` may be null (some settlement files lack it); null yields `no_rule` with a warning |
| `channel` | `card_present` \| `card_not_present` \| `unknown` | |
| `mcc` | 4 digits, optional | |
| `transaction_type` | `sale` \| `refund` | default `sale` |

Response, always HTTP 200 for a well-formed request:

- `status`: `found` or `no_source`.
- `reason` when `no_source`, one of `no_rule` (geography class has no routing rule), `no_candidates`, `no_version_in_force` (every candidate table is valid only after `rate_date`), `not_in_candidates` (the judge found no row for this product), `judge_failed` (output failed verification twice).
- `geography_class` (see 5.2) and the filters used.
- `sections`: 1 to 3 items, each `{role: rate_table | regulatory_cap, source_id, title, publisher, scheme, citation_url (with #page=N for PDFs), page_start, page_end, heading, valid_from, version_basis, quoted_rows[], rationale}`. `version_basis` is `override` (from `version_overrides.yaml`), `table_valid_from` (date read from the table), `document_snapshot` (date from the Wayback snapshot), or `undated`. Sections with `undated` carry a warning.
- `warnings[]`, `candidates_considered`.

A malformed request returns 422. LLM or database unavailable returns 503.

### 5.2 Geography routing (code, data-driven)

`classify(merchant_country, issuer_country) -> GeographyClass` with membership sets in a data file (EEA, UK, CH). Classes and the document families they allow:

| class | rule | Visa | Mastercard | also |
|---|---|---|---|---|
| `domestic` | same country | visa-europe "Interchange fees by country: X" (or the country's own source: visa-us, visa-canada, visa-colombia, ...) | mastercard-europe "X intra-location" (mastercard-us, ...) | cap regulation of that country (US: fed-regulation-ii) |
| `intra_eea` | both EEA, different | visa-europe Intra EEA | mastercard-europe Intra-EEA | eu-ifr |
| `inbound_inter_regional` | merchant EEA, issuer outside EEA (UK counts as outside) | visa-europe Inter EEA | mastercard-europe EEA inbound interregional, Undertaking to the European Commission | none: the PSR's UK-EEA cap concerns payments to UK merchants with EEA cards |
| `uk_eea` | one side UK, the other EEA | to be established from the corpus | to be established from the corpus | uk-psr-cross-border-review, uk-psr-cross-border-cap-consultation |
| other | | no rule: `no_rule`, unless the generic domestic rule applies (a source whose `country_hint` contains the merchant country and issuer country equals merchant country) | | |

Rules are data (a YAML file mapping class and scheme to `source_ids`, title patterns, `doc_types`), loaded by one function that returns a retrieval filter. The `uk_eea` row and any other "to be established" cell are filled by reading the corpus during the build and recorded in the file; a missing source goes on the gap list (5.6), not guessed. GGH's own `Sub Region Relationship` column is a cross-check, not ground truth; its exact meaning must be verified before use.

Router scope in v1: the Europe classes above, US domestic, and the generic domestic rule for any country that has a domestic source. Sources whose `scheme` is `multi` (for example Fiserv Canada) count for either scheme in the generic rule. Inbound inter-regional logic outside the EEA (Australia, Canada, Colombia, Brazil, Philippines) is not routed in v1: those transactions return `no_rule` and the coverage matrix lists them as `GAP (rule)`. The Mastercard Canada, Australia and Colombia files are still fetched or put on the manual list (5.6), so a later rule has sources to point at.

### 5.3 Version in force

- Each chunk gets `valid_from`: the last "Valid from" date found in the chunk text above its first table's body (the table's header rows count: Mastercard PDFs put the label in the first row) (a "supersedes", footer or page-header date does not count), else inherited from the previous chunk of the same document version until a new one appears, else null. Precedence for a section's validity: `corpus/version_overrides.yaml` entry, then the table's own "Valid from" date, then `snapshot_at`. `effective_date_hint` from the manifest stays in the context line but is never used to select a version.
- Each document version gets `snapshot_at`: the first Wayback capture of its exact bytes (`archived_since` in the manifest, matched by the archive's SHA-1 digest), else the capture it was fetched from. It dates versions that carry no "Valid from" and must never be the latest capture or the crawl date, or an old release that stayed online would look newer than its successor.
- `family_key` identifies a document across versions and renamed files: (scheme, geography family, country), derived from `source_id`, `country_hint` and the title pattern.
- Selection before the LLM: among candidate sections, group by (`family_key`, heading path); in a group the document version holding the greatest `valid_from` <= `rate_date` wins and keeps all its chunks valid on that date (one version can hold a consumer table valid since 2022 and a commercial one valid since 2026 under one heading); copies of the same table in other versions collapse. An undated section is dropped when every dated section of its family comes after `rate_date`. Sections with null `valid_from` are kept after dated ones and marked `undated`. A section with an empty heading is not grouped: only the `valid_from` <= `rate_date` test applies to it, and it is sent to the judge with its `valid_from`, newest first. If a group has only sections valid after `rate_date`, it yields no candidate. The reason is derived from the rate-table search (the regulatory-cap search only when the class has no rate table): nothing found is `no_candidates`, found but none in force is `no_version_in_force`, and the judge is not called; a regulation in force never stands in for a missing table.
- Fixtures that must pass: the Mastercard Belgium document with `rate_date` 2026-05-01 picks the table valid 2024-04-01; with 2026-11-02 it picks the table valid 2026-11-01.
- The old `current` flag and its "superseded excluded" behaviour go away; version selection is by date.

### 5.4 Store and retrieval (Postgres + pgvector)

- Docker Compose service `pgvector/pgvector:pg16` in this repo; named volume; host port bound to 127.0.0.1 on a port other than 5432.
- Tables `documents` (existing columns plus `family_key`, `snapshot_at`, `confidential` boolean) and `chunks` (existing columns plus `valid_from date`, `embedding vector(768)`, `fts tsvector` generated from context (weight A) and text (weight B), `unaccent` + `simple` configuration for English, Spanish and Portuguese). GIN index on `fts`; B-tree indexes on the filter columns. No vector index in v1: with a few thousand rows an exact scan after filtering is exact and fast, and it avoids losing recall under selective filters. Add HNSW only if measured latency requires it.
- Hybrid search = Postgres full-text rank (OR of query terms, `ts_rank_cd`) fused with cosine distance by reciprocal rank fusion (k = 60, 50 candidates each), exactly as the SQLite version does. Full-text rank in Postgres is not BM25; the evaluation in 5.7 decides whether that matters.
- Embeddings and chunking are unchanged: same model, same `embedding_text`, same chunker. `rag.py build` writes to Postgres. A one-time `migrate-sqlite` command copies chunks and vectors from `index/rag.db` when its model and `INDEX_VERSION` match, so the 25 to 45 minute CPU embedding is not repeated. Documents whose context line changes (new dates, family keys) are re-embedded by the existing `context_sig` mechanism.
- `corpus/` (manifest and Markdown text) stays the system of record; Postgres is derived from it. `rag.py build` reads the manifest and the text files and never regenerates them; only `crawl.py` writes the corpus.
- After cutover the SQLite code in `rag.py` is deleted. The file `index/rag.db` is left in place (git-ignored); deleting it is the user's call.

### 5.5 LLM judge

- Anthropic API, called through one function `judge(transaction, candidates) -> JudgeResult`, so another provider is a small change. Model name and key from environment (`LLM_MODEL`, `ANTHROPIC_API_KEY`); no default key.
- Forced tool call with one JSON schema: `{status: found | no_source, sections: [up to 3 × {chunk_id, quoted_rows[], rationale}], reason}`. The role of a section (`rate_table` or `regulatory_cap`) is not chosen by the judge: it is the role of the routing search that produced the candidate.
- Prompt carries: the allowlisted transaction fields (5.1 minus `transaction_id`), the geography class, and up to 10 candidates (`chunk_id`, title, publisher, document type, `valid_from`, page, heading, text). No other data.
- Verification in code, after the call: every `chunk_id` is among the candidates; every `quoted_rows` entry is a substring of that chunk's text after whitespace normalisation. On failure, one retry with the error; on a second failure the answer is `no_source` / `judge_failed`.
- Candidates with `doc_type` `acquirer_fee` or `confidential` documents are never sent.
- The prompt tells the judge not to compute a fee and to abstain when no candidate has a row for the product, funding, segment and channel.

### 5.6 Corpus completion

- Coverage matrix command: rows are (scheme, geography class, merchant country) for the v1 scope below, columns are months from 2025-01 to 2026-12; each cell says which document version and which table covers it, or `GAP`. Scope for v1: merchant countries in Europe (EEA, UK, CH) and the US with full class coverage; every other country that has at least a domestic source via the generic rule; countries with no public source (e.g. Philippines) listed as `no_public_source`.
- History capture: a `crawl.py` mode that, for every stored document URL and for every earlier capture of a source's listing page (older files are found through old listings), lists the Wayback captures with digest collapsing (the run in force on 2025-01-01 and every later one), fetches each version it does not already hold, and stores it as a normal manifest record. Every version, stored or new, is dated by the first capture of its exact bytes (`archived_since`); a version already stored is matched by digest, only dated, and otherwise left untouched. Rulebooks and surveys are skipped. Politeness rules stay as they are (spacing, robots, honest user agent). The window starts 2025-01-01 so the March 2025 GGH sample can be evaluated against the tables in force then.
- A reviewed `corpus/version_overrides.yaml` (committed) lets a human set `family_key`, `valid_from` and `confidential` per document when extraction is wrong or absent.
- Gaps the crawler cannot close (Mastercard Canada, Australia, Colombia PDFs blocked to automated clients, any class with no archived copy) are written to `docs/manual-downloads.md` with the exact URL and the `corpus/inbox/<source>/` target, extending the README table. The user saves those files.
- New seeds are added only for Visa and Mastercard interchange documents the matrix proves missing and that a public URL provides.

### 5.7 Evaluation and cutover gate

- Adapter `ggh_row_to_transaction` maps a GGH row to the request schema: `Card Brand` to scheme; `Merchant Country` and `Cardholder Country` (three-letter prefix, `pycountry`) to ISO alpha-2; `Consumer Type` to segment; `Funding Source` to funding; `Payment Product` to `product_label`; `POS Entry Type` `ECommerce` to `card_not_present`; `Trx Type` to `transaction_type`; `Effective Date` to `rate_date`.
- `eval.py` runs the 269 rows through retrieval (judge optional) and reports, per geography class and scheme: share of rows whose chosen section contains a table cell equal to `ICF MCM Rate Pct` (2 decimals, tolerating `,` as decimal separator), share `no_source` by reason, and the routing's class distribution.
- An Adyen adapter reads `~/cost-audit/data/ay_with_card_details_clean.csv` (path argument, never copied into the repo). The file has no merchant country, so the merchant country is one constant per run, given as a flag. The adapter sends `Booking Date` as `rate_date`. It reports the same hit rate using `Interchange (NC) / gross amount` as the charged rate, within 0.005 percentage points. This is an indicator, not precision: overcharged transactions legitimately miss.
- Cutover gate: this isolates the store swap from the version feature. Run the retrieval layer alone (same scheme, country and doc type filters, no `rate_date` selection, all versions included, top 10) on the GGH rows against the SQLite index and against Postgres. Postgres must hit at least as many rows as SQLite; the numbers go in the commit message. The SQLite baseline is measured before its code is deleted.
- End-to-end hit rate (routing, version selection, judge) is reported on all rows and on "covered rows", the rows for which the coverage matrix shows a table for their scheme, class and `rate_date`. There is no pass bar in v1: the first report sets the baseline the user reviews.

### 5.8 Operations

Environment: `DATABASE_URL`, `ANTHROPIC_API_KEY`, `LLM_MODEL`. The API (FastAPI, uvicorn) binds to 127.0.0.1 and loads the embedding model at startup. `GET /healthz` checks database connectivity. README gets new Index/Search/API sections; the old SQLite sections are replaced, not appended.

## 6. Decisions

Made by the user: pgvector as store; interchange only for v1; LLM through an API; the transaction carries amount and geography; missing fee files are to be added; approach A.

My calls (change any of them):
- Closed-loop networks (Amex, Diners) out of v1.
- No vector index; exact scan after filtering.
- Full-text rank instead of BM25, judged by the 5.7 gate.
- History window starts 2025-01-01.
- Validity tracked per table (`valid_from` on chunks), not per document.
- Response carries up to 3 sections with roles `rate_table` and `regulatory_cap`, because the UK-EEA rate lives in a regulator document.
- Anthropic API behind one function; model from env.
- API unauthenticated, localhost only.
- `index/rag.db` left on disk after cutover.
- Router scope in v1: Europe classes, US domestic, generic domestic rule. Inbound inter-regional outside the EEA returns `no_rule`.
- `rate_date` is the settlement/clearing-style date of each dataset (GGH `Effective Date`, Adyen `Booking Date`).
- Cutover gate compares the retrieval layer alone, without version selection; end-to-end hit rate is reported with no pass bar.
- The LLM sees amount, currency, MCC, product label, scheme, segment, funding, channel and both countries; never card numbers, merchant IDs, transaction IDs or anything confidential.
- Adyen evaluation takes one merchant country per run.
- Validity precedence: overrides file, then the table's own "Valid from" date, then snapshot date; the manifest `effective_date_hint` is never used for selection.

## 7. Left to the builder

File and module layout (follow the repo's flat-module style, split `rag.py` where it helps); exact SQL for RRF; the `valid_from` extraction regex; exact family-key derivation; prompt wording; the YAML shape of the routing rules; test data fixtures; whether the Docker host port is 54329 or another; pytest as a dev dependency; `ruff` settings.

## 8. Known risks

- Wayback may lack older versions of some documents; the coverage matrix will show `GAP` and the manual list grows.
- "Valid from" extraction from PDFs that glue words together may fail on some tables; those yield `undated` and a warning, not a guess.
- The UK-EEA cross-border rate may be defined only in regulator documents, not scheme tables; `role: regulatory_cap` carries it.
- Rate tables split mid-table lose merged product cells (README); `quoted_rows` can only quote what the chunk holds, and the analyst must read the cited page.

## 9. Addendum 2026-12-02: MCP server

No LLM key was available, so the judge can be the MCP client (Claude Code on a subscription). `mcp_server.py` is a
stdio MCP server (`mcp` 2.x, `MCPServer`) with two tools: `find_interchange_candidates` (`routing.find_candidates`,
then `judge.sendable`, returning the candidates with their text) and `check_quotes` (`judge.quote_errors` on a public
chunk looked up by id with `search.get_chunk`). The server instructions are `judge.SYSTEM_PROMPT` plus the tool workflow,
so the selection rules have one source. `judge.py` and the HTTP API are unchanged in behavior. Interactive use only:
the batch evaluation keeps using `judge.py` with an API key. Candidate text reaches Anthropic through the user's
session; `search` never returns confidential documents and `judge.is_sendable` is the second guard.
