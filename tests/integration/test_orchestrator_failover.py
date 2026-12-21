"""Integration tests for FEAT-005 & FEAT-006: failover, handoff, auth detection, and IPC."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from llm_router.config import RouterSettings
from llm_router.models import ProviderStatus
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.gemini import GeminiAdapter
from llm_router.providers.grok import GrokAdapter
from llm_router.router.orchestrator import RoutingOrchestrator

MOCK_PROVIDER_SCRIPT = r"""
import os, sys

mode = os.environ.get("MOCK_MODE", "ok")
name = os.environ.get("MOCK_NAME", "provider")
turn = 0
print(f"{name} started", flush=True)
print("READY>", flush=True)

for line in sys.stdin:
    text = line.strip()
    if not text:
        continue
    if text == "exit":
        break
    turn += 1
    if mode == "rate_limit":
        print("API Error: 429 Rate limit reached. Try again later.", flush=True)
        print("READY>", flush=True)
    elif mode == "auth_required":
        print("Authentication required. Visit https://auth.x.ai/device and enter Device Code: WXYZ-9876", flush=True)
        print("READY>", flush=True)
    else:
        print(f"[{name} turn={turn}] handled: {text}", flush=True)
        print("READY>", flush=True)
"""


def _write_mock_cli(tmp_path: Path, filename: str, name: str, mode: str) -> str:
    script = tmp_path / filename
    script.write_text(MOCK_PROVIDER_SCRIPT, encoding="utf-8")
    wrapper = tmp_path / f"run_{name}.sh"
    wrapper.write_text(
        f"#!/bin/sh\nexport MOCK_NAME={name}\nexport MOCK_MODE={mode}\nexec {sys.executable} -u {script}\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return str(wrapper)


@pytest.mark.asyncio
async def test_failover_rate_limit_and_handoff(tmp_path: Path) -> None:
    claude_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "claude", "rate_limit")
    grok_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "grok", "ok")
    gemini_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "gemini", "ok")

    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
        ROUTER_LLM_BACKEND="rule_only",
        ROUTER_IDLE_SETTLE_SEC=0.4,
        ROUTER_TURN_TIMEOUT_SEC=10.0,
        ROUTER_RATE_LIMIT_COOLDOWN_SEC=120,
    )
    adapters = {
        "claude": ClaudeAdapter(claude_cmd),
        "grok": GrokAdapter(grok_cmd),
        "gemini": GeminiAdapter(gemini_cmd),
    }
    orch = RoutingOrchestrator(settings=settings, adapters=adapters)
    await orch.startup()
    try:
        res = await orch.submit_task("Implement feature X", session_id="sess-failover-1")
        assert res.status == "completed"
        assert res.provider == "grok"
        assert res.handoff_used is True
        assert "[grok turn=1]" in res.output
        assert orch.get_provider("claude").status == ProviderStatus.RATE_LIMITED

        ctx = orch.handoff.get_handoff_context("sess-failover-1")
        assert "Implement feature X" in ctx["context_markdown"]
        assert len(ctx["recent_events"]) >= 2

        # Shared IPC test
        msg_path = orch.handoff.post_shared_message("gemini", "Please review patch", sender="grok")
        assert msg_path.is_file()
        assert "Please review patch" in msg_path.read_text(encoding="utf-8")
    finally:
        await orch.shutdown()


@pytest.mark.asyncio
async def test_failover_auth_required_extracts_url_and_device_code(tmp_path: Path) -> None:
    claude_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "claude", "auth_required")
    grok_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "grok", "ok")
    gemini_cmd = _write_mock_cli(tmp_path, "mock_cli.py", "gemini", "ok")

    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
        ROUTER_LLM_BACKEND="rule_only",
        ROUTER_IDLE_SETTLE_SEC=0.4,
        ROUTER_TURN_TIMEOUT_SEC=10.0,
    )
    adapters = {
        "claude": ClaudeAdapter(claude_cmd),
        "grok": GrokAdapter(grok_cmd),
        "gemini": GeminiAdapter(gemini_cmd),
    }
    orch = RoutingOrchestrator(settings=settings, adapters=adapters)
    await orch.startup()
    try:
        res = await orch.submit_task("Check login failover", session_id="sess-auth-1")
        assert res.status == "completed"
        assert res.provider == "grok"
        claude_st = orch.get_provider("claude")
        assert claude_st.status == ProviderStatus.AUTH_REQUIRED
        assert claude_st.auth_url == "https://auth.x.ai/device"
        assert claude_st.device_code == "WXYZ-9876"
    finally:
        await orch.shutdown()
