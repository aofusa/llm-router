"""本物の HTTP サーバとして立ち上げる(SSE は ASGI の模擬では試せないため)。"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from llm_router.config import RouterSettings
from llm_router.main import create_app
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.grok import GrokAdapter
from llm_router.router.orchestrator import RoutingOrchestrator
from tests.support import mock_command

TOKEN = "t" * 32


def router_settings(tmp_path: Path, **extra: Any) -> RouterSettings:
    (tmp_path / "work").mkdir(exist_ok=True)
    return RouterSettings(**{
        "_env_file": None, "ROUTER_API_TOKEN": TOKEN, "ROUTER_STATE_DIR": str(tmp_path / "s"), "ROUTER_WORKSPACE_DIR": str(tmp_path / "work"),
        "ROUTER_LLM_BACKEND": "rule_only", "ROUTER_IDLE_SETTLE_SEC": 0.4, "ROUTER_TURN_TIMEOUT_SEC": 30.0, **extra,
    })


class Client:
    def __init__(self, base: str) -> None:
        self.http = httpx.AsyncClient(base_url=base, timeout=40)
        self.events: list[dict[str, Any]] = []
        self._listener: asyncio.Task[None] | None = None

    async def login(self, path: str = "session", **body: str) -> httpx.Response:
        r = await self.http.post(f"/api/v1/auth/{path}", json=body or {"token": TOKEN})
        if r.is_success:
            self.http.headers["X-CSRF-Token"] = self.http.cookies["llm_router_csrf"]
        return r

    async def raw(self, name: str, /, **args: Any) -> httpx.Response:
        return await self.http.post(f"/api/v1/rpc/{name}", json=args)

    async def rpc(self, name: str, /, **args: Any) -> Any:
        r = await self.raw(name, **args)
        assert r.is_success, f"{name}: {r.status_code} {r.text}"
        return r.json()["result"]

    async def listen(self) -> None:
        ready = asyncio.Event()

        async def run() -> None:
            async with self.http.stream("GET", "/api/v1/events", timeout=None) as r:
                assert r.status_code == 200
                async for line in r.aiter_lines():
                    ready.set()
                    if line.startswith("data: "):
                        self.events.append(json.loads(line[6:]))

        self._listener = asyncio.create_task(run())
        await asyncio.wait_for(ready.wait(), 5)

    async def until(self, test: Callable[[dict[str, Any]], Any], limit: float = 25) -> dict[str, Any]:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if found := next((e for e in self.events if test(e)), None):
                return found
            await asyncio.sleep(0.03)
        raise AssertionError(f"届かない。直近: {[e['type'] for e in self.events][-20:]}")

    async def ask(self, cid: str, text: str, **args: Any) -> dict[str, Any]:
        """依頼を送り、終わったときの返事を返す。"""
        self.events.clear()
        await self.rpc("chat.send", conversation_id=cid, text=text, **args)
        return await self.finish(cid)

    async def finish(self, cid: str) -> dict[str, Any]:
        await self.until(lambda e: e["type"] == "turn_done" and e["conversation_id"] == cid)
        return (await self.rpc("conversations.get", id=cid))["messages"][-1]

    def output(self, pane: str) -> str:
        return b"".join(base64.b64decode(e["data"]) for e in self.events if e["type"] == "pane_output" and e["pane_id"] == pane).decode("utf-8", "replace")

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        await self.http.aclose()


@asynccontextmanager
async def running(tmp_path: Path, mock_env: dict[str, str] | None = None, **extra: Any) -> AsyncIterator[tuple[str, RoutingOrchestrator]]:
    settings = router_settings(tmp_path, **extra)
    adapters = {
        "claude": ClaudeAdapter(mock_command(tmp_path / "bin", "claude-mock", **(mock_env or {}))),
        "grok": GrokAdapter(mock_command(tmp_path / "bin", "grok-mock", **(mock_env or {}))),
    }
    orch = RoutingOrchestrator(settings=settings, adapters=adapters)
    server = uvicorn.Server(uvicorn.Config(create_app(settings=settings, orchestrator=orch), port=0, log_level="warning", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    while not server.started:
        assert not task.done(), "サーバが起動しない"
        await asyncio.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", orch
    finally:
        server.should_exit = True
        await task
