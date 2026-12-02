"""Loaders that turn transaction extracts into `Transaction` objects, each with the
interchange rate the extract says was charged (used to evaluate retrieval)."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import pycountry

from cost_audit.finder.models import Transaction


@dataclass(frozen=True)
class LabeledTransaction:
    transaction: Transaction
    charged_rate_pct: float | None
    source_row: int  # 1-based data row in the extract


def _ggh_rows(path: Path) -> list[dict[str, str]]:
    """The GGH extract is cp1252 and every line is wrapped in one outer pair of quotes
    with the inner quotes doubled."""
    lines = [line for line in path.read_bytes().decode("cp1252", errors="replace").splitlines() if line.strip()]

    def parse(line: str) -> list[str]:
        if line.startswith('"') and line.endswith('"'):
            line = line[1:-1]
        return next(csv.reader([line.replace('""', '"')]))

    header = parse(lines[0])
    return [dict(zip(header, parse(line), strict=False)) for line in lines[1:]]


def _alpha2(label: str) -> str | None:
    """'GBR United Kingdom' -> 'GB'."""
    code = label.split(" ", 1)[0].strip()
    country = pycountry.countries.get(alpha_3=code) if len(code) == 3 else None
    return country.alpha_2 if country else None


_SEGMENT = {"Consumer": "consumer", "Non Consumer": "commercial"}
_FUNDING = {"Credit": "credit", "Debit": "debit", "Deferred Debit": "debit", "Prepaid": "prepaid"}


def load_ggh(path: Path) -> list[LabeledTransaction]:
    labeled = []
    for number, row in enumerate(_ggh_rows(path), start=1):
        merchant_country = _alpha2(row["Merchant Country"])
        if merchant_country is None:
            raise ValueError(f"{path} row {number}: unknown merchant country {row['Merchant Country']!r}")
        rate = row["ICF MCM Rate Pct"].strip()
        labeled.append(LabeledTransaction(
            Transaction(
                transaction_id=row["Partner Trx ID"].lstrip("'") or None,
                rate_date=date.fromisoformat(row["Effective Date"]),
                amount=abs(Decimal(row["Trx Amount"])),  # refunds are negative; transaction_type carries that
                currency=row["Trx Ccy"],
                scheme="visa" if row["Card Brand"].upper() == "VISA" else "mastercard",
                segment=_SEGMENT.get(row["Consumer Type"], "unknown"),
                funding=_FUNDING.get(row["Funding Source"], "unknown"),
                product_label=row["Payment Product"] or None,
                merchant_country=merchant_country,
                issuer_country=_alpha2(row["Cardholder Country"]),
                channel="card_not_present" if row["POS Entry Type"] == "ECommerce" else "unknown",
                mcc=row["Merchant MCC"] or None,
                transaction_type="refund" if row["Trx Type"].startswith("Refund") else "sale",
            ),
            float(rate) if rate else None,
            number,
        ))
    return labeled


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
