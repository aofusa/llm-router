"""Non-PTY execution providers: local_llamacpp (CPU text-only) and openai_compatible HTTP."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import httpx

from llm_router.config import RouterSettings
from llm_router.logging_utils import mask_secrets
from llm_router.models import RouteAction, RouteDecision
from llm_router.providers.registry import ProviderConfig
from llm_router.router.model_resolver import resolve_model_path

logger = logging.getLogger(__name__)

SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class _SessionHistoryStore:
    """Stores per-session chat history safely under state_dir/sessions/."""

    def __init__(self, state_dir: Path) -> None:
        self._root = (state_dir.resolve() / "sessions").resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _file_for(self, session_id: str, provider_id: str) -> Path:
        if not SAFE_KEY_RE.fullmatch(session_id) or not SAFE_KEY_RE.fullmatch(provider_id):
            raise ValueError("Invalid session_id or provider_id")
        target = (self._root / f"{session_id}__{provider_id}.jsonl").resolve()
        if not target.is_relative_to(self._root):
            raise ValueError("Path traversal detected")
        return target

    def load(self, session_id: str, provider_id: str, max_messages: int = 20) -> list[dict[str, str]]:
        path = self._file_for(session_id, provider_id)
        if not path.is_file():
            return []
        msgs: list[dict[str, str]] = []
        for line in path.read_text(encoding="utf-8").splitlines()[-max_messages:]:
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and "role" in obj and "content" in obj:
                    msgs.append({"role": str(obj["role"]), "content": str(obj["content"])})
            except json.JSONDecodeError:
                continue
        return msgs

    def append(self, session_id: str, provider_id: str, role: str, content: str) -> None:
        path = self._file_for(session_id, provider_id)
        rec = {"role": role, "content": mask_secrets(content)[:16000]}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


class LocalLlamaCppExecutor:
    """Executes user prompts directly on a local CPU text-only GGUF model."""

    def __init__(self, config: ProviderConfig, settings: RouterSettings) -> None:
        self.config = config
        self.settings = settings
        self._history = _SessionHistoryStore(settings.state_path)
        self._llm: Any = None
        self._loaded = False
        self._model_path: Path | None = None

    def load(self) -> bool:
        if self._loaded and self._llm is not None:
            return True

        # Resolve model path using shared HF cache logic
        tmp_settings = self.settings.model_copy(
            update={
                "router_llm_model": self.config.model_preset,
                "router_llm_model_path": self.config.model_path or self.settings.router_llm_model_path,
            }
        )
        tmp_settings.cli_model_path = self.config.model_path or self.settings.cli_model_path
        tmp_settings.cli_hf_cache_dir = self.settings.cli_hf_cache_dir
        res = resolve_model_path(tmp_settings)
        self._model_path = res.path
        if res.path is None or not res.path.is_file():
            logger.warning(
                "local_llamacpp provider '%s' model '%s' not found (searched=%s)",
                self.config.id,
                self.config.model_preset,
                res.searched_locations,
            )
            return False

        try:
            from llama_cpp import Llama
        except ImportError:
            logger.warning("llama-cpp-python is not installed for provider '%s'", self.config.id)
            return False

        self._llm = Llama(
            model_path=str(res.path),
            n_ctx=self.config.n_ctx,
            n_threads=self.config.n_threads,
            n_gpu_layers=0,
            verbose=False,
        )
        self._loaded = True
        return True

    def is_ready(self) -> bool:
        return self._loaded and self._llm is not None

    async def execute(self, session_id: str, prompt: str) -> tuple[str, RouteDecision]:
        if not self.is_ready():
            if not await asyncio.to_thread(self.load):
                return "", RouteDecision(
                    action=RouteAction.FAILOVER_ERROR,
                    confidence=1.0,
                    reason=f"Local model '{self.config.model_preset}' is not available",
                    handoff_needed=True,
                    source="rule",
                )

        messages = self._history.load(session_id, self.config.id)
        messages.append({"role": "user", "content": prompt})

        def _run() -> str:
            assert self._llm is not None
            out = self._llm.create_chat_completion(
                messages=messages,
                max_tokens=512,
                temperature=0.2,
            )
            return str(out["choices"][0]["message"]["content"]).strip()

        try:
            reply = await asyncio.to_thread(_run)
            self._history.append(session_id, self.config.id, "user", prompt)
            self._history.append(session_id, self.config.id, "assistant", reply)
            return reply, RouteDecision(
                action=RouteAction.COMPLETE,
                confidence=1.0,
                reason=f"Completed via local_llamacpp ({self.config.model_preset})",
                handoff_needed=False,
                source="local_llm",
            )
        except Exception as exc:
            return "", RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"local_llamacpp execution error: {exc}",
                handoff_needed=True,
                source="rule",
            )


class OpenAICompatibleExecutor:
    """Executes user prompts against any OpenAI Chat Completions compatible HTTP service."""

    def __init__(self, config: ProviderConfig, settings: RouterSettings) -> None:
        self.config = config
        self.settings = settings
        self._history = _SessionHistoryStore(settings.state_path)

    def _resolve_api_key(self) -> str:
        if not self.config.api_key_env:
            return ""
        return os.environ.get(self.config.api_key_env, "").strip()

    async def execute(self, session_id: str, prompt: str) -> tuple[str, RouteDecision]:
        if not self.config.base_url or not self.config.model:
            return "", RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason="openai_compatible provider missing base_url or model",
                handoff_needed=True,
                source="rule",
            )

        url = f"{self.config.base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        api_key = self._resolve_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        messages = self._history.load(session_id, self.config.id)
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.config.model,
            "messages": messages,
        }

        try:
            async with httpx.AsyncClient(timeout=self.config.timeout_sec) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException:
            return "", RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"HTTP timeout contacting {self.config.id}",
                handoff_needed=True,
                source="rule",
            )
        except httpx.HTTPError as exc:
            return "", RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"HTTP connection error contacting {self.config.id}: {exc}",
                handoff_needed=True,
                source="rule",
            )

        if resp.status_code == 429:
            return resp.text[:500], RouteDecision(
                action=RouteAction.FAILOVER_RATE_LIMIT,
                confidence=1.0,
                reason=f"HTTP 429 rate limit from {self.config.id}",
                handoff_needed=True,
                source="rule",
            )
        if resp.status_code in (401, 403):
            return resp.text[:500], RouteDecision(
                action=RouteAction.FAILOVER_AUTH,
                confidence=1.0,
                reason=f"HTTP {resp.status_code} authentication error from {self.config.id}",
                handoff_needed=True,
                source="rule",
            )
        if resp.status_code >= 400:
            return resp.text[:500], RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"HTTP {resp.status_code} error from {self.config.id}",
                handoff_needed=True,
                source="rule",
            )

        try:
            data = resp.json()
            reply = str(data["choices"][0]["message"]["content"]).strip()
        except Exception as exc:
            return resp.text[:500], RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"Invalid OpenAI-compatible JSON response: {exc}",
                handoff_needed=True,
                source="rule",
            )

        self._history.append(session_id, self.config.id, "user", prompt)
        self._history.append(session_id, self.config.id, "assistant", reply)
        return reply, RouteDecision(
            action=RouteAction.COMPLETE,
            confidence=1.0,
            reason=f"Completed via openai_compatible ({self.config.model})",
            handoff_needed=False,
            source="rule",
        )
