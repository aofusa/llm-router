"""チャット画面の入口。操作は RPC、通知は SSE で受け渡す。"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from llm_router.api.security import AuthSessionStore
from llm_router.chat import rpc
from llm_router.chat.engine import Engine
from llm_router.chat.store import NotFound

if TYPE_CHECKING:
    from llm_router.accounts import Accounts

logger = logging.getLogger(__name__)
# 30 MB の添付を base64 で送れる大きさ
MAX_BODY = 45 * 1024 * 1024


async def read_json(request: Request) -> dict[str, Any]:
    size = 0
    chunks = []
    async for c in request.stream():
        size += len(c)
        if size > MAX_BODY:
            raise HTTPException(status_code=413, detail="送る内容が大きすぎます")
        chunks.append(c)
    try:
        body = json.loads(b"".join(chunks) or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="JSON の形式が正しくありません") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON の形式が正しくありません")
    return body


def message_of(exc: ValueError) -> str:
    if isinstance(exc, ValidationError):
        first = exc.errors()[0]
        return str(first["msg"]).removeprefix("Value error, ") + f"({'.'.join(map(str, first['loc']))})"
    return str(exc)


def build_chat_router(
    engine_of: Callable[[Request], Awaitable[Engine]], auth_store: AuthSessionStore, accounts: Accounts | None = None
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/v1/rpc/{name}")
    async def call(name: str, request: Request) -> dict[str, Any]:
        engine = await engine_of(request)
        args = await read_json(request)
        user = getattr(request.state, "user", None)
        try:
            if name.startswith(("account.", "users.")) and accounts and user:
                return {"result": await accounts.call(user, name, args, auth_store)}
            if name == "bootstrap" and user:
                return {"result": {**await rpc.call(engine, name, args), "user": {"name": user["name"], "role": user["role"]}}}
            return {"result": await rpc.call(engine, name, args)}
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=message_of(exc)) from exc
        except (OSError, RuntimeError, TimeoutError) as exc:
            logger.warning("rpc %s failed: %s", name, exc)
            raise HTTPException(status_code=409, detail=str(exc) or "実行できませんでした") from exc

    @router.get("/api/v1/events")
    async def events(request: Request) -> StreamingResponse:
        engine = await engine_of(request)

        async def stream() -> AsyncIterator[str]:
            async for ev in engine.events():
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n" if ev else ": ok\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    return router
