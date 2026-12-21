"""Tests for FEAT-009: unified providers.json, local_llamacpp default fallback, and openai_compatible HTTP."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from llm_router.config import RouterSettings
from llm_router.models import ProviderStatus, RouteAction, RouteDecision
from llm_router.providers.registry import ProviderConfig, ProvidersFileConfig, load_providers_config
from llm_router.router.orchestrator import RoutingOrchestrator


def test_missing_or_empty_providers_json_defaults_to_local_functiongemma_only(tmp_path: Path) -> None:
    # Missing file
    s_missing = RouterSettings(
        _env_file=None,
        ROUTER_PROVIDERS_CONFIG=str(tmp_path / "does_not_exist.json"),
        ROUTER_STATE_DIR=str(tmp_path / "state1"),
    )
    cfg1 = load_providers_config(s_missing)
    assert [p.id for p in cfg1.providers] == ["local-functiongemma"]
    assert cfg1.providers[0].type == "local_llamacpp"
    assert cfg1.providers[0].model_preset == "functiongemma"
    assert cfg1.default_priority == ["local-functiongemma"]

    # Empty providers list
    empty_file = tmp_path / "empty_providers.json"
    empty_file.write_text(json.dumps({"version": 1, "providers": []}), encoding="utf-8")
    s_empty = RouterSettings(
        _env_file=None,
        ROUTER_PROVIDERS_CONFIG=str(empty_file),
        ROUTER_STATE_DIR=str(tmp_path / "state2"),
    )
    cfg2 = load_providers_config(s_empty)
    assert [p.id for p in cfg2.providers] == ["local-functiongemma"]
    assert cfg2.providers[0].type == "local_llamacpp"


def test_default_repo_providers_json_loads_claude_grok_gemini() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    settings = RouterSettings(
        _env_file=None,
        ROUTER_PROVIDERS_CONFIG=str(repo_root / "providers.json"),
    )
    cfg = load_providers_config(settings)
    assert cfg.default_priority == ["claude", "grok", "gemini"]
    assert [p.id for p in cfg.providers] == ["claude", "grok", "gemini"]


def test_provider_config_rejects_raw_secret_and_bad_url() -> None:
    with pytest.raises(ValueError):
        ProviderConfig(id="bad-key", type="openai_compatible", api_key_env="sk-12345-not-an-env-var")
    with pytest.raises(ValueError):
        ProviderConfig(id="bad-url", type="openai_compatible", base_url="file:///etc/passwd")


@pytest.mark.asyncio
async def test_openai_compatible_and_fallback_only_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    received_requests: list[dict[str, Any]] = []
    server_state = {"mode": "ok"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received_requests.append(
                {"path": self.path, "auth": self.headers.get("Authorization"), "body": body}
            )
            if server_state["mode"] == "rate_limit":
                self.send_response(429)
                self.end_headers()
                self.wfile.write(b'{"error":"rate limit exceeded"}')
                return
            last_msg = body["messages"][-1]["content"]
            resp = {
                "id": "chatcmpl-test",
                "choices": [{"message": {"role": "assistant", "content": f"HTTP_REPLY: {last_msg}"}}],
            }
            payload = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    monkeypatch.setenv("TEST_EXT_API_KEY", "ext-secret-value-999")

    pfile = ProvidersFileConfig(
        version=1,
        default_priority=["local-fallback", "ext-http"],
        providers=[
            ProviderConfig(
                id="local-fallback",
                type="local_llamacpp",
                enabled=True,
                fallback_only=True,
                model_preset="functiongemma",
            ),
            ProviderConfig(
                id="ext-http",
                type="openai_compatible",
                enabled=True,
                fallback_only=False,
                base_url=f"http://127.0.0.1:{port}/v1",
                model="test-model",
                api_key_env="TEST_EXT_API_KEY",
            ),
        ],
    )
    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
        ROUTER_LLM_BACKEND="rule_only",
    )
    orch = RoutingOrchestrator(settings=settings, providers_config=pfile)

    # Stub local executor for deterministic offline test
    async def fake_local_exec(session_id: str, prompt: str):
        return f"LOCAL_FALLBACK_OK: {prompt}", RouteDecision(
            action=RouteAction.COMPLETE,
            confidence=1.0,
            reason="stub local ok",
            source="local_llm",
        )

    orch._local_executors["local-fallback"].execute = fake_local_exec  # type: ignore[method-assign]
    orch._states["local-fallback"].status = ProviderStatus.READY
    orch._states["ext-http"].status = ProviderStatus.READY

    try:
        # 1. Even though local-fallback is first in priority, fallback_only=True means ext-http runs first
        r1 = await orch.submit_task("hello external", session_id="sess-http-1")
        assert r1.status == "completed"
        assert r1.provider == "ext-http"
        assert r1.output == "HTTP_REPLY: hello external"
        assert received_requests[0]["auth"] == "Bearer ext-secret-value-999"

        # 2. When ext-http returns 429, it fails over to local-fallback with handoff
        server_state["mode"] = "rate_limit"
        r2 = await orch.submit_task("continue task", session_id="sess-http-1")
        assert r2.status == "completed"
        assert r2.provider == "local-fallback"
        assert r2.handoff_used is True
        assert "LOCAL_FALLBACK_OK:" in r2.output
        assert orch.get_provider("ext-http").status == ProviderStatus.RATE_LIMITED
    finally:
        await orch.shutdown()
        srv.shutdown()
