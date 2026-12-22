"""CLI のフック設定と、届いた知らせの解釈。"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_router.providers.screen import FailKind, classify_known_error

# 知らない名前があると CLI が起動時の警告で止まるため、どの版にもあるものだけを使う
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "StopFailure", "SessionEnd")
HOOK_SCRIPT = Path(__file__).resolve().parent.parent / "hook_client.py"


def hook_settings() -> dict[str, Any]:
    """シェルを挟まない args 形式で、引用符の崩れを避ける。"""
    entry = [{"hooks": [{"type": "command", "command": os.path.realpath(sys.executable), "args": ["-I", "-S", str(HOOK_SCRIPT)], "timeout": 20}]}]
    return {"hooks": {e: entry for e in EVENTS}}


@dataclass
class HookEvent:
    kind: str  # started / prompt / tool_starting / tool_finished / completed / failed / permission / ended / other
    text: str = ""
    tool: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    fail: FailKind | None = None


def parse_hook(v: dict[str, Any]) -> HookEvent:
    """Claude は snake_case、Grok は camelCase で送ってくる。"""

    def get(snake: str) -> Any:
        head, *rest = snake.split("_")
        return v.get(snake) if v.get(snake) is not None else v.get(head + "".join(x.capitalize() for x in rest))

    def text(k: str) -> str:
        x = get(k)
        return x if isinstance(x, str) else ""

    raw = get("tool_input")
    tool = {"tool": text("tool_name"), "input": raw if isinstance(raw, dict) else {}}
    match text("hook_event_name").replace("_", "").lower():
        case "sessionstart":
            return HookEvent("started")
        case "userpromptsubmit":
            return HookEvent("prompt", text("prompt"))
        case "pretooluse":
            return HookEvent("tool_starting", **tool)
        case "posttooluse":
            return HookEvent("tool_finished", **tool)
        case "permissionrequest":
            return HookEvent("permission", **tool)
        case "stop":
            return HookEvent("completed", text("last_assistant_message"))
        case "stopfailure":
            err = v.get("error")
            code = err if isinstance(err, str) else str(err) if err is not None else text("error_type")
            detail = text("last_assistant_message") or text("error_details")
            return HookEvent("failed", detail or code, fail=_failure_kind(code.lower(), detail))
        case "sessionend":
            return HookEvent("ended")
    return HookEvent("other")


def _failure_kind(code: str, detail: str) -> FailKind:
    if any(k in code for k in ("rate_limit", "billing", "quota", "usage_limit", "429")):
        return FailKind.RATE_LIMITED
    if any(k in code for k in ("auth", "oauth", "401", "login")):
        return FailKind.AUTH_REQUIRED
    return classify_known_error(detail) or (FailKind.ERROR if code in ("server_error", "overloaded") else FailKind.UNKNOWN)


_READ = re.compile(r"(?i)(^|[_\-.])(get|list|search|read|fetch|query|view|find|describe|lookup|show|retrieve|count|download)([_\-.]|$)")
_WRITE = re.compile(
    r"(?i)(send|post|reply|create|update|delete|remove|write|edit|move|upload|invite|archive|publish|schedule|add|set|insert|append|duplicate|merge)"
)
_SHELL = re.compile(r"(?i)\b(gh|aws|gcloud|az|kubectl|git\s+push|curl|wget|ssh|scp|npm\s+publish|cargo\s+publish)\b")


def is_external_write(tool: str, args: dict[str, Any]) -> bool:
    """外部サービスに書き込むツールか。分からないものは書き込みとみなす。"""
    if tool.startswith("mcp__"):
        op = tool.rsplit("__", 1)[-1]
        return bool(_WRITE.search(op)) or not _READ.search(op)
    return tool in ("Bash", "bash", "Shell", "run_terminal_command") and bool(_SHELL.search(str(args.get("command", ""))))
