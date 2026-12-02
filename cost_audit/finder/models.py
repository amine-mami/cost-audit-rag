"""Request and response models of the interchange source finder."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class Transaction(BaseModel):
    """One card transaction. Unknown fields are rejected: a misspelt `issuer_country`
    would otherwise silently become a null issuer."""

    model_config = ConfigDict(extra="forbid")

    transaction_id: str | None = None
    rate_date: date
    amount: Decimal = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    scheme: Literal["visa", "mastercard"]
    segment: Literal["consumer", "commercial", "unknown"] = "unknown"
    funding: Literal["credit", "debit", "prepaid", "unknown"] = "unknown"
    product_label: str | None = None
    merchant_country: Country
    issuer_country: Country | None = None
    channel: Literal["card_present", "card_not_present", "unknown"] = "unknown"
    mcc: str | None = Field(default=None, pattern=r"^\d{4}$")
    transaction_type: Literal["sale", "refund"] = "sale"


class Section(BaseModel):
    role: Literal["rate_table", "regulatory_cap"]
    source_id: str
    title: str
    publisher: str
    scheme: str
    citation_url: str
    page_start: int | None
    page_end: int | None
    heading: str
    valid_from: date | None
    version_basis: Literal["override", "table_valid_from", "document_snapshot", "undated"]
    quoted_rows: list[str]
    rationale: str


class SourcesResponse(BaseModel):
    transaction_id: str | None
    status: Literal["found", "no_source"]
    reason: str | None  # no_rule | no_candidates | no_version_in_force | not_in_candidates | judge_failed
    geography_class: str
    filters: list[dict]  # the retrieval searches that were run, one per role
    sections: list[Section]
    warnings: list[str]
    candidates_considered: int
