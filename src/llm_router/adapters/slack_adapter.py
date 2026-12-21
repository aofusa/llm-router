"""Slack integration adapter with channel allow-list and thread session continuity (FEAT-011)."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from llm_router.logging_utils import mask_secrets
from llm_router.models import RouterEvent, TaskResult

logger = logging.getLogger(__name__)

SLACK_MAX_CHUNK = 2900


def split_slack_text(text: str, max_len: int = SLACK_MAX_CHUNK) -> list[str]:
    clean = mask_secrets(text).strip()
    if not clean:
        return ["(empty response)"]
    return [clean[i : i + max_len] for i in range(0, len(clean), max_len)]


class SlackAdapter:
    """Handles Slack app_mention / message events and replies in-thread with session continuity."""

    def __init__(
        self,
        bot_token: str,
        allowed_channels: list[str] | None = None,
        api_base_url: str = "https://slack.com/api",
        timeout_sec: float = 15.0,
    ) -> None:
        self._bot_token = bot_token.strip()
        self._allowed_channels = {c.strip() for c in (allowed_channels or []) if c.strip()}
        self._api_base_url = api_base_url.rstrip("/")
        self._timeout = timeout_sec
        self._orchestrator: Any = None

    async def startup(self, orchestrator: Any) -> None:
        self._orchestrator = orchestrator

    async def shutdown(self) -> None:
        self._orchestrator = None

    async def on_task_completed(self, result: TaskResult) -> None:
        return None

    async def on_event(self, event: RouterEvent) -> None:
        return None

    @staticmethod
    def build_session_id(channel: str, thread_ts: str) -> str:
        safe_ch = re.sub(r"[^A-Za-z0-9_-]", "", channel)[:20]
        safe_ts = re.sub(r"[^0-9]", "_", thread_ts)[:32]
        return f"slack-{safe_ch}-{safe_ts}"[:64]

    async def handle_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Process a Slack event payload safely; returns router result dict or None if ignored."""
        if self._orchestrator is None:
            raise RuntimeError("SlackAdapter is not attached to an orchestrator")

        # Prevent bot self-reply loops
        if event.get("bot_id") or event.get("subtype") == "bot_message":
            return None

        channel = str(event.get("channel", "")).strip()
        if not channel:
            return None
        if self._allowed_channels and channel not in self._allowed_channels:
            logger.info("Ignoring Slack message from non-allowed channel=%s", channel)
            return None

        text = str(event.get("text", "")).strip()
        # Strip leading bot mention <@UXXXX>
        text = re.sub(r"^<@[A-Z0-9]+>\s*", "", text).strip()
        if not text:
            return None

        thread_ts = str(event.get("thread_ts") or event.get("ts") or "root")
        session_id = self.build_session_id(channel, thread_ts)

        result: TaskResult = await self._orchestrator.submit_task(
            prompt=text,
            session_id=session_id,
        )
        footer = f"\n_[provider: {result.provider or 'none'} | handoff: {result.handoff_used}]_"
        body = (result.output or result.error or "No response") + footer

        for chunk in split_slack_text(body):
            await self._post_message(channel=channel, thread_ts=thread_ts, text=chunk)

        return result.model_dump(mode="json")

    async def _post_message(self, channel: str, thread_ts: str, text: str) -> None:
        if not self._bot_token:
            return
        headers = {
            "Authorization": f"Bearer {self._bot_token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        payload = {"channel": channel, "thread_ts": thread_ts, "text": text}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._api_base_url}/chat.postMessage", headers=headers, json=payload
            )
            resp.raise_for_status()
