"""MCP server: lets an MCP client (Claude Code) be the judge, so no LLM key is needed here.

    claude mcp add --transport stdio interchange -- uv run --directory <repo> python -m cost_audit.interfaces.mcp_server

Two tools. `find_interchange_candidates` routes one transaction and returns the candidate sections with
their text, exactly the public candidates `judge.py` would send to a model. `check_quotes` runs the same
verbatim check `judge.py` applies to a model's answer. Nothing here computes a fee.

Environment: DATABASE_URL."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
from mcp.server.mcpserver import MCPServer

from cost_audit.finder.judge import is_sendable, quote_errors, sendable
from cost_audit.finder.llm import SYSTEM_PROMPT
from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import Candidate, Rules, find_candidates
from cost_audit.index import search, store

INSTRUCTIONS = (
    SYSTEM_PROMPT
    + """

How to use the tools:
1. Call find_interchange_candidates with the transaction. It returns the candidate sections with their text.
2. Choose from the candidates by chunk_id, following the rules above.
3. Call check_quotes with the chunk_id and the rows you will quote. Fix the quotes and call it again until ok is true.
4. Answer with, for each chosen section: source, title, page, citation_url, valid_from (say when it is undated), the \
verified quoted rows, and one line on why they apply to this transaction. If nothing applies, say there is no source \
and why. Do not state or compute the fee."""
)


def _candidate(candidate: Candidate) -> dict[str, Any]:
    hit, selected = candidate.selected.hit, candidate.selected
    return {
        "chunk_id": hit.chunk_id, "role": candidate.role, "source_id": hit.source_id, "publisher": hit.publisher,
        "title": hit.title, "doc_type": hit.doc_type, "page_start": hit.page_start, "page_end": hit.page_end,
        "heading": hit.heading, "valid_from": selected.valid_from.isoformat() if selected.valid_from else None,
        "version_basis": selected.version_basis, "citation_url": hit.citation_url, "text": hit.text,
    }


def candidates_for(txn: Transaction, *, con: psycopg.Connection, embedder, rules: Rules | None = None) -> dict[str, Any]:
    result = find_candidates(con, embedder, txn, rules)
    usable = sendable(result.candidates)
    return {
        "geography_class": result.geography_class.value,
        "reason": result.reason or (None if usable else "no_candidates"),
        "warnings": result.warnings,
        "candidates": [_candidate(c) for c in usable],
    }


def check_quotes(chunk_id: int, quoted_rows: list[str], *, con: psycopg.Connection) -> dict[str, Any]:
    hit = search.get_chunk(con, chunk_id)
    if hit is None or not is_sendable(hit):
        return {"ok": False, "errors": [f"chunk_id {chunk_id} is not a public chunk"]}
    errors = quote_errors(chunk_id, hit.text, quoted_rows)
    return {"ok": not errors, "errors": errors}


def create_server(*, connect: Callable[[], psycopg.Connection], embedder) -> MCPServer:
    server = MCPServer("interchange-sources", instructions=INSTRUCTIONS)

    @server.tool(name="find_interchange_candidates")
    def find_interchange_candidates_tool(transaction: Transaction) -> dict[str, Any]:
        """Find the public interchange document sections that may define the fee rate or formula for one card
        transaction, in force on its rate_date. Returns the candidates with their full text, the geography class,
        and a reason when there is none (no_rule, no_candidates, no_version_in_force)."""
        con = connect()
        try:
            return candidates_for(transaction, con=con, embedder=embedder)
        finally:
            con.close()

    @server.tool(name="check_quotes")
    def check_quotes_tool(chunk_id: int, quoted_rows: list[str]) -> dict[str, Any]:
        """Check that every row in quoted_rows is copied verbatim from the chunk with this chunk_id: same words and
        numbers, starting and ending on whole words, numbers or cells. Returns ok and the errors to fix."""
        con = connect()
        try:
            return check_quotes(chunk_id, quoted_rows, con=con)
        finally:
            con.close()

    return server


def main() -> None:
    from cost_audit.index.embedder import Embedder

    con = store.connect()
    meta = store.get_meta(con)
    con.close()
    if "model" not in meta:
        raise SystemExit("the index is empty: run `uv run python -m cost_audit.index.rag build` first")
    create_server(connect=store.connect, embedder=Embedder(meta["model"])).run()


if __name__ == "__main__":
    main()
