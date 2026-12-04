from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from helpers import FakeClient, hit

from cost_audit.finder.judge import (
    JudgedSection,
    judge,
    render_user_prompt,
    sendable,
    verify,
)
from cost_audit.finder.llm import AnthropicClient, LLMUnavailable
from cost_audit.finder.models import Transaction
from cost_audit.finder.routing import Candidate, GeographyClass
from cost_audit.index.versions import Selected

TABLE_ROW = "|**Visa Consumer Credit**<sup>**4**</sup>**&**|Card-Not-Present|1.50%|"


def _txn(**overrides) -> Transaction:
    fields = {
        "transaction_id": "TX-SECRET-1", "rate_date": date(2026, 5, 1), "amount": Decimal("436.50"), "currency": "GBP",
        "scheme": "visa", "segment": "consumer", "funding": "credit", "product_label": "Visa Consumer Credit",
        "merchant_country": "FI", "issuer_country": "US", "channel": "card_not_present", "mcc": "3022",
    }
    fields.update(overrides)
    return Transaction(**fields)


def _candidate(chunk_id: int = 1, text: str = f"| Product | Fee | General |\n|---|---|---|\n{TABLE_ROW}\n",
               role: str = "rate_table", **hit_fields) -> Candidate:
    h = hit(chunk_id=chunk_id, text=text, **hit_fields)
    return Candidate(role, Selected(h, date(2026, 1, 24), "table_valid_from"))


def _found(chunk_id: int = 1, quote: str = TABLE_ROW) -> dict:
    return {"status": "found", "sections": [{"chunk_id": chunk_id, "quoted_rows": [quote], "rationale": "matches"}]}


GEO = GeographyClass.INBOUND_INTER_REGIONAL


def test_prompt_contains_only_allowlisted_fields():
    prompt = render_user_prompt(_txn(), GEO, [_candidate()])
    assert "TX-SECRET-1" not in prompt
    for expected in ("2026-05-01", "436.50", "GBP", "visa", "consumer", "credit", "Visa Consumer Credit", "FI", "US",
                     "card_not_present", "3022", "inbound_inter_regional", "chunk_id 1", "valid from 2026-01-24"):
        assert expected in prompt


def test_confidential_and_acquirer_fee_candidates_are_never_sent():
    ok = _candidate(1)
    secret = _candidate(2, confidential=True, text="SECRET SCHEDULE")
    acquirer = _candidate(3, doc_type="acquirer_fee", text="ACQUIRER MARKUP")
    assert sendable([ok, secret, acquirer]) == [ok]
    client = FakeClient(_found(1))
    judge(_txn(), GEO, [ok, secret, acquirer], client)
    assert "SECRET SCHEDULE" not in client.prompts[0][1] and "ACQUIRER MARKUP" not in client.prompts[0][1]


def test_verify_accepts_a_quote_with_different_whitespace():
    messy = "|**Visa  Consumer\n Credit**<sup>**4**</sup>**&**|Card-Not-Present|1.50%|"
    assert verify(_found(quote=messy), [_candidate()]) == []


def test_verify_rejects_a_quote_that_is_not_in_the_chunk():
    errors = verify(_found(quote="|**Visa Consumer Credit**|Card-Not-Present|1.15%|"), [_candidate()])
    assert errors and "not found in chunk 1" in errors[0]


def test_verify_rejects_a_quote_that_cuts_a_number_or_a_word_in_half():
    chunk = _candidate(text="| Product | Fee |\n|---|---|\n| Consumer Credit | 1.55% |\n")
    assert verify(_found(quote="| Consumer Credit | 1.5"), [chunk]) != []      # 1.55% is not 1.5
    assert verify(_found(quote="onsumer Credit | 1.55%"), [chunk]) != []      # starts inside a word
    assert verify(_found(quote="| Consumer Credit | 1.55% |"), [chunk]) == []
    assert verify(_found(quote="Consumer Credit | 1.55%"), [chunk]) == []     # starts and ends on cell boundaries


def test_verify_accepts_a_later_occurrence_that_is_bounded():
    chunk = _candidate(text="| a | 1.55% |\n| Credit | 1.5% |\n")
    assert verify(_found(quote="| Credit | 1.5%"), [chunk]) == []


def test_verify_rejects_unknown_chunk_ids_and_trivial_quotes():
    assert verify(_found(chunk_id=99), [_candidate()])
    assert verify(_found(quote="1"), [_candidate()])


def test_verify_rejects_more_than_three_sections_and_malformed_payloads():
    four = {"status": "found", "sections": [
        {"chunk_id": 1, "quoted_rows": [TABLE_ROW], "rationale": "r"}] * 4}
    assert verify(four, [_candidate()])
    assert verify({}, [_candidate()])
    assert verify({"status": "found", "sections": []}, [_candidate()])


def test_judge_returns_the_verified_sections():
    result = judge(_txn(), GEO, [_candidate()], FakeClient(_found()))
    assert result.status == "found" and result.reason is None
    assert result.sections == [JudgedSection(1, [TABLE_ROW], "matches")]


def test_judge_retries_once_with_the_error_and_then_fails():
    bad = _found(quote="|invented|row|9.99%|")
    client = FakeClient(bad, bad)
    result = judge(_txn(), GEO, [_candidate()], client)
    assert (result.status, result.reason, result.sections, len(client.prompts)) == ("no_source", "judge_failed", [], 2)
    assert "rejected" in client.prompts[1][1] and "not found in chunk 1" in client.prompts[1][1]


def test_judge_succeeds_on_the_retry():
    client = FakeClient(_found(quote="|invented|row|9.99%|"), _found())
    result = judge(_txn(), GEO, [_candidate()], client)
    assert result.status == "found" and len(client.prompts) == 2


def test_judge_maps_no_source_to_not_in_candidates():
    result = judge(_txn(), GEO, [_candidate()], FakeClient({"status": "no_source", "reason": "no commercial row"}))
    assert (result.status, result.reason, result.sections) == ("no_source", "not_in_candidates", [])


def test_judge_without_sendable_candidates_makes_no_call():
    client = FakeClient()
    result = judge(_txn(), GEO, [_candidate(confidential=True)], client)
    assert (result.status, result.reason, client.prompts) == ("no_source", "no_candidates", [])


def test_anthropic_client_requires_its_environment(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="LLM_MODEL"):
        AnthropicClient(api_key="k")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        AnthropicClient(model="m")


class _Messages:
    def __init__(self, result) -> None:
        self.result, self.kwargs = result, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _client_with(result) -> tuple[AnthropicClient, _Messages]:
    client = AnthropicClient(model="test-model", api_key="test-key")
    messages = _Messages(result)
    client._client = SimpleNamespace(messages=messages)
    return client, messages


def test_anthropic_client_forces_the_answer_tool_and_returns_its_input():
    message = SimpleNamespace(
        stop_reason="tool_use", content=[SimpleNamespace(type="text"), SimpleNamespace(type="tool_use", input=_found())]
    )
    client, messages = _client_with(message)
    assert client.answer("system", "user") == _found()
    assert messages.kwargs["model"] == "test-model"
    assert messages.kwargs["tool_choice"] == {"type": "tool", "name": "answer"}
    assert messages.kwargs["tools"][0]["input_schema"]["properties"]["sections"]["maxItems"] == 3


def test_anthropic_client_returns_an_empty_answer_when_the_model_made_no_tool_call():
    client, _ = _client_with(SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text")]))
    assert client.answer("s", "u") == {}


def test_anthropic_client_wraps_api_errors_as_llm_unavailable():
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    client, _ = _client_with(error)
    with pytest.raises(LLMUnavailable):
        client.answer("s", "u")


def test_anthropic_client_only_sends_parameters_the_installed_sdk_accepts():
    # a live call failed with "unexpected keyword argument 'temperature'" while the fake accepted anything
    import inspect

    message = SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(type="tool_use", input=_found())])
    client, messages = _client_with(message)
    client.answer("system", "user")
    real = inspect.signature(anthropic.Anthropic(api_key="k").messages.create)
    real.bind(**messages.kwargs)  # raises TypeError on an unknown parameter


def test_a_reasoning_model_that_spends_its_whole_budget_thinking_is_reported_not_judged_as_no_answer():
    # live: nemotron-3.5-lightning used all 1500 output tokens on thinking and made no tool call
    client, _ = _client_with(SimpleNamespace(stop_reason="max_tokens", content=[SimpleNamespace(type="thinking")]))
    with pytest.raises(LLMUnavailable, match="LLM_MAX_TOKENS"):
        client.answer("s", "u")


def test_the_output_budget_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("LLM_MAX_TOKENS", "8000")
    client, messages = _client_with(
        SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(type="tool_use", input=_found())])
    )
    client.answer("s", "u")
    assert messages.kwargs["max_tokens"] == 8000
