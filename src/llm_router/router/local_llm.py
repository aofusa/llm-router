"""CPU-only, text-only local LLM router engine (FunctionGemma default, Gemma 4 E2B optional)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from llm_router.config import RouterSettings
from llm_router.models import RouteAction, RouteDecision
from llm_router.router.model_resolver import ModelResolution, resolve_model_path

logger = logging.getLogger(__name__)

JSON_OBJECT_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)

ROUTING_SYSTEM_PROMPT = (
    "You are a routing classifier for CLI LLM sessions. "
    "Given the latest CLI output snippet, classify the status into strict JSON with keys: "
    '"action" (one of "complete", "failover_rate_limit", "failover_auth", "failover_error", "wait_more"), '
    '"confidence" (0.0-1.0), "reason" (short string), "handoff_needed" (boolean). '
    "Output ONLY valid JSON."
)


class LocalRouterLLM:
    """Base interface for CPU text-only local routing evaluator."""

    def __init__(self, settings: RouterSettings, resolution: ModelResolution) -> None:
        self.settings = settings
        self.resolution = resolution
        self.loaded = False

    def load(self) -> None:
        self.loaded = True

    def is_ready(self) -> bool:
        return self.loaded

    async def classify_output(
        self,
        provider: str,
        prompt_sent: str,
        output_snippet: str,
    ) -> RouteDecision:
        return RouteDecision(
            action=RouteAction.COMPLETE,
            confidence=0.8,
            reason="Default rule-only completion",
            handoff_needed=False,
            source="rule",
        )

    async def summarize_handoff(
        self,
        original_prompt: str,
        previous_provider: str,
        partial_output: str,
    ) -> str | None:
        return None


class LlamaCppRouterLLM(LocalRouterLLM):
    """llama-cpp-python CPU-only text-only evaluator (no vision/audio projectors loaded)."""

    def __init__(self, settings: RouterSettings, resolution: ModelResolution) -> None:
        super().__init__(settings, resolution)
        self._llm: Any = None

    def load(self) -> None:
        if self.resolution.path is None or not self.resolution.path.is_file():
            logger.warning(
                "Local LLM model '%s' not found (searched=%s). Falling back to rule-only mode.",
                self.resolution.model_key,
                self.resolution.searched_locations,
            )
            self.loaded = False
            return

        try:
            from llama_cpp import Llama
        except ImportError:
            logger.warning(
                "llama-cpp-python is not installed. Falling back to rule-only routing."
            )
            self.loaded = False
            return

        logger.info(
            "Loading CPU text-only local LLM model=%s source=%s path=%s threads=%d ctx=%d",
            self.resolution.model_key,
            self.resolution.source,
            self.resolution.path,
            self.settings.router_llm_threads,
            self.settings.router_llm_ctx_size,
        )
        # Strictly CPU-only (n_gpu_layers=0) and text-only (no clip_model_path / mmproj)
        self._llm = Llama(
            model_path=str(self.resolution.path),
            n_ctx=self.settings.router_llm_ctx_size,
            n_threads=self.settings.router_llm_threads,
            n_gpu_layers=0,
            verbose=False,
        )
        self.loaded = True

    def _infer_sync(self, prompt: str, max_tokens: int = 160, temperature: float = 0.0) -> str:
        assert self._llm is not None
        out = self._llm(
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stop=["<|end_of_turn|>", "<end_of_turn>", "\n\n"],
            echo=False,
        )
        return str(out["choices"][0]["text"]).strip()

    def _infer_json_sync(self, system_prompt: str, user_prompt: str, max_tokens: int = 160) -> str:
        assert self._llm is not None
        out = self._llm.create_chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=max_tokens,
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        return str(out["choices"][0]["message"]["content"]).strip()

    async def classify_output(
        self,
        provider: str,
        prompt_sent: str,
        output_snippet: str,
    ) -> RouteDecision:
        if not self.loaded or self._llm is None:
            return await super().classify_output(provider, prompt_sent, output_snippet)

        trimmed = output_snippet[-1500:]
        user_msg = f"Provider: {provider}\nCLI Output:\n{trimmed}"
        try:
            raw_text = await asyncio.to_thread(
                self._infer_json_sync, ROUTING_SYSTEM_PROMPT, user_msg, 160
            )
            return parse_llm_decision(raw_text)
        except Exception as exc:
            logger.warning("Local LLM classification failed, using safe fallback: %s", exc)
            return RouteDecision(
                action=RouteAction.COMPLETE,
                confidence=0.5,
                reason=f"Local LLM fallback due to inference error: {exc}",
                handoff_needed=False,
                source="local_llm",
            )

    async def summarize_handoff(
        self,
        original_prompt: str,
        previous_provider: str,
        partial_output: str,
    ) -> str | None:
        # Only use LLM summarization for larger optional models like gemma4:e2b
        if not self.loaded or self._llm is None or self.settings.router_llm_model == "functiongemma":
            return None
        formatted = (
            "<start_of_turn>user\n"
            "Summarize the partial progress and remaining work in 5 concise bullet points "
            "so another coding assistant can seamlessly continue.\n"
            f"Original Request: {original_prompt[:800]}\n"
            f"Previous Provider: {previous_provider}\n"
            f"Partial Output:\n{partial_output[-2000:]}\n"
            "<end_of_turn>\n"
            "<start_of_turn>model\n"
        )
        try:
            return await asyncio.to_thread(self._infer_sync, formatted, 256, 0.2)
        except Exception as exc:
            logger.warning("Local LLM handoff summary failed: %s", exc)
            return None


def parse_llm_decision(raw_text: str) -> RouteDecision:
    """Safely parse JSON decision from local LLM output with fail-safe defaults."""
    match = JSON_OBJECT_RE.search(raw_text)
    if not match:
        return RouteDecision(
            action=RouteAction.COMPLETE,
            confidence=0.5,
            reason="Non-JSON local LLM output; defaulting to complete",
            handoff_needed=False,
            source="local_llm",
        )
    try:
        data = json.loads(match.group(0))
        action_raw = str(data.get("action", "complete")).strip().lower()
        action = RouteAction(action_raw) if action_raw in {a.value for a in RouteAction} else RouteAction.COMPLETE
        conf = float(data.get("confidence", 0.7))
        conf = max(0.0, min(1.0, conf))
        return RouteDecision(
            action=action,
            confidence=conf,
            reason=str(data.get("reason", "local_llm classification"))[:300],
            handoff_needed=bool(data.get("handoff_needed", action != RouteAction.COMPLETE)),
            source="local_llm",
        )
    except Exception:
        return RouteDecision(
            action=RouteAction.COMPLETE,
            confidence=0.5,
            reason="Malformed JSON from local LLM; defaulting to complete",
            handoff_needed=False,
            source="local_llm",
        )


def create_local_router_llm(settings: RouterSettings) -> LocalRouterLLM:
    resolution = resolve_model_path(settings)
    if settings.router_llm_backend == "rule_only":
        llm = LocalRouterLLM(settings, resolution)
        llm.load()
        return llm
    llm = LlamaCppRouterLLM(settings, resolution)
    llm.load()
    return llm
