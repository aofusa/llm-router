"""Integration tests for FEAT-007: FastAPI REST API, security headers, CSRF, dashboard, and FastMCP."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from llm_router.config import RouterSettings
from llm_router.main import create_app
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.gemini import GeminiAdapter
from llm_router.providers.grok import GrokAdapter
from llm_router.router.orchestrator import RoutingOrchestrator

MOCK_OK_CLI = r"""
import sys
print("READY>", flush=True)
for line in sys.stdin:
    text = line.strip()
    if not text:
        continue
    if text == "exit":
        break
    print(f"ECHO_OK: {text}", flush=True)
    print("READY>", flush=True)
"""


def _make_test_app(tmp_path: Path):
    script = tmp_path / "mock_ok.py"
    script.write_text(MOCK_OK_CLI, encoding="utf-8")
    wrapper = tmp_path / "run_ok.sh"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} -u {script}\n", encoding="utf-8")
    wrapper.chmod(0o755)

    settings = RouterSettings(
        _env_file=None,
        ROUTER_API_TOKEN="test-secret-token-1234567890",
        ROUTER_STATE_DIR=str(tmp_path / "state"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
        ROUTER_LLM_BACKEND="rule_only",
        ROUTER_IDLE_SETTLE_SEC=0.3,
        ROUTER_TURN_TIMEOUT_SEC=10.0,
    )
    adapters = {
        "claude": ClaudeAdapter(str(wrapper)),
        "grok": GrokAdapter(str(wrapper)),
        "gemini": GeminiAdapter(str(wrapper)),
    }
    orch = RoutingOrchestrator(settings=settings, adapters=adapters)
    return create_app(settings=settings, orchestrator=orch, auto_start_providers=True)


def test_api_auth_headers_tasks_and_priority(tmp_path: Path) -> None:
    app = _make_test_app(tmp_path)
    headers = {"Authorization": "Bearer test-secret-token-1234567890"}

    with TestClient(app) as client:
        # Health endpoints & security headers
        h = client.get("/healthz")
        assert h.status_code == 200
        assert h.headers.get("x-frame-options") == "DENY"
        assert h.headers.get("x-content-type-options") == "nosniff"
        assert "default-src 'self'" in h.headers.get("content-security-policy", "")

        # Unauthenticated request rejected
        unauth = client.get("/api/v1/providers")
        assert unauth.status_code == 401

        # Authenticated provider list
        provs = client.get("/api/v1/providers", headers=headers)
        assert provs.status_code == 200
        assert [p["name"] for p in provs.json()] == ["claude", "grok", "gemini"]

        # Priority update via API
        upd = client.put(
            "/api/v1/providers/priority",
            headers=headers,
            json={"priority": ["grok", "claude", "gemini"]},
        )
        assert upd.status_code == 200
        assert [p["name"] for p in upd.json()] == ["grok", "claude", "gemini"]

        # Submit task routed to top priority (grok)
        task = client.post(
            "/api/v1/tasks",
            headers=headers,
            json={"prompt": "Hello API", "session_id": "sess-api-1"},
        )
        assert task.status_code == 200
        body = task.json()
        assert body["status"] == "completed"
        assert body["provider"] == "grok"
        assert "ECHO_OK: Hello API" in body["output"]

        # Cookie + CSRF dashboard auth flow
        login = client.post("/api/v1/auth/session", json={"token": "test-secret-token-1234567890"})
        assert login.status_code == 200
        csrf = login.json()["csrf_token"]
        # Mutation without CSRF header must fail with 403
        no_csrf = client.put("/api/v1/providers/priority", json={"priority": ["claude", "grok", "gemini"]})
        assert no_csrf.status_code == 403
        # Mutation with CSRF header succeeds
        with_csrf = client.put(
            "/api/v1/providers/priority",
            headers={"X-CSRF-Token": csrf},
            json={"priority": ["claude", "grok", "gemini"]},
        )
        assert with_csrf.status_code == 200

        # Dashboard HTML served
        dash = client.get("/")
        assert dash.status_code == 200
        assert "llm-router" in dash.text

        # Unauthenticated MCP request rejected (clear cookie first)
        client.cookies.clear()
        mcp_unauth = client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert mcp_unauth.status_code == 401

        # MCP Streamable HTTP endpoint mounted and reachable with Bearer auth
        mcp_resp = client.post(
            "/mcp/",
            headers={**headers, "Accept": "application/json, text/event-stream", "Host": "127.0.0.1:8080"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0.1"},
                },
            },
        )
        assert mcp_resp.status_code in (200, 202)
