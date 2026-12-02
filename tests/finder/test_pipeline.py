from __future__ import annotations

from datetime import date

import pytest
from helpers import FakeClient, FakeEmbedder, seed, unit

from cost_audit.finder.judge import LLMUnavailable
from cost_audit.finder.models import Transaction
from cost_audit.finder.pipeline import sources_for

ROW = "|**Visa Consumer Credit**|Card-Not-Present|1.15%|"


def _txn(**overrides) -> Transaction:
    fields = {
        "transaction_id": "TX-1", "rate_date": date(2026, 5, 1), "amount": "100", "currency": "EUR", "scheme": "visa",
        "segment": "consumer", "funding": "credit", "merchant_country": "FI", "issuer_country": "FI",
        "channel": "card_not_present",
    }
    fields.update(overrides)
    return Transaction(**fields)


def _seed_finland(pg, **chunk_fields) -> int:
    seed(pg, "fi", text=f"| Product | Fee |\n|---|---|\n{ROW}\n", vector=unit(0), page_start=2, heading="Finland",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"], "title": "Finland table",
              "family_key": "visa:visa-europe:domestic:FI"}, **chunk_fields)
    return pg.execute("SELECT id FROM chunks").fetchone()[0]


def _answer(chunk_id: int, quote: str = ROW) -> dict:
    return {"status": "found", "sections": [{"chunk_id": chunk_id, "quoted_rows": [quote], "rationale": "Finland domestic"}]}


def _run(pg, txn, client):
    return sources_for(txn, con=pg, embedder=FakeEmbedder(), client=client)


def test_found_response_cites_the_selected_chunk(pg):
    chunk_id = _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    response = _run(pg, _txn(), FakeClient(_answer(chunk_id)))
    assert (response.status, response.reason, response.transaction_id) == ("found", None, "TX-1")
    section = response.sections[0]
    assert (section.role, section.source_id, section.page_start, section.heading) == ("rate_table", "visa-europe", 2, "Finland")
    assert section.citation_url.endswith("#page=2") and section.quoted_rows == [ROW]
    assert (section.valid_from, section.version_basis) == (date(2026, 1, 24), "table_valid_from")
    assert response.geography_class == "domestic" and response.warnings == []
    assert {"role": "rate_table", "schemes": ["visa", "multi"], "doc_types": ["interchange"], "countries": ["FI"]} in response.filters


def test_undated_section_adds_a_warning(pg):
    chunk_id = _seed_finland(pg)
    response = _run(pg, _txn(), FakeClient(_answer(chunk_id)))
    assert response.status == "found" and response.sections[0].version_basis == "undated"
    assert any("Finland table" in w and "validity date unknown" in w for w in response.warnings)


def test_null_issuer_is_no_rule_and_makes_no_llm_call(pg):
    _seed_finland(pg)
    client = FakeClient()
    response = _run(pg, _txn(issuer_country=None), client)
    assert (response.status, response.reason, response.sections, client.prompts) == ("no_source", "no_rule", [], [])
    assert "issuer_country missing" in response.warnings


def test_rate_date_before_every_table_is_no_version_in_force(pg):
    _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    client = FakeClient()
    response = _run(pg, _txn(rate_date=date(2025, 6, 1)), client)
    assert (response.status, response.reason, client.prompts) == ("no_source", "no_version_in_force", [])


def test_no_candidates_when_the_corpus_has_nothing(pg):
    assert _run(pg, _txn(), FakeClient()).reason == "no_candidates"


def test_judge_abstention_is_not_in_candidates(pg):
    _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    response = _run(pg, _txn(), FakeClient({"status": "no_source", "reason": "no commercial row"}))
    assert (response.status, response.reason, response.sections) == ("no_source", "not_in_candidates", [])


def test_unverifiable_quote_never_reaches_the_response(pg):
    chunk_id = _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    bad = _answer(chunk_id, quote="|**Visa Consumer Credit**|Card-Not-Present|0.10%|")
    response = _run(pg, _txn(), FakeClient(bad, bad))
    assert (response.status, response.reason, response.sections) == ("no_source", "judge_failed", [])


def test_llm_outage_propagates(pg):
    _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")

    class Down:
        def answer(self, system, user):
            raise LLMUnavailable("down")

    with pytest.raises(LLMUnavailable):
        _run(pg, _txn(), Down())


def test_no_version_in_force_is_reported_even_when_a_regulation_is_in_force_and_the_judge_is_not_called(pg):
    _seed_finland(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    seed(pg, "ifr", text="Regulation caps consumer credit at 0.3%", vector=unit(3), heading="Article 4",
         doc={"source_id": "eu-ifr", "scheme": "multi", "doc_type": "regulation", "country_hint": [],
              "snapshot_at": __import__("datetime").datetime(2024, 4, 20)})
    client = FakeClient()
    response = _run(pg, _txn(rate_date=date(2025, 6, 1)), client)
    assert (response.status, response.reason, response.sections, client.prompts) == ("no_source", "no_version_in_force", [], [])
