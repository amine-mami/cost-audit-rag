"""Search CLI and index build entry point over the crawled corpus.

    uv run python -m cost_audit.index.rag build                       # index corpus/manifest.jsonl into Postgres
    uv run python -m cost_audit.index.rag search "query" [filters]    # hybrid keyword + vector search with citations

The index lives in Postgres with pgvector (`docker compose up -d db`, see store.py for the schema):
    documents   one row per manifest record
    chunks      Markdown chunks with page range, heading path, e5 vector and a full-text vector

Search (search.py) runs full-text and vector search separately and merges them with reciprocal
rank fusion: keywords catch exact terms (product names, "CNP", MCCs), vectors catch paraphrases
and Spanish or Portuguese wording.

Building (builder.py) is incremental: only manifest records not yet indexed are chunked and embedded;
records gone from the manifest are dropped. Changing the embedding model or builder.INDEX_VERSION
rebuilds everything.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from cost_audit.index import builder, search, store
from cost_audit.index.embedder import DEFAULT_MODEL, E5_MODELS, Embedder


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dsn", help="Postgres URL; default $DATABASE_URL, else the local compose service")
    commands = parser.add_subparsers(dest="command", required=True)

    build_cmd = commands.add_parser("build", help="index new manifest records")
    build_cmd.add_argument("--corpus", type=Path, default=Path("corpus"))
    build_cmd.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(E5_MODELS))

    search_cmd = commands.add_parser("search", help="hybrid search with citations")
    search_cmd.add_argument("query")
    search_cmd.add_argument("-k", type=int, default=8)
    search_cmd.add_argument("--scheme", choices=["visa", "mastercard", "multi"])
    search_cmd.add_argument("--country", help="ISO alpha-2; also keeps multi-country documents")
    search_cmd.add_argument("--doc-type", nargs="+", dest="doc_types",
                            choices=["interchange", "scheme_fee", "acquirer_fee", "regulation", "rulebook", "survey"])
    search_cmd.add_argument("--source", nargs="+", dest="sources", metavar="ID")
    search_cmd.add_argument("--json", action="store_true")
    return parser


def _print_hits(hits: list[search.Hit]) -> None:
    for number, hit in enumerate(hits, start=1):
        pages = f"p. {hit.page_start}" + (f"-{hit.page_end}" if hit.page_end != hit.page_start else "") if hit.page_start else "html"
        print(f"[{number}] {hit.title} ({hit.source_id}, {pages}) score={hit.score} bm25={hit.bm25_rank} vector={hit.vector_rank}")
        print(f"    {hit.citation_url}")
        if hit.heading:
            print(f"    § {hit.heading}")
        snippet = hit.text if len(hit.text) <= 700 else hit.text[:700] + " …"
        print("    " + snippet.replace("\n", "\n    ") + "\n")


def _search(args: argparse.Namespace) -> None:
    con = store.connect(args.dsn)
    meta = store.get_meta(con)
    if "model" not in meta:
        raise SystemExit("the index is empty: run `uv run python -m cost_audit.index.rag build` first")
    filters = search.Filters(
        schemes=(args.scheme,) if args.scheme else None, country=args.country,
        doc_types=tuple(args.doc_types) if args.doc_types else None,
        source_ids=tuple(args.sources) if args.sources else None,
    )
    hits = search.search(con, args.query, Embedder(meta["model"]).query(args.query), filters, args.k)
    if args.json:
        print(json.dumps([asdict(h) for h in hits], indent=2, ensure_ascii=False, default=str))
    else:
        _print_hits(hits)


def main() -> int:
    args = _build_parser().parse_args()
    if args.command == "build":
        builder.build(args.corpus, args.dsn, args.model)
    else:
        _search(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
