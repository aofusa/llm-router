"""外部アプリとの連携。接続とトークンの管理は CLI に任せ、状態の確認と案内だけを行う。"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any

CONNECTORS_PAGE = "https://claude.ai/settings/connectors"


@dataclass(frozen=True)
class Definition:
    id: str
    title: str
    words: tuple[str, ...]
    note: str = ""


DEFS = (
    Definition("notion", "Notion", ("notion", "ノーション")),
    Definition(
        "slack", "Slack", ("slack", "スラック"),
        "Claude の公式コネクタを使います。Claude のサブスクリプションでのログインが必要です。"
        "ワークスペースによっては、管理者によるアプリの承認が必要です。",
    ),
    Definition(
        "microsoft365", "SharePoint / Teams(Microsoft 365)",
        ("sharepoint", "シェアポイント", "teams", "microsoft 365", "microsoft365"),
        "動作は未確認です。組織の全体管理者による承認が必要で、個人用アカウントでは使えません。",
    ),
)
_LINE = re.compile(r"^\s*(.+?):\s+(\S.*?)\s+-\s+(.+)$")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_URL = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!*+,;=%-]+")
_COMMAND = re.compile(r"[A-Za-z0-9@._/:=+-]+( [A-Za-z0-9@._/:=+-]+)*")


def title(cid: str) -> str:
    return next((d.title for d in DEFS if d.id == cid), cid)


def mentioned(text: str) -> list[str]:
    t = text.lower()
    return [d.id for d in DEFS if any(w in t for w in d.words)]


def connector_of(name: str) -> str | None:
    return next(iter(mentioned(name)), None)


def parse_line(line: str) -> tuple[str, str, str] | None:
    """`claude mcp list` の 1 行から (名前, 状態, 説明) を読む。"""
    m = _LINE.match(line)
    if not m:
        return None
    state = m[3].lower()
    if "connected" in state and "not connected" not in state and "failed" not in state:
        s = "connected"
    else:
        s = "needs_login" if "auth" in state or "login" in state else "failed"
    return m[1], s, m[3].strip()


def parse_list(kind: str, text: str) -> list[tuple[str, str, str]]:
    out = []
    for line in text.splitlines():
        if found := parse_line(line):
            out.append(found)
        elif kind == "grok" and connector_of(line):
            # Grok の一覧は接続状態を含まないので、登録済みとだけ分かる
            out.append((line.strip(), "configured", "登録済み(接続は未確認)"))
    return out


def actions(kind: str, cid: str, command: str) -> list[dict[str, str]]:
    """画面に出す操作。コマンドはそのまま表示し、管理シェルで実行する。サーバにブラウザはないので URL を表示させる。"""
    page = {"label": "公式コネクタを開く", "url": CONNECTORS_PAGE}
    c = shlex.quote(command)
    if kind == "claude":
        if cid != "notion":
            return [page]
        return [
            page,
            {"label": "MCP として追加", "command": f"{c} mcp add --transport http --scope user notion https://mcp.notion.com/mcp"},
            {"label": "ログイン", "command": f"{c} mcp login --no-browser notion"},
            {"label": "切断", "command": f"{c} mcp logout notion"},
        ]
    if kind == "grok" and cid == "notion":
        return [
            {"label": "追加", "command": f"{c} mcp add --scope user --transport http notion https://mcp.notion.com/mcp"},
            {"label": "ログイン", "command": f"{c} mcp login notion"},
            {"label": "削除", "command": f"{c} mcp remove notion"},
        ]
    return []


def mcp_arguments(action: str, name: str, target: str, allow_command: bool) -> list[str]:
    if not _NAME.fullmatch(name):
        raise ValueError("名前には英数字・ハイフン・下線だけを使えます")
    if action == "remove":
        return ["mcp", "remove", name]
    if _URL.fullmatch(target):
        return ["mcp", "add", "--transport", "http", "--scope", "user", name, target]
    if allow_command and "://" not in target and _COMMAND.fullmatch(target):
        return ["mcp", "add", "--scope", "user", name, "--", *target.split()]
    raise ValueError("URL(https://…)か、記号を含まない起動コマンドを入力してください" if allow_command else "URL(https://…)を入力してください")


def view(statuses: list[dict[str, Any]], servers: list[dict[str, Any]], providers: list[tuple[str, str, str]]) -> dict[str, Any]:
    """`providers` は (id, 種類, コマンド)。"""
    items = []
    for d in DEFS:
        per = []
        for pid, kind, command in providers:
            s = next((x for x in statuses if x["provider"] == pid and x["connector"] == d.id), None)
            per.append({
                "provider": pid,
                "status": s["status"] if s else "unknown",
                "detail": s["detail"] if s else "",
                "checked_at": s["checked_at"] if s else 0,
                "actions": actions(kind, d.id, command),
            })
        items.append({"id": d.id, "title": d.title, "note": d.note, "providers": per})
    return {"items": items, "servers": servers}
