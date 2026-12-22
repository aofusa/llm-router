"""CLI の画面とエラー文の読み取り(app-connector の crates/providers と同じ規則)。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class FailKind(str, Enum):
    RATE_LIMITED = "rate_limited"
    AUTH_REQUIRED = "auth_required"
    CRASHED = "crashed"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    ERROR = "error"
    UNKNOWN = "unknown"


class ScreenState(str, Enum):
    READY = "ready"
    BUSY = "busy"
    TRUST = "trust"
    LOGIN = "login"
    MENU = "menu"
    UNKNOWN = "unknown"


@dataclass
class ApprovalPrompt:
    question: str
    options: list[list[str]] = field(default_factory=list)  # [送るキー, 表示文]


_TRUST = re.compile(r"(?i)(trust this (folder|workspace|directory)|trust the (files|contents)|do you trust)")
_LOGIN = re.compile(r"(?i)(select login method|paste code here|sign in to (grok|continue)|log in to (grok|continue)|choose how to (log|sign) in|continue with google)")
_BUSY = re.compile(r"(?i)((esc|ctrl\+c) to (interrupt|cancel|stop)|Starting session)")
_OPTION = re.compile(r"^[\s│┃]*(❯|>)?\s*(\d)[.)]\s+(.+?)[\s│┃]*$")
_PLAIN_READY = re.compile(r"^\s*[>❯›]\s*$|READY>\s*$")


def _is_rule(line: str) -> bool:
    t = line.strip()
    return len(t) >= 10 and sum(c in "─━╌" for c in t) * 10 >= len(t) * 7


def screen_state(kind: str, text: str) -> ScreenState:
    lines = text.splitlines()
    if _TRUST.search(text):
        return ScreenState.TRUST
    if _LOGIN.search(text):
        return ScreenState.LOGIN
    if parse_approval(text):
        return ScreenState.MENU
    if any(_BUSY.search(x) for x in lines[-12:]):
        return ScreenState.BUSY
    pairs = list(zip(lines, lines[1:]))
    if kind == "claude" and any(_is_rule(a) and b.lstrip().startswith("❯") for a, b in pairs):
        return ScreenState.READY
    if kind == "grok" and any(
        (a.strip().startswith(("┌", "╭")) or _is_rule(a)) and b.strip().lstrip("│┃ ").startswith((">", "❯")) for a, b in pairs
    ):
        return ScreenState.READY
    last = next((x for x in reversed(lines) if x.strip()), "")
    return ScreenState.READY if _PLAIN_READY.search(last) else ScreenState.UNKNOWN


def parse_approval(text: str) -> ApprovalPrompt | None:
    """番号付きの選択肢が画面の一番下に出ているか。読み取れなければ None。"""
    lines = text.splitlines()
    last = next((i for i in range(len(lines) - 1, -1, -1) if _OPTION.match(lines[i])), None)
    if last is None:
        return None
    first = last
    while first > 0 and _OPTION.match(lines[first - 1]):
        first -= 1
    found = [m for x in lines[first : last + 1] if (m := _OPTION.match(x))]
    if len(found) < 2 or [m[2] for m in found] != [str(i + 1) for i in range(len(found))] or not any(m[1] for m in found):
        return None
    # 選択肢の下に入力欄があれば、それは回答の中の箇条書き
    if any(x.lstrip().startswith("❯") for x in lines[last + 1 :]):
        return None
    question = next((q for x in reversed(lines[:first]) if (q := x.strip(" │┃"))), "")
    return ApprovalPrompt(question, [[m[2], m[3]] for m in found])


def _squash(s: str) -> str:
    return "".join(c for c in s if not c.isspace() and c not in "│|┃")


def extract_answer(kind: str, transcript: str, prompt: str) -> str:
    """全文から、直前に送った依頼への応答だけを取り出す。"""
    lines = transcript.splitlines()
    head = _squash(next((x for x in prompt.splitlines() if x.strip()), ""))[:20]

    def marker(x: str) -> bool:
        return x.lstrip(" │┃").startswith(("❯", ">"))

    end = len(lines)
    at = next((i for i in range(len(lines) - 1, -1, -1) if marker(lines[i])), None)
    # 送った依頼の行しかないなら、まだ応答中で入力欄は戻っていない
    if at is not None and (not head or head not in _squash(lines[at])):
        end = at
        while end > 0 and (_is_rule(lines[end - 1]) or lines[end - 1].lstrip().startswith(("┌", "╭")) or not lines[end - 1].strip()):
            end -= 1
    start = next((i + 1 for i in range(end - 1, -1, -1) if marker(lines[i]) and (head in _squash(lines[i]) or "[Pasted" in lines[i])), None)
    if start is None:
        return ""
    bullets = "●•◆" if kind == "grok" else "⏺●"
    body = lines[start:end]
    # 依頼の続き(複数行)を飛ばし、最初の印から始める
    begin = next((i for i, x in enumerate(body) if x.lstrip()[:1] and x.lstrip()[0] in bullets), 0)
    out = []
    for x in body[begin:]:
        t = x.rstrip()
        s = t.lstrip()
        out.append(s[1:].lstrip() if s[:1] and s[0] in bullets else t.removeprefix("  "))
    return "\n".join(out).strip()


_RATE = re.compile(
    r"(?i)^(you'?ve (hit|reached) your .{0,40}limit|(claude (ai )?|your )?(usage|session|weekly|5-hour|rate) limit (reached|exceeded)"
    r"|api error:? \(?429|out of (usage|credits)|you'?re out of .{0,20}(usage|credits)|resource_exhausted)"
)
_AUTH = re.compile(
    r"(?i)^(not logged in|please run (/login|claude auth login)|invalid api key|api error:? \(?401|.{0,30}oauth token (has )?expired"
    r"|authentication (failed|required|error)|you are not (logged|signed) in|please (log|sign) in)"
)
_OTHER = re.compile(r"(?i)^(api error|error:|connection error|request timed out|network error)")


def classify_error_text(answer: str) -> FailKind | None:
    """CLI 自身が出すエラー文だけに一致させる。回答の中の「429」や "rate limit" には反応しない。"""
    lines = [s for x in answer.splitlines() if (s := x.strip().lstrip("⏺●⎿✗×⚠• ").strip())]
    # エラーは単独の短い表示として出る。長い文章は回答とみなす
    if not lines or len(lines) > 4:
        return None
    first = lines[0].replace("’", "'")
    for pattern, kind in ((_RATE, FailKind.RATE_LIMITED), (_AUTH, FailKind.AUTH_REQUIRED), (_OTHER, FailKind.ERROR)):
        if pattern.match(first):
            return kind
    return None


_KNOWN = (
    (
        re.compile(
            r"(?i)(\b429\b|too many requests|rate.?limit|quota|(usage|weekly|session|spending|plan) limit|credit balance"
            r"|out of (credits|usage|included)|billing|利用上限|使用量の上限|制限に達)"
        ),
        FailKind.RATE_LIMITED,
    ),
    (
        re.compile(
            r"(?i)(\b401\b|\b(log|sign)[ -]?in\b|\blogin\b|logged (in|out)|signed out|re-?authenticat|not authenticated|authentication"
            r"|unauthorized|api key|(session|token) (has |is )?(expired|revoked|invalid)|ログイン|サインイン|認証)"
        ),
        FailKind.AUTH_REQUIRED,
    ),
    (
        re.compile(
            r"(?i)(\b5\d\d\b|overloaded|timed? ?out|econn|enotfound|unable to connect|connection|network|disconnected"
            r"|internal server|unavailable|接続でき|タイムアウト)"
        ),
        FailKind.ERROR,
    ),
)


def classify_known_error(text: str) -> FailKind | None:
    """エラーだと分かっている文の種類を、広めの語で決める。回答かもしれない文には使わない。"""
    return next((kind for pattern, kind in _KNOWN if pattern.search(text)), None)
