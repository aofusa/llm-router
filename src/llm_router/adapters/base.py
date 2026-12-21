"""Common integration adapter protocol and HMAC-signed webhook notifier (FEAT-010)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from llm_router.logging_utils import mask_secrets
from llm_router.models import RouterEvent, TaskResult

logger = logging.getLogger(__name__)


class IntegrationAdapter(Protocol):
    async def startup(self, orchestrator: Any) -> None: ...
    async def shutdown(self) -> None: ...
    async def on_task_completed(self, result: TaskResult) -> None: ...
    async def on_event(self, event: RouterEvent) -> None: ...


def compute_webhook_signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class WebhookNotifierAdapter:
    """Delivers task completion and lifecycle events to an external HTTP webhook with HMAC-SHA256."""

    def __init__(self, webhook_url: str, secret: str = "", timeout_sec: float = 10.0) -> None:
        parsed = urlparse(webhook_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid webhook URL: {webhook_url!r}")
        self._url = webhook_url.strip()
        self._secret = secret
        self._timeout = timeout_sec

    async def startup(self, orchestrator: Any) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def _post(self, event_name: str, payload: dict[str, Any]) -> None:
        body = json.dumps({"event": event_name, "data": payload}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._secret:
            headers["X-Router-Signature"] = compute_webhook_signature(self._secret, body)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                await client.post(self._url, content=body, headers=headers)
        except Exception as exc:
            logger.warning("Webhook delivery failed for %s: %s", event_name, exc)

    async def on_task_completed(self, result: TaskResult) -> None:
        data = result.model_dump(mode="json")
        data["output"] = mask_secrets(str(data.get("output", "")))[:8000]
        await self._post("task_completed", data)

    async def on_event(self, event: RouterEvent) -> None:
        if event.event_type in ("auth_required", "provider_failover"):
            await self._post(event.event_type, event.model_dump(mode="json"))
