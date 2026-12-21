"""Core routing orchestrator with priority selection, failover, and cross-model handoff."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

from llm_router.auth.manager import AuthManager
from llm_router.config import VALID_PROVIDERS, RouterSettings
from llm_router.handoff.manager import HandoffManager
from llm_router.models import (
    FailoverAttempt,
    ProviderState,
    ProviderStatus,
    RouteAction,
    RouteDecision,
    RouterEvent,
    RuntimeDynamicConfig,
    TaskResult,
    utc_now,
)
from llm_router.providers.base import ProviderAdapter, create_provider_adapters
from llm_router.router.local_llm import LocalRouterLLM, create_local_router_llm
from llm_router.router.rule_detector import RuleDetector
from llm_router.sessions.base import SessionBackend
from llm_router.sessions.pty_backend import NativePtyBackend
from llm_router.sessions.tmux_backend import TmuxBackend

logger = logging.getLogger(__name__)


def create_session_backend(settings: RouterSettings) -> SessionBackend:
    if settings.session_backend == "tmux":
        return TmuxBackend(
            state_dir=settings.state_path,
            session_name=settings.tmux_session_name,
        )
    return NativePtyBackend(
        state_dir=settings.state_path,
        max_buffer_bytes=settings.router_max_output_bytes,
    )


class RoutingOrchestrator:
    """Coordinates persistent CLI sessions, local LLM routing, failover, and handoffs."""

    def __init__(
        self,
        settings: RouterSettings,
        backend: SessionBackend | None = None,
        adapters: dict[str, ProviderAdapter] | None = None,
        local_llm: LocalRouterLLM | None = None,
    ) -> None:
        self.settings = settings
        self.settings.ensure_directories()
        self.backend = backend or create_session_backend(settings)
        self.adapters = adapters or create_provider_adapters(settings)
        self.rule_detector = RuleDetector()
        self.local_llm = local_llm or create_local_router_llm(settings)
        self.handoff = HandoffManager(settings.state_path, settings.workspace_path)
        self.auth = AuthManager(settings, self.adapters, self.backend, self._emit_event)

        dyn = settings.load_dynamic_config()
        self._priority: list[str] = list(dyn.priority)
        self._states: dict[str, ProviderState] = {}
        for idx, name in enumerate(self._priority):
            enabled = dyn.enabled.get(name, True)
            self._states[name] = ProviderState(
                name=name,
                enabled=enabled,
                priority_index=idx,
                status=ProviderStatus.STARTING if enabled else ProviderStatus.DISABLED,
            )

        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_last_provider: dict[str, str] = {}
        self._tasks: dict[str, TaskResult] = {}
        self._event_subscribers: set[asyncio.Queue[RouterEvent]] = set()
        self._started = False

    async def startup(self, auto_start_providers: bool = True) -> None:
        if self._started:
            return
        self._started = True
        if auto_start_providers:
            for name in self._priority:
                st = self._states[name]
                if not st.enabled:
                    st.status = ProviderStatus.DISABLED
                    continue
                await self.start_provider(name)

    async def shutdown(self) -> None:
        await self.auth.stop_all()
        await self.backend.stop_all()
        self._started = False

    async def start_provider(self, provider: str) -> ProviderState:
        st = self._states[provider]
        adapter = self.adapters[provider]
        if not st.enabled:
            st.status = ProviderStatus.DISABLED
            return st
        if not adapter.is_binary_available():
            st.status = ProviderStatus.ERROR
            st.last_error = f"CLI binary not found: {adapter.build_start_command()[0]}"
            st.updated_at = utc_now()
            return st

        try:
            await self.backend.start(
                provider=provider,
                command=adapter.build_start_command(),
                env=adapter.build_env(),
                cwd=str(self.settings.workspace_path),
            )
            st.status = ProviderStatus.READY
            st.last_error = None
            st.updated_at = utc_now()
            await self._emit_event(RouterEvent(event_type="provider_ready", provider=provider))
        except Exception as exc:
            st.status = ProviderStatus.ERROR
            st.last_error = str(exc)
            st.updated_at = utc_now()
            logger.error("Failed to start provider=%s: %s", provider, exc)
        return st

    async def restart_provider(self, provider: str) -> ProviderState:
        await self.backend.stop(provider)
        return await self.start_provider(provider)

    def list_providers(self) -> list[ProviderState]:
        self._refresh_cooldowns()
        return [self._states[name] for name in self._priority]

    def get_provider(self, provider: str) -> ProviderState:
        if provider not in self._states:
            raise KeyError(f"Unknown provider: {provider}")
        self._refresh_cooldowns()
        return self._states[provider]

    async def update_priority(self, new_priority: list[str]) -> list[ProviderState]:
        cleaned = [p.strip().lower() for p in new_priority if p.strip().lower() in VALID_PROVIDERS]
        for p in VALID_PROVIDERS:
            if p not in cleaned:
                cleaned.append(p)
        self._priority = list(dict.fromkeys(cleaned))
        for idx, name in enumerate(self._priority):
            self._states[name].priority_index = idx
            self._states[name].updated_at = utc_now()
        self._persist_dynamic_config()
        await self._emit_event(
            RouterEvent(event_type="priority_updated", payload={"priority": self._priority})
        )
        return self.list_providers()

    async def set_provider_enabled(self, provider: str, enabled: bool) -> ProviderState:
        if provider not in self._states:
            raise KeyError(f"Unknown provider: {provider}")
        st = self._states[provider]
        st.enabled = enabled
        st.updated_at = utc_now()
        if not enabled:
            st.status = ProviderStatus.DISABLED
            await self.backend.stop(provider)
        else:
            st.status = ProviderStatus.STARTING
            await self.start_provider(provider)
        self._persist_dynamic_config()
        await self._emit_event(
            RouterEvent(
                event_type="provider_toggled",
                provider=provider,
                payload={"enabled": enabled, "status": st.status.value},
            )
        )
        return st

    def _persist_dynamic_config(self) -> None:
        cfg = RuntimeDynamicConfig(
            priority=list(self._priority),
            enabled={name: self._states[name].enabled for name in VALID_PROVIDERS},
        )
        self.settings.save_dynamic_config(cfg)

    def _refresh_cooldowns(self) -> None:
        now = utc_now()
        for st in self._states.values():
            if st.status == ProviderStatus.RATE_LIMITED and st.cooldown_until and now >= st.cooldown_until:
                st.status = ProviderStatus.READY
                st.cooldown_until = None
                st.last_error = None
                st.updated_at = now

    def _candidate_order(self, preferred_provider: str | None = None) -> list[str]:
        self._refresh_cooldowns()
        order = list(self._priority)
        if preferred_provider and preferred_provider in order:
            order.remove(preferred_provider)
            order.insert(0, preferred_provider)
        return order

    def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        if session_id not in self._session_locks:
            self._session_locks[session_id] = asyncio.Lock()
        return self._session_locks[session_id]

    async def submit_task(
        self,
        prompt: str,
        session_id: str | None = None,
        preferred_provider: str | None = None,
    ) -> TaskResult:
        sid = session_id or f"sess-{uuid.uuid4().hex[:12]}"
        tid = f"task-{uuid.uuid4().hex[:12]}"
        result = TaskResult(task_id=tid, session_id=sid, status="running")
        self._tasks[tid] = result

        lock = self._get_session_lock(sid)
        async with lock:
            attempts: list[FailoverAttempt] = []
            handoff_used = False
            last_partial_output = ""
            last_fail_reason = ""
            prev_provider = self._session_last_provider.get(sid)

            for provider in self._candidate_order(preferred_provider):
                st = self._states[provider]
                if not st.enabled or st.status == ProviderStatus.DISABLED:
                    attempts.append(FailoverAttempt(provider=provider, status="skipped", reason="disabled"))
                    continue
                if st.status == ProviderStatus.RATE_LIMITED:
                    attempts.append(
                        FailoverAttempt(provider=provider, status="skipped", reason="rate_limited_cooldown")
                    )
                    continue
                if st.status == ProviderStatus.AUTH_REQUIRED:
                    recovered = await self.auth.attempt_auto_reauth(provider, st)
                    if not recovered:
                        attempts.append(
                            FailoverAttempt(provider=provider, status="skipped", reason="auth_required")
                        )
                        continue

                if not self.backend.is_alive(provider):
                    await self.start_provider(provider)
                    if st.status != ProviderStatus.READY:
                        attempts.append(
                            FailoverAttempt(
                                provider=provider,
                                status="failed",
                                reason=st.last_error or "failed_to_start",
                            )
                        )
                        continue

                # Determine whether we are handing off across providers
                effective_prompt = prompt
                if prev_provider and prev_provider != provider:
                    summary = await self.local_llm.summarize_handoff(
                        original_prompt=prompt,
                        previous_provider=prev_provider,
                        partial_output=last_partial_output,
                    )
                    effective_prompt = self.handoff.build_handoff_prompt(
                        session_id=sid,
                        original_prompt=prompt,
                        previous_provider=prev_provider,
                        partial_output=last_partial_output,
                        reason=last_fail_reason or "provider_switch",
                        summary=summary,
                    )
                    handoff_used = True

                output_text, decision = await self._execute_on_provider(provider, effective_prompt)
                if decision.action == RouteAction.COMPLETE:
                    self._session_last_provider[sid] = provider
                    self.handoff.record_turn(
                        session_id=sid,
                        provider=provider,
                        prompt=prompt,
                        output=output_text,
                        status="completed",
                        reason=decision.reason,
                    )
                    attempts.append(
                        FailoverAttempt(provider=provider, status="completed", reason=decision.reason)
                    )
                    result.status = "completed"
                    result.provider = provider
                    result.output = output_text
                    result.handoff_used = handoff_used
                    result.attempts = attempts
                    result.completed_at = utc_now()
                    await self._emit_event(
                        RouterEvent(
                            event_type="task_completed",
                            provider=provider,
                            session_id=sid,
                            task_id=tid,
                            payload={"handoff_used": handoff_used},
                        )
                    )
                    return result

                # Handle failover transitions
                last_partial_output = output_text
                last_fail_reason = decision.reason
                prev_provider = provider
                attempts.append(
                    FailoverAttempt(
                        provider=provider,
                        status=decision.action.value,
                        reason=decision.reason,
                    )
                )

                if decision.action == RouteAction.FAILOVER_RATE_LIMIT:
                    st.status = ProviderStatus.RATE_LIMITED
                    st.last_error = decision.reason
                    st.cooldown_until = utc_now() + timedelta(
                        seconds=self.settings.router_rate_limit_cooldown_sec
                    )
                    st.updated_at = utc_now()
                elif decision.action == RouteAction.FAILOVER_AUTH:
                    await self.auth.mark_auth_required(
                        provider=provider,
                        state=st,
                        reason=decision.reason,
                        auth_url=decision.auth_hint,
                        device_code=decision.device_code,
                    )
                else:
                    st.status = ProviderStatus.ERROR
                    st.last_error = decision.reason
                    st.updated_at = utc_now()

                await self._emit_event(
                    RouterEvent(
                        event_type="provider_failover",
                        provider=provider,
                        session_id=sid,
                        task_id=tid,
                        payload={"action": decision.action.value, "reason": decision.reason},
                    )
                )

            # All providers exhausted
            result.status = "failed"
            result.attempts = attempts
            result.handoff_used = handoff_used
            result.error = "All enabled providers failed or are unavailable."
            result.retry_after_sec = self._compute_retry_after()
            result.completed_at = utc_now()
            return result

    async def _execute_on_provider(
        self, provider: str, prompt: str
    ) -> tuple[str, RouteDecision]:
        st = self._states[provider]
        adapter = self.adapters[provider]
        st.status = ProviderStatus.BUSY
        st.updated_at = utc_now()

        before = await self.backend.read_recent_output(provider, max_bytes=self.settings.router_max_output_bytes)
        before_len = len(before)

        single_line_prompt = " ".join(prompt.splitlines()).strip()
        try:
            await self.backend.send_input(provider, single_line_prompt, submit=True)
        except Exception as exc:
            return "", RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"Failed to write input to session: {exc}",
                handoff_needed=True,
                source="rule",
            )

        loop = asyncio.get_running_loop()
        start_time = loop.time()
        last_change_time = start_time
        last_delta = ""
        timed_out = False

        while True:
            await asyncio.sleep(0.1)
            now = loop.time()
            current = await self.backend.read_recent_output(
                provider, max_bytes=self.settings.router_max_output_bytes
            )
            raw_delta = current[before_len:] if len(current) >= before_len else current
            delta = self._strip_echo(raw_delta, single_line_prompt)

            if delta != last_delta:
                last_delta = delta
                last_change_time = now

            alive = self.backend.is_alive(provider)
            exit_code = self.backend.get_exit_code(provider)

            # Fast deterministic check during streaming
            early = self.rule_detector.evaluate(
                adapter=adapter,
                output_text=delta,
                process_alive=alive,
                exit_code=exit_code,
                timed_out=False,
            )
            if early is not None:
                return delta.strip(), early

            # Check prompt ready + brief settle window
            idle_elapsed = now - last_change_time
            if delta.strip() and adapter.detect_prompt_ready(delta) and idle_elapsed >= 0.25:
                break

            if delta.strip() and idle_elapsed >= self.settings.router_idle_settle_sec:
                break

            if now - start_time >= self.settings.router_turn_timeout_sec:
                timed_out = True
                break

        alive = self.backend.is_alive(provider)
        exit_code = self.backend.get_exit_code(provider)
        rule_decision = self.rule_detector.evaluate(
            adapter=adapter,
            output_text=last_delta,
            process_alive=alive,
            exit_code=exit_code,
            timed_out=timed_out,
        )
        if rule_decision is not None:
            return last_delta.strip(), rule_decision

        # Stage-2 local LLM verification
        llm_decision = await self.local_llm.classify_output(
            provider=provider,
            prompt_sent=prompt,
            output_snippet=last_delta,
        )
        if llm_decision.action == RouteAction.COMPLETE:
            st.status = ProviderStatus.READY
            st.updated_at = utc_now()
        return last_delta.strip(), llm_decision

    @staticmethod
    def _strip_echo(delta: str, prompt: str) -> str:
        cleaned = delta.replace("\r\n", "\n").replace("\r", "\n")
        if prompt and cleaned.startswith(prompt):
            cleaned = cleaned[len(prompt):].lstrip("\n")
        return cleaned

    def _compute_retry_after(self) -> int:
        now = utc_now()
        waits: list[int] = []
        for st in self._states.values():
            if st.cooldown_until and st.cooldown_until > now:
                waits.append(int((st.cooldown_until - now).total_seconds()))
        return min(waits) if waits else 60

    def get_task(self, task_id: str) -> TaskResult | None:
        return self._tasks.get(task_id)

    async def _emit_event(self, event: RouterEvent) -> None:
        for q in list(self._event_subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def subscribe_events(self) -> AsyncIterator[RouterEvent]:
        q: asyncio.Queue[RouterEvent] = asyncio.Queue(maxsize=128)
        self._event_subscribers.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._event_subscribers.discard(q)
