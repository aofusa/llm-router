"""Handoff context persistence and inter-provider shared inbox/board management."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_router.config import VALID_PROVIDERS
from llm_router.logging_utils import mask_secrets

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class HandoffManager:
    """Manages session handoff artifacts and shared inter-provider files securely."""

    def __init__(self, state_dir: Path, workspace_dir: Path) -> None:
        self._state_dir = state_dir.resolve()
        self._workspace_dir = workspace_dir.resolve()
        self._handoff_root = (self._state_dir / "handoff").resolve()
        self._shared_root = (self._state_dir / "shared").resolve()
        self._handoff_root.mkdir(parents=True, exist_ok=True)
        self._shared_root.mkdir(parents=True, exist_ok=True)
        for p in VALID_PROVIDERS:
            (self._shared_root / "inbox" / p).mkdir(parents=True, exist_ok=True)

    def _safe_session_dir(self, session_id: str) -> Path:
        if not SAFE_ID_RE.fullmatch(session_id):
            raise ValueError(f"Invalid session_id: {session_id!r}")
        target = (self._handoff_root / session_id).resolve()
        if not target.is_relative_to(self._handoff_root):
            raise ValueError("Path traversal detected in session_id")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _capture_git_diff_stat(self) -> str:
        try:
            res = subprocess.run(
                ["git", "status", "--short"],
                cwd=str(self._workspace_dir),
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()[:2000]
        except (OSError, subprocess.TimeoutExpired):
            pass
        return "(no git status available)"

    def record_turn(
        self,
        session_id: str,
        provider: str,
        prompt: str,
        output: str,
        status: str,
        reason: str = "",
        summary: str | None = None,
    ) -> Path:
        sdir = self._safe_session_dir(session_id)
        now = datetime.now(timezone.utc).isoformat()
        event = {
            "timestamp": now,
            "provider": provider,
            "status": status,
            "reason": reason,
            "prompt": mask_secrets(prompt)[:4000],
            "output": mask_secrets(output)[-8000:],
        }
        events_file = sdir / "events.jsonl"
        with events_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

        diff_text = self._capture_git_diff_stat()
        (sdir / "diff_snapshot.txt").write_text(diff_text + "\n", encoding="utf-8")

        context_md = sdir / "context.md"
        summary_block = f"\n## Local LLM Summary\n{summary}\n" if summary else ""
        content = (
            f"# Handoff Context (session: {session_id})\n\n"
            f"- Updated: {now}\n"
            f"- Last Provider: {provider}\n"
            f"- Last Status: {status}\n"
            f"- Reason: {reason}\n\n"
            f"## Latest User Request\n{mask_secrets(prompt)[:3000]}\n"
            f"{summary_block}\n"
            f"## Previous Provider Output Excerpt\n```\n{mask_secrets(output)[-3000:]}\n```\n\n"
            f"## Workspace Changes\n```\n{diff_text}\n```\n"
        )
        context_md.write_text(content, encoding="utf-8")
        return context_md

    def get_handoff_context(self, session_id: str) -> dict[str, Any]:
        sdir = self._safe_session_dir(session_id)
        context_md = sdir / "context.md"
        events_file = sdir / "events.jsonl"
        events: list[dict[str, Any]] = []
        if events_file.is_file():
            for line in events_file.read_text(encoding="utf-8").splitlines()[-20:]:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return {
            "session_id": session_id,
            "context_path": str(context_md),
            "context_markdown": context_md.read_text(encoding="utf-8") if context_md.is_file() else "",
            "recent_events": events,
        }

    def build_handoff_prompt(
        self,
        session_id: str,
        original_prompt: str,
        previous_provider: str,
        partial_output: str,
        reason: str,
        summary: str | None = None,
    ) -> str:
        context_path = self.record_turn(
            session_id=session_id,
            provider=previous_provider,
            prompt=original_prompt,
            output=partial_output,
            status="handoff",
            reason=reason,
            summary=summary,
        )
        clean_req = " ".join(original_prompt.split())
        summary_inline = f" Summary: {' '.join(summary.split())[:300]}." if summary else ""
        return (
            f"[HANDOFF from={previous_provider}] Continue the task seamlessly. "
            f"Read handoff context file {context_path} and shared dir {self._shared_root}.{summary_inline} "
            f"Original user request: {clean_req}"
        )

    def post_shared_message(
        self,
        target_provider: str,
        message: str,
        sender: str = "router",
    ) -> Path:
        if not SAFE_ID_RE.fullmatch(target_provider):
            raise ValueError(f"Unsupported target provider: {target_provider!r}")
        inbox_dir = (self._shared_root / "inbox" / target_provider).resolve()
        if not inbox_dir.is_relative_to(self._shared_root):
            raise ValueError("Invalid inbox path")
        inbox_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        msg_file = inbox_dir / f"{ts}_{re.sub(r'[^a-zA-Z0-9_-]', '', sender)[:24]}.md"
        clean_msg = mask_secrets(message)
        msg_file.write_text(
            f"# Message from {sender} ({ts})\n\n{clean_msg}\n",
            encoding="utf-8",
        )
        board = self._shared_root / "board.md"
        with board.open("a", encoding="utf-8") as fh:
            fh.write(f"- [{ts}] {sender} -> {target_provider}: {clean_msg[:200]}\n")
        return msg_file
