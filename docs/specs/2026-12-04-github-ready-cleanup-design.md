# GitHub-ready cleanup: design

Date: 2026-12-04. Status: awaiting approval.

## Intent

Amine plans to push this repository to GitHub, and a colleague will clone it and set it up on his own machine.
Three things stand between the repo and that:

1. It reads and ships a private transaction extract (the "GGH" extract): a loader, an evaluation command, a
   fixture with rows from it, and two result files computed from it. None of that should be in what he publishes,
   including the git history.
2. Seven source files are long (up to 393 lines), which makes the code hard to read on GitHub.
3. The README explains the pieces but has no "start here": no prerequisites, no ordered setup, and the corpus
   (38 MB of crawled PDFs) is not in git, so a colleague has nothing to search until he builds it.

A baseline of the current state exists (`2508fa3` on `main`, 13 commits, no remote), so a bad step can be undone
until the history rewrite; the rewrite itself is backed up first (see "Done means").

## Goals

- **No GGH code or data.** The GGH loader, the `gate` evaluation command and everything built only for it are
  gone, and so are the files that carry its rows or results. `report --adyen` keeps working.
- **No GGH data files in any commit.** `tests/fixtures/ggh_sample.csv`, `eval/baseline_postgres.json` and
  `eval/report-2026-12-01.md` appear in no commit of the rewritten history.
- **No long code files.** No `.py` file under `cost_audit/` is longer than 200 lines. Splits follow seams that
  already exist in the code. Behavior is unchanged: same tests, same CLI commands, same index.
- **A README that works from a fresh clone**, and a `.gitignore` that keeps generated and private paths out of git.

## Non-goals

- No new features, renamed commands or changed behavior. `python -m cost_audit.ingest.crawl`,
  `...index.rag`, `...evaluation.eval`, `...evaluation.coverage`, `...interfaces.api` and
  `...interfaces.mcp_server` stay as they are, so `claude mcp` registrations keep working.
- No change to `scheme_fee` / `acquirer_fee` handling in code (Amine's earlier decision: code stays).
- Test files are not capped at 200 lines. Tests move or are renamed only where the module they cover moves.
- Dated records under `docs/plans/` and `docs/specs/` are not edited (as in the earlier restructure).
- No push, no GitHub setup, no license, no CI.
- No change to the Postgres schema, `INDEX_VERSION`, chunking, embeddings or search.

## Anti-goals

- A split that changes the index: `rag build` on the existing database must report nothing added, re-indexed
  or removed.
- Compatibility re-exports or shims left behind after a move. Every caller imports from the new home.
- A history rewrite that changes commit messages, order or the content of any other file, or one with no backup.
- Anything third-party or private in the published tree: crawled PDFs, the `data/` folder, `.history/`.

## Constraints

- Run from the repo root; Python >= 3.12 through `uv`; tests and `rag build` need the compose database
  (`docker compose up -d --wait db`, `127.0.0.1:54329`).
- `git-filter-repo` is installed on this machine but broken (missing Python module); run it as
  `uvx git-filter-repo`.
- The `.history/`, `corpus/raw`, `corpus/text`, `corpus/runs`, `corpus/manifest.jsonl` and `data/` paths are
  untracked and must stay untouched in the working tree (they are Amine's local files).

## Approaches

**History (decided by Amine):** rewrite to drop the GGH files, over a fresh single commit or pushing as is.

**Splitting long files.** (a) Split at existing seams, target at most 180 lines so nothing sits at the limit
(chosen). (b) One file per class or function group: many tiny files, harder to read than the original.
(c) Leave the files and rely on folding in editors: does not meet the request.

**Corpus for a colleague.** (a) Not in git; the README has him crawl (about 20 minutes), save the hand-saved
files, and build the index (chosen). (b) Commit the 38 MB: redistributes Visa, Mastercard and regulator PDFs
and bloats the repo. (c) Attach a corpus archive to a GitHub release: extra process, not needed to start.

## What changes

### 1. GGH removal

- `cost_audit/evaluation/adapters.py`: remove `load_ggh`, `_ggh_rows` and any helper used only by them
  (`_alpha2`, `_SEGMENT`, `_FUNDING` if the Adyen loader does not use them). `LabeledTransaction` and
  `load_adyen` stay.
- `cost_audit/evaluation/eval.py`: remove `GGH_CSV`, the `gate` subcommand, `--ggh`, and the gate-only code
  (`GateFilters`, `GateResult`, `SearchFn`, `gate_filters`, `gate_query`, `run_gate`, `postgres_search_fn`).
  `report` takes only `--adyen` (now required, with `--merchant-country`); `rate_in_text` and `run_report` stay.
  Fix the module docstring.
- Tests: delete the two `load_ggh` tests in `tests/evaluation/test_adapters.py`, the gate tests in
  `tests/evaluation/test_eval.py`, and `tests/fixtures/ggh_sample.csv`.
- Delete `eval/baseline_postgres.json` and `eval/report-2026-12-01.md` (the report also holds results computed
  from the private Adyen extract). The `eval/` folder disappears.
- Live docs: README (the `gate` and `--ggh` lines), `docs/manual-downloads.md` (lines quoting GGH row counts
  and naming the acquirer in "the GGH extract"), and `docs/cost-audit-rag-architecture.html` (the "GGH, Adyen"
  and `load_ggh` labels) lose the GGH wording.

### 2. Splitting (cap 200 lines, aim for 180)

Line counts today, and the split. Names are decided; exact boundaries are the builder's.

| File | Lines | Split |
|---|---|---|
| `ingest/crawl.py` | 393 | `ingest/report.py`: `SourceReport`, `print_report`, `summary_line`, `write_run_report` and their helpers (`_outcome`, `_failed`, `_duration`). `ingest/history.py`: `_Document`, `_HistoryCrawl`, `crawl_history`. `Log`, `Track` and their no-op defaults go to `ingest/progress.py` (both crawls use them). `load_sources` and `VIA` go to `ingest/models.py`. `crawl.py` keeps seed crawling and the CLI. A private helper that two modules now share becomes public in the module that owns it. |
| `index/rag.py` | 263 | `index/embedder.py`: `Embedder`, `DEFAULT_MODEL`, `E5_MODELS`. `index/builder.py`: `INDEX_VERSION`, `EMBED_BATCH`, `build` and its helpers. `rag.py` keeps the CLI (`build`, `search`) so the commands are unchanged. |
| `finder/judge.py` | 238 | `finder/llm.py`: `SYSTEM_PROMPT`, `ANSWER_TOOL`, `LLMUnavailable`, `LLMClient`, `AnthropicClient`. `judge.py` keeps sendable filtering, prompt rendering, quote checks and `judge`. |
| `ingest/fetch.py` | 228 | `ingest/links.py`: `discover_links`, `_clean_label`. If `fetch.py` is still over 180, move the next self-contained group out of `Fetcher`'s module, builder's choice. |
| `index/chunking.py` | 217 | `index/context.py`: `context_line`, `embedding_text`. |
| `ingest/corpus.py` | 210 | `ingest/models.py`: `Source`, `Origin`, and `load_sources` with `VIA` (from `crawl.py`); `MANIFEST_FIELDS` too if only they use it. |
| `evaluation/eval.py` | 216 | Shrinks below 180 through the GGH removal alone. |

Moves keep names, except a shared private helper that becomes public. Every importer (in `cost_audit/` and `tests/`)
is rewritten to the new module, including imports inside functions and string patch targets; docstrings that name
a moved symbol (`chunking.py` and the README mention `rag.INDEX_VERSION`, now `builder.INDEX_VERSION`; the
`FakeEmbedder` docstring mentions `rag.Embedder`) are updated. A test file that covers a moved module is renamed
to match when its subject moves entirely (`test_crawl_history.py` becomes `test_history.py`). No re-export is
left in the old module.

### 3. README and `.gitignore`

The README gets a start-here path, ahead of the existing reference sections:

- **What this is**, in three lines, and what a colleague needs: Python 3.12+ via `uv`, Docker with Compose,
  internet access (publisher sites, the Internet Archive, Hugging Face), about 1 GB for the embedding model
  download and about 40 MB of corpus.
- **Quick start**, in order, each command copy-pasteable from the repo root: `uv sync`;
  `docker compose up -d --wait db`; `uv run pytest -q` (proves the install); crawl (about 20 minutes; exit
  code 1 and what `corpus/runs/` says); save the hand-saved files listed in "Filling gaps by hand" into
  `corpus/inbox/<source id>/` and run the crawl again for just those sources (`--only`), because inbox files
  only enter the manifest during a crawl run; `rag build` (first build 25 to 45 minutes on CPU); a `rag search`
  to prove it works.
- **Use it**: the HTTP API and the MCP registration for Claude Code, with the exact commands.
- **Configuration**: one table of `DATABASE_URL`, `ANTHROPIC_API_KEY`, `LLM_MODEL`, `LLM_MAX_TOKENS`,
  `ANTHROPIC_BASE_URL`, `PORT`: default, what needs it, and that the MCP route needs none.
- **Troubleshooting**: port 54329 in use, Docker not running, a source reported `blocked` or `not_archived`,
  the evaluation command needs a private Adyen extract that is not in the repo.
- The existing reference sections stay; the Layout block is updated for the new files, and the coverage table
  keeps its dated header.
- **Nothing private in the examples.** The evaluation example uses `<adyen-extract.csv>` instead of the path in a
  sibling repo, and the coverage section describes the markets without naming the airlines the datasets
  came from.

`.gitignore` gains `.history/`, `data/`, `corpus/raw/`, `corpus/text/`, `corpus/runs/`, `corpus/manifest.jsonl`,
`.pytest_cache/` and `.ruff_cache/` (kept: `.venv/`, `__pycache__/`, `corpus/inbox/`).
`corpus/version_overrides.yaml` stays tracked.

### 4. History rewrite (last step)

After everything above is merged to `main` (and the work branch deleted): re-run the audit
`git log --all --name-only --format= | sort -u` and confirm the only GGH-derived paths are the three below
(on 2026-12-04 they were; `eval/baseline_sqlite.json` named in the earlier plan was never committed); write a
backup bundle of all refs to `~/cost-audit-rag-before-rewrite.bundle` and verify it (it still holds the old
history, so it stays local and is deleted by Amine once he has published); run
`uvx git-filter-repo --invert-paths --path tests/fixtures/ggh_sample.csv --path eval/baseline_postgres.json
--path eval/report-2026-12-01.md --prune-empty never --force`; then check the result. All commit hashes change;
subjects and order do not. This step is destructive and gets its own review.

## Decisions

Decided by Amine: publish with rewritten history that drops the GGH files; go with the calls below.

My calls, open to correction:

- **Residual in history.** The rewrite drops the files that carry data or results. Older commits still contain
  earlier versions of `adapters.py` / `eval.py` (the loader code, including the extract's column names) and the
  dated plans and specs name the partner ("GGH Data Solutions"), the acquirer and the airline clients. No rows
  and no results remain.
  Scrubbing those too would mean rewriting file contents across history; say so if you want it.
- `gate` is deleted, not rewired to Adyen: it only ever measured the GGH rows, and a command no colleague can run
  without private data is not worth keeping.
- Both `eval/` files go, including the Adyen half of the report.
- 200-line cap on `cost_audit/**/*.py` only, measured with `wc -l`.
- The corpus stays out of git.
- The new README quick start crawls from scratch rather than shipping data.
- The history rewrite is the plan's last task and runs without a further pause once the plan is approved.
- The baseline `rag build` check assumes the live index matches the manifest (it did after the 2026-12-03
  rebuild: 205 documents, 4951 chunks). If the baseline run reports anything other than 0/0/0, the builder
  stops and reports instead of letting a 25 to 45 minute rebuild run unattended.

## Done means

- `git log --all -- tests/fixtures/ggh_sample.csv eval/baseline_postgres.json eval/report-2026-12-01.md` prints
  nothing; `git grep -il -e load_ggh -e ggh_sample -e GGH_CSV -- . ':!docs/plans' ':!docs/specs'` at HEAD prints
  nothing (the dated plans and specs keep their old wording); the bundle exists and `git bundle verify` passes;
  `git log --format=%s` shows the same subjects as before in the same order, plus the new commits.
- Every `.py` under `cost_audit/` is at most 200 lines (`find cost_audit -name '*.py' | xargs wc -l`).
- `uv run pytest -q` passes with the database up, the test count equal to today's minus the deleted GGH and gate
  tests (the count is recorded before the first change); `uv run ruff check .` is clean.
- `uv run python -m cost_audit.index.rag build` on the existing database reports `0 added, 0 re-indexed,
  0 removed`.
- `--help` works for `ingest.crawl`, `index.rag`, `evaluation.eval` and `evaluation.coverage`;
  `claude mcp list` still shows `interchange` connected; a call to `find_interchange_candidates` still returns
  candidates.
- A fresh `git clone` of the rewritten repo into a temporary folder passes `uv sync` and `uv run pytest -q`
  (database up), and every command in the README quick start resolves (`--help` or a dry check; the crawl and the
  first index build are not re-run).
- `git status` shows only intended changes; `corpus/`, `data/` and `.history/` are untouched.

## Left to the builder

Exact line boundaries of each split, module docstrings of the new files, the order of commits, the README prose,
and the wording of the architecture diagram labels.
