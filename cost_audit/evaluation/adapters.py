"""Loaders that turn transaction extracts into `Transaction` objects, each with the
interchange rate the extract says was charged (used to evaluate retrieval)."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from cost_audit.finder.models import Transaction


@dataclass(frozen=True)
class LabeledTransaction:
    transaction: Transaction
    charged_rate_pct: float | None
    source_row: int  # 1-based data row in the extract


_ADYEN_BRANDS = {"visa": "visa", "mc": "mastercard"}
_ADYEN_FUNDING = {"CREDIT": "credit", "DEBIT": "debit", "DEFERRED_DEBIT": "debit", "PREPAID": "prepaid"}
_ADYEN_WALLETS = ("applepay", "googlepay", "mobilepay", "vipps")  # in-app wallets are card-not-present


def load_adyen(path: Path, merchant_country: str, limit: int | None = None) -> tuple[list[LabeledTransaction], dict[str, int]]:
    """Settled Visa and Mastercard rows of an Adyen settlement-detail extract for ONE merchant country (the
    file has none). The charged rate is `Interchange (NC) / amount`; rows are skipped, and counted by
    reason, when they are another brand or type, have no interchange or amount, or settle in two currencies.
    Returns (labeled transactions, skipped counts)."""
    labeled: list[LabeledTransaction] = []
    skipped: dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        for number, row in enumerate(csv.DictReader(handle), start=1):
            if limit is not None and len(labeled) >= limit:
                break
            if row["Type"] != "Settled":
                skip("type")
            elif row["Global Card Brand"] not in _ADYEN_BRANDS:
                skip("brand")
            elif row["Gross Currency"] != row["Net Currency"]:
                skip("currency_mismatch")
            elif not row["Interchange (NC)"].strip():
                skip("no_interchange")
            else:
                amount = Decimal(row["Gross Credit (GC)"] or row["Gross Debit (GC)"] or "0")
                if amount <= 0:
                    skip("no_amount")
                    continue
                variant = row["Payment Method Variant"]
                labeled.append(LabeledTransaction(
                    Transaction(
                        rate_date=date.fromisoformat(row["Booking Date"][:10]), amount=amount,
                        currency=row["Gross Currency"], scheme=_ADYEN_BRANDS[row["Global Card Brand"]],
                        segment=row["card_segment"] if row["card_segment"] in ("consumer", "commercial") else "unknown",
                        funding=_ADYEN_FUNDING.get(row["card_funding"], "unknown"), product_label=variant or None,
                        merchant_country=merchant_country, issuer_country=row["Issuer Country"] or None,
                        channel="card_not_present" if any(w in variant for w in _ADYEN_WALLETS) else "unknown",
                    ),
                    float(Decimal(row["Interchange (NC)"]) / amount * 100),
                    number,
                ))
    return labeled, skipped
