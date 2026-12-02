from __future__ import annotations

from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient
from helpers import FakeClient, FakeEmbedder, seed, unit

from cost_audit.finder.judge import LLMUnavailable
from cost_audit.index import store
from cost_audit.interfaces.api import create_app

ROW = "|**Visa Consumer Credit**|Card-Not-Present|1.15%|"
TXN = {
    "transaction_id": "TX-1", "rate_date": "2026-05-01", "amount": "100.00", "currency": "EUR", "scheme": "visa",
    "segment": "consumer", "funding": "credit", "merchant_country": "FI", "issuer_country": "FI",
    "channel": "card_not_present",
}


def _app(pg_dsn, client, connect=None):
    app = create_app(connect=connect or (lambda: store.connect(pg_dsn)), embedder=FakeEmbedder(), client=client)
    return TestClient(app, base_url="http://localhost")


def _seed(pg) -> int:
    seed(pg, "fi", text=f"| Product | Fee |\n|---|---|\n{ROW}\n", vector=unit(0), page_start=2, heading="Finland",
         valid_from=date(2026, 1, 24), valid_from_basis="table",
         doc={"source_id": "visa-europe", "scheme": "visa", "country_hint": ["FI"], "family_key": "visa:visa-europe:domestic:FI"})
    pg.commit()
    return pg.execute("SELECT id FROM chunks").fetchone()[0]


def test_post_returns_the_cited_section(pg, pg_dsn):
    chunk_id = _seed(pg)
    answer = {"status": "found", "sections": [{"chunk_id": chunk_id, "quoted_rows": [ROW], "rationale": "r"}]}
    response = _app(pg_dsn, FakeClient(answer)).post("/v1/interchange/sources", json=TXN)
    body = response.json()
    assert response.status_code == 200 and body["status"] == "found" and body["transaction_id"] == "TX-1"
    assert body["sections"][0]["citation_url"].endswith("#page=2") and body["sections"][0]["quoted_rows"] == [ROW]


def test_no_source_is_still_http_200(pg, pg_dsn):
    response = _app(pg_dsn, FakeClient()).post("/v1/interchange/sources", json={**TXN, "issuer_country": None})
    assert response.status_code == 200 and response.json()["reason"] == "no_rule"


@pytest.mark.parametrize("change", [
    {"merchant_country": "FIN"}, {"fee_layer": "interchange"}, {"issuer_contry": "DE"}, {"amount": "abc"}, {"scheme": "amex"},
])
def test_malformed_requests_are_422(pg_dsn, change):
    response = _app(pg_dsn, FakeClient()).post("/v1/interchange/sources", json={**TXN, **change})
    assert response.status_code == 422


def test_missing_required_field_is_422(pg_dsn):
    body = {k: v for k, v in TXN.items() if k != "rate_date"}
    assert _app(pg_dsn, FakeClient()).post("/v1/interchange/sources", json=body).status_code == 422


def _broken_connect():
    raise psycopg.OperationalError("connection refused")


def test_database_down_is_503(pg_dsn):
    app = _app(pg_dsn, FakeClient(), connect=_broken_connect)
    assert app.post("/v1/interchange/sources", json=TXN).status_code == 503


def test_llm_down_is_503(pg, pg_dsn):
    _seed(pg)

    class Down:
        def answer(self, system, user):
            raise LLMUnavailable("down")

    response = _app(pg_dsn, Down()).post("/v1/interchange/sources", json=TXN)
    assert response.status_code == 503 and "down" in response.json()["detail"]


def test_healthz_checks_the_database(pg_dsn):
    assert _app(pg_dsn, FakeClient()).get("/healthz").json() == {"status": "ok"}
    assert _app(pg_dsn, FakeClient(), connect=_broken_connect).get("/healthz").status_code == 503


def test_a_request_with_a_foreign_host_header_is_refused(pg_dsn):
    # DNS rebinding: a web page could reach 127.0.0.1 under its own host name
    response = _app(pg_dsn, FakeClient()).post(
        "/v1/interchange/sources", json=TXN, headers={"host": "evil.example"})
    assert response.status_code == 400
    assert _app(pg_dsn, FakeClient()).get("/healthz", headers={"host": "127.0.0.1:8000"}).status_code == 200
