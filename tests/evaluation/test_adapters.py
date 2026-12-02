from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from cost_audit.evaluation.adapters import load_ggh
from cost_audit.finder.models import Transaction

FIXTURE = Path(__file__).parents[1] / "fixtures" / "ggh_sample.csv"


def test_load_ggh_parses_wrapped_cp1252_rows():
    first = load_ggh(FIXTURE)[0]
    txn = first.transaction
    assert (txn.scheme, txn.merchant_country, txn.issuer_country) == ("mastercard", "GB", "US")
    assert (txn.segment, txn.funding, txn.channel) == ("consumer", "credit", "card_not_present")
    assert txn.product_label == "Mastercard Consumer Credit"
    assert txn.rate_date == date(2025, 3, 22)
    assert (txn.amount, txn.currency, txn.mcc, txn.transaction_type) == (Decimal("436.5"), "GBP", "3022", "sale")
    assert first.charged_rate_pct == 1.5
    assert first.source_row == 1


def test_load_ggh_maps_commercial_and_refund():
    _, commercial, refund = load_ggh(FIXTURE)
    assert (commercial.transaction.scheme, commercial.transaction.segment) == ("visa", "commercial")
    assert commercial.transaction.issuer_country == "GB"
    assert refund.transaction.transaction_type == "refund"
    assert refund.transaction.amount == Decimal("34.4")  # the sign is carried by transaction_type
    assert refund.charged_rate_pct == 0.0
    assert refund.transaction.issuer_country == "IE"


def _txn(**overrides):
    fields = {
        "rate_date": date(2026, 1, 5), "amount": "10.00", "currency": "EUR", "scheme": "visa",
        "merchant_country": "FI", "issuer_country": "DE",
    }
    fields.update(overrides)
    return Transaction(**fields)


def test_transaction_defaults():
    txn = _txn()
    assert (txn.segment, txn.funding, txn.channel, txn.transaction_type) == (
        "unknown", "unknown", "unknown", "sale")


def test_transaction_allows_null_issuer_country():
    assert _txn(issuer_country=None).issuer_country is None


@pytest.mark.parametrize("field,value", [
    ("merchant_country", "GBR"), ("merchant_country", "gb"), ("issuer_country", "Ireland"),
    ("currency", "eur"), ("mcc", "30222"), ("amount", "-1"), ("scheme", "amex"),
    ("transaction_type", "chargeback"),
])
def test_transaction_rejects_invalid_values(field, value):
    with pytest.raises(ValidationError):
        _txn(**{field: value})


ADYEN = Path(__file__).parents[1] / "fixtures" / "adyen_sample.csv"


def test_load_adyen_skips_other_brands_types_and_currency_mismatches():
    from cost_audit.evaluation.adapters import load_adyen

    labeled, skipped = load_adyen(ADYEN, "FI")
    assert skipped == {"brand": 1, "currency_mismatch": 1, "type": 1}
    assert [item.source_row for item in labeled] == [1, 2, 6]


def test_load_adyen_maps_fields_and_computes_the_charged_rate():
    from cost_audit.evaluation.adapters import load_adyen

    first, second, third = (item for item in load_adyen(ADYEN, "FI")[0])
    txn = first.transaction
    assert (txn.scheme, txn.merchant_country, txn.issuer_country, txn.rate_date) == ("visa", "FI", "FI", date(2026, 1, 2))
    assert (txn.amount, txn.currency, txn.funding, txn.segment, txn.channel) == (
        Decimal("300.00"), "EUR", "credit", "consumer", "card_not_present")
    assert txn.product_label == "visa_applepay"
    assert first.charged_rate_pct == pytest.approx(0.2)
    assert (second.transaction.scheme, second.transaction.funding, second.transaction.segment) == ("mastercard", "debit", "commercial")
    assert second.charged_rate_pct == pytest.approx(1.15)
    assert (third.transaction.issuer_country, third.transaction.funding, third.transaction.amount) == (None, "debit", Decimal("500.00"))
    assert third.charged_rate_pct == pytest.approx(0.2)


def test_load_adyen_limit_applies_to_usable_rows():
    from cost_audit.evaluation.adapters import load_adyen

    assert len(load_adyen(ADYEN, "FI", limit=2)[0]) == 2
