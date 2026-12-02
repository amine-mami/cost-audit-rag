from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

from helpers import seed, unit

from cost_audit.evaluation.coverage import coverage_matrix, covered, status_on
from cost_audit.finder.routing import load_rules
from cost_audit.index.search import Filters

MONTHS = ["2025-12", "2026-01", "2026-02"]


def _fi_visa(pg, **chunk_fields):
    seed(pg, "fi", text="Visa Finland | 1.15%", vector=unit(0), heading="Finland",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"], "family_key": "visa:visa-europe:domestic:FI"},
         **chunk_fields)


def _row(rows, scheme, geography, country):
    return next(r for r in rows if (r.scheme, r.geography_class, r.merchant_country) == (scheme, geography, country))


def test_status_uses_the_table_date_then_the_snapshot_then_reports_undated(pg):
    seed(pg, "a", text="x", vector=unit(0), valid_from=date(2026, 1, 24), valid_from_basis="table",
         doc={"source_id": "a", "country_hint": ["FI"]})
    seed(pg, "b", text="x", vector=unit(1), doc={"source_id": "b", "country_hint": ["SE"], "snapshot_at": datetime(2026, 3, 1)})
    seed(pg, "c", text="x", vector=unit(2), doc={"source_id": "c", "country_hint": ["NO"]})
    assert status_on(pg, Filters(countries=("FI",)), date(2026, 1, 23)) == "GAP"
    assert status_on(pg, Filters(countries=("FI",)), date(2026, 1, 24)) == "ok"
    assert status_on(pg, Filters(countries=("SE",)), date(2026, 2, 1)) == "GAP"
    assert status_on(pg, Filters(countries=("SE",)), date(2026, 4, 1)) == "ok"
    assert status_on(pg, Filters(countries=("NO",)), date(2026, 4, 1)) == "undated"
    assert status_on(pg, Filters(countries=("DK",)), date(2026, 4, 1)) == "GAP"
    assert covered(pg, Filters(countries=("FI",)), date(2026, 2, 1)) and not covered(pg, Filters(countries=("NO",)), date(2026, 2, 1))


def test_confidential_documents_do_not_count_as_coverage(pg):
    seed(pg, "x", text="x", vector=unit(0), valid_from=date(2025, 1, 1),
         doc={"source_id": "x", "country_hint": ["FI"], "confidential": True})
    assert status_on(pg, Filters(countries=("FI",)), date(2026, 1, 1)) == "GAP"


def test_matrix_marks_months_before_the_first_table_as_gaps(pg):
    _fi_visa(pg, valid_from=date(2026, 1, 24), valid_from_basis="table")
    rows = coverage_matrix(pg, load_rules(), MONTHS)
    # the first day of a month must be covered, so January (table valid from the 24th) is still a gap
    assert _row(rows, "visa", "domestic", "FI").months == {"2025-12": "GAP", "2026-01": "GAP", "2026-02": "ok"}
    assert _row(rows, "mastercard", "domestic", "FI").months == dict.fromkeys(MONTHS, "GAP")


def test_matrix_reports_undated_coverage(pg):
    _fi_visa(pg)
    assert set(_row(coverage_matrix(pg, load_rules(), MONTHS), "visa", "domestic", "FI").months.values()) == {"undated"}


def test_matrix_rows_follow_the_classes_that_apply(pg):
    rows = coverage_matrix(pg, load_rules(), MONTHS)
    classes = {(r.geography_class, r.merchant_country) for r in rows if r.scheme == "visa"}
    assert {("domestic", "FI"), ("intra_eea", "FI"), ("inbound_inter_regional", "FI"), ("uk_eea", "GB"),
            ("domestic", "GB"), ("domestic", "US")} <= classes
    assert ("uk_eea", "FI") not in classes and ("intra_eea", "US") not in classes


def test_matrix_marks_a_class_without_a_rule_as_a_rule_gap(pg):
    rules = load_rules()
    without_inbound = replace(rules, classes={k: v for k, v in rules.classes.items() if k != "inbound_inter_regional"})
    rows = coverage_matrix(pg, without_inbound, MONTHS)
    assert set(_row(rows, "visa", "inbound_inter_regional", "FI").months.values()) == {"GAP (rule)"}


def test_matrix_marks_a_country_without_documents_as_no_public_source(pg):
    rows = coverage_matrix(pg, load_rules(), MONTHS)
    assert set(_row(rows, "visa", "domestic", "PH").months.values()) == {"no_public_source"}


def test_matrix_adds_countries_that_have_interchange_documents(pg):
    seed(pg, "co", text="x", vector=unit(0), valid_from=date(2026, 1, 1), valid_from_basis="table",
         doc={"source_id": "visa-colombia", "scheme": "visa", "country_hint": ["CO"]})
    rows = coverage_matrix(pg, load_rules(), MONTHS)
    assert _row(rows, "visa", "domestic", "CO").months == {"2025-12": "GAP", "2026-01": "ok", "2026-02": "ok"}
    assert _row(rows, "mastercard", "domestic", "CO").months == dict.fromkeys(MONTHS, "GAP")


def test_matrix_marks_inbound_inter_regional_outside_the_eea_as_a_rule_gap(pg):
    rows = coverage_matrix(pg, load_rules(), MONTHS)
    for country in ("AU", "CA", "CO", "BR", "GB", "US", "CH"):
        for scheme in ("visa", "mastercard"):
            assert set(_row(rows, scheme, "inbound_inter_regional", country).months.values()) == {"GAP (rule)"}, country
