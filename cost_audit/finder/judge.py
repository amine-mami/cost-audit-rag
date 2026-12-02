"""The LLM judge: from the candidate sections, pick the ones that define this transaction's
interchange rate and quote the rows. Everything the model returns is verified in code: a chunk
it was not shown or a quote that is not verbatim in the chunk never reaches the caller.

Only the allowlisted transaction fields and public document text are sent: never the transaction ID,
card numbers, merchant IDs, confidential documents or acquirer fee schedules."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal, Protocol

from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import Candidate, GeographyClass

MAX_SECTIONS = 3
MIN_QUOTE_CHARS = 8
ATTEMPTS = 2

SYSTEM_PROMPT = """You help audit card interchange fees. You are given one card transaction and candidate sections \
of public scheme or regulator documents. Choose the section or sections that define the interchange rate for THIS \
transaction and quote the rows that apply.

Rules:
- Choose only from the candidates, by chunk_id. Choose at most 3: the rate table, and a regulation section only if it \
caps or overrides the rate.
- Copy quoted_rows verbatim from the candidate text: same wording, same numbers, whole table rows or whole sentences. \
Never paraphrase or compute.
- Never compute a fee or an amount. The reader computes it from your quotes.
- Match the transaction's product, funding (credit/debit/prepaid), segment (consumer/commercial), channel \
(card present/not present) and issuer country to the table's rows and column headings.
- If no candidate has a row for this transaction, answer status "no_source" with a short reason. A wrong section is \
worse than none.
- Candidates were chosen for the rate date, but some have no known validity date (marked undated) and may be older or \
newer than it. Among versions of the same table prefer the latest valid_from on or before the rate date, and say in the \
rationale when you rely on an undated table."""

ANSWER_TOOL = {
    "name": "answer",
    "description": "Report the sections that define the interchange rate for the transaction, or that there is none.",
    "input_schema": {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["found", "no_source"]},
            "sections": {
                "type": "array",
                "maxItems": MAX_SECTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "chunk_id": {"type": "integer"},
                        "quoted_rows": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        "rationale": {"type": "string"},
                    },
                    "required": ["chunk_id", "quoted_rows", "rationale"],
                },
            },
            "reason": {"type": "string"},
        },
        "required": ["status"],
    },
}


class LLMUnavailable(Exception):
    """The LLM provider could not be reached or refused the request."""


class LLMClient(Protocol):
    def answer(self, system: str, user: str) -> dict:
        """The input of the forced `answer` tool call ({} when the model made none)."""


class AnthropicClient:
    def __init__(self, model: str | None = None, api_key: str | None = None, max_tokens: int | None = None) -> None:
        self.model = model or os.environ.get("LLM_MODEL")
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not self.model:
            raise RuntimeError("LLM_MODEL is not set")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        import anthropic

        self.max_tokens = max_tokens or int(os.environ.get("LLM_MAX_TOKENS", "1500"))
        self._client = anthropic.Anthropic(api_key=key)

    def answer(self, system: str, user: str) -> dict:
        import anthropic

        try:
            message = self._client.messages.create(
                model=self.model, max_tokens=self.max_tokens, system=system,
                tools=[ANSWER_TOOL], tool_choice={"type": "tool", "name": "answer"},
                messages=[{"role": "user", "content": user}],
            )
        except anthropic.APIError as error:
            raise LLMUnavailable(f"{type(error).__name__}: {error}") from error
        answer = next((dict(block.input) for block in message.content if block.type == "tool_use"), {})
        if not answer and message.stop_reason == "max_tokens":
            # a reasoning model can spend the whole budget thinking; that is a setting, not an unanswerable question
            raise LLMUnavailable(f"{self.model} ran out of output tokens ({self.max_tokens}) before answering; "
                                 "raise LLM_MAX_TOKENS")
        return answer


@dataclass(frozen=True)
class JudgedSection:
    chunk_id: int
    quoted_rows: list[str]
    rationale: str


@dataclass(frozen=True)
class JudgeResult:
    status: Literal["found", "no_source"]
    sections: list[JudgedSection]
    reason: str | None  # not_in_candidates | judge_failed | no_candidates


def is_sendable(hit) -> bool:
    """Public text only: confidential documents and acquirer fee schedules never leave the machine."""
    return not hit.confidential and hit.doc_type != "acquirer_fee"


def sendable(candidates: list[Candidate]) -> list[Candidate]:
    return [c for c in candidates if is_sendable(c.selected.hit)]


def render_user_prompt(txn: Transaction, geo: GeographyClass, candidates: list[Candidate]) -> str:
    lines = [
        "Transaction",
        f"- rate_date: {txn.rate_date.isoformat()}",
        f"- amount: {txn.amount} {txn.currency}",
        f"- scheme: {txn.scheme}",
        f"- segment: {txn.segment}",
        f"- funding: {txn.funding}",
        f"- product_label: {txn.product_label or 'unknown'}",
        f"- merchant_country: {txn.merchant_country}",
        f"- issuer_country: {txn.issuer_country or 'unknown'}",
        f"- channel: {txn.channel}",
        f"- mcc: {txn.mcc or 'unknown'}",
        f"- transaction_type: {txn.transaction_type}",
        f"- geography_class: {geo.value}",
        "",
        "Candidates",
    ]
    for candidate in candidates:
        h, s = candidate.selected.hit, candidate.selected
        page = f"page {h.page_start}" if h.page_start else "html page"
        valid = f"valid from {s.valid_from.isoformat()} ({s.version_basis})" if s.valid_from else "valid from unknown (undated)"
        lines += [
            "",
            f"[chunk_id {h.chunk_id}] role={candidate.role} | {h.publisher} | {h.title} | {h.doc_type} | {page} | {valid}",
            f"heading: {h.heading}",
            h.text,
        ]
    return "\n".join(lines)


def _normal(text: str) -> str:
    return " ".join(text.split())


def _bounded(text: str, quote: str) -> bool:
    """`quote` occurs in `text` without cutting a word or a number: '1.5' does not match inside '1.55%'."""
    start = text.find(quote)
    while start != -1:
        end = start + len(quote)
        before, after = text[start - 1] if start else "", text[end] if end < len(text) else ""
        cuts_start = before.isalnum() and quote[0].isalnum()
        cuts_end = (after.isalnum() and quote[-1].isalnum()) or (
            quote[-1].isdigit() and after in ".," and text[end + 1 : end + 2].isdigit())
        if not (cuts_start or cuts_end):
            return True
        start = text.find(quote, start + 1)
    return False


def quote_errors(chunk_id: int, chunk_text: str, quotes) -> list[str]:
    """Why `quotes` are not verbatim rows of the chunk; empty when they are."""
    if not isinstance(quotes, list) or not quotes or not all(isinstance(q, str) for q in quotes):
        return [f"chunk {chunk_id}: quoted_rows must be a non-empty list of strings"]
    text, errors = _normal(chunk_text), []
    for quote in quotes:
        normal = _normal(quote)
        if len(normal) < MIN_QUOTE_CHARS:
            errors.append(f"chunk {chunk_id}: quote {quote!r} is too short to be a row")
        elif not _bounded(text, normal):
            errors.append(f"quote not found in chunk {chunk_id} (a quote must be verbatim and start and end on "
                          f"whole words, numbers or cells): {quote!r}")
    return errors


def verify(payload: dict, candidates: list[Candidate]) -> list[str]:
    """Why `payload` cannot be accepted; empty when it can."""
    if not isinstance(payload, dict) or payload.get("status") not in ("found", "no_source"):
        return ['the answer must be an object with status "found" or "no_source"']
    if payload["status"] == "no_source":
        return []
    sections = payload.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= MAX_SECTIONS:
        return [f'status "found" needs between 1 and {MAX_SECTIONS} sections']
    texts = {c.selected.hit.chunk_id: c.selected.hit.text for c in candidates}
    errors, seen = [], set()
    for section in sections:
        chunk_id = section.get("chunk_id") if isinstance(section, dict) else None
        if chunk_id not in texts:
            errors.append(f"chunk_id {chunk_id!r} is not one of the candidates")
            continue
        if chunk_id in seen:
            errors.append(f"chunk_id {chunk_id} is chosen twice")
        seen.add(chunk_id)
        problems = quote_errors(chunk_id, texts[chunk_id], section.get("quoted_rows"))
        errors += problems
        if not problems and not isinstance(section.get("rationale"), str):
            errors.append(f"chunk {chunk_id}: rationale must be a string")
    return errors


def judge(txn: Transaction, geo: GeographyClass, candidates: list[Candidate], client: LLMClient) -> JudgeResult:
    usable = sendable(candidates)
    if not usable:
        return JudgeResult("no_source", [], "no_candidates")
    prompt = render_user_prompt(txn, geo, usable)
    errors: list[str] = []
    for _ in range(ATTEMPTS):
        retry = "\n\nYour previous answer was rejected:\n- " + "\n- ".join(errors) if errors else ""
        payload = client.answer(SYSTEM_PROMPT, prompt + retry)
        errors = verify(payload, usable)
        if errors:
            continue
        if payload["status"] == "no_source":
            return JudgeResult("no_source", [], "not_in_candidates")
        return JudgeResult("found", [
            JudgedSection(s["chunk_id"], list(s["quoted_rows"]), s["rationale"]) for s in payload["sections"]
        ], None)
    return JudgeResult("no_source", [], "judge_failed")
