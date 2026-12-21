"""Stage-1 fast rule-based detector for obvious provider state transitions."""

from __future__ import annotations

from llm_router.models import RouteAction, RouteDecision
from llm_router.providers.base import ProviderAdapter


class RuleDetector:
    """Fast 0ms deterministic filter before invoking the local LLM."""

    def evaluate(
        self,
        adapter: ProviderAdapter,
        output_text: str,
        process_alive: bool,
        exit_code: int | None = None,
        timed_out: bool = False,
    ) -> RouteDecision | None:
        """Return a RouteDecision if deterministic, or None if ambiguous (delegate to local LLM)."""
        if not process_alive:
            return RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=1.0,
                reason=f"Provider process exited unexpectedly (exit_code={exit_code})",
                handoff_needed=True,
                source="rule",
            )

        auth_match = adapter.detect_auth_required(output_text)
        if auth_match:
            return RouteDecision(
                action=RouteAction.FAILOVER_AUTH,
                confidence=0.98,
                reason=f"Authentication required detected: {auth_match}",
                auth_hint=adapter.extract_oauth_url(output_text),
                device_code=adapter.extract_device_code(output_text),
                handoff_needed=True,
                source="rule",
            )

        rate_match = adapter.detect_rate_limit(output_text)
        if rate_match:
            return RouteDecision(
                action=RouteAction.FAILOVER_RATE_LIMIT,
                confidence=0.98,
                reason=f"Rate or quota limit detected: {rate_match}",
                handoff_needed=True,
                source="rule",
            )

        if timed_out:
            return RouteDecision(
                action=RouteAction.FAILOVER_ERROR,
                confidence=0.95,
                reason="Provider turn timed out without completing response",
                handoff_needed=True,
                source="rule",
            )

        # Ambiguous or normal completion: let local LLM verify if available
        return None
