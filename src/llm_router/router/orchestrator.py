"""Core routing orchestrator supporting CLI PTY, local_llamacpp, and openai_compatible providers."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

from llm_router.auth.manager import AuthManager
from llm_router.chat import handoff as history_text
from llm_router.chat.store import Database, Store, recover
from llm_router.config import RouterSettings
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
from llm_router.providers.base import Launch, ProviderAdapter
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.executors import LocalLlamaCppExecutor, OpenAICompatibleExecutor
from llm_router.providers.gemini import GeminiAdapter
from llm_router.providers.grok import GrokAdapter
from llm_router.providers.registry import (
    ProviderConfig,
    ProvidersFileConfig,
    load_providers_config,
)
from llm_router.providers.screen import FailKind, classify_known_error
from llm_router.router.local_llm import LocalRouterLLM, create_local_router_llm
from llm_router.router.panes import Attempt, PaneManager, Turn, describe
from llm_router.router.rule_detector import RuleDetector
from llm_router.sessions.base import SessionBackend
from llm_router.sessions.pty_backend import PRIVATE_ENV, NativePtyBackend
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


def _adapter_for_config(cfg: ProviderConfig) -> ProviderAdapter:
    if cfg.adapter == "claude" or cfg.id == "claude":
        return ClaudeAdapter(cfg.command or "claude")
    if cfg.adapter == "grok" or cfg.id == "grok":
        return GrokAdapter(cfg.command or "grok")
    if cfg.adapter == "gemini" or cfg.id == "gemini":
        return GeminiAdapter(cfg.command or "agy")
    ad = ProviderAdapter(cfg.command or cfg.id)
    ad.name = cfg.id
    return ad


class HostPlace:
    """サーバを動かすユーザーの環境でそのまま CLI を動かす(アカウント機能が無効のとき)。"""

    owner = ""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def base_env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV}

    def wrap(self, command: list[str], env: dict[str, str], cwd: str) -> tuple[list[str], dict[str, str]]:
        return command, env


class RoutingOrchestrator:
    """Coordinates persistent CLI sessions, local LLM execution, external HTTP providers, failover, and handoffs."""

    def __init__(
        self,
        settings: RouterSettings,
        backend: SessionBackend | None = None,
        adapters: dict[str, ProviderAdapter] | None = None,
        local_llm: LocalRouterLLM | None = None,
        providers_config: ProvidersFileConfig | None = None,
    ) -> None:
        self.settings = settings
        self.settings.ensure_directories()
        self.backend = backend or create_session_backend(settings)
        self.panes = PaneManager(self.backend, settings.state_path, hook_tcp=settings.router_accounts_enabled)
        self.place = HostPlace(settings.workspace_path)
        self.db = Database(settings.state_path / "router.db", settings.database_url)
        recover(self.db)
        self.store = Store(self.db)
        self.rule_detector = RuleDetector()
        self.local_llm = local_llm or create_local_router_llm(settings)
        self.handoff = HandoffManager(settings.state_path, settings.workspace_path)

        # Build provider registry:
        # 1. Explicit providers_config if supplied
        # 2. Explicit adapters dict (unit/integration test injection compatibility)
        # 3. load_providers_config(settings) -> providers.json if present, else local functiongemma only
        if providers_config is not None:
            pfile = providers_config
        elif adapters is not None:
            pfile = ProvidersFileConfig(
                version=1,
                default_priority=list(adapters.keys()),
                providers=[
                    ProviderConfig(
                        id=k,
                        type="cli_pty",
                        enabled=settings.get_enabled_map().get(k, True),
                        command=" ".join(v.build_start_command()),
                        adapter=k if k in ("claude", "grok", "gemini") else "generic",
                    )
                    for k, v in adapters.items()
                ],
            )
        else:
            pfile = load_providers_config(settings)

        self._provider_configs: dict[str, ProviderConfig] = {p.id: p for p in pfile.providers}
        self.adapters: dict[str, ProviderAdapter] = {}
        self._local_executors: dict[str, LocalLlamaCppExecutor] = {}
        self._http_executors: dict[str, OpenAICompatibleExecutor] = {}

        for pcfg in pfile.providers:
            if pcfg.type == "cli_pty":
                if adapters and pcfg.id in adapters:
                    self.adapters[pcfg.id] = adapters[pcfg.id]
                else:
                    self.adapters[pcfg.id] = _adapter_for_config(pcfg)
            elif pcfg.type == "local_llamacpp":
                self._local_executors[pcfg.id] = LocalLlamaCppExecutor(pcfg, settings)
            elif pcfg.type in ("openai_compatible", "anthropic_http"):
                self._http_executors[pcfg.id] = OpenAICompatibleExecutor(pcfg, settings)

        self.auth = AuthManager(settings, self.adapters, self.backend, self._emit_event, self.panes.close)

        default_priority = list(pfile.default_priority) or [p.id for p in pfile.providers]
        default_enabled = {p.id: p.enabled for p in pfile.providers}
        dyn = settings.load_dynamic_config(
            default_priority=default_priority,
            default_enabled=default_enabled,
        )
        self._priority: list[str] = list(dyn.priority)
        self._states: dict[str, ProviderState] = {}
        for idx, name in enumerate(self._priority):
            pcfg = self._provider_configs[name]
            enabled = dyn.enabled.get(name, pcfg.enabled)
            model_label = pcfg.model or (pcfg.model_preset if pcfg.type == "local_llamacpp" else None)
            self._states[name] = ProviderState(
                name=name,
                provider_type=pcfg.type,
                fallback_only=pcfg.fallback_only,
                model=model_label,
                enabled=enabled,
                priority_index=idx,
                status=ProviderStatus.STARTING if enabled else ProviderStatus.DISABLED,
            )

        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_last_provider: dict[str, str] = {}
        self._tasks: dict[str, TaskResult] = {}
        self._event_subscribers: set[asyncio.Queue[RouterEvent]] = set()
        self._integration_adapters: list[Any] = []
        self._background: set[asyncio.Task[None]] = set()
        self._started = False

    def register_integration_adapter(self, adapter: Any) -> None:
        self._integration_adapters.append(adapter)

    @property
    def provider_configs(self) -> dict[str, ProviderConfig]:
        return self._provider_configs

    @property
    def provider_states(self) -> dict[str, ProviderState]:
        return self._states

    def has_provider(self, name: str) -> bool:
        return name in self._states

    def get_provider_config(self, name: str) -> ProviderConfig:
        return self._provider_configs[name]

    async def startup(self, auto_start_providers: bool = True) -> None:
        if self._started:
            return
        self._started = True
        await self.panes.start()
        if auto_start_providers:
            for name in self._priority:
                st = self._states[name]
                if not st.enabled:
                    st.status = ProviderStatus.DISABLED
                    continue
                await self.start_provider(name)
        for integ in self._integration_adapters:
            try:
                await integ.startup(self)
            except Exception as exc:
                logger.warning("Integration adapter startup failed: %s", exc)

    async def shutdown(self) -> None:
        for integ in self._integration_adapters:
            try:
                await integ.shutdown()
            except Exception:
                pass
        await self.auth.stop_all()
        await self.panes.stop()
        await self.backend.stop_all()
        self._started = False

    async def start_provider(self, provider: str) -> ProviderState:
        st = self._states[provider]
        pcfg = self._provider_configs[provider]
        if not st.enabled:
            st.status = ProviderStatus.DISABLED
            return st

        if pcfg.type == "local_llamacpp":
            exec_obj = self._local_executors[provider]
            loaded = await asyncio.to_thread(exec_obj.load)
            st.status = ProviderStatus.READY if loaded else ProviderStatus.ERROR
            st.last_error = None if loaded else f"Local model '{pcfg.model_preset}' not found"
            st.updated_at = utc_now()
            return st

        if pcfg.type in ("openai_compatible", "anthropic_http"):
            if pcfg.base_url and pcfg.model:
                st.status = ProviderStatus.READY
                st.last_error = None
            else:
                st.status = ProviderStatus.ERROR
                st.last_error = "Missing base_url or model in provider config"
            st.updated_at = utc_now()
            return st

        # cli_pty provider
        adapter = self.adapters[provider]
        if not adapter.is_binary_available():
            st.status = ProviderStatus.ERROR
            st.last_error = f"CLI binary not found: {adapter.build_start_command()[0]}"
            st.updated_at = utc_now()
            return st

        try:
            if not self.backend.is_alive(provider):
                self.panes.residents.pop(provider, None)
                await self.panes.launch(self.place, provider, adapter, Launch(), str(self.settings.workspace_path), {}, pane=provider)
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
        if self._provider_configs[provider].type == "cli_pty":
            await self._close_task_panes(provider)
        return await self.start_provider(provider)

    async def _close_task_panes(self, provider: str) -> None:
        await self.panes.close(provider)
        await self.panes.close_where(lambda r: r.owner == "" and r.provider == provider and (r.conversation or "task:").startswith("task:"))

    def list_providers(self) -> list[ProviderState]:
        self._refresh_cooldowns()
        return [self._states[name] for name in self._priority]

    def get_provider(self, provider: str) -> ProviderState:
        if provider not in self._states:
            raise KeyError(f"Unknown provider: {provider}")
        self._refresh_cooldowns()
        return self._states[provider]

    async def update_priority(self, new_priority: list[str]) -> list[ProviderState]:
        known = set(self._states.keys())
        cleaned = [p.strip().lower() for p in new_priority if p.strip().lower() in known]
        for p in self._priority:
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
            if self._provider_configs[provider].type == "cli_pty":
                await self._close_task_panes(provider)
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
            enabled={name: self._states[name].enabled for name in self._states},
        )
        self.settings.save_dynamic_config(cfg)

    def _refresh_cooldowns(self) -> None:
        now = utc_now()
        for st in self._states.values():
            if st.status in (ProviderStatus.RATE_LIMITED, ProviderStatus.ERROR) and st.cooldown_until and now >= st.cooldown_until:
                st.status = ProviderStatus.READY
                st.cooldown_until = None
                st.last_error = None
                st.updated_at = now

    def _candidate_order(self, preferred_provider: str | None = None) -> list[str]:
        self._refresh_cooldowns()
        primary = [p for p in self._priority if not self._provider_configs[p].fallback_only]
        fallbacks = [p for p in self._priority if self._provider_configs[p].fallback_only]
        order = primary + fallbacks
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
        while len(self._tasks) > 1000 and next(iter(self._tasks.values())).completed_at:
            self._tasks.pop(next(iter(self._tasks)))
        try:
            return await self._run_task(result, prompt, preferred_provider)
        except BaseException as exc:
            result.status, result.error, result.completed_at = "failed", str(exc) or type(exc).__name__, utc_now()
            raise

    async def _run_task(self, result: TaskResult, prompt: str, preferred_provider: str | None) -> TaskResult:
        sid, tid = result.session_id, result.task_id
        lock = self._get_session_lock(sid)
        async with lock:
            attempts: list[FailoverAttempt] = []
            handoff_used = False
            last_partial_output = ""
            last_fail_reason = ""
            prev_provider = self._session_last_provider.get(sid)

            for provider in self._candidate_order(preferred_provider):
                st = self._states[provider]
                pcfg = self._provider_configs[provider]

                if not st.enabled or st.status == ProviderStatus.DISABLED:
                    attempts.append(FailoverAttempt(provider=provider, status="skipped", reason="disabled"))
                    continue
                if st.status == ProviderStatus.RATE_LIMITED:
                    attempts.append(
                        FailoverAttempt(provider=provider, status="skipped", reason="rate_limited_cooldown")
                    )
                    continue
                if st.status == ProviderStatus.AUTH_REQUIRED:
                    if pcfg.type == "cli_pty":
                        recovered = await self.auth.attempt_auto_reauth(provider, st)
                        if not recovered:
                            attempts.append(
                                FailoverAttempt(provider=provider, status="skipped", reason="auth_required")
                            )
                            continue
                    else:
                        attempts.append(
                            FailoverAttempt(provider=provider, status="skipped", reason="auth_required")
                        )
                        continue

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

                output_text, decision, wrote = await self._execute_on_provider(provider, sid, effective_prompt, result)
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
                    await self._notify_task_completed(result)
                    return result

                result.output = ""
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
                    if pcfg.type == "cli_pty":
                        await self.auth.mark_auth_required(
                            provider=provider,
                            state=st,
                            reason=decision.reason,
                            auth_url=decision.auth_hint,
                            device_code=decision.device_code,
                        )
                    else:
                        st.status = ProviderStatus.AUTH_REQUIRED
                        st.last_error = decision.reason
                        st.updated_at = utc_now()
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

                if wrote:
                    # 二重の投稿を避けるため、別のサービスで自動的にやり直さない
                    result.output = output_text
                    result.error = "The provider failed after writing to an external service. Check the result before retrying."
                    break

            result.status = "failed"
            result.attempts = attempts
            result.handoff_used = handoff_used
            result.error = result.error or "All enabled providers failed or are unavailable."
            result.retry_after_sec = self._compute_retry_after()
            result.completed_at = utc_now()
            return result

    async def _execute_on_provider(
        self, provider: str, session_id: str, prompt: str, result: TaskResult
    ) -> tuple[str, RouteDecision, bool]:
        """Run one turn. The last value tells whether an external service was written to."""
        st = self._states[provider]
        pcfg = self._provider_configs[provider]
        st.status = ProviderStatus.BUSY
        st.updated_at = utc_now()

        if pcfg.type != "cli_pty":
            output, decision = await self.execute_api(provider, session_id, prompt)
            if decision.action == RouteAction.COMPLETE:
                st.status = ProviderStatus.READY
                st.updated_at = utc_now()
            return output, decision, False

        adapter = self.adapters[provider]
        conversation = f"task:{session_id}"
        turn = Turn(
            on_text=lambda text: setattr(result, "output", text),
            on_attention=lambda _pane, text: self._emit_soon("attention", provider, result, {"message": text}),
            on_approval=lambda a: self._emit_soon("approval_required", provider, result, {"tool": a.tool, "question": a.question}),
        )
        try:
            resident, known = await self.panes.acquire(
                self.place, self.store, provider, adapter, Launch(), str(self.settings.workspace_path), {},
                conversation, title=session_id, limit=self.settings.router_max_resident, primary=True,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            at = Attempt(kind=FailKind.UNAVAILABLE, detail=str(exc))
        else:
            if not known and self._session_last_provider.get(session_id) == provider:
                prompt = self._with_history(session_id, prompt)
            limit = self.settings.router_turn_timeout_sec
            at = await self.panes.attempt(resident, prompt, turn, settle=self.settings.router_idle_settle_sec, idle=limit, total=limit)
            if at.kind is None:
                self.store.save_cli_session(conversation, provider, resident.session_id)
        decision = await self.decide(provider, adapter, prompt, at)
        if decision.action == RouteAction.COMPLETE:
            st.status = ProviderStatus.READY
            st.updated_at = utc_now()
        return at.text, decision, at.wrote

    async def execute_api(self, provider: str, session_id: str, prompt: str) -> tuple[str, RouteDecision]:
        """CLI ではないサービス(ローカルの GGUF、OpenAI 互換 HTTP)で実行する。"""
        executor = self._local_executors.get(provider) or self._http_executors[provider]
        return await executor.execute(session_id, prompt)

    async def fail_kind(self, provider: str, prompt: str, at: Attempt) -> FailKind:
        """理由の分からない失敗だけ、広めの規則とローカル LLM で種類を決める。"""
        if at.kind is not FailKind.UNKNOWN:
            return at.kind or FailKind.ERROR
        if kind := classify_known_error(at.detail):
            return kind
        if not at.detail or not self.local_llm.is_ready():
            return FailKind.ERROR
        guess = await self.local_llm.classify_output(provider=provider, prompt_sent=prompt, output_snippet=at.detail)
        return {
            RouteAction.FAILOVER_RATE_LIMIT: FailKind.RATE_LIMITED,
            RouteAction.FAILOVER_AUTH: FailKind.AUTH_REQUIRED,
        }.get(guess.action, FailKind.ERROR)

    async def decide(self, provider: str, adapter: ProviderAdapter, prompt: str, at: Attempt) -> RouteDecision:
        if at.kind is None and not at.stopped:
            return RouteDecision(action=RouteAction.COMPLETE, confidence=1.0, reason="Completed", handoff_needed=False, source="rule")
        kind = await self.fail_kind(provider, prompt, at)
        seen = f"{at.detail}\n{at.text}"
        return RouteDecision(
            action={
                FailKind.RATE_LIMITED: RouteAction.FAILOVER_RATE_LIMIT,
                FailKind.AUTH_REQUIRED: RouteAction.FAILOVER_AUTH,
            }.get(kind, RouteAction.FAILOVER_ERROR),
            confidence=0.98,
            reason=describe(kind, at.detail),
            auth_hint=adapter.extract_oauth_url(seen) if kind is FailKind.AUTH_REQUIRED else None,
            device_code=adapter.extract_device_code(seen) if kind is FailKind.AUTH_REQUIRED else None,
            handoff_needed=True,
            source="rule",
        )

    def _with_history(self, session_id: str, prompt: str) -> str:
        """CLI を起動し直して文脈を失ったとき、これまでのやり取りを添える。"""
        past = []
        for e in self.handoff.get_handoff_context(session_id)["recent_events"]:
            if e.get("status") == "completed":
                past += [
                    {"role": "user", "content": str(e["prompt"]), "provider": ""},
                    {"role": "assistant", "content": str(e["output"]), "provider": str(e["provider"])},
                ]
        return history_text.build(prompt, past, [])

    def _emit_soon(self, kind: str, provider: str, result: TaskResult, payload: dict[str, Any]) -> None:
        event = RouterEvent(event_type=kind, provider=provider, session_id=result.session_id, task_id=result.task_id, payload=payload)
        task = asyncio.get_running_loop().create_task(self._emit_event(event))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _compute_retry_after(self) -> int:
        now = utc_now()
        waits: list[int] = []
        for st in self._states.values():
            if st.cooldown_until and st.cooldown_until > now:
                waits.append(int((st.cooldown_until - now).total_seconds()))
        return min(waits) if waits else 60

    def get_task(self, task_id: str) -> TaskResult | None:
        return self._tasks.get(task_id)

    async def _notify_task_completed(self, result: TaskResult) -> None:
        for integ in self._integration_adapters:
            fn = getattr(integ, "on_task_completed", None)
            if callable(fn):
                try:
                    await fn(result)
                except Exception as exc:
                    logger.warning("Integration adapter on_task_completed failed: %s", exc)

    async def _emit_event(self, event: RouterEvent) -> None:
        for q in list(self._event_subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass
        for integ in self._integration_adapters:
            fn = getattr(integ, "on_event", None)
            if callable(fn):
                try:
                    await fn(event)
                except Exception as exc:
                    logger.warning("Integration adapter on_event failed: %s", exc)

    async def subscribe_events(self) -> AsyncIterator[RouterEvent]:
        q: asyncio.Queue[RouterEvent] = asyncio.Queue(maxsize=128)
        self._event_subscribers.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._event_subscribers.discard(q)
