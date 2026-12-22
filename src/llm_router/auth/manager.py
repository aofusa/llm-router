"""Authentication monitor, safe auto-reauth attempts, and Web login guidance."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from llm_router.config import RouterSettings
from llm_router.models import ProviderState, ProviderStatus, RouterEvent, utc_now
from llm_router.providers.base import AuthProbeResult, ProviderAdapter
from llm_router.sessions.base import SessionBackend

logger = logging.getLogger(__name__)


class AuthManager:
    """Handles safe credential probing, auto-login attempts (API key/ADC), and interactive login guidance."""

    def __init__(
        self,
        settings: RouterSettings,
        adapters: dict[str, ProviderAdapter],
        backend: SessionBackend,
        emit_event: Callable[[RouterEvent], Awaitable[None]],
        release: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._settings = settings
        self._adapters = adapters
        self._backend = backend
        self._emit_event = emit_event
        self._release = release or backend.stop
        self._watch_tasks: dict[str, asyncio.Task[None]] = {}

    def probe(self, provider: str) -> AuthProbeResult:
        adapter = self._adapters[provider]
        return adapter.probe_auth_status()

    async def attempt_auto_reauth(
        self,
        provider: str,
        state: ProviderState,
    ) -> bool:
        """Attempt legitimate non-interactive re-authentication (API key / ADC / existing token).

        Never bypasses CAPTCHA, MFA, or interactive browser OAuth prompts.
        """
        probe = self.probe(provider)
        if probe.authenticated and probe.method in ("api_key", "adc", "oauth"):
            logger.info(
                "Auto-reauth probe succeeded for provider=%s via %s (%s)",
                provider,
                probe.method,
                probe.detail,
            )
            state.status = ProviderStatus.READY
            state.auth_url = None
            state.device_code = None
            state.last_error = None
            state.updated_at = utc_now()
            await self._emit_event(
                RouterEvent(
                    event_type="provider_ready",
                    provider=provider,
                    payload={"method": probe.method, "detail": probe.detail},
                )
            )
            return True
        return False

    async def mark_auth_required(
        self,
        provider: str,
        state: ProviderState,
        reason: str,
        auth_url: str | None = None,
        device_code: str | None = None,
    ) -> None:
        state.status = ProviderStatus.AUTH_REQUIRED
        state.last_error = reason
        if auth_url:
            state.auth_url = auth_url
        if device_code:
            state.device_code = device_code
        state.updated_at = utc_now()

        await self._emit_event(
            RouterEvent(
                event_type="auth_required",
                provider=provider,
                payload={
                    "reason": reason,
                    "auth_url": state.auth_url,
                    "device_code": state.device_code,
                },
            )
        )
        self._start_login_completion_watcher(provider, state)

    async def trigger_interactive_login(
        self,
        provider: str,
        state: ProviderState,
    ) -> dict[str, str | None]:
        """Trigger the CLI's legitimate interactive login command inside its session for Web UI completion."""
        adapter = self._adapters[provider]
        login_cmd = adapter.build_login_command()
        if not login_cmd:
            return {"status": "unsupported", "auth_url": state.auth_url, "device_code": state.device_code}

        # Start or restart the session running the login command so the user can interact via Web xterm.js
        await self._release(provider)
        await self._backend.start(
            provider=provider,
            command=login_cmd,
            env=adapter.build_env(),
            cwd=str(self._settings.workspace_path),
        )
        await asyncio.sleep(0.5)
        recent = await self._backend.read_recent_output(provider)
        url = adapter.extract_oauth_url(recent) or state.auth_url
        code = adapter.extract_device_code(recent) or state.device_code
        await self.mark_auth_required(
            provider=provider,
            state=state,
            reason="Interactive login initiated from Web dashboard",
            auth_url=url,
            device_code=code,
        )
        return {"status": "login_started", "auth_url": url, "device_code": code}

    def _start_login_completion_watcher(self, provider: str, state: ProviderState) -> None:
        existing = self._watch_tasks.get(provider)
        if existing and not existing.done():
            return

        async def _watch() -> None:
            timeout = self._settings.router_auth_wait_timeout_sec
            elapsed = 0.0
            adapter = self._adapters[provider]
            while elapsed < timeout and state.status == ProviderStatus.AUTH_REQUIRED:
                await asyncio.sleep(2.0)
                elapsed += 2.0
                recent = await self._backend.read_recent_output(provider)
                new_url = adapter.extract_oauth_url(recent)
                new_code = adapter.extract_device_code(recent)
                if (new_url and new_url != state.auth_url) or (new_code and new_code != state.device_code):
                    state.auth_url = new_url or state.auth_url
                    state.device_code = new_code or state.device_code
                    await self._emit_event(
                        RouterEvent(
                            event_type="auth_required",
                            provider=provider,
                            payload={
                                "reason": state.last_error or "Login required",
                                "auth_url": state.auth_url,
                                "device_code": state.device_code,
                            },
                        )
                    )

                probe = self.probe(provider)
                if probe.authenticated:
                    state.status = ProviderStatus.READY
                    state.auth_url = None
                    state.device_code = None
                    state.last_error = None
                    state.updated_at = utc_now()
                    await self._emit_event(
                        RouterEvent(
                            event_type="provider_ready",
                            provider=provider,
                            payload={"method": probe.method, "detail": "Authentication restored"},
                        )
                    )
                    return

        self._watch_tasks[provider] = asyncio.create_task(
            _watch(), name=f"auth-watch-{provider}"
        )

    async def stop_all(self) -> None:
        for t in self._watch_tasks.values():
            if not t.done():
                t.cancel()
        self._watch_tasks.clear()
