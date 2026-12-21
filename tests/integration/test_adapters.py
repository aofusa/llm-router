"""Integration tests for FEAT-010 (Webhook & GitHub Runner), FEAT-011 (Slack), and FEAT-012 (Notion)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from llm_router.adapters.base import WebhookNotifierAdapter, compute_webhook_signature
from llm_router.adapters.github_runner import GitHubRunnerClient
from llm_router.adapters.notion_adapter import NotionAdapter, markdown_to_notion_blocks
from llm_router.adapters.slack_adapter import SlackAdapter, split_slack_text
from llm_router.models import TaskResult


class _FakeOrchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def submit_task(
        self, prompt: str, session_id: str | None = None, preferred_provider: str | None = None
    ) -> TaskResult:
        self.calls.append((prompt, session_id))
        return TaskResult(
            task_id="task-test-001",
            session_id=session_id or "sess-default",
            status="completed",
            provider="claude",
            output=f"HANDLED: {prompt} (secret leak test: sk-ant-1234567890abcdef)",
            handoff_used=False,
        )


def _start_capture_server() -> tuple[HTTPServer, int, list[dict[str, Any]]]:
    captured: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            captured.append(
                {
                    "path": self.path,
                    "headers": dict(self.headers),
                    "raw": raw,
                    "json": json.loads(raw.decode("utf-8")),
                }
            )
            resp = json.dumps({"ok": True, "id": "page-123", "status": "completed"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port, captured


@pytest.mark.asyncio
async def test_webhook_hmac_signature_and_secret_masking() -> None:
    srv, port, captured = _start_capture_server()
    try:
        adapter = WebhookNotifierAdapter(
            webhook_url=f"http://127.0.0.1:{port}/hook",
            secret="my-webhook-secret",
        )
        res = TaskResult(
            task_id="t1",
            session_id="s1",
            status="completed",
            provider="claude",
            output="done with key sk-ant-999999999999",
        )
        await adapter.on_task_completed(res)
        assert len(captured) == 1
        rec = captured[0]
        expected_sig = compute_webhook_signature("my-webhook-secret", rec["raw"])
        assert rec["headers"].get("X-Router-Signature") == expected_sig
        assert "sk-ant-999999999999" not in rec["raw"].decode("utf-8")
    finally:
        srv.shutdown()


@pytest.mark.asyncio
async def test_github_runner_client_review_and_issue_jobs() -> None:
    srv, port, captured = _start_capture_server()
    try:
        client = GitHubRunnerClient(
            router_base_url=f"http://127.0.0.1:{port}",
            api_token="runner-token-abc",
        )
        r1 = await client.submit_job("review-pr", "aofusa/llm-router", 42, "+print('hi')")
        assert r1["status"] == "completed"
        assert captured[0]["path"] == "/api/v1/tasks"
        assert captured[0]["json"]["session_id"] == "gh-review-pr-aofusa-llm-router-42"
        assert "PR #42" in captured[0]["json"]["prompt"]

        r2 = await client.submit_job("issue-to-pr", "aofusa/llm-router", 7, "Add feature Y")
        assert r2["status"] == "completed"
        assert captured[1]["json"]["session_id"] == "gh-issue-to-pr-aofusa-llm-router-7"
    finally:
        srv.shutdown()


@pytest.mark.asyncio
async def test_slack_adapter_channel_allowlist_bot_filter_and_thread_session() -> None:
    srv, port, captured = _start_capture_server()
    try:
        orch = _FakeOrchestrator()
        slack = SlackAdapter(
            bot_token="xoxb-test-token",
            allowed_channels=["C_ALLOWED"],
            api_base_url=f"http://127.0.0.1:{port}",
        )
        await slack.startup(orch)

        # Bot message ignored
        assert await slack.handle_event({"bot_id": "B1", "channel": "C_ALLOWED", "text": "loop"}) is None
        # Disallowed channel ignored
        assert await slack.handle_event({"channel": "C_OTHER", "text": "hi", "ts": "1.1"}) is None
        assert len(orch.calls) == 0

        # Allowed channel & thread continuity
        res1 = await slack.handle_event(
            {"channel": "C_ALLOWED", "text": "<@U12345> check status", "ts": "1700000.001"}
        )
        res2 = await slack.handle_event(
            {
                "channel": "C_ALLOWED",
                "text": "follow up",
                "ts": "1700000.002",
                "thread_ts": "1700000.001",
            }
        )
        assert res1 is not None and res2 is not None
        assert orch.calls[0][1] == orch.calls[1][1]  # same thread -> same session_id
        assert len(captured) == 2
        assert captured[0]["path"] == "/chat.postMessage"
        # Secret redacted before posting to Slack
        assert "sk-ant-1234567890abcdef" not in captured[0]["json"]["text"]

        # Chunking test
        assert len(split_slack_text("a" * 6000)) == 3
    finally:
        srv.shutdown()


@pytest.mark.asyncio
async def test_notion_adapter_markdown_chunking_redaction_and_export() -> None:
    md = (
        "# Title\n"
        "## Section\n"
        "- item 1\n"
        "```python\nprint('hello')\n```\n"
        + ("x" * 2500)
        + "\nAPI_KEY=sk-ant-secretvalue12345"
    )
    blocks = markdown_to_notion_blocks(md)
    assert any(b["type"] == "heading_1" for b in blocks)
    assert any(b["type"] == "code" for b in blocks)
    serialized = json.dumps(blocks)
    assert "sk-ant-secretvalue12345" not in serialized

    srv, port, captured = _start_capture_server()
    try:
        notion = NotionAdapter(
            api_key="secret_notion_key",
            database_id="db-12345",
            auto_export=True,
            api_base_url=f"http://127.0.0.1:{port}",
        )
        res = TaskResult(
            task_id="task-n1",
            session_id="sess-n1",
            status="completed",
            provider="claude",
            output="Investigation result with token=xai-abcdef1234567890",
            handoff_used=True,
        )
        await notion.on_task_completed(res)
        assert len(captured) == 1
        assert captured[0]["path"] == "/pages"
        assert captured[0]["json"]["parent"]["database_id"] == "db-12345"
        assert "xai-abcdef1234567890" not in captured[0]["raw"].decode("utf-8")
    finally:
        srv.shutdown()
