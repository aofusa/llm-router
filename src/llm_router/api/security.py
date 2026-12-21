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


class AuthSessionStore:
    """In-memory server-side session store for Web dashboard HttpOnly cookies."""

    def __init__(self, api_token: str, cookie_secure: bool = False) -> None:
        self._api_token = api_token
        self._cookie_secure = cookie_secure
        self._sessions: dict[str, _SessionRecord] = {}

    def verify_bearer(self, token: str) -> bool:
        if not token or not self._api_token:
            return False
        return hmac.compare_digest(token.encode("utf-8"), self._api_token.encode("utf-8"))

    def create_session(self, response: Response) -> str:
        self._prune_expired()
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        self._sessions[sid] = _SessionRecord(
            csrf_token=csrf,
            expires_at=time.monotonic() + SESSION_TTL_SEC,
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

    def authenticate_request(self, request: Request, require_csrf_on_mutation: bool = True) -> None:
        """Authenticate via Authorization Bearer header OR HttpOnly session cookie (+ CSRF)."""
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            if self.verify_bearer(token):
                return
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token")

        sid = request.cookies.get(SESSION_COOKIE_NAME)
        rec = self.validate_cookie_session(sid)
        if rec is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

        if require_csrf_on_mutation and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            csrf_header = request.headers.get("x-csrf-token", "")
            if not csrf_header or not hmac.compare_digest(csrf_header, rec.csrf_token):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")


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

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        client_ip = request.client.host if request.client else "unknown"
        if not self._limiter.allow(client_ip):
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
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self' ws: wss:; frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
