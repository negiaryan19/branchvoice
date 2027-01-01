"""Regression tests for Phase 4.2B final production readiness fixes."""
from __future__ import annotations

import ast
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend import agent_api
from backend.cloud import agent_app, health, migrations_meta
from backend.cloud.agent_store import AgentStore
from backend.cloud.agent_tasks import CloudAgentBackendUnavailableError

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_expected_migration_head_matches_alembic_scripts() -> None:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == [migrations_meta.EXPECTED_MIGRATION_HEAD]
    assert health.EXPECTED_MIGRATION_HEAD == migrations_meta.EXPECTED_MIGRATION_HEAD


def test_is_expected_migration_fails_closed() -> None:
    def _fake_conn(rows: list[str]):
        return SimpleNamespace(
            execute=lambda _stmt: SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: rows)
            )
        )

    assert migrations_meta.is_expected_migration(_fake_conn(["0008"])) == (True, "0008")
    assert migrations_meta.is_expected_migration(_fake_conn(["0004"])) == (False, "0004")
    assert migrations_meta.is_expected_migration(_fake_conn(["0007"])) == (False, "0007")
    assert migrations_meta.is_expected_migration(_fake_conn([])) == (False, None)
    assert migrations_meta.is_expected_migration(_fake_conn(["0007", "0008"])) == (False, "0007,0008")


def test_headless_agent_page_returns_503_not_500() -> None:
    app = FastAPI()
    app.include_router(agent_api.router)
    missing = REPO_ROOT / "nonexistent-ui-file.html"
    with (
        patch.object(agent_api, "WORKSPACE_DIST", missing),
        patch.object(agent_api, "LEGACY_UI", missing),
    ):
        client = TestClient(app)
        resp = client.get("/agent")
    assert resp.status_code == 503
    assert "frontend" in resp.json()["detail"].lower()


def test_get_default_store_refuses_silent_sqlite_fallback() -> None:
    with patch.dict(os.environ, {"DATABASE_URL": "mysql://u:p@db/bv"}, clear=False):
        with pytest.raises(CloudAgentBackendUnavailableError, match="non-PostgreSQL"):
            agent_api.get_default_store()

    with patch.dict(
        os.environ,
        {"DATABASE_URL": "", "BRANCHVOICE_AGENT_EXECUTION_MODE": "celery"},
        clear=False,
    ):
        with pytest.raises(CloudAgentBackendUnavailableError, match="PostgreSQL"):
            agent_api.get_default_store()

    with patch.dict(
        os.environ,
        {"DATABASE_URL": "", "BRANCHVOICE_AGENT_EXECUTION_MODE": "inline", "BRANCHVOICE_REQUIRE_POSTGRES": "true"},
        clear=False,
    ):
        with pytest.raises(CloudAgentBackendUnavailableError, match="PostgreSQL"):
            agent_api.get_default_store()


def test_sqlite_revoke_session_requires_matching_secret() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = AgentStore(Path(td) / "agent.sqlite3")
        created = store.create_owner("alice")
        token = created["session_token"]
        sid = token.split(".", 1)[0]

        assert store.revoke_session(f"{sid}.wrong-secret") is False
        assert store.authenticate_session(token) is not None

        assert store.revoke_session(token) is True
        assert store.authenticate_session(token) is None
        assert store.revoke_session(token) is False


def test_bearer_session_sets_httponly_cookie_and_logout_revokes() -> None:
    with tempfile.TemporaryDirectory() as td:
        store = AgentStore(Path(td) / "agent.sqlite3")
        store.backend_name = "postgres-durable"  # simulate PG policy path without touching DB
        created = store.create_owner("bob")
        token = created["session_token"]

        app = FastAPI()
        app.include_router(agent_api.router)
        with (
            patch.object(agent_api, "get_default_store", return_value=store),
            patch.dict(os.environ, {"BRANCHVOICE_ALLOW_OPEN_OWNER_REGISTRATION": "false"}, clear=False),
        ):
            client = TestClient(app)
            assert client.get("/api/agent/session").status_code == 401
            assert client.post("/api/agent/session", json={}).status_code == 403
            assert (
                client.post(
                    "/api/agent/session",
                    headers={"Authorization": "Bearer deadbeef.invalid"},
                    json={},
                ).status_code
                == 401
            )

            ok = client.post(
                "/api/agent/session",
                headers={"Authorization": f"Bearer {token}"},
                json={},
            )
            assert ok.status_code == 200
            set_cookie = ok.headers.get("set-cookie", "").lower()
            assert "bv_owner_session=" in set_cookie
            assert "httponly" in set_cookie
            assert "samesite=strict" in set_cookie

            me = client.get("/api/agent/session")
            assert me.status_code == 200
            assert me.json()["username"] == "bob"

            out = client.post("/api/agent/logout", json={})
            assert out.status_code == 200
            assert out.json() == {"logged_out": True, "revoked": True}
            assert store.authenticate_session(token) is None
            assert client.get("/api/agent/session").status_code == 401


def test_agent_app_csrf_and_security_headers() -> None:
    client = TestClient(agent_app.app)
    r_cross_origin = client.post(
        "/api/agent/session",
        headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
        json={},
    )
    assert r_cross_origin.status_code == 403

    r_cross_site = client.post(
        "/api/agent/session",
        headers={"Sec-Fetch-Site": "cross-site", "Content-Type": "application/json"},
        json={},
    )
    assert r_cross_site.status_code == 403

    r_bad_ct = client.post(
        "/api/agent/session",
        headers={"Content-Type": "text/plain"},
        content="{}",
    )
    assert r_bad_ct.status_code == 415

    r_ok = client.get("/api/agent/health")
    assert r_ok.status_code == 200
    assert r_ok.headers["cache-control"] == "no-store"
    assert r_ok.headers["x-content-type-options"] == "nosniff"
    assert r_ok.headers["x-frame-options"] == "DENY"


def test_dispatcher_configures_info_logging_and_redacts_secrets(caplog: pytest.LogCaptureFixture) -> None:
    src = (REPO_ROOT / "backend" / "cloud" / "dispatch.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    assert "logging.basicConfig" in src
    assert any(
        isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)
        for node in tree.body
    )

    fake_intent = {
        "id": 7,
        "run_id": "11111111-1111-1111-1111-111111111111",
        "owner_id": "22222222-2222-2222-2222-222222222222",
        "topic": "agent.execute_run",
        "attempts": 1,
    }
    fake_store = SimpleNamespace(
        claim_next_outbox=lambda *_a, **_kw: fake_intent,
        fail_outbox_attempt=lambda *_a, **_kw: "RETRY_SCHEDULED",
    )

    def _boom(*_a, **_kw):
        raise RuntimeError("connect failed postgresql+psycopg://admin:supersecret@db/bv")

    with patch.dict(
        os.environ,
        {
            "DATABASE_URL": os.environ.get(
                "DATABASE_URL", "postgresql+psycopg://unused:unused@127.0.0.1:1/unused"
            ),
            "REDIS_URL": os.environ.get("REDIS_URL", "redis://127.0.0.1:1/0"),
        },
        clear=False,
    ):
        from backend.cloud import dispatch

        with caplog.at_level(logging.INFO, logger="branchvoice.cloud.dispatcher"):
            handled = dispatch.dispatch_one_agent_outbox(
                worker_id="disp-test", store=fake_store, publisher=_boom
            )
    assert handled is True
    combined = "\n".join(r.getMessage() for r in caplog.records)
    assert "outbox_dispatch_failed" in combined
    assert "RETRY_SCHEDULED" in combined
    assert "supersecret" not in combined
    assert "[REDACTED]" in combined


def test_nginx_and_frontend_dockerfile_proxy_contract() -> None:
    nginx = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "resolver 127.0.0.11 valid=10s ipv6=off;" in nginx
    assert "set $agent_upstream http://agent-api:8801;" in nginx
    assert "proxy_pass $agent_upstream;" in nginx
    assert "set $cloud_upstream http://cloud-api:8800;" in nginx
    assert "proxy_pass $cloud_upstream;" in nginx
    assert "proxy_buffering off;" in nginx
    assert "try_files /workspace.html =404;" in nginx
    # Every location defining add_header must preserve X-Frame-Options and X-Content-Type-Options.
    assert nginx.count('add_header X-Frame-Options "DENY" always;') >= 5
    assert nginx.count('add_header X-Content-Type-Options "nosniff" always;') >= 5

    df = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    assert "npm ci" in df
    assert "npm run build" in df
    assert "nginx:1.27-alpine" in df
