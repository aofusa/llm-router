"""BUG-001〜004 の再現テスト。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from llm_router.config import RouterSettings
from llm_router.main import create_app
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.grok import GrokAdapter
from llm_router.router.orchestrator import RoutingOrchestrator
from tests.support import mock_command


def make(tmp_path: Path, **extra: object) -> RoutingOrchestrator:
    settings = RouterSettings(
        _env_file=None,
        ROUTER_API_TOKEN="t" * 32,
        ROUTER_STATE_DIR=str(tmp_path / "s"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
        ROUTER_LLM_BACKEND="rule_only",
        ROUTER_IDLE_SETTLE_SEC=0.4,
        ROUTER_TURN_TIMEOUT_SEC=20.0,
        **extra,
    )
    adapters = {
        "claude": ClaudeAdapter(mock_command(tmp_path / "bin", "claude-mock")),
        "grok": GrokAdapter(mock_command(tmp_path / "bin", "grok-mock")),
    }
    return RoutingOrchestrator(settings=settings, adapters=adapters)


@pytest.mark.asyncio
async def test_bug_001_conversations_do_not_share_context(tmp_path: Path) -> None:
    orch = make(tmp_path)
    await orch.startup()
    await asyncio.sleep(1)  # 起動時の表示を応答と取り違える問題と分けるため、落ち着くのを待つ
    try:
        a, b = await asyncio.gather(
            orch.submit_task("会話Aの依頼", session_id="conv-a"), orch.submit_task("会話Bの依頼", session_id="conv-b")
        )
        assert "会話Aの依頼" in a.output and "会話B" not in a.output
        assert "会話Bの依頼" in b.output and "会話A" not in b.output
        assert "echo #1" in a.output and "echo #1" in b.output, "同じ CLI を共有している"
        again = await orch.submit_task("続き", session_id="conv-a")
        assert "echo #2" in again.output, "会話の CLI が常駐していない"
    finally:
        await orch.shutdown()


@pytest.mark.asyncio
async def test_bug_002_answer_about_limits_is_not_a_limit(tmp_path: Path) -> None:
    orch = make(tmp_path)
    await orch.startup()
    await asyncio.sleep(1)  # 起動時の表示を応答と取り違える問題と分けるため、落ち着くのを待つ
    try:
        r = await orch.submit_task("HTTP 429 Too Many Requests と rate limit、device code の意味を説明して")
        assert (r.status, r.provider) == ("completed", "claude"), [x.model_dump() for x in r.attempts]
    finally:
        await orch.shutdown()


@pytest.mark.asyncio
async def test_bug_003_newlines_survive(tmp_path: Path) -> None:
    orch = make(tmp_path)
    await orch.startup()
    await asyncio.sleep(1)  # 起動時の表示を応答と取り違える問題と分けるため、落ち着くのを待つ
    try:
        r = await orch.submit_task("1行目\n    字下げした2行目\n3行目")
        assert "lines=3" in r.output, r.output
    finally:
        await orch.shutdown()


@pytest.mark.asyncio
async def test_bug_004_task_stream_sends_progress(tmp_path: Path) -> None:
    orch = make(tmp_path)
    app = create_app(settings=orch.settings, orchestrator=orch)
    headers = {"Authorization": f"Bearer {'t' * 32}"}
    await orch.startup()
    await asyncio.sleep(1)  # 起動時の表示を応答と取り違える問題と分けるため、落ち着くのを待つ
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=headers, timeout=30) as c:
            job = asyncio.create_task(c.post("/api/v1/tasks", json={"prompt": "[slow] 途中経過"}))
            started = time.monotonic()
            while not orch._tasks:
                await asyncio.sleep(0.02)
                assert time.monotonic() - started < 5
            tid = next(iter(orch._tasks))
            body = (await c.get(f"/api/v1/tasks/{tid}/stream")).text
            states = [json.loads(x[6:]) for x in body.splitlines() if x.startswith("data: ")]
            assert len(states) > 2 and states[-1]["status"] == "completed", [s["status"] for s in states]
            assert any("step 3" in s["output"] for s in states[:-1]), "途中の出力が届かない"
            assert (await job).json()["output"] == states[-1]["output"]
    finally:
        await orch.shutdown()
