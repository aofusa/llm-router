"""Security utilities: Bearer/Cookie session auth, CSRF protection, rate limiting, and headers."""

from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import HTTPException, Request, Response, status
from starlette.middleware.base import BaseHTTPMiddleware

SESSION_COOKIE_NAME = "llm_router_session"
CSRF_COOKIE_NAME = "llm_router_csrf"
SESSION_TTL_SEC = 3600 * 8


@dataclass
class _SessionRecord:
    csrf_token: str
    expires_at: float
    # アカウント機能が有効なときの利用者。無効なら空
    user: str = ""


class AuthSessionStore:
    """In-memory server-side session store for Web dashboard HttpOnly cookies."""

    def __init__(self, api_token: str, cookie_secure: bool = False) -> None:
        self._api_token = api_token
        self._cookie_secure = cookie_secure
        # アカウント機能が有効か。有効なら、利用者のセッションで REST API・MCP・共有の端末は使えない
        self.accounts = False
        self._sessions: dict[str, _SessionRecord] = {}

    def verify_bearer(self, token: str) -> bool:
        if not token or not self._api_token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._api_token.encode("utf-8"))

    def create_session(self, response: Response, user: str = "") -> str:
        self._prune_expired()
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        self._sessions[sid] = _SessionRecord(
            csrf_token=csrf,
            expires_at=time.monotonic() + SESSION_TTL_SEC,
            user=user,
        )
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sid,
            httponly=True,
            secure=self._cookie_secure,
            samesite="strict",
            max_age=SESSION_TTL_SEC,
            path="/",
        )
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=csrf,
            httponly=False,
            secure=self._cookie_secure,
            samesite="strict",
            max_age=SESSION_TTL_SEC,
            path="/",
        )
        return csrf

    def drop_user(self, user: str) -> None:
        self._sessions = {k: v for k, v in self._sessions.items() if v.user != user}

    def clear_session(self, request: Request, response: Response) -> None:
        sid = request.cookies.get(SESSION_COOKIE_NAME)
        if sid:
            self._sessions.pop(sid, None)
        response.delete_cookie(SESSION_COOKIE_NAME, path="/")
        response.delete_cookie(CSRF_COOKIE_NAME, path="/")

    def validate_cookie_session(self, sid: str | None) -> _SessionRecord | None:
        if not sid:
            return None
        rec = self._sessions.get(sid)
        if not rec:
            return None
        if time.monotonic() > rec.expires_at:
            self._sessions.pop(sid, None)
            return None
        return rec

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._sessions.items() if now > v.expires_at]
        for k in expired:
            self._sessions.pop(k, None)

    def authenticate_request(self, request: Request, require_csrf_on_mutation: bool = True, shared: bool = True) -> str:
        """Authenticate via Authorization Bearer header OR HttpOnly session cookie (+ CSRF).

        Returns the user id of the session (empty for the API token). `shared` marks the endpoints that act on
        the CLIs of the server itself; accounts must not reach them.
        """
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            if self.verify_bearer(token):
                return ""
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token")

        sid = request.cookies.get(SESSION_COOKIE_NAME)
        rec = self.validate_cookie_session(sid)
        if rec is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

        if require_csrf_on_mutation and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            csrf_header = request.headers.get("x-csrf-token", "")
            if not csrf_header or not hmac.compare_digest(csrf_header, rec.csrf_token):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")
        if self.accounts and (shared or not rec.user):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This endpoint needs the API token")
        return rec.user


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 180, window_sec: float = 60.0) -> None:
        self._max = max_requests
        self._window = window_sec
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self._hits[key]
        while q and now - q[0] > self._window:
            q.popleft()
        if len(q) >= self._max:
            return False
        q.append(now)
        return True


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        rate_limiter: SlidingWindowRateLimiter,
        auth_store: AuthSessionStore | None = None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._limiter = rate_limiter
        self._auth_store = auth_store
        self._ui_limiter = SlidingWindowRateLimiter(max_requests=6000)
        self._login_limiter = SlidingWindowRateLimiter(max_requests=20)

    def _known(self, request: Request) -> bool:
        return self._auth_store is not None and self._auth_store.validate_cookie_session(request.cookies.get(SESSION_COOKIE_NAME)) is not None

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        client_ip = request.client.host if request.client else "unknown"
        path = request.url.path
        if path.startswith(("/app", "/static")) or (path.startswith(("/api/v1/rpc/", "/api/v1/events")) and self._known(request)):
            # 画面の部品と、サインイン済みの端末入力は 1 文字ずつ届くので多めに許す
            limiter = self._ui_limiter
        elif path in ("/api/v1/auth/session", "/api/v1/auth/login", "/api/v1/auth/setup"):
            limiter = self._login_limiter
        else:
            limiter = self._limiter
        if not limiter.allow(client_ip):
            return Response(content='{"detail":"Rate limit exceeded"}', status_code=429, media_type="application/json")

        if self._auth_store is not None and request.url.path.startswith("/mcp"):
            try:
                self._auth_store.authenticate_request(request, require_csrf_on_mutation=False)
            except HTTPException as exc:
                return Response(
                    content=f'{{"detail":"{exc.detail}"}}',
                    status_code=exc.status_code,
                    media_type="application/json",
                )

        response: Response = await call_next(request)
        # 端末の表示部品(xterm)だけは、その場で作るスタイルを必要とする
        inline = " 'unsafe-inline'" if path.startswith("/app") else ""
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'; style-src 'self'{inline}; img-src 'self' data: blob:; "
            "connect-src 'self' ws: wss:; frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
