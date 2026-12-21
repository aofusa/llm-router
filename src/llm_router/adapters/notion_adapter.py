"""Notion integration adapter for structured Markdown export with secret redaction (FEAT-012)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from llm_router.logging_utils import mask_secrets
from llm_router.models import RouterEvent, TaskResult

logger = logging.getLogger(__name__)

NOTION_RICH_TEXT_LIMIT = 1900


def _rich_text_chunks(text: str) -> list[dict[str, Any]]:
    safe = mask_secrets(text)
    if not safe:
        return [{"type": "text", "text": {"content": ""}}]
    return [
        {"type": "text", "text": {"content": safe[i : i + NOTION_RICH_TEXT_LIMIT]}}
        for i in range(0, len(safe), NOTION_RICH_TEXT_LIMIT)
    ]


def markdown_to_notion_blocks(markdown: str) -> list[dict[str, Any]]:
    """Convert Markdown text into Notion block objects with automatic 2000-char safe chunking."""
    blocks: list[dict[str, Any]] = []
    lines = mask_secrets(markdown).splitlines()
    in_code = False
    code_lang = "plain text"
    code_lines: list[str] = []

    for line in lines:
        if line.strip().startswith("```"):
            if not in_code:
                in_code = True
                code_lang = line.strip()[3:].strip() or "plain text"
                code_lines = []
            else:
                in_code = False
                code_text = "\n".join(code_lines)
                for chunk in _rich_text_chunks(code_text):
                    blocks.append(
                        {
                            "object": "block",
                            "type": "code",
                            "code": {"rich_text": [chunk], "language": code_lang},
                        }
                    )
            continue

        if in_code:
            code_lines.append(line)
            continue

        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("### "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_3",
                    "heading_3": {"rich_text": _rich_text_chunks(stripped[4:])},
                }
            )
        elif stripped.startswith("## "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_2",
                    "heading_2": {"rich_text": _rich_text_chunks(stripped[3:])},
                }
            )
        elif stripped.startswith("# "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_1",
                    "heading_1": {"rich_text": _rich_text_chunks(stripped[2:])},
                }
            )
        elif stripped.startswith("- ") or stripped.startswith("* "):
            blocks.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {"rich_text": _rich_text_chunks(stripped[2:])},
                }
            )
        else:
            for chunk in _rich_text_chunks(stripped):
                blocks.append(
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": [chunk]},
                    }
                )

    return blocks[:100]


class NotionAdapter:
    """Exports completed task results and handoff contexts to a Notion database."""

    def __init__(
        self,
        api_key: str,
        database_id: str,
        auto_export: bool = False,
        api_base_url: str = "https://api.notion.com/v1",
        notion_version: str = "2022-06-28",
        timeout_sec: float = 20.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._database_id = database_id.strip()
        self._auto_export = auto_export
        self._api_base_url = api_base_url.rstrip("/")
        self._notion_version = notion_version
        self._timeout = timeout_sec

    async def startup(self, orchestrator: Any) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def on_event(self, event: RouterEvent) -> None:
        return None

    async def on_task_completed(self, result: TaskResult) -> None:
        if self._auto_export and self._api_key and self._database_id:
            await self.export_task_result(result)

    async def export_task_result(
        self,
        result: TaskResult,
        title: str | None = None,
    ) -> dict[str, Any]:
        if not self._api_key or not self._database_id:
            raise RuntimeError("NotionAdapter requires NOTION_API_KEY and NOTION_DATABASE_ID")

        page_title = mask_secrets(title or f"llm-router {result.task_id} ({result.provider or 'none'})")[:180]
        markdown = (
            f"## Summary\n"
            f"- Task ID: {result.task_id}\n"
            f"- Session ID: {result.session_id}\n"
            f"- Provider: {result.provider or 'none'}\n"
            f"- Handoff Used: {result.handoff_used}\n\n"
            f"## Output\n"
            f"{result.output or result.error or '(empty)'}\n"
        )
        payload = {
            "parent": {"database_id": self._database_id},
            "properties": {
                "Title": {"title": [{"text": {"content": page_title}}]},
                "Session ID": {"rich_text": [{"text": {"content": result.session_id}}]},
                "Provider": {"rich_text": [{"text": {"content": result.provider or "none"}}]},
                "Handoff Used": {"checkbox": bool(result.handoff_used)},
            },
            "children": markdown_to_notion_blocks(markdown),
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Notion-Version": self._notion_version,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(f"{self._api_base_url}/pages", headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()
