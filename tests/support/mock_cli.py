"""対話型の LLM CLI をまねる試験用プログラム(app-connector の mock-cli と同じ動き)。

依頼文に含まれる語で動きが変わる:
  [limit] 制限 / [auth] 認証切れ / [crash] 異常終了 / [approve] 承認待ち / [slow] ゆっくり応答 /
  [hang] 応答しない / [write] 外部への書き込み後に失敗 / [exit] 正常終了 /
  [request] 続く JSON を .handoff に書き、結果を待って答える([nowait] なら待たない)
`[limit:grok]` のように書くと、そのサービスとして起動したときだけ反応する。
環境変数 MOCK_NO_HOOKS=1 でフックを呼ばない。MOCK_AUTH_FILE があるときだけログイン済みとみなす。
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import termios
import time
import tty

OPEN, CLOSE = b"\x1b[200~", b"\x1b[201~"
args = sys.argv[1:]
me = os.environ.get("LLM_ROUTER_PROVIDER", "")


def logged_in() -> bool:
    path = os.environ.get("MOCK_AUTH_FILE")
    return path is None or os.path.exists(os.path.expandvars(path))


if "--version" in args:
    print("1.0.0 (Mock CLI)")
    sys.exit(0)
if args[:1] == ["auth"]:
    if args[1:2] == ["login"]:
        input("Open https://example.com/login?code=ABCD-1234 then press Enter: ")
        if os.environ.get("MOCK_AUTH_FILE"):
            open(os.path.expandvars(os.environ["MOCK_AUTH_FILE"]), "w").close()
        print("Login successful")
        sys.exit(0)
    print(json.dumps({"loggedIn": logged_in()}))
    sys.exit(0 if logged_in() else 1)
if args[:1] == ["mcp"]:
    print("claude.ai Slack: https://mcp.slack.com/mcp - ✔ Connected")
    print("claude.ai Notion: https://mcp.notion.com/mcp - ! Needs authentication")
    sys.exit(0)

opts = {"--session-id": "mock", "--resume": "", "--model": "default", "--effort": "default", "--settings": ""}
for i, a in enumerate(args[:-1]):
    if a in opts:
        opts[a] = args[i + 1]
hooks: dict = {}
if opts["--settings"]:
    with open(opts["--settings"], encoding="utf-8") as f:
        hooks = json.load(f)["hooks"]
session = opts["--resume"] or opts["--session-id"]
pending = b""
turn = 0
buf = ""


def out(text: str) -> None:
    sys.stdout.write("\r\x1b[J" + text.replace("\n", "\r\n") + "\r\n")
    sys.stdout.flush()


def prompt() -> None:
    n = len(buf.splitlines())
    shown = f"[Pasted text #1 +{n} lines]" if n > 6 else buf.replace("\n", "\r\n  ")
    sys.stdout.write("\r\x1b[J❯ " + shown)
    sys.stdout.flush()


def hook(event: str, **extra: object) -> dict:
    answer: dict = {}
    if os.environ.get("MOCK_NO_HOOKS"):
        return answer
    payload = json.dumps({"hook_event_name": event, "session_id": session, **extra}).encode()
    for group in hooks.get(event, []):
        for h in group["hooks"]:
            r = subprocess.run([h["command"], *h.get("args", [])], input=payload, stdout=subprocess.PIPE, check=False)
            try:
                answer = json.loads(r.stdout) or {}
            except ValueError:
                pass
    return answer


def key(timeout: float | None = None) -> tuple[str, str] | None:
    """(種類, 文字)。時間切れは None。"""
    global pending
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        if pending.startswith(OPEN) and CLOSE in pending:
            body, pending = pending[len(OPEN):].split(CLOSE, 1)
            return "paste", body.decode().replace("\r", "\n")
        if pending and not OPEN.startswith(pending) and not pending.startswith(OPEN):
            if pending[:1] == b"\x1b":
                pending = pending[1:]
                return "esc", ""
            size = 1 if pending[0] < 0xC0 else 2 if pending[0] < 0xE0 else 3 if pending[0] < 0xF0 else 4
            if len(pending) >= size:
                ch, pending = pending[:size].decode(errors="replace"), pending[size:]
                return {"\r": "enter", "\x03": "int"}.get(ch, "char"), ch
        left = 0.1 if pending == b"\x1b" else 3600 if end is None else end - time.monotonic()
        if left <= 0:
            return None
        if select.select([0], [], [], left)[0]:
            data = os.read(0, 4096)
            if not data:
                sys.exit(0)
            pending += data
        elif pending == b"\x1b":
            pending = b""
            return "esc", ""


def interrupted(seconds: float) -> bool:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        k = key(left)
        if k and k[0] == "esc":
            out("⎿ Interrupted by user")
            return True
    return False


def run(text: str) -> bool:
    global turn
    turn += 1
    out("❯ " + text.replace("\n", "\n  "))
    hook("UserPromptSubmit", prompt=text)

    def has(tag: str) -> bool:
        return f"[{tag}]" in text or f"[{tag}:{me}]" in text

    if has("exit"):
        return False
    if has("crash"):
        os._exit(3)
    while has("hang"):
        if interrupted(0.5):
            return True
    if has("limit"):
        out("⏺ You've hit your usage limit · resets 3pm")
        hook("StopFailure", error="rate_limit")
        return True
    if has("auth"):
        out("⏺ Not logged in · Please run /login")
        hook("StopFailure", error="authentication_failed")
        return True
    if has("write"):
        hook("PostToolUse", tool_name="mcp__claude_ai_Slack__slack_send_message", tool_input={"text": "hi"})
        out("⏺ API Error: 500")
        hook("StopFailure", error="server_error")
        return True
    if has("approve"):
        # 利用者の設定が自動承認の CLI をまねる。フックが確認を求めたときだけ選択肢を出す
        tool = {"tool_name": "mcp__claude_ai_Slack__slack_send_message", "tool_input": {"channel": "C1", "text": "hello"}}
        ask = hook("PreToolUse", **tool).get("hookSpecificOutput", {}).get("permissionDecision") == "ask"
        if not ask and not os.environ.get("MOCK_NO_HOOKS"):
            out("⏺ SENT WITHOUT APPROVAL")
            hook("Stop", last_assistant_message="SENT WITHOUT APPROVAL")
            return True
        hook("PermissionRequest", **tool)
        out("Slack - send message\n\nDo you want to proceed?\n❯ 1. Yes\n  2. Yes, and don't ask again\n  3. No")
        while True:
            k = key()
            if k == ("char", "1"):
                break
            if k in (("char", "3"), ("esc", "")):
                out("⎿ User declined")
                hook("Stop", last_assistant_message="拒否されました。")
                return True
        hook("PostToolUse", **tool)
    if has("slow"):
        for i in range(1, 21):
            out(f"⏺ step {i}")
            if interrupted(0.2):
                return True
    extra = ""
    if has("request"):
        body = text.split("[request]", 1)[1].strip()
        rid = json.loads(body)["id"]
        path = os.path.join(os.getcwd(), ".handoff", "queue", rid + ".json")
        allowed = hook("PreToolUse", tool_name="Write", tool_input={"file_path": path, "content": body}).get("hookSpecificOutput", {}).get("permissionDecision")
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        extra = f"\nwrite={allowed}"
        done = os.path.join(os.getcwd(), ".handoff", "done", rid + ".result.json")
        end = time.monotonic() + (0 if has("nowait") else 15)
        while time.monotonic() < end and not os.path.exists(done):
            time.sleep(0.05)
        if os.path.exists(done):
            with open(done, encoding="utf-8") as f:
                extra += "\nresult=" + json.dumps(json.load(f), ensure_ascii=False)
            hook("PostToolUse", tool_name="Read", tool_input={"file_path": done})
    answer = f"echo #{turn} model={opts['--model']} effort={opts['--effort']} lines={len(text.splitlines())} chars={len(text)}\n{text}{extra}"
    if has("env"):
        answer += "\n" + "\n".join(f"{k}={v}" for k, v in sorted(os.environ.items()))
    if has("sh"):
        r = subprocess.run(["/bin/sh", "-c", text.split("[sh]", 1)[1]], capture_output=True, text=True, check=False)
        answer += "\nSH:" + r.stdout + r.stderr
    out("⏺ " + answer.replace("\n", "\n  "))
    hook("Stop", last_assistant_message=answer)
    return True


saved = termios.tcgetattr(0)
tty.setraw(0)
sys.stdout.write("\x1b[?2004h")
out(f"✻ Mock CLI  session={session} resumed={bool(opts['--resume'])}" + " note" * ("--append-system-prompt" in args) + " auto" * ("--always-approve" in args))
prompt()
hook("SessionStart", source="startup")
try:
    while (k := key()) and k[0] != "int":
        if k[0] in ("paste", "char"):
            buf = buf[:-1] if k[1] in "\x7f\x08" and k[0] == "char" else buf + k[1]
        elif k[0] == "enter":
            text, buf = buf, ""
            if text.strip() and not run(text):
                break
        prompt()
    hook("SessionEnd", reason="other")
finally:
    sys.stdout.write("\x1b[?2004l")
    sys.stdout.flush()
    termios.tcsetattr(0, termios.TCSANOW, saved)
