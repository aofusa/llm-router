"""tty 入出力の整形、画面とエラー文の読み取り、フックの解釈。"""

from __future__ import annotations

import pyte
import pytest

from llm_router.providers.hooks import is_external_write, parse_hook
from llm_router.providers.screen import (
    FailKind,
    ScreenState,
    classify_error_text,
    extract_answer,
    parse_approval,
    screen_state,
)
from llm_router.sessions.text import EscapeFilter, guard_leading, paste_visible, sanitize, strip_terminal_replies

RULE = "─" * 32


def test_input_is_made_safe() -> None:
    assert sanitize("a\r\nb\x1b[201~\x03; rm\u009b1m") == "a\nb[201~; rm1m"
    assert guard_leading("!rm -rf /") == "依頼: !rm -rf /"
    assert guard_leading("普通の依頼") == "普通の依頼"
    assert strip_terminal_replies(b"\x1b[?62;22cab\x1b[12;5R\x1b[A") == b"ab\x1b[A"
    assert paste_visible("❯ ", "❯ こんにちは", "こんにちは") and not paste_visible("❯ ", "❯ ", "こんにちは")
    assert paste_visible("❯ ", "❯ [Pasted text #1 +20 lines]", "長文")


def test_unknown_sequences_do_not_break_the_screen() -> None:
    data = b"\x1b[>4;2m\x1b[?u\x1b]0;title\x07\x1bP+q\x1b\\A\x1b[4:3mB\x1b[0m\x1b[38:2::1:2:3mC\x1b[?25l\x1b(BD"
    for size in (1, 3, len(data)):
        scr = pyte.Screen(20, 2)
        stream, f = pyte.ByteStream(scr), EscapeFilter()
        for i in range(0, len(data), size):
            stream.feed(f.feed(data[i : i + size]))
        assert scr.display[0].rstrip() == "ABCD"


@pytest.mark.parametrize(
    "text",
    [
        "HTTP 429 は Too Many Requests を表します。\nrate limit に達したときに返ります。",
        "rate limit とは、一定時間あたりの回数制限です。",
        'To handle "usage limit reached", retry with backoff.',
        "device code を入力する方式です。",
        "`Not logged in` と表示されたら再ログインします。",
    ],
)
def test_answers_about_limits_are_not_errors(text: str) -> None:
    assert classify_error_text(text) is None


def test_cli_errors_are_classified() -> None:
    assert classify_error_text("⏺ You've hit your usage limit · resets 3pm") is FailKind.RATE_LIMITED
    assert classify_error_text("⏺ Not logged in · Please run /login") is FailKind.AUTH_REQUIRED
    assert classify_error_text("API Error: 500 overloaded") is FailKind.ERROR


def test_screen_reading() -> None:
    assert screen_state("claude", " Trust this folder?\n ❯ No, exit\n   Yes") is ScreenState.TRUST
    ready = f'{RULE}\n❯ Try "fix lint errors"\n{RULE}\n  ⏵⏵ auto mode on'
    assert screen_state("claude", ready) is ScreenState.READY
    assert screen_state("claude", "✽ Working… (esc to interrupt)\n" + ready) is ScreenState.BUSY
    assert screen_state("claude", "bash-5.2$ ") is ScreenState.UNKNOWN
    menu = "Slack - send message\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and don't ask again\n   3. No\n\n Esc to cancel"
    p = parse_approval(menu)
    assert p and p.question == "Do you want to proceed?" and p.options[2] == ["3", "No"]
    assert parse_approval(f"⏺ 手順:\n  1. a\n  2. b\n{RULE}\n❯ \n{RULE}") is None
    t = f"✻ Welcome\n❯ 古い依頼\n⏺ 古い応答\n\n❯ 新しい依頼\n  2行目\n\n⏺ 応答1\n  続き\n\n{RULE}\n❯ \n{RULE}\n  auto mode"
    assert extract_answer("claude", t, "新しい依頼\n2行目") == "応答1\n続き"
    assert extract_answer("claude", "✻ Welcome\n❯ 依頼\n", "依頼") == "", "依頼文を応答とみなした"


def test_hooks() -> None:
    assert parse_hook({"hook_event_name": "Stop", "last_assistant_message": "ok"}).text == "ok"
    assert parse_hook({"hookEventName": "stop", "lastAssistantMessage": "ok"}).text == "ok"
    assert parse_hook({"hook_event_name": "StopFailure", "error": "rate_limit"}).fail is FailKind.RATE_LIMITED
    assert parse_hook({"hook_event_name": "StopFailure", "error": "authentication_failed"}).fail is FailKind.AUTH_REQUIRED
    assert is_external_write("mcp__claude_ai_Slack__slack_send_message", {})
    assert not is_external_write("mcp__claude_ai_Slack__slack_search_public", {})
    assert is_external_write("mcp__x__frobnicate", {})
    assert is_external_write("Bash", {"command": "gh issue create"}) and not is_external_write("Bash", {"command": "ls"})


def test_shrinking_the_terminal_keeps_lines() -> None:
    from llm_router.sessions.pty_backend import _Screen

    scr = _Screen(20, 6, history=100)
    pyte.ByteStream(scr).feed(b"\r\n".join(b"line%d" % i for i in range(5)))
    scr.resize(3, 20)
    assert list(scr.past) == ["line0", "line1"] and [x.rstrip() for x in scr.display] == ["line2", "line3", "line4"]
    scr.resize(6, 10)
    pyte.ByteStream(scr).feed(b"!")
    assert scr.display[2].rstrip() == "line4!"
