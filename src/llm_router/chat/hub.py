"""利用者ごとの Engine をまとめる。アカウント機能が無効なら、所有者が空の 1 つだけを使う。"""

from __future__ import annotations

import asyncio

from llm_router.chat.engine import Engine
from llm_router.providers.hooks import HookEvent
from llm_router.router.orchestrator import RoutingOrchestrator
from llm_router.router.panes import Resident


class Hub:
    def __init__(self, orch: RoutingOrchestrator) -> None:
        self.orch = orch
        self.engines: dict[str, Engine] = {}
        self._lock = asyncio.Lock()
        orch.panes.on_terminal = self._terminal
        orch.panes.on_request_file = lambda r, ev: r.owner in self.engines and self.engines[r.owner].dispatcher.on_hook(r, ev)
        orch.panes.on_change = lambda owner: self.engines[owner].emit("panes") if owner in self.engines else None

    def _terminal(self, r: Resident, ev: HookEvent) -> None:
        if e := self.engines.get(r.owner):
            e.on_terminal(r, ev)

    async def host(self) -> Engine:
        """サーバを動かすユーザーの環境で動く Engine(アカウントなし、または API トークン)。"""
        async with self._lock:
            if "" not in self.engines:
                e = Engine(self.orch, self.orch.store, self.orch.place, self.orch.settings.state_path / "attachments")
                await e.start()
                self.engines[""] = e
            return self.engines[""]

    async def stop(self) -> None:
        for e in self.engines.values():
            await e.stop()
        self.engines.clear()
