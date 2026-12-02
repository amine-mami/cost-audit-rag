"""Which (scheme, geography class, merchant country, month) the corpus can price.

    uv run python -m cost_audit.evaluation.coverage [--from 2025-01] [--to 2026-12] [--csv docs/coverage.csv]

A cell is `ok` when a table valid on the first day of the month exists (its own "Valid from" date, else
the Wayback snapshot date), `undated` when only documents with no usable date exist, `GAP` when nothing
matches, `GAP (rule)` when routing_rules.yaml has no search for the class, and `no_public_source` when the
merchant country has no domestic interchange document at all."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg

from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import (
    GeographyClass,
    Rules,
    classify,
    load_rules,
    plan_searches,
)
from cost_audit.index.search import Filters, where_clause

SCHEMES = ("visa", "mastercard")
BASE_COUNTRIES = ("GB", "CH", "US")  # plus the EEA
AUDIT_COUNTRIES = ("PH", "BR", "CO", "CA", "AU")  # markets of the audit datasets, listed even without documents


def status_on(con: psycopg.Connection, filters: Filters, on: date) -> str:
    """`ok`, `undated` or `GAP` for the chunks matching `filters`, judged on the date `on`."""
    where, params = where_clause(filters)
    dated_ok, any_undated = con.execute(
        "SELECT bool_or(coalesce(c.valid_from, d.snapshot_at::date) <= %s), "
        "bool_or(coalesce(c.valid_from, d.snapshot_at::date) IS NULL) "
        f"FROM chunks c JOIN documents d USING (doc_key) WHERE {where}",
        [on, *params],
    ).fetchone()
    if dated_ok:
        return "ok"
    return "undated" if any_undated else "GAP"


def covered(con: psycopg.Connection, filters: Filters, on: date) -> bool:
    """True when a table with a known date <= `on` exists (`undated` coverage does not count)."""
    return status_on(con, filters, on) == "ok"


@dataclass(frozen=True)
class CoverageRow:
    scheme: str
    geography_class: str
    merchant_country: str
    months: dict[str, str]


def _classes_for(merchant: str, rules: Rules) -> list[tuple[GeographyClass, str]]:
    """The classes that apply to a merchant country, each with a representative issuer country."""
    classes = [(GeographyClass.DOMESTIC, merchant)]
    if merchant in rules.eea:
        classes += [
            (GeographyClass.INTRA_EEA, "FR" if merchant == "DE" else "DE"),
            (GeographyClass.INBOUND_INTER_REGIONAL, "US"),
        ]
    if merchant in rules.uk:
        classes.append((GeographyClass.UK_EEA, "IE"))
    if merchant not in rules.eea:  # foreign cards at a non-EEA merchant: no rule yet, so a gap to list
        classes.append((GeographyClass.INBOUND_INTER_REGIONAL, "GB" if merchant == "US" else "US"))
    return classes


def _countries_with_documents(con: psycopg.Connection) -> dict[str, set[str]]:
    """merchant country -> schemes that have an interchange document tagged with it."""
    rows = con.execute(
        "SELECT unnest(country_hint), scheme FROM documents WHERE doc_type = 'interchange' AND NOT confidential"
    ).fetchall()
    result: dict[str, set[str]] = {}
    for country, scheme in rows:
        result.setdefault(country, set()).add(scheme)
    return result


def coverage_matrix(con: psycopg.Connection, rules: Rules, months: list[str]) -> list[CoverageRow]:
    documented = _countries_with_documents(con)
    countries = sorted({*rules.eea, *BASE_COUNTRIES, *AUDIT_COUNTRIES, *documented})
    starts = {m: date(int(m[:4]), int(m[5:7]), 1) for m in months}
    rows = []
    for scheme in SCHEMES:
        for merchant in countries:
            for geography, issuer in _classes_for(merchant, rules):
                if geography is GeographyClass.DOMESTIC and merchant not in documented:
                    rows.append(CoverageRow(scheme, geography.value, merchant, dict.fromkeys(months, "no_public_source")))
                    continue
                txn = Transaction(rate_date=date(2026, 1, 1), amount=Decimal(1), currency="EUR", scheme=scheme,
                                  merchant_country=merchant, issuer_country=issuer)
                # inbound inter-regional at a non-EEA merchant classifies as unknown: no plans, a rule gap
                plans = plan_searches(txn, geography, rules) if classify(merchant, issuer, rules) is geography else []
                if not plans:
                    cells = dict.fromkeys(months, "GAP (rule)")
                else:
                    primary = next((p for p in plans if p.role == "rate_table"), plans[0])
                    cells = {m: status_on(con, primary.filters, starts[m]) for m in months}
                rows.append(CoverageRow(scheme, geography.value, merchant, cells))
    return rows


def _months(first: str, last: str) -> list[str]:
    year, month = int(first[:4]), int(first[5:7])
    months = []
    while f"{year:04d}-{month:02d}" <= last:
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="first", default="2025-01")
    parser.add_argument("--to", dest="last", default="2026-12")
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--dsn", help="Postgres URL; default $DATABASE_URL, else the local compose service")
    args = parser.parse_args()

    from cost_audit.index import store

    months = _months(args.first, args.last)
    rows = coverage_matrix(store.connect(args.dsn), load_rules(), months)
    symbol = {"ok": "+", "undated": "~", "GAP": ".", "GAP (rule)": "r", "no_public_source": "x"}
    print(f"months {months[0]} .. {months[-1]}   + ok   ~ undated   . GAP   r GAP (rule)   x no_public_source")
    for row in rows:
        line = "".join(symbol[row.months[m]] for m in months)
        print(f"{row.scheme:10} {row.geography_class:24} {row.merchant_country:3} {line}")
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["scheme", "geography_class", "merchant_country", *months])
            writer.writerows([r.scheme, r.geography_class, r.merchant_country, *(r.months[m] for m in months)] for r in rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
