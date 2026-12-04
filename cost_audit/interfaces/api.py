"""HTTP API: `uv run python -m cost_audit.interfaces.api` serves on 127.0.0.1:8000 (override with $PORT).

    POST /v1/interchange/sources   one transaction in, cited interchange sections out
    GET  /healthz                  200 when the database answers, else 503

Environment: DATABASE_URL, ANTHROPIC_API_KEY, LLM_MODEL, LLM_MAX_TOKENS (optional)."""

from __future__ import annotations

import os
from collections.abc import Callable

import psycopg
from fastapi import FastAPI, HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from cost_audit.finder.judge import AnthropicClient, LLMClient, LLMUnavailable
from cost_audit.finder.models import SourcesResponse, Transaction
from cost_audit.finder.pipeline import sources_for
from cost_audit.index import store


def create_app(*, connect: Callable[[], psycopg.Connection], embedder, client: LLMClient) -> FastAPI:
    app = FastAPI(title="Interchange source finder")
    # The API has no authentication and spends the LLM key: answer only requests addressed to the loopback host,
    # so a web page cannot reach it through DNS rebinding.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def database_unavailable(error: Exception) -> HTTPException:
        return HTTPException(status_code=503, detail=f"database unavailable: {error}")

    @app.post("/v1/interchange/sources", response_model=SourcesResponse)
    def interchange_sources(txn: Transaction) -> SourcesResponse:
        try:
            con = connect()
        except psycopg.OperationalError as error:
            raise database_unavailable(error) from error
        try:
            return sources_for(txn, con=con, embedder=embedder, client=client)
        except psycopg.OperationalError as error:
            raise database_unavailable(error) from error
        except LLMUnavailable as error:
            raise HTTPException(status_code=503, detail=f"LLM unavailable: {error}") from error
        finally:
            con.close()

    @app.get("/healthz")
    def healthz() -> dict:
        try:
            con = connect()
            try:
                con.execute("SELECT 1")
            finally:
                con.close()
        except psycopg.Error as error:
            raise database_unavailable(error) from error
        return {"status": "ok"}

    return app


def main() -> None:
    import uvicorn

    from cost_audit.index.embedder import Embedder

    client = AnthropicClient()  # fails fast when LLM_MODEL or ANTHROPIC_API_KEY is missing
    con = store.connect()
    meta = store.get_meta(con)
    con.close()
    if "model" not in meta:
        raise SystemExit("the index is empty: run `uv run python -m cost_audit.index.rag build` first")
    app = create_app(connect=store.connect, embedder=Embedder(meta["model"]), client=client)
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
