from __future__ import annotations

import asyncio
from datetime import date

import pytest
from helpers import FakeEmbedder, hit, seed, unit
from mcp.server.mcpserver.exceptions import ToolError

from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import Candidate, CandidateResult, GeographyClass
from cost_audit.index import store
from cost_audit.index.versions import Selected
from cost_audit.interfaces.mcp_server import candidates_for, check_quotes, create_server

ROW = "|**Visa Consumer Credit**|Card-Not-Present|1.15%|"
TEXT = f"| Product | Channel | Fee |\n|---|---|---|\n{ROW}\n|**Visa Consumer Debit**|Card-Not-Present|0.55%|\n"
TXN = {
    "transaction_id": "TX-1", "rate_date": "2026-05-01", "amount": "100", "currency": "EUR", "scheme": "visa",
    "segment": "consumer", "funding": "credit", "merchant_country": "FI", "issuer_country": "FI",
    "channel": "card_not_present",
}


def _seed(pg, key="fi", text=TEXT, vector=0, **doc) -> int:
    seed(pg, key, text=text, vector=unit(vector), page_start=2, page_end=2, heading="Finland",
         valid_from=date(2026, 1, 24), valid_from_basis="table",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"], "title": "Finland table",
              "family_key": "visa:visa-europe:domestic:FI", **doc})
    pg.commit()
    return pg.execute("SELECT id FROM chunks WHERE doc_key = %s", (key,)).fetchone()[0]


def _candidates(pg, **overrides) -> dict:
    return candidates_for(Transaction(**{**TXN, **overrides}), con=pg, embedder=FakeEmbedder())


def test_candidates_carry_the_text_and_the_facts_the_reader_cites(pg):
    chunk_id = _seed(pg)
    result = _candidates(pg)
    assert (result["geography_class"], result["reason"], result["warnings"]) == ("domestic", None, [])
    [candidate] = result["candidates"]
    assert candidate == {
        "chunk_id": chunk_id, "role": "rate_table", "source_id": "visa-europe", "publisher": "Visa Europe",
        "title": "Finland table", "doc_type": "interchange", "page_start": 2, "page_end": 2, "heading": "Finland",
        "valid_from": "2026-01-24", "version_basis": "table_valid_from",
        "citation_url": "https://example.org/fi.pdf#page=2", "text": TEXT,
    }


def test_a_confidential_chunk_is_never_returned(pg):
    _seed(pg, confidential=True)
    result = _candidates(pg)
    assert result["candidates"] == [] and result["reason"] == "no_candidates"


def test_a_non_public_candidate_is_dropped_even_if_routing_returned_it(pg, monkeypatch):
    private = Candidate("rate_table", Selected(hit(confidential=True), None, "undated"))
    found = CandidateResult(GeographyClass.DOMESTIC, [], [private], None, [])
    monkeypatch.setattr("cost_audit.interfaces.mcp_server.find_candidates", lambda *args, **kwargs: found)
    result = _candidates(pg)
    assert result["candidates"] == [] and result["reason"] == "no_candidates"


def test_a_transaction_the_router_has_no_rule_for_returns_the_reason_and_no_candidates(pg):
    _seed(pg)
    result = _candidates(pg, issuer_country=None)
    assert (result["reason"], result["candidates"]) == ("no_rule", [])
    assert result["warnings"] == ["issuer_country missing"]


def test_check_quotes_accepts_verbatim_rows(pg):
    chunk_id = _seed(pg)
    assert check_quotes(chunk_id, [ROW, "Card-Not-Present|0.55%"], con=pg) == {"ok": True, "errors": []}


def test_check_quotes_rejects_a_paraphrase_and_a_number_cut_from_a_longer_one(pg):
    chunk_id = _seed(pg, text="| Visa Consumer Credit | CNP | 1.55% |\n")
    result = check_quotes(chunk_id, ["Visa consumer credit is 1.55 percent", "Visa Consumer Credit | CNP | 1.5"], con=pg)
    assert result["ok"] is False and len(result["errors"]) == 2
    assert all("not found in chunk" in error for error in result["errors"])


def test_check_quotes_treats_a_confidential_or_unknown_chunk_as_unknown(pg):
    secret = _seed(pg, key="secret", confidential=True)
    unknown = check_quotes(999999, [ROW], con=pg)
    assert unknown["ok"] is False and "is not a public chunk" in unknown["errors"][0]
    assert check_quotes(secret, [ROW], con=pg) == {"ok": False, "errors": [f"chunk_id {secret} is not a public chunk"]}


def test_check_quotes_needs_at_least_one_row(pg):
    chunk_id = _seed(pg)
    result = check_quotes(chunk_id, [], con=pg)
    assert result["ok"] is False


def _call(server, name, arguments):
    return asyncio.run(server.call_tool(name, arguments))


def test_the_server_exposes_two_tools_and_the_judge_rules(pg, pg_dsn):
    server = create_server(connect=lambda: store.connect(pg_dsn), embedder=FakeEmbedder())
    names = [tool.name for tool in asyncio.run(server.list_tools())]
    assert sorted(names) == ["check_quotes", "find_interchange_candidates"]
    assert "Never compute a fee" in server.instructions and "check_quotes" in server.instructions


def test_the_tools_run_end_to_end_through_the_server(pg, pg_dsn):
    chunk_id = _seed(pg)
    server = create_server(connect=lambda: store.connect(pg_dsn), embedder=FakeEmbedder())
    found = _call(server, "find_interchange_candidates", {"transaction": TXN}).structured_content
    assert [c["chunk_id"] for c in found["candidates"]] == [chunk_id]
    checked = _call(server, "check_quotes", {"chunk_id": chunk_id, "quoted_rows": [ROW]}).structured_content
    assert checked == {"ok": True, "errors": []}


def test_a_misspelt_transaction_field_is_an_error_not_a_null(pg, pg_dsn):
    server = create_server(connect=lambda: store.connect(pg_dsn), embedder=FakeEmbedder())
    bad = {**TXN, "issuer_contry": "FI"}
    with pytest.raises(ToolError):
        _call(server, "find_interchange_candidates", {"transaction": bad})
