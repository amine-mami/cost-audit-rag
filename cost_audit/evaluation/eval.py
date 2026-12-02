"""Evaluation of retrieval against the interchange rate a transaction extract says was charged.

    uv run python -m cost_audit.evaluation.eval gate --ggh <csv> --out eval/gate_postgres.json
    uv run python -m cost_audit.evaluation.eval report --ggh <csv> [--judge]
    uv run python -m cost_audit.evaluation.eval report --adyen <csv> --merchant-country FI [--limit N] [--judge]

`gate` runs the retrieval layer alone (same scheme, country and document-type filters, all
versions, top 10, no date selection) over the GGH rows and counts the rows whose top chunks
contain a table cell equal to the charged rate.

`report` runs the whole path (routing, date selection, and with --judge the LLM) and counts, per scheme and
geography class, the rows whose candidate sections (retrieval) or quoted rows (judged) contain the charged
rate, and the rows each step answered `no_source`. "Covered" rows are those for which the corpus holds a
table with a known date on or before the transaction. A miss is not proof of an overcharge: the transaction
may be mispriced, or the rate may sit in a chunk the table splitting cut away."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pycountry

from cost_audit.evaluation.adapters import LabeledTransaction, load_adyen, load_ggh
from cost_audit.finder.models import Transaction

GGH_CSV = Path("data/ggh_output/Cost Modelling Data Extract - GGH Data Solutions - 2026-01-08 to 2026-01-26.csv")


@dataclass(frozen=True)
class GateFilters:
    scheme: str
    country: str
    doc_types: tuple[str, ...]


SearchFn = Callable[[str, GateFilters], list[str]]  # (query, filters) -> texts of the top 10 chunks


@dataclass(frozen=True)
class GateResult:
    hits: int
    total: int
    missed_rows: list[int]


def gate_filters(txn: Transaction) -> GateFilters:
    return GateFilters(txn.scheme, txn.merchant_country, ("interchange",))


def gate_query(txn: Transaction) -> str:
    country = pycountry.countries.get(alpha_2=txn.issuer_country) if txn.issuer_country else None
    channel = {"card_not_present": "card not present ecommerce", "card_present": "card present point of sale"}
    words = [
        txn.scheme, txn.segment, txn.funding, txn.product_label, channel.get(txn.channel), "interchange fee",
        country.name if country else txn.issuer_country,
    ]
    return " ".join(w for w in words if w and w != "unknown")


def rate_in_text(text: str, rate_pct: float) -> bool:
    """True when `text` holds a percentage cell equal to `rate_pct` at two decimals, with '.' or
    ',' as the decimal separator ('1.50%', '1,5%'); '11.50%' and '1.505%' do not count."""
    whole, fraction = f"{rate_pct:.2f}".split(".")
    fractions = [fraction] + ([fraction[0]] if fraction.endswith("0") else [])
    alternatives = "|".join(f"{whole}[.,]{f}" for f in fractions)
    return re.search(rf"(?<![\d.,])(?:{alternatives})(?!\d)\s*%", text) is not None


def run_gate(labeled: list[LabeledTransaction], search: SearchFn) -> GateResult:
    hits, total, missed = 0, 0, []
    for item in labeled:
        if item.charged_rate_pct is None:
            continue
        total += 1
        texts = search(gate_query(item.transaction), gate_filters(item.transaction))
        if any(rate_in_text(text, item.charged_rate_pct) for text in texts):
            hits += 1
        else:
            missed.append(item.source_row)
    return GateResult(hits, total, missed)


def postgres_search_fn(con, embedder) -> SearchFn:
    from cost_audit.index.search import Filters, search

    def run(query: str, gate: GateFilters) -> list[str]:
        filters = Filters(schemes=(gate.scheme,), country=gate.country, doc_types=gate.doc_types)
        return [hit.text for hit in search(con, query, embedder.query(query), filters, 10)]

    return run


@dataclass
class CellStats:
    total: int = 0
    retrieval_hits: int = 0
    judged_hits: int = 0
    no_source: Counter = field(default_factory=Counter)
    covered_total: int = 0
    covered_retrieval_hits: int = 0
    covered_judged_hits: int = 0


@dataclass
class Report:
    cells: dict[tuple[str, str], CellStats]
    judged: bool

    def format(self) -> str:
        def share(hits: int, total: int) -> str:
            return f"{hits} ({round(100 * hits / total)}%)" if total else "-"

        header = ("| scheme | class | rows | retrieval hits | judged hits | no_source | covered rows "
                  "| covered retrieval hits | covered judged hits |")
        lines = [header, "|" + "---|" * 9]
        for (scheme, geography), c in sorted(self.cells.items()):
            reasons = ", ".join(f"{reason}: {n}" for reason, n in sorted(c.no_source.items())) or "-"
            judged = share(c.judged_hits, c.total) if self.judged else "-"
            covered_judged = share(c.covered_judged_hits, c.covered_total) if self.judged else "-"
            lines.append(
                f"| {scheme} | {geography} | {c.total} | {share(c.retrieval_hits, c.total)} | {judged} | {reasons} "
                f"| {c.covered_total} | {share(c.covered_retrieval_hits, c.covered_total)} | {covered_judged} |"
            )
        return "\n".join(lines)


def run_report(labeled: list[LabeledTransaction], con, embedder, client) -> Report:
    from cost_audit.evaluation.coverage import covered
    from cost_audit.finder.judge import judge
    from cost_audit.finder.routing import find_candidates

    cells: dict[tuple[str, str], CellStats] = {}
    for item in labeled:
        if item.charged_rate_pct is None:
            continue
        txn, rate = item.transaction, item.charged_rate_pct
        result = find_candidates(con, embedder, txn)
        stats = cells.setdefault((txn.scheme, result.geography_class.value), CellStats())
        stats.total += 1
        primary = next((p for p in result.plans if p.role == "rate_table"), result.plans[0] if result.plans else None)
        is_covered = primary is not None and covered(con, primary.filters, txn.rate_date)
        stats.covered_total += is_covered
        if result.reason:
            stats.no_source[result.reason] += 1
            continue
        hit = any(rate_in_text(c.selected.hit.text, rate) for c in result.candidates)
        stats.retrieval_hits += hit
        stats.covered_retrieval_hits += hit and is_covered
        if client is None:
            continue
        judged = judge(txn, result.geography_class, result.candidates, client)
        if judged.status == "no_source":
            stats.no_source[judged.reason] += 1
            continue
        judged_hit = any(rate_in_text(q, rate) for section in judged.sections for q in section.quoted_rows)
        stats.judged_hits += judged_hit
        stats.covered_judged_hits += judged_hit and is_covered
    return Report(cells, judged=client is not None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    gate = commands.add_parser("gate", help="retrieval-only hit rate on the GGH rows")
    gate.add_argument("--ggh", type=Path, default=GGH_CSV)
    gate.add_argument("--dsn", help="Postgres URL; default $DATABASE_URL, else the local compose service")
    gate.add_argument("--out", type=Path)
    report = commands.add_parser("report", help="end-to-end hit rates per scheme and geography class")
    source = report.add_mutually_exclusive_group(required=True)
    source.add_argument("--ggh", type=Path)
    source.add_argument("--adyen", type=Path)
    report.add_argument("--merchant-country", help="ISO alpha-2; required with --adyen (the file has none)")
    report.add_argument("--limit", type=int, help="usable rows to read")
    report.add_argument("--judge", action="store_true", help="also run the LLM (needs ANTHROPIC_API_KEY and LLM_MODEL)")
    report.add_argument("--dsn", help="Postgres URL; default $DATABASE_URL, else the local compose service")
    args = parser.parse_args()

    from cost_audit.index import rag, store

    con = store.connect(args.dsn)
    embedder = rag.Embedder(store.get_meta(con)["model"])

    if args.command == "gate":
        result = run_gate(load_ggh(args.ggh), postgres_search_fn(con, embedder))
        out = {"store": "postgres", **asdict(result)}
        print(json.dumps({k: v for k, v in out.items() if k != "missed_rows"}), f"missed {len(result.missed_rows)} rows")
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(out, indent=2) + "\n")
        return 0

    skipped: dict[str, int] = {}
    if args.adyen:
        if not args.merchant_country:
            parser.error("--adyen needs --merchant-country")
        labeled, skipped = load_adyen(args.adyen, args.merchant_country.upper(), args.limit)
    else:
        labeled = load_ggh(args.ggh)[: args.limit]
    client = None
    if args.judge:
        from cost_audit.finder.judge import AnthropicClient

        client = AnthropicClient()
    print(f"{len(labeled)} transactions" + (f"; skipped {skipped}" if skipped else "") + "\n")
    print(run_report(labeled, con, embedder, client).format())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
