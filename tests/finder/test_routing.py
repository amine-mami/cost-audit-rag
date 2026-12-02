from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest
from helpers import FakeEmbedder, seed, unit

from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import (
    GeographyClass,
    classify,
    find_candidates,
    load_rules,
    plan_searches,
)


def _txn(**overrides) -> Transaction:
    fields = {
        "rate_date": date(2026, 5, 1), "amount": "100", "currency": "EUR", "scheme": "visa", "segment": "consumer",
        "funding": "credit", "merchant_country": "FI", "issuer_country": "FI", "channel": "card_not_present",
    }
    fields.update(overrides)
    return Transaction(**fields)


@pytest.mark.parametrize("merchant,issuer,expected", [
    ("FI", "FI", "domestic"),
    ("FI", "DE", "intra_eea"),
    ("FI", "US", "inbound_inter_regional"),
    ("FI", "GB", "inbound_inter_regional"),  # a UK issuer is outside the EEA, never intra-EEA
    ("IE", "GB", "inbound_inter_regional"),
    ("GB", "IE", "uk_eea"),
    ("GB", "GB", "domestic"),
    ("GB", "US", "unknown"),
    ("US", "FI", "unknown"),
    ("US", "US", "domestic"),
    ("FI", None, "unknown"),
])
def test_classify(merchant, issuer, expected):
    assert classify(merchant, issuer) == expected


def test_every_region_member_is_a_two_letter_string():
    rules = load_rules()
    assert all(isinstance(c, str) and len(c) == 2 for c in rules.eea | rules.uk)
    assert {"NO", "IS", "LI"} <= rules.eea  # YAML reads an unquoted NO as false
    assert classify("NO", "FI") is GeographyClass.INTRA_EEA


def test_classify_returns_the_enum():
    assert classify("FI", "DE") is GeographyClass.INTRA_EEA


def test_plan_searches_is_empty_for_the_unknown_class():
    assert plan_searches(_txn(issuer_country=None), GeographyClass.UNKNOWN, load_rules()) == []


def test_domestic_rate_table_plan_is_strict_about_the_merchant_country():
    plans = plan_searches(_txn(scheme="mastercard"), GeographyClass.DOMESTIC, load_rules())
    rate = next(p for p in plans if p.role == "rate_table")
    assert rate.filters.countries == ("FI",) and rate.filters.doc_types == ("interchange",)
    assert set(rate.filters.schemes) == {"mastercard", "multi"} and rate.limit == 7


def test_domestic_cap_plans_follow_the_merchant_country():
    rules = load_rules()
    us = plan_searches(_txn(merchant_country="US", issuer_country="US"), GeographyClass.DOMESTIC, rules)
    assert [p.filters.source_ids for p in us if p.role == "regulatory_cap"] == [("fed-regulation-ii",)]
    fi = plan_searches(_txn(), GeographyClass.DOMESTIC, rules)
    assert [p.filters.source_ids for p in fi if p.role == "regulatory_cap"] == [("eu-ifr",)]
    assert all(p.limit == 3 for p in fi if p.role == "regulatory_cap")
    gb = plan_searches(_txn(merchant_country="GB", issuer_country="GB"), GeographyClass.DOMESTIC, rules)
    assert [p for p in gb if p.role == "regulatory_cap"] == []


def test_intra_eea_plans_target_the_scheme_family():
    rules = load_rules()
    visa = plan_searches(_txn(issuer_country="DE"), GeographyClass.INTRA_EEA, rules)
    assert next(p for p in visa if p.role == "rate_table").filters.family_keys == ("visa:visa-europe:intra_eea:-",)
    mc = plan_searches(_txn(scheme="mastercard", issuer_country="DE"), GeographyClass.INTRA_EEA, rules)
    assert next(p for p in mc if p.role == "rate_table").filters.family_keys == ("mastercard:mastercard-europe:intra_eea:-",)


def test_inbound_plans_are_rate_tables_only():
    # the PSR's UK-EEA cap concerns payments to UK merchants with EEA cards, not UK cards at EEA merchants
    rules = load_rules()
    for issuer in ("GB", "US"):
        plans = plan_searches(_txn(issuer_country=issuer), GeographyClass.INBOUND_INTER_REGIONAL, rules)
        assert [p.role for p in plans] == ["rate_table"]


def test_uk_eea_has_only_a_regulatory_cap_plan():
    plans = plan_searches(_txn(merchant_country="GB", issuer_country="IE"), GeographyClass.UK_EEA, load_rules())
    assert [p.role for p in plans] == ["regulatory_cap"]


def test_rules_reference_only_sources_in_the_manifest():
    manifest = Path("corpus/manifest.jsonl")
    if not manifest.exists():
        pytest.skip("no corpus manifest")
    known = {json.loads(line)["source_id"] for line in manifest.read_text().splitlines()}
    rules = load_rules()
    referenced = set()
    for geography in GeographyClass:
        for scheme in ("visa", "mastercard"):
            for issuer in ("DE", "GB", "US", "FI"):
                txn = _txn(scheme=scheme, issuer_country=issuer)
                for merchant in ("FI", "US", "GB"):
                    for plan in plan_searches(txn.model_copy(update={"merchant_country": merchant}), geography, rules):
                        referenced.update(plan.filters.source_ids or ())
                        referenced.update(key.split(":")[1] for key in plan.filters.family_keys or ())
    assert referenced and referenced <= known


def _seed_fi_visa(pg, **chunk_fields):
    seed(pg, "fi", text="Visa Consumer Credit | Card-Not-Present | 1.15%", vector=unit(0),
         valid_from=date(2026, 1, 24), valid_from_basis="table", heading="Finland",
         doc={"source_id": "visa-europe", "scheme": "visa", "doc_type": "interchange", "country_hint": ["FI"],
              "family_key": "visa:visa-europe:domestic:FI"}, **chunk_fields)


def test_find_candidates_domestic_visa_fi_returns_the_finland_table_and_the_cap(pg):
    _seed_fi_visa(pg)
    seed(pg, "mc-fi", text="Mastercard Finland", vector=unit(1), valid_from=date(2025, 10, 1), heading="Finland",
         doc={"source_id": "mastercard-europe", "scheme": "mastercard", "country_hint": ["FI"],
              "family_key": "mastercard:mastercard-europe:domestic:FI"})
    seed(pg, "intra", text="Intra EEA table", vector=unit(2), valid_from=date(2016, 9, 1), heading="Intra",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": [], "family_key": "visa:visa-europe:intra_eea:-"})
    seed(pg, "ifr", text="Regulation caps consumer credit at 0.3%", vector=unit(3), heading="Article 4",
         doc={"source_id": "eu-ifr", "scheme": "multi", "doc_type": "regulation", "country_hint": []})
    result = find_candidates(pg, FakeEmbedder(), _txn())
    assert result.geography_class is GeographyClass.DOMESTIC and result.reason is None
    assert [(c.role, c.selected.hit.source_id) for c in result.candidates] == [
        ("rate_table", "visa-europe"), ("regulatory_cap", "eu-ifr")]
    assert result.candidates[0].selected.version_basis == "table_valid_from"
    assert result.candidates[1].selected.version_basis == "undated"


def test_find_candidates_no_version_in_force_when_the_date_precedes_every_table(pg):
    _seed_fi_visa(pg)
    result = find_candidates(pg, FakeEmbedder(), _txn(rate_date=date(2025, 12, 31)))
    assert (result.reason, result.candidates) == ("no_version_in_force", [])


def test_find_candidates_null_issuer_is_no_rule_with_a_warning(pg):
    _seed_fi_visa(pg)
    result = find_candidates(pg, FakeEmbedder(), _txn(issuer_country=None))
    assert (result.reason, result.candidates, result.plans) == ("no_rule", [], [])
    assert "issuer_country missing" in result.warnings


def test_find_candidates_unknown_class_is_no_rule_without_a_warning(pg):
    result = find_candidates(pg, FakeEmbedder(), _txn(merchant_country="GB", issuer_country="US"))
    assert result.reason == "no_rule" and result.warnings == []


def test_find_candidates_no_candidates_when_nothing_matches(pg):
    result = find_candidates(pg, FakeEmbedder(), _txn())
    assert (result.reason, result.candidates) == ("no_candidates", [])


def test_find_candidates_respects_the_per_role_limits(pg):
    for i in range(10):
        seed(pg, f"t{i}", text="interchange fee", vector=unit(i), valid_from=date(2026, 1, 1), heading=f"Table {i}",
             doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"],
                  "family_key": "visa:visa-europe:domestic:FI", "sha256": f"a{i}"})
    for i in range(5):
        seed(pg, f"c{i}", text="interchange fee cap", vector=unit(20 + i), valid_from=date(2026, 1, 1), heading=f"Art {i}",
             doc={"source_id": "eu-ifr", "scheme": "multi", "doc_type": "regulation", "country_hint": [],
                  "family_key": "multi:eu-ifr:other:-", "sha256": f"b{i}"})
    roles = [c.role for c in find_candidates(pg, FakeEmbedder(), _txn()).candidates]
    assert roles.count("rate_table") == 7 and roles.count("regulatory_cap") == 3


def _seed_ifr(pg):
    seed(pg, "ifr", text="Regulation caps consumer credit at 0.3%", vector=unit(3), heading="Article 4",
         doc={"source_id": "eu-ifr", "scheme": "multi", "doc_type": "regulation", "country_hint": [],
              "snapshot_at": datetime(2024, 4, 20)})


def test_a_regulation_in_force_does_not_hide_no_version_in_force(pg):
    _seed_fi_visa(pg)
    _seed_ifr(pg)
    result = find_candidates(pg, FakeEmbedder(), _txn(rate_date=date(2025, 12, 31)))
    assert (result.reason, result.candidates) == ("no_version_in_force", [])


def test_a_regulation_does_not_hide_no_candidates_either(pg):
    _seed_ifr(pg)
    assert find_candidates(pg, FakeEmbedder(), _txn()).reason == "no_candidates"


def test_uk_eea_is_judged_on_its_regulatory_cap_search(pg):
    seed(pg, "psr", text="UK-EEA cap on card-not-present", vector=unit(0), heading="Remedy",
         valid_from=date(2025, 11, 21), valid_from_basis="table",
         doc={"source_id": "uk-psr-cross-border-cap-consultation", "scheme": "multi", "doc_type": "regulation",
              "country_hint": ["GB"]})
    txn = _txn(merchant_country="GB", issuer_country="IE", currency="GBP")
    assert [c.role for c in find_candidates(pg, FakeEmbedder(), txn).candidates] == ["regulatory_cap"]
    early = find_candidates(pg, FakeEmbedder(), txn.model_copy(update={"rate_date": date(2025, 1, 1)}))
    assert (early.reason, early.candidates) == ("no_version_in_force", [])
