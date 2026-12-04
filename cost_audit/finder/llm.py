"""The LLM seam: the prompt and forced-answer tool the judge sends, and the provider client behind it."""

from __future__ import annotations

import os
from typing import Protocol

MAX_SECTIONS = 3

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
