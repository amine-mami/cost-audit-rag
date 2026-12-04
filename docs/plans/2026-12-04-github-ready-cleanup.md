# GitHub-ready cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the GGH extract code and data (including from git history), split every long source file, and give the README a start-here path a colleague can follow on a fresh machine.

**Architecture:** Work on branch `github-ready-cleanup` in this checkout: remove GGH, split `ingest`, `index`, `finder`, rewrite the README and `.gitignore`, then merge to `main` and rewrite history last. Splits are pure moves at existing seams with every importer migrated and no re-exports.

**Tech Stack:** Python 3.12+, uv, pytest, ruff, Postgres + pgvector (docker compose), git, `uvx git-filter-repo`.

**Spec:** `docs/specs/2026-12-04-github-ready-cleanup-design.md`

## Global Constraints

- Run every command from the repo root. Tests, `rag build` and `rag search` need the database: `docker compose up -d --wait db` (`127.0.0.1:54329`).
- No `.py` file under `cost_audit/` longer than 200 lines (`wc -l`); aim for 180 or fewer.
- CLI commands stay as they are: `python -m cost_audit.ingest.crawl`, `...index.rag`, `...evaluation.eval`, `...evaluation.coverage`, `...interfaces.api`, `...interfaces.mcp_server`.
- Moves keep names; a private helper that two modules now share becomes public in the module that owns it. Migrate every importer (in `cost_audit/` and `tests/`, including imports inside functions and string patch targets). No re-export left in the old module.
- Do not change `INDEX_VERSION`, chunking, embeddings, search, the Postgres schema, or `scheme_fee` / `acquirer_fee` handling in code.
- Do not edit `docs/plans/` or `docs/specs/` records other than these two files.
- `corpus/raw`, `corpus/text`, `corpus/runs`, `corpus/manifest.jsonl`, `corpus/inbox`, `data/` and `.history/` stay untouched in the working tree. No push.
- Commits: in omp use the eval `commit` helper (`d = await commit.draft()` then `d.commit(...)`), never `git add` / `git commit -a`. The `git add` lines below name the files each commit holds.
- `git-filter-repo` on this machine is broken: run it as `uvx git-filter-repo`.

## Review Focus

Untested by any task's own assertions, most likely first:

1. A function-level import still pointing at a moved module (`api.py`, `mcp_server.py`, `eval.py` import `Embedder` / `AnthropicClient` inside functions): fails only when the command runs. Pinned in Task 4 (import-resolution script, MCP call) and Task 3 (`rag search`).
2. `eval report` without `--adyen` or `--merchant-country`, or an old `eval gate` / `--ggh` call: usage error, exit 2, no traceback. Pinned in Task 1.
3. `python -m cost_audit.ingest.crawl` after the split: a circular import or runpy "found in sys.modules" warning if `report.py` / `history.py` import `crawl.py`. Pinned in Task 2 (empty stderr).
4. A split that changes the index (new `INDEX_VERSION`, different context text) forcing a full re-embed. Pinned in Task 3 (`rag build` reports 0/0/0).
5. `.gitignore` hiding something needed (`corpus/version_overrides.yaml`) or missing `data/`. Pinned in Task 5 (`git check-ignore`).

---

### Task 1: Baseline and GGH removal

**Files:**
- Modify: `cost_audit/evaluation/adapters.py`, `cost_audit/evaluation/eval.py`, `tests/evaluation/test_adapters.py`, `tests/evaluation/test_eval.py`, `docs/manual-downloads.md`, `docs/cost-audit-rag-architecture.html`
- Delete: `tests/fixtures/ggh_sample.csv`, `eval/baseline_postgres.json`, `eval/report-2026-12-01.md`

**Interfaces:**
- Produces: `eval report --adyen <csv> --merchant-country <XX> [--limit N] [--judge] [--dsn URL]` (both `--adyen` and `--merchant-country` required); `adapters.load_adyen` and `adapters.LabeledTransaction` unchanged; `eval.rate_in_text`, `eval.run_report`, `eval.Report`, `eval.CellStats` unchanged. No `gate` command.

- [ ] **Step 1: Create the branch, commit the design and plan, record the baseline.** `git switch -c github-ready-cleanup`; commit `docs/specs/2026-12-04-github-ready-cleanup-design.md` and `docs/plans/2026-12-04-github-ready-cleanup.md` as `docs: design and plan for the GitHub-ready cleanup`. `docker compose up -d --wait db`. Run `uv run pytest -q | tail -3`, `uv run ruff check .`, `uv run python -m cost_audit.index.rag build`, `find cost_audit -name '*.py' | xargs wc -l | sort -rn | head -12` and write the outputs to `/tmp/cleanup-baseline.txt`. Expected: all tests pass, ruff clean, build prints `205 documents, 4951 chunks; 0 added, 0 re-indexed, 0 removed`. If build reports anything else, stop and report; do not let a rebuild run.
- [ ] **Step 2: Delete the tests that cover removed code.** In `tests/evaluation/test_adapters.py` remove `test_load_ggh_parses_wrapped_cp1252_rows`, `test_load_ggh_maps_commercial_and_refund`, the `load_ggh` import and `FIXTURE` if nothing else uses it; in `tests/evaluation/test_eval.py` remove `test_gate_filters_use_scheme_merchant_country_and_interchange_documents`, `test_gate_query_mentions_product_channel_and_issuer`, `test_run_gate_counts_hits_with_fake_search`, `test_run_gate_skips_rows_without_a_charged_rate`, `test_postgres_search_fn_applies_the_gate_filters` and the imports only they used. `git rm tests/fixtures/ggh_sample.csv eval/baseline_postgres.json eval/report-2026-12-01.md`.
- [ ] **Step 3: Remove the code.** In `adapters.py` remove `load_ggh`, `_ggh_rows`, `_alpha2`, `_SEGMENT`, `_FUNDING` and the imports they alone used (`pycountry`, and `csv` only if unused). In `eval.py` remove `GGH_CSV`, `GateFilters`, `GateResult`, `SearchFn`, `gate_filters`, `gate_query`, `run_gate`, `postgres_search_fn`, the `gate` subcommand and `--ggh`; make `--adyen` and `--merchant-country` `required=True` on `report` and drop the `args.ggh` branch and the "`--adyen` needs `--merchant-country`" check; rewrite the module docstring so it shows only `eval report --adyen ...`. Keep the `pycountry` dependency in `pyproject.toml` (`routing.py` and `convert.py` use it).
- [ ] **Step 4: Run `uv run ruff check .` and `uv run pytest tests/evaluation -q`.** Expected: clean; all pass.
- [ ] **Step 5: Pin the CLI edge cases.** Run `uv run python -m cost_audit.evaluation.eval report`, `... eval report --adyen x.csv`, `... eval gate` and `... eval report --ggh x.csv`. Expected: each exits 2 with a usage message and no traceback. Run `uv run python -m cost_audit.evaluation.eval report --help`: lists only `--adyen`, `--merchant-country`, `--limit`, `--judge`, `--dsn`.
- [ ] **Step 6: Clean the live docs.** In `docs/manual-downloads.md` rewrite the two places that quote GGH-derived row counts and name the acquirer in "the GGH extract" as generic text: UK merchant with a non-UK card has no public table; ask the UK acquirer for its UK-EEA and inter-regional schedule. In `docs/cost-audit-rag-architecture.html` change only the labels `adapters.py ← GGH, Adyen` to `adapters.py ← Adyen` and `load_ggh · load_adyen` to `load_adyen`, and any label naming the gate command. Check: `git grep -il ggh -- . ':!docs/plans' ':!docs/specs' ':!README.md'` prints nothing.
- [ ] **Step 7: Commit** `refactor: remove the GGH extract loader, the gate command and their data`: `git add -A cost_audit/evaluation tests/evaluation tests/fixtures eval docs/manual-downloads.md docs/cost-audit-rag-architecture.html`.

---

### Task 2: Split `ingest`

**Files:**
- Create: `cost_audit/ingest/models.py`, `cost_audit/ingest/links.py`, `cost_audit/ingest/report.py`, `cost_audit/ingest/history.py`
- Modify: `cost_audit/ingest/crawl.py`, `corpus.py`, `fetch.py`, `progress.py`
- Modify (importers): `tests/ingest/*.py`
- Rename: `tests/ingest/test_crawl_history.py` to `tests/ingest/test_history.py`

**Interfaces:**
- Produces: `models.Source`, `models.Origin`, `models.load_sources(path: Path) -> list[Source]`, `models.VIA`; `links.discover_links(page: Fetched, pattern: re.Pattern[str]) -> dict[str, str]`; `report.SourceReport`, `report.print_report`, `report.summary_line`, `report.write_run_report`; `history.crawl_history` (same signature as today); `progress.Log`, `progress.Track`, `progress.no_log`, `progress.no_track`. `crawl.crawl_source` and the CLI `main` stay in `crawl.py`. `corpus.Corpus`, `corpus.mark_archived`, `corpus.safe_name` stay in `corpus.py`; `fetch.Fetcher`, `fetch.Fetched`, `fetch.FetchError` stay in `fetch.py`.
- `report.py` and `history.py` must not import `crawl.py`.

- [ ] **Step 1: Move the code** as the Interfaces block says (spec section 2): `Source`, `Origin` (and `MANIFEST_FIELDS` if only they use it) from `corpus.py`; `load_sources` and `VIA` from `crawl.py`; `discover_links` and `_clean_label` from `fetch.py`; `SourceReport`, `print_report`, `summary_line`, `write_run_report` and their helpers from `crawl.py`; `_Document`, `_HistoryCrawl`, `crawl_history` from `crawl.py`; `Log`, `Track`, `_no_log`, `_no_track` from `crawl.py` into `progress.py` as public names. Move the module-level docstring text that belongs to a moved block with it.
- [ ] **Step 2: Migrate every importer** in `cost_audit/ingest/` and `tests/ingest/` (`from cost_audit.ingest.crawl import SourceReport, load_sources, summary_line`, `from cost_audit.ingest.corpus import Source, Origin`, and so on). `git mv tests/ingest/test_crawl_history.py tests/ingest/test_history.py`.
- [ ] **Step 3: Run `uv run ruff check .` and `uv run pytest tests/ingest -q`.** Expected: clean; all pass.
- [ ] **Step 4: Check sizes and the entry point.** `wc -l cost_audit/ingest/*.py`: every file at most 200 (aim 180); if `fetch.py` is still over 180, move the next self-contained group out and add it to `links.py` or a new module named for it. Run `uv run python -m cost_audit.ingest.crawl --help 2>stderr.txt; wc -c stderr.txt; rm stderr.txt`. Expected: usage prints and stderr is empty (no runpy warning, no circular import).
- [ ] **Step 5: Commit** `refactor: split the crawler into models, links, report and history modules`: `git add -A cost_audit/ingest tests/ingest`.

---

### Task 3: Split `index`

**Files:**
- Create: `cost_audit/index/embedder.py`, `cost_audit/index/builder.py`, `cost_audit/index/context.py`
- Modify: `cost_audit/index/rag.py`, `cost_audit/index/chunking.py`, `cost_audit/interfaces/api.py`, `cost_audit/interfaces/mcp_server.py`, `cost_audit/evaluation/eval.py`, `tests/index/test_build.py`, `tests/index/test_versions.py`, `tests/helpers.py`

**Interfaces:**
- Produces: `embedder.Embedder`, `embedder.DEFAULT_MODEL`, `embedder.E5_MODELS`; `builder.build(corpus: Path, dsn: str | None, model: str, embedder: Embedder | None = None) -> None`, `builder.INDEX_VERSION` (still `"4"`), `builder.EMBED_BATCH`; `context.context_line(document: dict, chunk: Chunk) -> str`, `context.embedding_text(context: str, text: str) -> str`. `rag.py` keeps only the CLI (`build` and `search` subcommands, `main`). `chunking.chunk_markdown`, `Chunk`, `Block`, `MAX_CHARS` stay in `chunking.py`.

- [ ] **Step 1: Move the code** as above. `builder.py` takes `Embedder` from `embedder.py` and `context_line` / `embedding_text` from `context.py`. `rag.py`'s `build` subcommand calls `builder.build`.
- [ ] **Step 2: Migrate every importer:** `from cost_audit.index.rag import Embedder` in `api.py` and `mcp_server.py` becomes `from cost_audit.index.embedder import Embedder`; `eval.py` imports `Embedder` from `cost_audit.index.embedder` (its local variable is already called `embedder`, so do not import the module); `tests/index/test_build.py` uses `builder.build` and `builder.INDEX_VERSION`; update the `FakeEmbedder` docstring in `tests/helpers.py` (`rag.Embedder` to `embedder.Embedder`) and the `chunking.py` docstring (`rag.INDEX_VERSION` to `builder.INDEX_VERSION`). Update the `rag.py` module docstring where it names `INDEX_VERSION`.
- [ ] **Step 3: Run `uv run ruff check .` and `uv run pytest tests/index tests/interfaces tests/evaluation tests/finder -q`.** Expected: clean; all pass.
- [ ] **Step 4: Prove the index is unchanged.** `uv run python -m cost_audit.index.rag build`. Expected: `205 documents, 4951 chunks; 0 added, 0 re-indexed, 0 removed`. Then `uv run python -m cost_audit.index.rag search "Visa consumer credit card not present interchange" --country FI -k 3`: prints 3 hits with citation URLs. Then `uv run python -m cost_audit.index.rag --help` prints usage.
- [ ] **Step 5: Check sizes:** `wc -l cost_audit/index/*.py` and `cost_audit/evaluation/eval.py`: each at most 200 (aim 180).
- [ ] **Step 6: Commit** `refactor: split the index builder, embedder and chunk context into modules`: `git add -A cost_audit/index cost_audit/interfaces cost_audit/evaluation tests/index tests/helpers.py`.

---

### Task 4: Split `finder`

**Files:**
- Create: `cost_audit/finder/llm.py`
- Modify: `cost_audit/finder/judge.py`, `cost_audit/finder/pipeline.py`, `cost_audit/interfaces/api.py`, `cost_audit/interfaces/mcp_server.py`, `cost_audit/evaluation/eval.py`, `tests/finder/test_judge.py`, `tests/finder/test_pipeline.py`, `tests/interfaces/test_api.py`, `tests/helpers.py`

**Interfaces:**
- Produces: `llm.SYSTEM_PROMPT`, `llm.ANSWER_TOOL`, `llm.LLMUnavailable`, `llm.LLMClient`, `llm.AnthropicClient`. `judge.py` keeps `JudgedSection`, `JudgeResult`, `is_sendable`, `sendable`, `render_user_prompt`, `quote_errors`, `verify`, `judge`, `MAX_SECTIONS`, `MIN_QUOTE_CHARS`, `ATTEMPTS`.

- [ ] **Step 1: Move the code** and make `judge.py` import `llm.LLMClient` (and what else it uses) from `llm.py`.
- [ ] **Step 2: Migrate every importer** of the moved names, including the function-level ones: `eval.py` (`AnthropicClient`), `api.py` (`AnthropicClient`, `LLMClient`, `LLMUnavailable`), `mcp_server.py` (`SYSTEM_PROMPT`), `pipeline.py` (`LLMClient`), and the tests that import them.
- [ ] **Step 3: Run `uv run ruff check .` and `uv run pytest -q`.** Expected: clean; the full suite passes with the count recorded in Task 1's baseline minus the 7 deleted GGH and gate tests.
- [ ] **Step 4: Resolve every import across the codebase (throwaway, not committed).** Run:

```sh
uv run python - <<'EOF'
import ast, importlib, importlib.util, pathlib
bad = []
for path in [*pathlib.Path("cost_audit").rglob("*.py"), *pathlib.Path("tests").rglob("*.py")]:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("cost_audit"):
            try:
                module = importlib.import_module(node.module)
            except Exception as error:
                bad.append((str(path), node.module, repr(error)))
                continue
            for alias in node.names:
                if not hasattr(module, alias.name) and importlib.util.find_spec(f"{node.module}.{alias.name}") is None:
                    bad.append((str(path), node.module, alias.name))
print(bad or "all imports resolve")
EOF
```

Expected output: `all imports resolve`.
- [ ] **Step 5: Smoke the MCP server end to end.** With the database up, start `uv run python -m cost_audit.interfaces.mcp_server` over stdio from a Python MCP client (`mcp.client.stdio`), list tools, and call `find_interchange_candidates` with a Visa consumer credit card-not-present transaction (FI merchant, FI issuer, rate_date 2026-09-15). Expected: tools `find_interchange_candidates` and `check_quotes`; the call returns `domestic` with candidates from `visa-europe`. Also `uv run python -m cost_audit.interfaces.api` starts and answers `GET /healthz` with 200 on `PORT=8765`, then stop it.
- [ ] **Step 6: Check sizes:** `find cost_audit -name '*.py' | xargs wc -l | sort -rn | head -5`. Expected: largest is at most 200.
- [ ] **Step 7: Commit** `refactor: move the LLM client and prompts out of judge.py`: `git add -A cost_audit/finder cost_audit/interfaces cost_audit/evaluation tests`.

---

### Task 5: README, `.gitignore` and layout

**Files:**
- Modify: `README.md`, `.gitignore`

**Interfaces:**
- Produces: the README start-here path; `.gitignore` entries `.history/`, `data/`, `corpus/raw/`, `corpus/text/`, `corpus/runs/`, `corpus/manifest.jsonl`, `.pytest_cache/`, `.ruff_cache/` added to the existing `.venv/`, `__pycache__/`, `corpus/inbox/` (and the comment above `corpus/inbox/`).

- [ ] **Step 1: Update `.gitignore`.** Run `git check-ignore -v data/x .history/x corpus/raw/x corpus/text/x corpus/runs/x corpus/manifest.jsonl corpus/inbox/x`: each is matched. Run `git check-ignore corpus/version_overrides.yaml; echo $?`: prints nothing and `1`. Run `git status --short`: `corpus/`, `data/` and `.history/` no longer appear.
- [ ] **Step 2: Add the start-here sections** to `README.md` directly after the opening description and before "What the corpus contains": **Requirements** (Python 3.12+ via `uv`, Docker with Compose, internet access to publisher sites, the Internet Archive and Hugging Face, about 1 GB for the embedding model and about 40 MB of corpus, 25 to 45 minutes for the first index build); **Quick start** as one numbered list with exactly these commands: `uv sync`; `docker compose up -d --wait db`; `uv run pytest -q`; `uv run python -m cost_audit.ingest.crawl` (about 20 minutes; exit code 1 means a source failed or was partial, see `corpus/runs/<timestamp>.json`); save the hand-saved files from "Filling gaps by hand" into `corpus/inbox/<source id>/`, then `uv run python -m cost_audit.ingest.crawl --only mastercard-canada mastercard-australia visa-australia mastercard-colombia`; `uv run python -m cost_audit.index.rag build`; `uv run python -m cost_audit.index.rag search "Visa consumer credit card not present interchange" --country FI`; **Configuration**: a table of `DATABASE_URL` (default `postgresql://cost_audit:cost_audit@127.0.0.1:54329/cost_audit`), `ANTHROPIC_API_KEY`, `LLM_MODEL`, `LLM_MAX_TOKENS` (default 1500), `ANTHROPIC_BASE_URL`, `PORT` (default 8000): who needs each (the HTTP API with a judge; the MCP route needs none); **Troubleshooting**: port 54329 in use, Docker not running, `blocked` and `not_archived` sources, the message `rag search` / `rag build` print on an empty corpus or index (run it in a throwaway database and quote what it prints), and that `eval report` needs a private Adyen extract that is not in the repo.
- [ ] **Step 3: Fix the existing sections.** Remove the `gate` and `--ggh` lines and the "GGH sample" wording from "Coverage, history and evaluation"; replace the example path `~/cost-audit/data/ay_with_card_details_clean.csv` with `<adyen-extract.csv>`; in "Coverage (run of 2026-11-22)" rewrite the section to describe the markets without naming the airline clients or the sibling-repo path; change "`INDEX_VERSION` in `rag.py`" to `builder.py`; rewrite the Layout block for `models.py`, `links.py`, `report.py`, `history.py`, `embedder.py`, `builder.py`, `context.py`, `llm.py` and drop the `eval/` mention if any.
- [ ] **Step 4: Verify the README.** `git grep -n -i -e ggh -e '~/cost-audit/' README.md` prints nothing, and the airline client names must be absent too. Run `--help` on every `python -m cost_audit...` command the README shows: each prints usage. Read the README top to bottom once as a colleague: every command in Quick start is copy-pasteable and in an order that works.
- [ ] **Step 5: Commit** `docs: add a start-here path to the README and ignore generated paths`: `git add README.md .gitignore`.

---

### Task 6: Merge, rewrite history, verify

**Review:** per-task — destructive operation

**Files:**
- Modify: none in the tree. Rewrites every commit of `main`.
- Create (outside the repo): `~/cost-audit-rag-before-rewrite.bundle`, `/tmp/subjects-before.txt`

**Interfaces:**
- Consumes: Tasks 1 to 5 committed on `github-ready-cleanup`.
- Produces: `main` with no commit containing `tests/fixtures/ggh_sample.csv`, `eval/baseline_postgres.json` or `eval/report-2026-12-01.md`; same commit subjects in the same order.

- [ ] **Step 1: Final checks on the branch.** `uv run pytest -q` (all pass), `uv run ruff check .` (clean), `find cost_audit -name '*.py' | xargs wc -l | sort -rn | head -3` (largest at most 200), `git grep -il -e load_ggh -e ggh_sample -e GGH_CSV -- . ':!docs/plans' ':!docs/specs'` (prints nothing), `git status --short` (no tracked or staged change).
- [ ] **Step 2: Merge.** `git switch main && git merge --ff-only github-ready-cleanup && git branch -d github-ready-cleanup`.
- [ ] **Step 3: Audit the history.** `git log --all --name-only --format= | sort -u | grep -i -E 'ggh|^eval/'`. Expected: exactly `eval/baseline_postgres.json`, `eval/report-2026-12-01.md`, `tests/fixtures/ggh_sample.csv`. If any other path appears, stop and report it; do not extend the path list.
- [ ] **Step 4: Back up.** `git log --format=%s > /tmp/subjects-before.txt`; `git bundle create ~/cost-audit-rag-before-rewrite.bundle --all`; `git bundle verify ~/cost-audit-rag-before-rewrite.bundle`. Expected: the verify prints `is okay`.
- [ ] **Step 5: Rewrite.** `uvx git-filter-repo --invert-paths --path tests/fixtures/ggh_sample.csv --path eval/baseline_postgres.json --path eval/report-2026-12-01.md --prune-empty never --force`.
- [ ] **Step 6: Check the result.** `git log --all -- tests/fixtures/ggh_sample.csv eval/baseline_postgres.json eval/report-2026-12-01.md` prints nothing; `diff /tmp/subjects-before.txt <(git log --format=%s)` prints nothing; `git status --short` shows no tracked change; `corpus/`, `data/` and `.history/` still exist with their files.
- [ ] **Step 7: Fresh-clone check.** `git clone . /tmp/fresh-check && cd /tmp/fresh-check && uv sync && uv run pytest -q` (all pass, database up), `uv run python -m cost_audit.ingest.crawl --help`, `uv run python -m cost_audit.index.rag --help`, `uv run python -m cost_audit.evaluation.eval report --help`, `uv run python -m cost_audit.evaluation.coverage --help`; then `cd - && rm -rf /tmp/fresh-check`.
- [ ] **Step 8: Check the MCP registration.** `claude mcp list` shows `interchange` connected. Report the bundle path and that it still holds the old history: it stays local and Amine deletes it once he has published. Stop the database: `docker compose stop db`.
