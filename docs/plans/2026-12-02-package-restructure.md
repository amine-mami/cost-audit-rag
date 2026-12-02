# Package Restructure Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the 17 flat root modules into the `cost_audit/` package grouped by responsibility, and mirror it in `tests/`, with no behavior change.

**Architecture:** One subpackage per task, leaf-first (`index`, `finder`, `ingest`, `interfaces`, `evaluation`). Each task moves its modules and their tests with plain `mv`, then rewrites every import of the moved modules repo-wide, so the suite is green at every commit. A last task updates the docs and runs the end-to-end checks.

**Tech Stack:** Python 3.12, uv, pytest, ruff; Postgres + pgvector from `docker-compose.yml` (tests need it).

**Spec:** `docs/specs/2026-12-02-package-restructure-design.md`

## Global Constraints

- Work on a new branch `restructure-packages` from `main` (baseline commit `d643d3ec99`); one commit per task.
- After every task: `uv run pytest -q` reports `225 passed`, `uv run ruff check .` reports `All checks passed!`.
- Absolute imports only; every `__init__.py` is empty (`cost_audit/`, and one per subpackage).
- No renames of modules, functions or classes; no behavior change; no edits to docstring prose except command lines.
- No `[build-system]`, console scripts, `src/` layout or new dependency; `pyproject.toml` is not edited.
- `corpus/`, `data/`, `eval/`, `sources/`, `docs/` do not move; `.history/` and `.venv/` are never touched or rewritten; `docs/plans/` and `docs/specs/` records are not edited (this plan and its spec excepted).
- Commands run from the repo root: `uv run python -m cost_audit.<package>.<module>`.

## Module map

| Package | Modules (root `X.py` becomes `cost_audit/<package>/X.py`) | Tests moved to `tests/<package>/` |
|---|---|---|
| `index` | `rag`, `chunking`, `store`, `search`, `versions` | `test_build.py`, `test_search.py`, `test_store.py`, `test_versions.py` |
| `finder` | `models`, `routing` (+ `routing_rules.yaml`), `judge`, `pipeline` | `test_routing.py`, `test_judge.py`, `test_pipeline.py` |
| `ingest` | `crawl`, `fetch`, `convert`, `corpus` | `test_crawl.py`, `test_crawl_history.py` |
| `interfaces` | `api`, `mcp_server` | `test_api.py`, `test_mcp_server.py` |
| `evaluation` | `adapters`, `eval`, `coverage` | `test_adapters.py`, `test_eval.py`, `test_coverage.py` |

`tests/conftest.py`, `tests/helpers.py`, `tests/fixtures/` stay in `tests/`.

## Review Focus

Failure modes the spec implies that the existing suite may not catch; each is pinned in the task named.

1. A function-level import (`api.main`, `mcp_server.main`, `eval`, `coverage`, tests) still names a flat module; no test runs it, ruff does not resolve modules. Pinned by the import-resolution script in Task 6.
2. A `python -m` entry point fails or warns (`__main__` guard, runpy warning from a non-empty `__init__.py`). Pinned by the `--help` and `/healthz` checks in Task 6.
3. A `__file__`-relative lookup breaks after the move (`routing_rules.yaml`, the two test fixture paths). Pinned by the full suite in Tasks 2, 5 and 1 (`test_versions`).
4. A test file run on its own from a subfolder cannot import `helpers`. Pinned by the single-subfolder run step in Task 1.
5. The rewrite touches `.history/`, `.venv/` or the dated records in `docs/plans/` and `docs/specs/`. Pinned by the `git status` check in Task 6.

---

## Common procedure for Tasks 1-5

Each task substitutes its own `<package>`, module list and test list from the Module map.

```bash
mkdir -p cost_audit/<package> tests/<package> && touch cost_audit/<package>/__init__.py
mv <module>.py cost_audit/<package>/            # for each module in the package
mv tests/<test>.py tests/<package>/             # for each test in the package
FILES=$(fd -e py -E .venv -E .history -E __pycache__ -E corpus .)
perl -pi -e 's/^(\s*)import (<m1>|<m2>)\s*$/$1from cost_audit.<package> import $2\n/;
             s/^(\s*)from (<m1>|<m2>)\b/$1from cost_audit.<package>.$2/' $FILES
```

`<m1>|<m2>` is the alternation of the package's module names. The rewrite is anchored on import statements, so local variables such as `corpus` and `search` are untouched. String targets (`monkeypatch.setattr("mcp_server.find_candidates", ...)`) are edited by hand, as are the command strings listed in each task. `touch` the top-level `cost_audit/__init__.py` in Task 1 only.

Every task ends with the same checks: `uv run ruff check .`, `uv run pytest -q` (expect `225 passed`) and
`rg -n "^\s*(import|from) (<m1>|<m2>)\b" -g '*.py' -g '!.venv' -g '!.history'` (expect no output).
Commit with the eval `commit` helper (`commit.draft()`, then `take` the moved, rewritten and new `__init__.py` paths, nothing else); the moves are plain `mv`, so git detects the renames.

---

### Task 1: `index` package

**Files:**
- Create: `cost_audit/__init__.py`, `cost_audit/index/__init__.py`, `tests/index/` (moved tests)
- Move: `rag.py`, `chunking.py`, `store.py`, `search.py`, `versions.py` into `cost_audit/index/`; `test_build.py`, `test_search.py`, `test_store.py`, `test_versions.py` into `tests/index/`
- Modify: every importer found by the rewrite (`routing.py`, `coverage.py`, `eval.py`, `api.py`, `mcp_server.py`, `tests/conftest.py`, `tests/helpers.py`, several tests); `cost_audit/index/rag.py` command strings; `tests/index/test_versions.py` fixture path

**Interfaces:**
- Produces: `cost_audit.index.{rag,chunking,store,search,versions}` with unchanged contents; later tasks import them as `from cost_audit.index import store` or `from cost_audit.index.search import Hit`.

- [ ] **Step 1: Create the branch and confirm the baseline**

Run: `git switch -c restructure-packages && docker compose up -d db && uv run pytest -q`
Expected: `225 passed`.

- [ ] **Step 2: Move and rewrite** per the Common procedure with `<package>` = `index`, modules `rag|chunking|store|search|versions`, and `touch cost_audit/__init__.py`.

- [ ] **Step 3: Fix the strings in `rag.py`**: the module docstring lines `uv run python rag.py build` / `rag.py search` become `uv run python -m cost_audit.index.rag build` / `... search`; the `SystemExit("... run `uv run python rag.py build` first")` message becomes `uv run python -m cost_audit.index.rag build`.

- [ ] **Step 4: Fix the fixture path in `tests/index/test_versions.py`**: `Path(__file__).parent / "fixtures"` becomes `Path(__file__).parents[1] / "fixtures"`.

- [ ] **Step 5: Run the common checks, then the subfolder alone**

Run: `uv run pytest tests/index -q` (a test run from one subfolder must still import `helpers`) and `uv run pytest tests/index/test_versions.py -q`.
Expected: all pass.

- [ ] **Step 6: Commit** with message `refactor: move the index modules into cost_audit/index`.

### Task 2: `finder` package

**Files:**
- Create: `cost_audit/finder/__init__.py`
- Move: `models.py`, `routing.py`, `routing_rules.yaml`, `judge.py`, `pipeline.py` into `cost_audit/finder/`; `test_routing.py`, `test_judge.py`, `test_pipeline.py` into `tests/finder/`
- Modify: every importer found by the rewrite

**Interfaces:**
- Consumes: `cost_audit.index` from Task 1.
- Produces: `cost_audit.finder.{models,routing,judge,pipeline}`; `routing.RULES_PATH` still resolves `routing_rules.yaml` beside it (`Path(__file__).with_name`), unedited.

- [ ] **Step 1: Move and rewrite** per the Common procedure, modules `models|routing|judge|pipeline`; also `mv routing_rules.yaml cost_audit/finder/`.
- [ ] **Step 2: Run the common checks.** `tests/test_coverage.py::*` (still at `tests/`) loads `load_rules()` from the moved yaml, so a missed `routing_rules.yaml` fails there.
- [ ] **Step 3: Commit** with message `refactor: move the finder modules into cost_audit/finder`.

### Task 3: `ingest` package

**Files:**
- Create: `cost_audit/ingest/__init__.py`
- Move: `crawl.py`, `fetch.py`, `convert.py`, `corpus.py` into `cost_audit/ingest/`; `test_crawl.py`, `test_crawl_history.py` into `tests/ingest/`
- Modify: every importer found by the rewrite; `cost_audit/ingest/crawl.py` command string

- [ ] **Step 1: Move and rewrite** per the Common procedure, modules `crawl|fetch|convert|corpus`.
- [ ] **Step 2: Fix the string in `crawl.py`**: `uv run python crawl.py --history ...` in the docstring becomes `uv run python -m cost_audit.ingest.crawl --history ...`. The `Path("sources/seeds.yaml")` and `Path("corpus")` defaults stay.
- [ ] **Step 3: Run the common checks.**
- [ ] **Step 4: Commit** with message `refactor: move the ingest modules into cost_audit/ingest`.

### Task 4: `interfaces` package

**Files:**
- Create: `cost_audit/interfaces/__init__.py`
- Move: `api.py`, `mcp_server.py` into `cost_audit/interfaces/`; `test_api.py`, `test_mcp_server.py` into `tests/interfaces/`
- Modify: every importer found by the rewrite; command strings in both modules; `tests/interfaces/test_mcp_server.py` string target

- [ ] **Step 1: Move and rewrite** per the Common procedure, modules `api|mcp_server`.
- [ ] **Step 2: Fix the strings.** `api.py`: docstring `uv run python api.py` becomes `uv run python -m cost_audit.interfaces.api`; the two `rag.py build` `SystemExit` messages in `api.py` and `mcp_server.py` become `uv run python -m cost_audit.index.rag build`; `mcp_server.py` docstring `claude mcp add ... python mcp_server.py` becomes `... python -m cost_audit.interfaces.mcp_server`.
- [ ] **Step 3: Fix the string target** in `tests/interfaces/test_mcp_server.py`: `monkeypatch.setattr("mcp_server.find_candidates", ...)` becomes `monkeypatch.setattr("cost_audit.interfaces.mcp_server.find_candidates", ...)`.
- [ ] **Step 4: Run the common checks.**
- [ ] **Step 5: Commit** with message `refactor: move the api and mcp server into cost_audit/interfaces`.

### Task 5: `evaluation` package

**Files:**
- Create: `cost_audit/evaluation/__init__.py`
- Move: `adapters.py`, `eval.py`, `coverage.py` into `cost_audit/evaluation/`; `test_adapters.py`, `test_eval.py`, `test_coverage.py` into `tests/evaluation/`
- Modify: every importer found by the rewrite (`eval.py` imports `coverage` and `adapters` inside functions); command strings; `tests/evaluation/test_adapters.py` fixture paths

- [ ] **Step 1: Move and rewrite** per the Common procedure, modules `adapters|eval|coverage`.
- [ ] **Step 2: Fix the strings.** `eval.py` docstring lines `uv run python eval.py gate|report ...` become `uv run python -m cost_audit.evaluation.eval gate|report ...`; `coverage.py` docstring `uv run python coverage.py ...` becomes `uv run python -m cost_audit.evaluation.coverage ...`. `GGH_CSV = Path("data/ggh_output/...")` stays.
- [ ] **Step 3: Fix the fixture paths** in `tests/evaluation/test_adapters.py` (`FIXTURE` and `ADYEN`): `Path(__file__).parent / "fixtures"` becomes `Path(__file__).parents[1] / "fixtures"`.
- [ ] **Step 4: Run the common checks.** After this step the repo root holds no `.py` file: `ls *.py` prints `No such file`.
- [ ] **Step 5: Commit** with message `refactor: move the evaluation modules into cost_audit/evaluation`.

### Task 6: Docs and end-to-end verification

**Files:**
- Modify: `README.md` (every `uv run python X.py` and `claude mcp add ... mcp_server.py` command; the Layout block), `docs/manual-downloads.md` (six command mentions)
- Create (throwaway, delete before finishing): `/tmp/check_imports.py`

- [ ] **Step 1: Rewrite the commands** in both docs with the mapping `python crawl.py` to `python -m cost_audit.ingest.crawl`, `rag.py` to `-m cost_audit.index.rag`, `api.py` to `-m cost_audit.interfaces.api`, `mcp_server.py` to `-m cost_audit.interfaces.mcp_server`, `coverage.py` to `-m cost_audit.evaluation.coverage`, `eval.py` to `-m cost_audit.evaluation.eval`. Prose that names a file (`store.py`, `routing.py`) stays.
- [ ] **Step 2: Rewrite the README Layout block** as one line per package folder, keeping the existing one-line descriptions, in this order: `sources/seeds.yaml`, `cost_audit/ingest/`, `cost_audit/index/`, `cost_audit/finder/` (including `routing_rules.yaml`), `cost_audit/interfaces/`, `cost_audit/evaluation/`, then the unchanged `docker-compose.yml`, `corpus/...` and `tests/` lines; `tests/` now says it mirrors the packages.
- [ ] **Step 3: Write and run the import-resolution check** (Review Focus 1). `/tmp/check_imports.py` walks every `*.py` under `cost_audit/` and `tests/` with `ast`, including imports nested in functions, and for each `import X` / `from X import Y` requires `importlib.util.find_spec(X)` to be non-`None`; for `X` starting with `cost_audit`, also that each `Y` is an attribute of the imported module or a submodule of the package. It prints each failure as `path:line: statement` and exits non-zero on any.

Run: `uv run python /tmp/check_imports.py`
Expected: no output, exit 0. A flat import left in a function body (for example `from rag import Embedder`) is reported.

- [ ] **Step 4: Check the entry points** (Review Focus 2).

Run: `for m in ingest.crawl index.rag evaluation.coverage evaluation.eval; do uv run python -m cost_audit.$m --help >/dev/null && echo "ok $m"; done`
Expected: four `ok` lines and no `RuntimeWarning`.

Run: `LLM_MODEL=x ANTHROPIC_API_KEY=x PORT=8765 uv run python -m cost_audit.interfaces.api & sleep 15; curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8765/healthz; kill %1; pkill -f cost_audit.interfaces.api`
Expected: `200` (port 8765, not 8000, which the user's server may hold; the dummy keys are never used by `/healthz`). If the process exits instead, report its error.

Run: `uv run python -c "import cost_audit.interfaces.mcp_server"`
Expected: no output.

- [ ] **Step 5: Check no old command remains**

Run: `rg -n "python (crawl|rag|api|mcp_server|coverage|eval)\.py" -g '!.venv' -g '!.history' -g '!docs/plans' -g '!docs/specs' -g '!corpus' .`
Expected: no output.

- [ ] **Step 6: Check the tree** (Review Focus 5)

Run: `git status --short`, `git diff --stat main -- docs/plans docs/specs` and `find .history corpus data -type f -newer docs/specs/2026-12-02-package-restructure-design.md`
Expected: status lists only `README.md` and `docs/manual-downloads.md` as modified plus the entries that were untracked on `main` (`corpus/raw`, `data/`, `.history/`, and so on); the diff and the `find` print nothing.

- [ ] **Step 7: Run the final checks**: `uv run ruff check .` (expect `All checks passed!`) and `uv run pytest -q` (expect `225 passed`); then `rm /tmp/check_imports.py`.
- [ ] **Step 8: Commit** with message `docs: update commands and layout for the cost_audit package`.
