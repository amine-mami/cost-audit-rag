from __future__ import annotations

from datetime import date
from decimal import Decimal

from cost_audit.evaluation.adapters import LabeledTransaction
from cost_audit.evaluation.eval import (
    GateFilters,
    gate_filters,
    gate_query,
    rate_in_text,
    run_gate,
)
from cost_audit.finder.models import Transaction


def _labeled(row: int, rate: float, **overrides) -> LabeledTransaction:
    fields = {
        "rate_date": date(2025, 3, 22), "amount": Decimal(100), "currency": "GBP", "scheme": "mastercard",
        "segment": "consumer", "funding": "credit", "product_label": "Mastercard Consumer Credit",
        "merchant_country": "GB", "issuer_country": "IE", "channel": "card_not_present",
    }
    fields.update(overrides)
    return LabeledTransaction(Transaction(**fields), rate, row)


def test_rate_in_text_matches_comma_and_dot_decimals():
    assert rate_in_text("| Mastercard Consumer Credit | Contactless | 0,30% |", 0.30)
    assert rate_in_text("| Credit | 1.50% |", 1.5)
    assert rate_in_text("| Credit | 1.5% |", 1.5)


def test_rate_in_text_rejects_neighbouring_numbers():
    assert not rate_in_text("| Credit | 11.50% |", 1.5)
    assert not rate_in_text("| Credit | 1.55% |", 1.5)
    assert not rate_in_text("| Credit | 1.505% |", 1.5)
    assert not rate_in_text("| Credit | 1.50 EUR |", 1.5)


def test_gate_filters_use_scheme_merchant_country_and_interchange_documents():
    assert gate_filters(_labeled(1, 1.5).transaction) == GateFilters("mastercard", "GB", ("interchange",))


def test_gate_query_mentions_product_channel_and_issuer():
    query = gate_query(_labeled(1, 1.5).transaction)
    for word in ("mastercard", "consumer", "credit", "Mastercard Consumer Credit", "card not present", "Ireland"):
        assert word in query


def test_run_gate_counts_hits_with_fake_search():
    labeled = [_labeled(1, 1.5), _labeled(2, 2.0)]

    def search(query: str, filters: GateFilters) -> list[str]:
        return ["| a | 1.50% |", "| b | 0.30% |"]

    result = run_gate(labeled, search)
    assert (result.hits, result.total, result.missed_rows) == (1, 2, [2])


def test_run_gate_skips_rows_without_a_charged_rate():
    result = run_gate([_labeled(1, 1.5), LabeledTransaction(_labeled(2, 1.5).transaction, None, 2)],
                      lambda q, f: ["1.50%"])
    assert (result.hits, result.total, result.missed_rows) == (1, 1, [])


def test_postgres_search_fn_applies_the_gate_filters(pg):
    from helpers import FakeEmbedder, seed, unit

    from cost_audit.evaluation.eval import postgres_search_fn

    seed(pg, "ok", text="Consumer credit | 1.50%", vector=unit(0),
         doc={"source_id": "ok", "scheme": "mastercard", "country_hint": ["GB"]})
    seed(pg, "wrong-scheme", text="Consumer credit | 1.50%", vector=unit(1),
         doc={"source_id": "ws", "scheme": "visa", "country_hint": ["GB"]})
    seed(pg, "wrong-type", text="Consumer credit | 1.50%", vector=unit(2),
         doc={"source_id": "wt", "scheme": "mastercard", "country_hint": ["GB"], "doc_type": "regulation"})
    search = postgres_search_fn(pg, FakeEmbedder())
    assert search("consumer credit", GateFilters("mastercard", "GB", ("interchange",))) == ["Consumer credit | 1.50%"]


def _seed_fi(pg):
    from helpers import seed, unit

    seed(pg, "fi", text="| Product | Fee |\n|---|---|\n|**Visa Consumer Credit**|Card-Not-Present|1.15%|\n", vector=unit(0),
         valid_from=date(2026, 1, 24), valid_from_basis="table", heading="Finland",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"], "family_key": "visa:visa-europe:domestic:FI"})
    return pg.execute("SELECT id FROM chunks").fetchone()[0]


def _fi(row: int, rate: float, **overrides) -> LabeledTransaction:
    fields = {"rate_date": date(2026, 5, 1), "scheme": "visa", "merchant_country": "FI", "issuer_country": "FI",
              "currency": "EUR", "segment": "consumer", "funding": "credit", "channel": "card_not_present"}
    fields.update(overrides)
    return _labeled(row, rate, **fields)


def test_report_counts_hits_and_reasons(pg):
    from helpers import FakeEmbedder

    from cost_audit.evaluation.eval import run_report

    _seed_fi(pg)
    labeled = [
        _fi(1, 1.15),                                   # table holds the charged rate
        _fi(2, 2.00),                                   # candidates found, rate not in them
        _fi(3, 1.15, rate_date=date(2025, 6, 1)),       # before the table
        _fi(4, 1.15, issuer_country=None),              # no routing rule
    ]
    report = run_report(labeled, pg, FakeEmbedder(), client=None)
    domestic = report.cells[("visa", "domestic")]
    assert (domestic.total, domestic.retrieval_hits, dict(domestic.no_source)) == (3, 1, {"no_version_in_force": 1})
    unknown = report.cells[("visa", "unknown")]
    assert (unknown.total, unknown.retrieval_hits, dict(unknown.no_source)) == (1, 0, {"no_rule": 1})


def test_report_restricts_to_covered_rows(pg):
    from helpers import FakeEmbedder

    from cost_audit.evaluation.eval import run_report

    _seed_fi(pg)
    labeled = [_fi(1, 1.15), _fi(2, 2.00), _fi(3, 1.15, rate_date=date(2025, 6, 1))]
    domestic = run_report(labeled, pg, FakeEmbedder(), client=None).cells[("visa", "domestic")]
    assert (domestic.covered_total, domestic.covered_retrieval_hits) == (2, 1)


def test_report_judged_hits_use_the_quoted_rows_and_count_every_row(pg):
    from helpers import FakeClient, FakeEmbedder

    from cost_audit.evaluation.eval import run_report

    chunk_id = _seed_fi(pg)
    row = "|**Visa Consumer Credit**|Card-Not-Present|1.15%|"
    answer = {"status": "found", "sections": [{"chunk_id": chunk_id, "quoted_rows": [row], "rationale": "r"}]}
    wrong = {"status": "found", "sections": [{"chunk_id": chunk_id, "quoted_rows": ["| Product | Fee |"], "rationale": "r"}]}
    abstain = {"status": "no_source", "reason": "no row for this product"}
    report = run_report([_fi(1, 1.15), _fi(2, 1.15), _fi(3, 1.15)], pg, FakeEmbedder(), client=FakeClient(answer, wrong, abstain))
    domestic = report.cells[("visa", "domestic")]
    assert (domestic.retrieval_hits, domestic.judged_hits, dict(domestic.no_source)) == (3, 1, {"not_in_candidates": 1})
    # retrieval hits, then judged hits over ALL rows (the abstaining row stays in the denominator), then no_source
    assert "| 3 | 3 (100%) | 1 (33%) | not_in_candidates: 1 |" in report.format()


def test_report_format_lists_each_scheme_and_class(pg):
    from helpers import FakeEmbedder

    from cost_audit.evaluation.eval import run_report

    _seed_fi(pg)
    text = run_report([_fi(1, 1.15), _fi(4, 1.15, issuer_country=None)], pg, FakeEmbedder(), None).format()
    assert "| visa | domestic | 1 | 1 (100%)" in text and "| visa | unknown | 1 | 0 (0%)" in text and "no_rule: 1" in text
