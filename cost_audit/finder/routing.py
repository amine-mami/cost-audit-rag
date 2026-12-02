"""From a transaction to the candidate sections the judge chooses from.

    classify          geography class of (merchant country, issuer country)
    plan_searches     the retrieval filters routing_rules.yaml assigns to that class
    find_candidates   classify, search each plan, keep the tables in force on the transaction's date
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

import pycountry
import yaml

from cost_audit.finder.models import Transaction
from cost_audit.index import search
from cost_audit.index.versions import Selected, select_in_force

RULES_PATH = Path(__file__).with_name("routing_rules.yaml")
LIMITS = {"rate_table": 7, "regulatory_cap": 3}
OVERFETCH = 8  # hits fetched per candidate kept: date selection drops older copies and other versions


class GeographyClass(StrEnum):
    DOMESTIC = "domestic"
    INTRA_EEA = "intra_eea"
    INBOUND_INTER_REGIONAL = "inbound_inter_regional"
    UK_EEA = "uk_eea"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Rules:
    eea: frozenset[str]
    uk: frozenset[str]
    classes: dict[str, dict]


def load_rules(path: Path = RULES_PATH) -> Rules:
    data = yaml.safe_load(path.read_text())
    return Rules(frozenset(data["regions"]["eea"]), frozenset(data["regions"]["uk"]), data["classes"])


@functools.cache
def _default_rules() -> Rules:
    return load_rules()


def classify(merchant_country: str, issuer_country: str | None, rules: Rules | None = None) -> GeographyClass:
    """A UK issuer at an EEA merchant is inbound inter-regional (the UK is outside the EEA), not intra-EEA."""
    rules = rules or _default_rules()
    if issuer_country is None:
        return GeographyClass.UNKNOWN
    if merchant_country == issuer_country:
        return GeographyClass.DOMESTIC
    if merchant_country in rules.eea and issuer_country in rules.eea:
        return GeographyClass.INTRA_EEA
    if merchant_country in rules.uk and issuer_country in rules.eea:
        return GeographyClass.UK_EEA
    if merchant_country in rules.eea:
        return GeographyClass.INBOUND_INTER_REGIONAL
    return GeographyClass.UNKNOWN


@dataclass(frozen=True)
class Plan:
    role: Literal["rate_table", "regulatory_cap"]
    filters: search.Filters
    limit: int


def _select(role_spec: dict | None, txn: Transaction, rules: Rules) -> dict | None:
    if not role_spec:
        return None
    if "any" in role_spec:
        return role_spec["any"]
    if txn.scheme in role_spec:
        return role_spec[txn.scheme]
    for selector, country in (("by_merchant", txn.merchant_country), ("by_issuer", txn.issuer_country)):
        if selector in role_spec and country:
            table = role_spec[selector]
            return table.get(country) or (table.get("EEA") if country in rules.eea else None)
    return None


def _filters(entry: dict, txn: Transaction) -> search.Filters:
    values = {"scheme": txn.scheme, "merchant": txn.merchant_country, "issuer": txn.issuer_country or ""}

    def field(name: str) -> tuple[str, ...] | None:
        raw = entry.get(name)
        return tuple(item.format(**values) for item in raw) if raw else None

    return search.Filters(
        schemes=field("schemes"), source_ids=field("source_ids"), doc_types=field("doc_types"),
        countries=field("countries"), family_keys=field("family_keys"), title_like=field("title_like"),
    )


def plan_searches(txn: Transaction, geo: GeographyClass, rules: Rules) -> list[Plan]:
    """One plan per role the class has a source for; empty means `no_rule`."""
    spec = rules.classes.get(geo.value)
    if not spec:
        return []
    plans = []
    for role, limit in LIMITS.items():
        entry = _select(spec.get(role), txn, rules)
        if entry:
            plans.append(Plan(role, _filters(entry, txn), limit))
    return plans


_GEOGRAPHY_WORDS = {
    GeographyClass.DOMESTIC: "domestic",
    GeographyClass.INTRA_EEA: "intra-EEA cross-border",
    GeographyClass.INBOUND_INTER_REGIONAL: "inbound interregional EEA",
    GeographyClass.UK_EEA: "UK EEA cross-border",
}


def _country_name(code: str | None) -> str | None:
    country = pycountry.countries.get(alpha_2=code) if code else None
    return country.name if country else code


def build_query(txn: Transaction, geo: GeographyClass) -> str:
    channel = {"card_not_present": "card not present ecommerce", "card_present": "card present point of sale"}
    words = [
        txn.scheme, txn.segment, txn.funding, txn.product_label, channel.get(txn.channel), "interchange fee",
        _GEOGRAPHY_WORDS.get(geo), _country_name(txn.merchant_country), _country_name(txn.issuer_country),
    ]
    return " ".join(w for w in words if w and w != "unknown")


@dataclass(frozen=True)
class Candidate:
    role: str
    selected: Selected


@dataclass(frozen=True)
class CandidateResult:
    geography_class: GeographyClass
    plans: list[Plan]
    candidates: list[Candidate]
    reason: str | None  # no_rule | no_candidates | no_version_in_force | None
    warnings: list[str]


def find_candidates(con, embedder, txn: Transaction, rules: Rules | None = None) -> CandidateResult:
    rules = rules or _default_rules()
    geography = classify(txn.merchant_country, txn.issuer_country, rules)
    warnings = ["issuer_country missing"] if txn.issuer_country is None else []
    plans = plan_searches(txn, geography, rules)
    if not plans:
        return CandidateResult(geography, [], [], "no_rule", warnings)

    query = build_query(txn, geography)
    vector = embedder.query(query)
    found: dict[str, int] = {}
    kept: dict[str, list[Candidate]] = {}
    for plan in plans:
        hits = search.search(con, query, vector, plan.filters, plan.limit * OVERFETCH)
        found[plan.role] = found.get(plan.role, 0) + len(hits)
        kept.setdefault(plan.role, []).extend(
            Candidate(plan.role, selected) for selected in select_in_force(hits, txn.rate_date)[: plan.limit]
        )
    # The rate table decides: a regulation in force must not stand in for a table that does not exist yet.
    primary = "rate_table" if "rate_table" in found else plans[0].role
    if not kept[primary]:
        reason = "no_version_in_force" if found[primary] else "no_candidates"
        return CandidateResult(geography, plans, [], reason, warnings)
    return CandidateResult(geography, plans, [c for role_candidates in kept.values() for c in role_candidates], None, warnings)
