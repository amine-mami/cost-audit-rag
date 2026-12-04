# cost-audit-rag

A versioned corpus of public card interchange publications (interchange tables,
regulations, rulebooks) for the airline payment cost audit,
and a retrieval (RAG) index over it, in Postgres with pgvector, that cites the source page for "why does
this rate apply?". An HTTP API takes a card transaction and returns the interchange table section in force
on its date, so the audit can compute the intended fee from it. Exact fee math comes from the cited section,
not from retrieved text.

## Requirements

- Python 3.12 or newer, managed with [`uv`](https://docs.astral.sh/uv/).
- Docker with Compose (Postgres + pgvector runs in a container).
- Internet access to the publishers' sites, the Internet Archive and Hugging Face (the embedding model is
  downloaded on first use).
- About 1 GB of disk for the embedding model and about 40 MB for the corpus.
- 25 to 45 minutes for the first index build on CPU.

## Quick start

From the repository root:

1. `uv sync`
2. `docker compose up -d --wait db`
3. `uv run pytest -q`. On a fresh clone one test is skipped (`no corpus manifest`) until the crawl in step 4 has
   written `corpus/manifest.jsonl`.
4. `uv run python -m cost_audit.ingest.crawl` takes about 20 minutes. Exit code 1 means a source failed or was
   partial: see `corpus/runs/<timestamp>.json`.
5. Save the hand-saved files listed in "Filling gaps by hand" into `corpus/inbox/<source id>/`, then run
   `uv run python -m cost_audit.ingest.crawl --only mastercard-canada mastercard-australia visa-australia mastercard-colombia`
6. `uv run python -m cost_audit.index.rag build`
7. `uv run python -m cost_audit.index.rag search "Visa consumer credit card not present interchange" --country FI`
8. Use it: "Source finder API" below starts the HTTP API (`uv run python -m cost_audit.interfaces.api`, needs an LLM
   key), and "Use it from Claude Code (MCP, no LLM key)" registers the retrieval server
   (`claude mcp add --transport stdio interchange -- uv run --directory "$PWD" python -m cost_audit.interfaces.mcp_server`).

The corpus (`corpus/raw`, `corpus/text`, `corpus/manifest.jsonl`) and the index are generated on your machine;
they are not in the repository.

## Configuration

| Variable | Default | Needed by |
|---|---|---|
| `DATABASE_URL` | `postgresql://cost_audit:cost_audit@127.0.0.1:54329/cost_audit` | everything that touches the index: `rag build`, `rag search`, the API, the MCP server, the tests |
| `ANTHROPIC_API_KEY` | none | the HTTP API (it calls an LLM as judge) and `eval report --judge`; the MCP route needs none |
| `LLM_MODEL` | none | the HTTP API, `eval report --judge` |
| `LLM_MAX_TOKENS` | 1500 | the HTTP API (a reasoning model needs several thousand) |
| `ANTHROPIC_BASE_URL` | Anthropic's API | the HTTP API, to use an Anthropic-compatible endpoint (OpenRouter: `https://openrouter.ai/api`) |
| `PORT` | 8000 | the HTTP API |

Crawling, building, searching and the MCP server need none of the LLM variables.

## Troubleshooting

- **Port 54329 is already in use**: another Postgres or a stale container holds it. Stop that one, or change the
  host port in `docker-compose.yml` and set `DATABASE_URL` to match.
- **`docker compose` cannot connect to the Docker daemon**: start Docker, then `docker compose up -d --wait db`.
- **A source is reported `blocked` or `not_archived`**: the publisher refuses automated clients, or the Internet
  Archive never captured the file. Save the document by hand (see "Filling gaps by hand") and re-run the crawl
  for that source.
- **`rag build` or `rag search` on an empty corpus or index**: neither prints a friendly message; both stop with
  a Python traceback. `rag build` on a corpus directory with no `manifest.jsonl` ends with
  `FileNotFoundError: [Errno 2] No such file or directory: '<corpus>/manifest.jsonl'`; run the crawl first.
  `rag search` against a database that has never been built ends with
  `psycopg.errors.UndefinedTable: relation "meta" does not exist`; run `rag build` first.
- **`eval report` has nothing to read**: it needs a private Adyen transaction extract (`--adyen <csv>`) that is
  not in this repository.

## What the corpus contains

Interchange only: scheme sites, regulators and acquirer-published copies of the interchange tables, plus the
regulations, rulebooks and surveys around them. Scheme fees and acquirer markup are out of scope.

## Collect

```sh
uv run python -m cost_audit.ingest.crawl                            # every source in sources/seeds.yaml
uv run python -m cost_audit.ingest.crawl --only visa-europe eu-ifr  # selected sources
```

A full run takes about 20 minutes, mostly spent waiting between Wayback
requests. Re-run when schemes publish (usually April and October). Unchanged
documents are only re-stamped; a changed document gets a new record, so older
rate tables stay available for pricing older transactions. Metadata derived
from seeds and link labels is refreshed on every run. The exit code is 1 when
any source failed or was partial; `corpus/runs/<timestamp>.json` lists every
failure with its reason.

A crawl, and a `--history` run (below), print a timestamped line for every step and a summary at the end. On a terminal
they also draw progress bars (the sources, and the documents of the current source); piped or redirected output gets only the lines.

## Index and search

```sh
docker compose up -d db                           # Postgres + pgvector on 127.0.0.1:54329
uv run python -m cost_audit.index.rag build
uv run python -m cost_audit.index.rag search "Visa consumer credit card not present interchange" --country FI
uv run python -m cost_audit.index.rag search "tasas de intercambio aerolíneas" --country CO -k 5 --json
```

The index lives in Postgres (`documents`, `chunks`; schema in `store.py`). `DATABASE_URL` overrides the default
`postgresql://cost_audit:cost_audit@127.0.0.1:54329/cost_audit`.

- `build` indexes manifest records not indexed yet, re-indexes records whose title,
  country or date hint changed, and drops records gone from the manifest. Run it after
  every crawl. The first build embeds about 4,500 chunks in 25 to 45 minutes on CPU
  (12 cores); later builds only embed new or re-indexed documents, and always refresh each
  chunk's validity date without re-embedding. Changing the model or `INDEX_VERSION` in
  `builder.py` rebuilds from scratch.
- Chunks follow the Markdown structure: headings (PDF titles wrapped over several lines
  are rejoined) give each chunk its section path, tables split by rows and repeat their
  header, and a context line (title, publisher, scheme, document type, countries,
  effective date hint, page, section) is prepended so a bare table row stays findable.
- Full-text search indexes the full chunk text. The vector model sees the context line plus the
  chunk with numeric table cells dropped: a grid of percentages otherwise drowns the row
  and column labels ("Card Not Present", "Infinite") and rate tables become unreachable
  by vector search.
- Search runs Postgres full-text ranking (`simple` + `unaccent`, so English, Spanish and Portuguese
  terms match) and vector search (`intfloat/multilingual-e5-base`, local ONNX) and merges them with
  reciprocal rank fusion (`search.py`). A query takes about 0.1 s after a 2 to 5 s model load.
- Filters: `--scheme`, `--country` (keeps documents tagged with that country plus
  multi-country ones such as intra-EEA tables, regulations and rulebooks), `--doc-type`, `--source`.
- Each hit carries a citation URL (`#page=N` for PDFs), the section path and the chunk
  text. From Python: `search.search(con, query, embedder.query(query), search.Filters(country="FI"), 10)`.

Retrieval limits: the index finds the right table and page, but table chunks split
mid-table lose merged product cells (a continuation row may show only its fee tier),
some PDFs glue words together ("MastercardConsumerCreditTier", weakening keyword search on them),
and the Kansas City Fed country charts have no extractable values. Read the cited
page before quoting a rate.

## Which table was in force

Interchange tables change in April and October, so the answer depends on the transaction date.
Validity belongs to a table, not a document: one PDF can hold a table "Valid From: 01-Apr-24" and
another "Valid From: 01-Nov-26".

- Every chunk gets `valid_from` from the "Valid from" line before its table (`versions.py`).
  The label can sit above a table or inside its header row. Where a table has none, the document's
  `archived_since` date (first archive capture of those exact bytes) is used; otherwise the section is `undated`
  and the API says so in `warnings`.
- `family_key` ties a table to its earlier versions even when the publisher renames the file.
- `corpus/version_overrides.yaml` corrects a document by hand (`source_id`, `url`, optionally `sha256` to target one
  version, then `valid_from`, `family_key` or `confidential`); it applies on the next `python -m cost_audit.index.rag build`.
- The manifest's `effective_date_hint` is a guess for reviewers and is never used to pick a version.

## Source finder API

Given one transaction, the API returns the interchange table section in force on its date (and the
regulation that caps it, when there is one), with a page citation; or `no_source` with a reason. It never
computes a fee: the reader computes the intended fee from the cited section.

```sh
export ANTHROPIC_API_KEY=...  LLM_MODEL=<model id>
# optional: LLM_MAX_TOKENS (default 1500; a reasoning model needs several thousand)
# optional: ANTHROPIC_BASE_URL for an Anthropic-compatible endpoint (OpenRouter: https://openrouter.ai/api)
uv run python -m cost_audit.interfaces.api                               # 127.0.0.1:8000, $PORT overrides
curl -s localhost:8000/v1/interchange/sources -H 'content-type: application/json' -d '{
  "transaction_id": "T1", "rate_date": "2026-05-01", "amount": "100.00", "currency": "EUR",
  "scheme": "visa", "segment": "consumer", "funding": "credit", "merchant_country": "FI",
  "issuer_country": "FI", "channel": "card_not_present"}'
```

Request fields: `rate_date` (the date whose rates apply; the caller decides which), `amount`, `currency`,
`scheme` (`visa`|`mastercard`), `segment`, `funding`, `product_label` (the scheme's product text),
`merchant_country`, `issuer_country` (null allowed: answered `no_rule`), `channel`, `mcc`,
`transaction_type`. Unknown fields are rejected with 422.

The response has `status` (`found`|`no_source`), `reason`, `geography_class`, `filters`, `sections`
(`role` `rate_table`|`regulatory_cap`, `citation_url`, pages, `heading`, `valid_from`, `version_basis`,
`quoted_rows`, `rationale`), `warnings` and `candidates_considered`. `no_source` reasons: `no_rule`
(the geography class has no source in `routing_rules.yaml`), `no_candidates`, `no_version_in_force` (every
table is valid only after `rate_date`), `not_in_candidates` (no row for this product) and `judge_failed`
(the model's quotes were not verbatim twice). A database or LLM outage answers 503.

How it works: `routing.py` classifies the merchant and issuer countries (domestic, intra-EEA, inbound
inter-regional, UK-EEA) and `routing_rules.yaml` says which documents define each class; the search is limited
to those documents and `versions.select_in_force` keeps the tables valid on `rate_date`; `judge.py` asks the
LLM to pick the sections and quote the rows, and rejects any answer whose quotes are not verbatim in the chunk.
Only the transaction fields listed above and public document text reach the LLM: never the transaction ID,
card numbers, merchant IDs, confidential documents or acquirer fee schedules.

## Use it from Claude Code (MCP, no LLM key)

`mcp_server.py` lets Claude Code be the judge, on your Claude subscription. The server only retrieves; it
needs no API key and computes no fee. It has two tools:

- `find_interchange_candidates(transaction)`: routes the transaction and returns the candidate sections in
  force on `rate_date`, each with `chunk_id`, role, source, page, `valid_from`, `citation_url` and full text,
  plus `geography_class`, `reason` (`no_rule`, `no_candidates`, `no_version_in_force`) and `warnings`.
- `check_quotes(chunk_id, quoted_rows)`: the same verbatim check `judge.py` applies to a model's answer; the
  client must fix its quotes until `ok` is true.

```sh
docker compose up -d db                 # the index must be built: uv run python -m cost_audit.index.rag build
claude mcp add --transport stdio interchange -- uv run --directory "$PWD" python -m cost_audit.interfaces.mcp_server
claude                                   # then: /mcp shows "interchange"; paste a transaction and ask for its source
```

Add `--scope user` to make it available in every project. The server's instructions carry the judge's
rules, so the transaction is all you need to give Claude. It is interactive: the batch evaluation
(`python -m cost_audit.evaluation.eval report --judge`) still needs the HTTP API and an API key. Candidate text goes to Anthropic through
your session; confidential documents and acquirer fee schedules are never returned.

## Coverage, history and evaluation

```sh
uv run python -m cost_audit.ingest.crawl --history --since 2025-01-01     # add the Wayback versions of every stored document
uv run python -m cost_audit.index.rag build
uv run python -m cost_audit.evaluation.coverage --csv docs/coverage.csv   # per scheme, class, merchant country and month
uv run python -m cost_audit.evaluation.eval report --adyen <adyen-extract.csv> --merchant-country FI --limit 2000   # private extract, not in the repo
```

- A full history run takes hours. It prints a timestamped line for every step (listing capture, document,
  version, failure) and saves the manifest after each source, so start with one source and watch it:
  `uv run python -m cost_audit.ingest.crawl --history --since 2025-01-01 --only visa-europe | tee history.log`
  (piped, it prints plain lines; on a terminal it also draws progress bars).
  Rulebooks and surveys are skipped: they hold no rates and are very large.
- History capture reads the Internet Archive's list of captures of each stored document URL, and of each earlier
  capture of a source's listing page (publishers rename a file per release, so the older files are found through the
  old listings). It stores each distinct version it does not already hold, and dates every version, stored or new,
  by the **first** capture of its exact bytes (`archived_since` in the manifest, matched by the archive's SHA-1
  digest), not by the latest capture or by the day you crawled. A file the archive never captured stays undated.
- `coverage.py` marks each month `ok` (a table with a known date on the first day of the month), `undated`,
  `GAP`, `GAP (rule)` (no search for the class in `routing_rules.yaml`) or `no_public_source`.
  `docs/manual-downloads.md` lists the files the crawler cannot fetch.
- `eval.py` compares retrieval with the interchange rate the transaction extract says was charged. A miss is
  not proof of an overcharge: the transaction may be mispriced, or the rate may sit in a chunk the table
  splitting cut away.

## Layout

```
sources/seeds.yaml                      source inventory (edit this to add markets)
cost_audit/ingest/                      collect publications into the corpus
  crawl.py                              collector CLI
  models.py, links.py                   sources and their origins; link discovery and URL names
  report.py, progress.py                per-source outcomes and run report; progress output
  history.py, robots.py                 Wayback history crawl; robots.txt policy
  fetch.py, convert.py, corpus.py       polite HTTP + Wayback; PDF/HTML to Markdown and hints; the on-disk corpus
cost_audit/index/                       chunk, embed, store and search
  rag.py                                the CLI (build, search)
  builder.py, embedder.py               index build and INDEX_VERSION; the embedding model
  chunking.py, context.py               chunking; the context line and the text each chunk is embedded as
  store.py, search.py                   Postgres schema and writes; hybrid search
  versions.py                           validity dates, family keys, tables in force
cost_audit/finder/                      one transaction in, cited sections out
  routing.py, routing_rules.yaml        geography classes and the documents that define each
  llm.py, judge.py                      prompts and LLM client; LLM selection of sections, with verbatim-quote checks
  pipeline.py, models.py                the source finder
cost_audit/interfaces/                  the source finder over HTTP and MCP
  api.py                                the HTTP API
  mcp_server.py                         the same retrieval as an MCP server (Claude Code is the judge)
cost_audit/evaluation/                  checking retrieval against real transactions
  adapters.py, eval.py, coverage.py     transaction extracts, evaluation, coverage matrix
docker-compose.yml                      Postgres + pgvector (127.0.0.1:54329)
corpus/raw/<source>/<hash12>-<name>     original bytes (generated, git-ignored)
corpus/text/<source>/<hash12>-<name>.md Markdown; PDFs carry <!-- page N --> markers for citations (generated, git-ignored)
corpus/inbox/<source>/                  files you save by hand (PDF or HTML); ingested every run (git-ignored)
corpus/manifest.jsonl                   one record per (source, url, sha256) (generated, git-ignored)
corpus/version_overrides.yaml           hand corrections of validity dates, family keys, confidentiality
corpus/runs/<timestamp>.json            per-source outcome of each run (generated, git-ignored)
tests/                                  pytest, one folder per package (needs `docker compose up -d --wait db`)
```

Manifest fields worth knowing:

- `sha256`: of the bytes for PDFs, of the extracted Markdown for HTML pages
  (pages embed per-request values that are not content changes).
- `url` is the publisher's URL; `fetched_url`, `via` and `wayback_snapshot` say where the bytes came from.
- `country_hint`, `card_type_hint`, `effective_date_hint` (+ `_from`) are guesses from
  the link label, file name and first pages. The date is the latest one following
  "effective / valid from / vigente", so it can be an upcoming date. Confirm them in
  review; they are not the rate of record.
- `first_seen_at` / `last_seen_at`: when this exact content was first and last seen at that URL.

PDF tables convert well in most files, but merged header cells sometimes split
("Prod | ucts"). Check rates against the PDF page before relying on them.

## Access rules

- Requests carry an honest user agent, honour robots.txt including `Crawl-delay`
  (EUR-Lex asks for 10 s), and are spaced 1.5 s per host (3 s for the Wayback Machine).
- A robots.txt that cannot be read (403, 5xx, bot challenge) counts as "disallow all"
  and is reported as `robots_unreadable`.
- mastercard.com (and mastercard.com.au) answer 403 to every automated client, even for
  robots.txt; EUR-Lex answers with an AWS WAF JavaScript challenge. Those sources use
  `via: wayback`: the crawler fetches the latest Internet Archive snapshot and records
  its timestamp. The crawler never spoofs a browser or solves challenges; documents
  the archive lacks are reported as `not_archived`, refusals as `blocked`.

## Coverage (run of 2026-11-22)

112 documents. Markets: Europe (EUR merchants, issuers mostly in the same country, then the US, Germany,
the UK, Norway, Sweden and Estonia), Colombia and Brazil, and the Philippines.

| Market | Visa | Mastercard | Regulation, other |
|---|---|---|---|
| Europe (EEA, UK, CH, non-EU Europe) | 34 PDFs: per-country domestic, intra-EEA, inter-EEA (non-EEA cards at EEA merchants, UK included) | 56 PDFs: intracountry, intra-EEA, EEA inbound inter-regional, Commission undertaking | EU IFR, UK PSR cross-border review and price-cap consultation |
| US | Visa USA and Interlink fees | 2026-2027 US rates | Regulation II page, Kansas City Fed US history |
| Canada | Visa Canada | Latest PDFs not archived; Fiserv's consolidated PDF covers Visa, Mastercard, Amex, Discover, UnionPay | |
| Australia, Asia-Pacific | AP intra-regional and inter-regional tables; domestic page has definitions only (rates load by JavaScript) | PDFs not archived; RBA undertaking only | RBA varied standards (2026 review) |
| Colombia | Visa domestic (Visa, and Credibanco's July 2026 copy) | Latest interchange not archived | |
| Brazil | Visa HTML tables | Page renders by JavaScript, no links | Kansas City Fed public-authority survey |
| Philippines | Nothing public | Nothing public | No BSP interchange rules found |
| Global | Visa Core Rules (936 pages) | Mastercard Rules (503 pages) | Kansas City Fed country surveys (charts are graphics: read the PDF) |

## Filling gaps by hand

Save the file into `corpus/inbox/<source id>/` and re-run; it is ingested with that
source's metadata and `via: manual`. Open these in a browser:

| Source id | Document |
|---|---|
| `mastercard-canada` | https://www.mastercard.com/content/dam/mccom/ca/en/business/support/documents/interchange-criteria-rates-aug12026-upcoming-rates-en.pdf |
| `mastercard-australia` | Domestic CREDIT, DEBIT and PREPAID POS PDFs linked from https://www.mastercard.com/au/en/business/support/merchant-interchange-rates.html |
| `visa-australia` | https://www.visa.com.au/about-visa/interchange.html, saved after the tables render (Save Page As, HTML) |
| `mastercard-colombia` | https://www.mastercard.com/content/dam/mccom/lac/col/colombia-administradora/pdfs/otras-publicaciones/refresh-mayo-2026/1q-2026-tarifas-de-intercambio.pdf |

`corpus/inbox/` is git-ignored: hand-saved files may be confidential. Re-run only these sources with
`uv run python -m cost_audit.ingest.crawl --only <source id> ...`.
