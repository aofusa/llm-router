"""FastAPI REST API and WebSocket routes."""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from llm_router.api.security import SESSION_COOKIE_NAME, AuthSessionStore
from llm_router.config import VALID_PROVIDERS
from llm_router.models import ProviderStatus, TaskRequest
from llm_router.router.orchestrator import RoutingOrchestrator

if TYPE_CHECKING:
    from llm_router.accounts import Accounts


class LoginSessionRequest(BaseModel):
    token: str = Field(min_length=1, max_length=512)


class UserLoginRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class SetupRequest(UserLoginRequest):
    token: str = Field(min_length=1, max_length=512)


class PriorityUpdateRequest(BaseModel):
    priority: list[str] = Field(min_length=1, max_length=10)


class ProviderPatchRequest(BaseModel):
    enabled: bool | None = None
    action: str | None = Field(default=None, pattern="^(restart|login)$")


class SharedMessageRequest(BaseModel):
    target_provider: str
    message: str = Field(min_length=1, max_length=32768)
    sender: str = Field(default="api", max_length=32)


def build_api_router(
    orchestrator: RoutingOrchestrator,
    auth_store: AuthSessionStore,
    accounts: Accounts | None = None,
) -> APIRouter:
    router = APIRouter()

    def require_auth(request: Request) -> None:
        auth_store.authenticate_request(request, require_csrf_on_mutation=True)

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz")
    async def readyz() -> dict[str, Any]:
        providers = orchestrator.list_providers()
        any_ready = any(p.status in (ProviderStatus.READY, ProviderStatus.BUSY) for p in providers)
        return {
            "status": "ready" if any_ready or orchestrator.local_llm.is_ready() else "degraded",
            "local_llm_loaded": orchestrator.local_llm.is_ready(),
            "local_llm_model": orchestrator.settings.router_llm_model,
            "local_llm_source": orchestrator.local_llm.resolution.source,
            "session_backend": orchestrator.settings.session_backend,
            "providers_ready": [p.name for p in providers if p.status == ProviderStatus.READY],
        }

    @router.get("/api/v1/auth/state")
    async def auth_state() -> dict[str, bool]:
        return {"accounts": accounts is not None, "setup": accounts is not None and accounts.needs_setup()}

    if accounts is not None:

        @router.post("/api/v1/auth/login")
        async def login_user(payload: UserLoginRequest, response: Response) -> dict[str, str]:
            user = await accounts.verify(payload.name, payload.password)
            if user is None:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="利用者名かパスワードが違います")
            return {"status": "authenticated", "csrf_token": auth_store.create_session(response, user["id"])}

        @router.post("/api/v1/auth/setup")
        async def setup_admin(payload: SetupRequest, response: Response) -> dict[str, str]:
            if not auth_store.verify_bearer(payload.token):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API トークンが違います")
            try:
                user = await accounts.setup(payload.name, payload.password)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"status": "authenticated", "csrf_token": auth_store.create_session(response, user["id"])}

    @router.post("/api/v1/auth/session")
    async def login_session(payload: LoginSessionRequest, response: Response) -> dict[str, str]:
        if accounts is not None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="利用者名とパスワードでサインインしてください")
        if not auth_store.verify_bearer(payload.token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API token")
        csrf = auth_store.create_session(response)
        return {"status": "authenticated", "csrf_token": csrf}

    def require_any(request: Request) -> None:
        auth_store.authenticate_request(request, shared=False)

    @router.post("/api/v1/auth/logout", dependencies=[Depends(require_any)])
    async def logout_session(request: Request, response: Response) -> dict[str, str]:
        auth_store.clear_session(request, response)
        return {"status": "logged_out"}

    @router.get("/api/v1/auth/me", dependencies=[Depends(require_any)])
    async def auth_me() -> dict[str, str]:
        return {"status": "authenticated"}

    @router.get("/api/v1/providers", dependencies=[Depends(require_auth)])
    async def list_providers() -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in orchestrator.list_providers()]

    @router.put("/api/v1/providers/priority", dependencies=[Depends(require_auth)])
    async def update_priority(payload: PriorityUpdateRequest) -> list[dict[str, Any]]:
        updated = await orchestrator.update_priority(payload.priority)
        return [p.model_dump(mode="json") for p in updated]

    @router.patch("/api/v1/providers/{name}", dependencies=[Depends(require_auth)])
    async def patch_provider(name: str, payload: ProviderPatchRequest) -> dict[str, Any]:
        if not orchestrator.has_provider(name):
            raise HTTPException(status_code=404, detail="Provider not found")
        if payload.enabled is not None:
            st = await orchestrator.set_provider_enabled(name, payload.enabled)
            return st.model_dump(mode="json")
        if payload.action == "restart":
            st = await orchestrator.restart_provider(name)
            return st.model_dump(mode="json")
        if payload.action == "login":
            st = orchestrator.get_provider(name)
            if orchestrator.get_provider_config(name).type != "cli_pty":
                raise HTTPException(status_code=400, detail="Interactive login is only for cli_pty providers")
            info = await orchestrator.auth.trigger_interactive_login(name, st)
            return {"provider": st.model_dump(mode="json"), "login": info}
        return orchestrator.get_provider(name).model_dump(mode="json")

    @router.get("/api/v1/providers/{name}/logs", dependencies=[Depends(require_auth)])
    async def get_provider_logs(name: str) -> dict[str, str]:
        if not orchestrator.has_provider(name):
            raise HTTPException(status_code=404, detail="Provider not found")
        if orchestrator.get_provider_config(name).type != "cli_pty":
            return {"provider": name, "screen": "(non-PTY provider)", "recent_output": ""}
        screen = await orchestrator.backend.read_screen(name)
        recent = await orchestrator.backend.read_recent_output(name, max_bytes=16384)
        return {"provider": name, "screen": screen, "recent_output": recent}

    @router.post("/api/v1/tasks", dependencies=[Depends(require_auth)])
    async def create_task(payload: TaskRequest) -> dict[str, Any]:
        res = await orchestrator.submit_task(
            prompt=payload.prompt,
            session_id=payload.session_id,
            preferred_provider=payload.preferred_provider,
        )
        return res.model_dump(mode="json")

    @router.get("/api/v1/tasks/{task_id}", dependencies=[Depends(require_auth)])
    async def get_task(task_id: str) -> dict[str, Any]:
        task = orchestrator.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task.model_dump(mode="json")

    @router.get("/api/v1/tasks/{task_id}/stream", dependencies=[Depends(require_auth)])
    async def stream_task(task_id: str) -> StreamingResponse:
        task = orchestrator.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")

        async def event_gen():
            last, beat = "", time.monotonic()
            while True:
                current = task.model_dump_json()
                if current != last:
                    last, beat = current, time.monotonic()
                    yield f"data: {current}\n\n"
                if task.completed_at:
                    return
                if time.monotonic() - beat > 15:
                    beat = time.monotonic()
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.2)

        return StreamingResponse(event_gen(), media_type="text/event-stream")

    @router.get("/api/v1/sessions/{session_id}/handoff", dependencies=[Depends(require_auth)])
    async def get_handoff(session_id: str) -> dict[str, Any]:
        try:
            return orchestrator.handoff.get_handoff_context(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/v1/shared/messages", dependencies=[Depends(require_auth)])
    async def post_shared(payload: SharedMessageRequest) -> dict[str, str]:
        try:
            path = orchestrator.handoff.post_shared_message(
                target_provider=payload.target_provider,
                message=payload.message,
                sender=payload.sender,
            )
            return {"status": "written", "path": str(path)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _authenticate_ws(websocket: WebSocket) -> bool:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            if auth_store.verify_bearer(auth_header[7:].strip()):
                return True
        if auth_store.accounts:
            return False
        sid = websocket.cookies.get(SESSION_COOKIE_NAME)
        return auth_store.validate_cookie_session(sid) is not None

    @router.websocket("/ws/terminal/{name}")
    async def ws_terminal(websocket: WebSocket, name: str) -> None:
        if not orchestrator.has_provider(name):
            await websocket.close(code=1008)
            return
        if orchestrator.get_provider_config(name).type != "cli_pty":
            await websocket.close(code=1008)
            return
        if not await _authenticate_ws(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()

        async def pump_output() -> None:
            async for chunk in orchestrator.backend.subscribe_output(name):
                await websocket.send_text(chunk.decode("utf-8", errors="replace"))

        async def pump_input() -> None:
            while True:
                msg = await websocket.receive_text()
                try:
                    parsed = json.loads(msg)
                    if isinstance(parsed, dict) and parsed.get("type") == "resize":
                        await orchestrator.backend.resize(
                            name, int(parsed.get("cols", 120)), int(parsed.get("rows", 40))
                        )
                        continue
                    if isinstance(parsed, dict) and parsed.get("type") == "input":
                        await orchestrator.backend.user_input(
                            name, str(parsed.get("data", "")).encode("utf-8")
                        )
                        continue
                except json.JSONDecodeError:
                    pass
                await orchestrator.backend.user_input(name, msg.encode("utf-8"))

        out_task = asyncio.create_task(pump_output())
        in_task = asyncio.create_task(pump_input())
        try:
            _, pending = await asyncio.wait({out_task, in_task}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        except WebSocketDisconnect:
            out_task.cancel()
            in_task.cancel()

    @router.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        if not await _authenticate_ws(websocket):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        try:
            async for event in orchestrator.subscribe_events():
                await websocket.send_text(event.model_dump_json())
        except WebSocketDisconnect:
            pass

    return router
