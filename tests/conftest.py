"""Shared fixtures. Database tests need the compose service: `docker compose up -d db`."""

from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from cost_audit.index import store

TEST_DB = "cost_audit_test"


def _dsn_for(dbname: str) -> str:
    base = urlsplit(os.environ.get("DATABASE_URL", store.DEFAULT_DSN))
    return urlunsplit(base._replace(path=f"/{dbname}"))


@pytest.fixture(scope="session")
def _test_database() -> str:
    admin = psycopg.connect(_dsn_for("postgres"), autocommit=True)
    try:
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB,)).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        admin.close()
    dsn = _dsn_for(TEST_DB)
    con = store.connect(dsn)
    store.init_schema(con)
    con.close()
    return dsn


@pytest.fixture
def pg_dsn(_test_database) -> str:
    return _test_database


@pytest.fixture
def pg(pg_dsn):
    con = store.connect(pg_dsn)
    con.execute("TRUNCATE chunks, documents, meta RESTART IDENTITY CASCADE")
    con.commit()
    yield con
    con.rollback()
    con.close()
