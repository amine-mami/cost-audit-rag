# Package restructure: design

Date: 2026-12-02. Status: awaiting approval.

## Intent

The repository has 17 modules flat at the root next to the data directories, and a flat `tests/`.
Amine wants the code grouped by responsibility so he can read it: open a folder and find the code that
belongs together. He is the only reader; this is not preparation for publishing or deployment.

A baseline commit of the flat layout exists (`d643d3ec99` on `main`, 225 tests passing, `ruff check`
clean), so a bad move can be reverted.

## Goals

- Every module lives in a package named for its responsibility; imports say where a name comes from.
- Tests mirror the package they cover.
- Behavior is unchanged: the same 225 tests pass, `ruff check .` stays clean, and every command still works
  under its new name.
- `README.md` and every command string in the code show the new commands and layout.

## Non-goals

- No change to what any function does. No renames of modules, functions or classes. No edits to docstring prose
  beyond command lines (module basenames stay, so "see `store.py`" remains true).
- `rag.py` is not split, although `api`, `mcp_server` and `eval` import `Embedder` from this CLI module.
  A follow-up could move it to `index/embedder.py`.
- No packaging: no `[build-system]`, no console scripts, no `src/` layout, no new dependency.
- `corpus/`, `data/`, `eval/`, `sources/`, `docs/` do not move. CLI defaults such as `Path("corpus")` and
  `Path("sources/seeds.yaml")` stay relative to the working directory, which must be the repo root as today.
- Dated records under `docs/plans/` and `docs/specs/` keep describing the layout of their day.

## Anti-goals

- A move that leaves a stale flat import behind, or one that only passes because a test never imports it.
- Moves that lose `git log --follow` history: each module is moved with its import edits only, so git still
  detects the rename.

## Approaches

1. **Top-level `cost_audit/` package, run with `python -m` (chosen).** `pyproject.toml` has no `[build-system]`
   and `pytest` already has `pythonpath = ["."]`, so nothing about installing or building changes.
2. `src/` layout with a build backend and console scripts: short commands (`cost-audit-crawl`), but it adds
   packaging machinery that an unpublished repo does not need.
3. Folders on `pythonpath` with flat imports: keeps module names colliding (`coverage` shadows the PyPI package)
   and hides the structure.

## Target layout

Dependencies point one way: `ingest` stands alone; `index` is a leaf; `finder` uses `index`; `interfaces` use
`finder` and `index`; `evaluation` uses all of them.

| New location | Was | Role |
|---|---|---|
| `cost_audit/ingest/` | `crawl.py`, `fetch.py`, `convert.py`, `corpus.py` | collect and convert publications into the on-disk corpus |
| `cost_audit/index/` | `rag.py`, `chunking.py`, `store.py`, `search.py`, `versions.py` | chunk, embed, store and search; which table was in force |
| `cost_audit/finder/` | `models.py`, `routing.py`, `routing_rules.yaml`, `judge.py`, `pipeline.py` | transaction in, cited sections out |
| `cost_audit/interfaces/` | `api.py`, `mcp_server.py` | HTTP API and MCP server over the finder |
| `cost_audit/evaluation/` | `adapters.py`, `eval.py`, `coverage.py` | transaction extracts, retrieval evaluation, coverage matrix |
| `tests/<package>/` | `tests/test_*.py` | mirrors the package (assignment below) |

Test assignment: `ingest` gets `test_crawl`, `test_crawl_history`; `index` gets `test_build`, `test_search`,
`test_store`, `test_versions`; `finder` gets `test_routing`, `test_judge`, `test_pipeline`; `interfaces` gets
`test_api`, `test_mcp_server`; `evaluation` gets `test_adapters`, `test_eval`, `test_coverage`.
`tests/conftest.py`, `tests/helpers.py` and `tests/fixtures/` stay at `tests/`.

## Decisions

Decided by Amine: the purpose (readability, for himself); option 1 and the grouping above; commands may
change; he re-registers the MCP server himself; baseline commit first.

My calls, open to correction:

- Package and subpackage `__init__.py` files are empty. Importing a package must not import its modules, so
  `python -m cost_audit.index.rag` runs without runpy's "found in sys.modules" warning.
- One import convention: absolute imports only. `import store` becomes `from cost_audit.index import store`
  (usage `store.x` unchanged); `from search import Hit` becomes `from cost_audit.index.search import Hit`.
  This includes imports inside functions (`api`, `mcp_server`, `eval`, `coverage`, tests) and string targets
  such as `monkeypatch.setattr("mcp_server.find_candidates", ...)`.
- New commands, run from the repo root:

  | Old | New |
  |---|---|
  | `python crawl.py` | `python -m cost_audit.ingest.crawl` |
  | `python rag.py` | `python -m cost_audit.index.rag` |
  | `python api.py` | `python -m cost_audit.interfaces.api` |
  | `python mcp_server.py` | `python -m cost_audit.interfaces.mcp_server` |
  | `python coverage.py` | `python -m cost_audit.evaluation.coverage` |
  | `python eval.py` | `python -m cost_audit.evaluation.eval` |

- `routing_rules.yaml` moves next to `routing.py`; `RULES_PATH = Path(__file__).with_name(...)` stays correct.
- Tests keep `from helpers import ...`: pytest's default import mode puts `tests/` (where `conftest.py` is) on
  `sys.path`, so helpers resolve from the subfolders without `__init__.py` files in `tests/`. Test basenames
  are unique, which that mode requires. The two fixture lookups that use `Path(__file__).parent / "fixtures"`
  (`test_adapters`, `test_versions`) become `Path(__file__).parents[1] / "fixtures"`.
- Strings that name the old commands change: three `SystemExit("... run `uv run python rag.py build` first")`
  messages, the module docstrings' command lines, `README.md` (commands and the Layout block) and
  `docs/manual-downloads.md`.
- Work runs on a new branch `restructure-packages` from `main`, one commit per subpackage so each commit is
  green on its own.

## Done means

- `uv run pytest -q` reports 225 passed; `uv run ruff check .` reports no findings.
- `grep` finds no flat import of a moved module (`import store`, `from judge import ...`) in `*.py` outside
  `.venv/` and `.history/`.
- `python -m cost_audit.ingest.crawl --help`, `...index.rag --help`, `...evaluation.coverage --help` and
  `...evaluation.eval --help` print their usage; `cost_audit.interfaces.api` answers `GET /healthz` with 200
  on a spare port; `cost_audit.interfaces.mcp_server` imports.
- `git status` shows only intended changes; `corpus/`, `data/`, `.history/` untouched.

## Left to the builder

The order of the per-subpackage commits, how the mechanical import rewrite is done (an AST rewrite, `ast_edit`
or by hand), and the exact wording of the updated README Layout block.
