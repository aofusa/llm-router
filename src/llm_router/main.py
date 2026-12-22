"""Main FastAPI + FastMCP entrypoint and CLI runner for llm-router."""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from llm_router import __version__
from llm_router.api.chat_routes import build_chat_router
from llm_router.api.mcp_server import create_mcp_server
from llm_router.api.routes import build_api_router
from llm_router.api.security import (
    SESSION_COOKIE_NAME,
    AuthSessionStore,
    SecurityHeadersMiddleware,
    SlidingWindowRateLimiter,
)
from llm_router.chat.engine import Engine
from llm_router.chat.hub import Hub
from llm_router.config import RouterSettings
from llm_router.logging_utils import configure_logging
from llm_router.router.orchestrator import RoutingOrchestrator

STATIC_DIR = Path(__file__).parent / "web" / "static"


def create_app(
    settings: RouterSettings | None = None,
    orchestrator: RoutingOrchestrator | None = None,
    auto_start_providers: bool = True,
) -> FastAPI:
    configure_logging()
    cfg = settings or RouterSettings()
    token = cfg.ensure_api_token()
    orch = orchestrator or RoutingOrchestrator(cfg)
    auth_store = AuthSessionStore(api_token=token, cookie_secure=cfg.router_cookie_secure)

    hub = Hub(orch)

    accounts = None
    if cfg.router_accounts_enabled:
        # 無効なら、この部分も必要なライブラリも読み込まない
        from llm_router.accounts import Accounts

        accounts = Accounts(orch.db, cfg, hub)
        auth_store.accounts = True

    async def engine_of(request: Request) -> Engine:
        uid = auth_store.authenticate_request(request, shared=False)
        if accounts is None or not uid:
            return await hub.host()
        user = accounts.user(uid)
        if user is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        request.state.user = user
        return await accounts.engine(user)

    mcp = create_mcp_server(orch)
    try:
        mcp_app = mcp.streamable_http_app(streamable_http_path="/")
    except TypeError:
        mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await orch.startup(auto_start_providers=auto_start_providers)
        async with mcp.session_manager.run():
            yield
        await hub.stop()
        await orch.shutdown()

    app = FastAPI(
        title="llm-router",
        version=__version__,
        lifespan=lifespan,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        rate_limiter=SlidingWindowRateLimiter(),
        auth_store=auth_store,
    )

    # Store references for introspection/testing
    app.state.settings = cfg
    app.state.orchestrator = orch
    app.state.auth_store = auth_store

    app.state.hub = hub

    app.include_router(build_api_router(orch, auth_store, accounts))
    app.include_router(build_chat_router(engine_of, auth_store, accounts))
    app.mount("/mcp", mcp_app)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def index(request: Request) -> Response:
            if auth_store.validate_cookie_session(request.cookies.get(SESSION_COOKIE_NAME)):
                return RedirectResponse("/app/", status_code=303)
            return FileResponse(str(STATIC_DIR / "login.html"))

        @app.get("/dashboard", include_in_schema=False)
        async def dashboard_index() -> FileResponse:
            """これまでの管理画面(REST API の状態確認用)。"""
            return FileResponse(str(STATIC_DIR / "index.html"))

        app.mount("/app", StaticFiles(directory=str(STATIC_DIR / "ui"), html=True), name="ui")

    return app


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run llm-router server.")
    parser.add_argument("--host", default=None, help="Bind host (overrides ROUTER_HOST)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (overrides ROUTER_PORT)")
    parser.add_argument(
        "--model-path",
        default=None,
        help="Explicit local LLM GGUF path (highest priority over .env and HF cache)",
    )
    parser.add_argument(
        "--hf-cache-dir",
        default=None,
        help="Hugging Face cache directory shared with huggingface-cli",
    )
    parser.add_argument(
        "--providers-config",
        default=None,
        help="Path to providers.json (overrides ROUTER_PROVIDERS_CONFIG)",
    )
    parser.add_argument(
        "--no-auto-start",
        action="store_true",
        help="Do not automatically launch LLM CLI sessions on boot",
    )
    return parser


def cli_main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    cfg = RouterSettings()
    if args.host:
        cfg.router_host = args.host
    if args.port:
        cfg.router_port = args.port
    if args.model_path:
        cfg.cli_model_path = args.model_path
    if args.hf_cache_dir:
        cfg.cli_hf_cache_dir = args.hf_cache_dir
    if args.providers_config:
        cfg.cli_providers_config = args.providers_config

    app = create_app(settings=cfg, auto_start_providers=not args.no_auto_start)
    uvicorn.run(app, host=cfg.router_host, port=cfg.router_port, log_level="info", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    cli_main()
