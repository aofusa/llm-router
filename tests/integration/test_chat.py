"""チャット画面の操作を、本物の HTTP サーバと模擬 CLI で通しで試す(FEAT-013〜016)。"""

from __future__ import annotations

import asyncio
import base64
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.support.server import TOKEN, Client, running


@pytest.fixture
async def chat(tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Client]:
    options = getattr(request, "param", {})
    async with running(tmp_path, options.get("mock"), **options.get("env", {})) as (base, orch):
        c = Client(base)
        c.orch = orch  # type: ignore[attr-defined]
        assert (await c.login()).status_code == 200
        await c.listen()
        yield c
        await c.close()


async def new(c: Client, **update: object) -> str:
    cid = (await c.rpc("conversations.create"))["id"]
    if update:
        await c.rpc("conversations.update", id=cid, **update)
    return cid


async def test_send_history_search_and_resident_cli(chat: Client) -> None:
    info = await chat.rpc("bootstrap")
    assert [p["id"] for p in info["providers"]] == ["claude", "grok"] and info["catalog"][0]["title"] == "Claude"
    a, b = await new(chat), await new(chat)
    m = await chat.ask(a, "合言葉は青い鳥\n  字下げ\n!3行目")
    assert (m["status"], m["provider"]) == ("done", "claude") and "echo #1" in m["content"] and "lines=3" in m["content"]
    assert "\n  字下げ" in m["content"]
    assert "echo #2" in (await chat.ask(a, "続き"))["content"]
    assert "echo #1" in (await chat.ask(b, "別の会話"))["content"]
    assert "依頼: !rm" in (await chat.ask(b, "!rm -rf x"))["content"]
    assert [h["conversation_id"] for h in await chat.rpc("conversations.search", query="青い鳥")][0] == a
    assert (await chat.rpc("conversations.list"))[1]["title"] == "合言葉は青い鳥"
    assert "合言葉は青い鳥" in await chat.rpc("conversations.export", id=a)
    await chat.rpc("conversations.delete", id=a)
    assert (await chat.raw("conversations.get", id=a)).status_code == 404
    assert all(p["conversation_id"] != a for p in await chat.rpc("panes.list"))


async def test_model_effort_and_resume_after_change(chat: Client) -> None:
    cid = await new(chat, provider="claude", model="sonnet", effort="max")
    m = await chat.ask(cid, "x")
    assert "model=sonnet effort=max" in m["content"] and (m["model"], m["effort"]) == ("sonnet", "max")
    await chat.rpc("conversations.update", id=cid, provider="grok", model="")
    m = await chat.ask(cid, "y")
    assert m["provider"] == "grok" and "effort=high" in m["content"] and "これまでの会話" in m["content"]
    await chat.rpc("conversations.update", id=cid, provider="claude", model="opus")
    m = await chat.ask(cid, "z")
    # 起動し直しても同じセッションを再開し、知らない分(grok とのやり取り)だけを伝える
    pane = next(p for p in await chat.rpc("panes.list") if p["conversation_id"] == cid and p["provider"] == "claude")
    screen = base64.b64decode((await chat.rpc("panes.view", id=pane["id"]))["replay"]).decode()
    assert "model=opus" in m["content"] and "resumed=True" in screen and "アシスタント(grok)" in m["content"]
    assert (await chat.raw("conversations.update", id=cid, model="--evil")).status_code == 400


async def test_limit_switches_and_carries_history(chat: Client) -> None:
    cid = await new(chat)
    await chat.ask(cid, "合言葉は青い鳥")
    m = await chat.ask(cid, "[limit:claude] 続けて")
    assert (m["status"], m["provider"]) == ("done", "grok") and "合言葉は青い鳥" in m["content"]
    ev = await chat.until(lambda e: e["type"] == "switched")
    assert ev["from"] == "Claude" and "利用制限" in ev["reason"]
    assert next(p for p in await chat.rpc("providers.refresh") if p["id"] == "claude")["state"] == "rate_limited"
    # REST API とも状態を共有する
    rest = (await chat.http.get("/api/v1/providers", headers={"Authorization": f"Bearer {TOKEN}"})).json()
    assert rest[0]["status"] == "RATE_LIMITED"
    pinned = await new(chat, provider="claude")
    m = await chat.ask(pinned, "x")
    assert m["status"] == "needs_switch" and "分後" in m["content"]
    await chat.rpc("providers.reset", id="claude")
    assert (await chat.ask(pinned, "x"))["status"] == "done"


async def test_crash_exit_write_and_stop(chat: Client) -> None:
    cid = await new(chat, provider="claude")
    m = await chat.ask(cid, "[write] 投稿して")
    assert m["status"] == "needs_confirm" and "自動では送り直していません" in m["content"]
    assert any(x["action"] == "external_write" for x in await chat.rpc("audit.list"))
    # 模擬 CLI の印が履歴から再び効かないよう、新しい会話で続ける
    cid = await new(chat, provider="claude")
    chat.events.clear()
    await chat.rpc("chat.send", conversation_id=cid, text="[slow] a")
    await chat.until(lambda e: e["type"] == "progress" and "step 2" in e["text"])
    assert (await chat.raw("chat.send", conversation_id=cid, text="b")).status_code == 400
    await chat.rpc("chat.stop", conversation_id=cid)
    m = await chat.finish(cid)
    assert m["status"] == "stopped" and "step 2" in m["content"]
    # CLI が終わったらペインも閉じ、次の依頼はシェルではなく新しい CLI に届く
    cid = await new(chat, provider="claude")
    assert (await chat.ask(cid, "[exit]"))["status"] == "needs_switch"
    await chat.rpc("providers.reset", id="claude")
    cid = await new(chat, provider="claude")
    assert (await chat.ask(cid, "touch pwned"))["content"].startswith("echo #1")
    # 自動の会話では、異常終了しても次のサービスが続ける
    auto = await new(chat)
    assert (await chat.ask(auto, "[crash:claude] x"))["provider"] == "grok"


async def test_approval_is_required_for_external_writes(chat: Client) -> None:
    cid = await new(chat)
    chat.events.clear()
    await chat.rpc("chat.send", conversation_id=cid, text="[approve] Slack に投稿")
    a = (await chat.until(lambda e: e["type"] == "approval"))["approval"]
    assert a["tool"].endswith("slack_send_message") and a["input"]["text"] == "hello" and [o[1] for o in a["options"]][0] == "Yes"
    await asyncio.sleep(1)
    assert (await chat.rpc("conversations.get", id=cid))["running"], "承認なしで進んだ"
    assert (await chat.rpc("bootstrap"))["approvals"][0]["id"] == a["id"]
    assert (await chat.raw("chat.approve", conversation_id=cid, approval_id=a["id"], key="9")).status_code == 400
    await chat.rpc("chat.approve", conversation_id=cid, approval_id=a["id"], key="1")
    assert "echo" in (await chat.finish(cid))["content"]
    chat.events.clear()
    await chat.rpc("chat.send", conversation_id=cid, text="[approve] もう一度")
    a = (await chat.until(lambda e: e["type"] == "approval"))["approval"]
    await chat.rpc("chat.approve", conversation_id=cid, approval_id=a["id"], key="3")
    assert (await chat.finish(cid))["content"] == "拒否されました。"
    log = [(x["action"], x["detail"].split(": ")[-1]) for x in await chat.rpc("audit.list")]
    assert ("approval", "Yes") in log and ("approval", "No") in log


@pytest.mark.parametrize("chat", [{"mock": {"MOCK_NO_HOOKS": "1"}}], indirect=True)
async def test_works_from_the_screen_without_hooks(chat: Client) -> None:
    cid = await new(chat)
    m = await chat.ask(cid, "HTTP 429 と rate limit の違いは?\n2行目")
    assert (m["status"], m["provider"]) == ("done", "claude") and "lines=2" in m["content"]
    m = await chat.ask(cid, "[limit:claude] 続けて")
    assert m["provider"] == "grok"
    chat.events.clear()
    await chat.rpc("chat.send", conversation_id=cid, text="[approve]")
    a = (await chat.until(lambda e: e["type"] == "approval"))["approval"]
    await chat.rpc("chat.approve", conversation_id=cid, approval_id=a["id"], key="1")
    assert (await chat.finish(cid))["status"] == "done"


async def test_terminal_shows_and_records_direct_use(chat: Client) -> None:
    cid = await new(chat)
    await chat.ask(cid, "最初")
    pane = next(p["id"] for p in await chat.rpc("panes.list") if p["conversation_id"] == cid)
    await chat.rpc("panes.resize", id=pane, rows=30, cols=100)
    replay = base64.b64decode((await chat.rpc("panes.view", id=pane))["replay"]).decode()
    assert "最初" in replay

    async def type_in(text: str) -> None:
        await chat.rpc("panes.write", id=pane, data=base64.b64encode(text.encode()).decode())

    await type_in("端末から")
    await chat.until(lambda _: "端末から" in chat.output(pane))
    # 書きかけの間はチャットの送信を待たせる
    chat.events.clear()
    await chat.rpc("chat.send", conversation_id=cid, text="チャットから")
    await chat.until(lambda e: e["type"] == "attention")
    await type_in("\r")
    await chat.finish(cid)
    said = [(x["source"], x["role"], x["content"].splitlines()[-1]) for x in (await chat.rpc("conversations.get", id=cid))["messages"][2:]]
    # 端末でのやり取りの答えを、待っていたチャットの答えと取り違えない
    assert ("chat", "assistant", "チャットから") in said and ("terminal", "assistant", "端末から") in said, said
    chat.events.clear()
    await type_in("もう一度\r")
    await chat.until(lambda e: e["type"] == "message" and e["message"]["role"] == "assistant" and e["message"]["source"] == "terminal")
    last = (await chat.rpc("conversations.get", id=cid))["messages"][-2:]
    assert [x["content"][:4] for x in last] == ["もう一度", "echo"]


async def test_attachments(chat: Client) -> None:
    cid = await new(chat)
    data = base64.b64encode("中身".encode()).decode()
    f = await chat.rpc("attachments.add", conversation_id=cid, name="../会議 メモ.txt", data=data)
    assert f["name"] == "会議 メモ.txt" and Path(f["path"]).read_text() == "中身"
    assert (await chat.raw("attachments.add", conversation_id=cid, path="/etc/passwd")).status_code == 400
    assert (await chat.raw("attachments.add", conversation_id=cid, name="a.exe", data="TVoAAA==")).status_code == 400
    m = await chat.ask(cid, "読んで", attachments=[f["id"]])
    assert f["path"] in m["content"]
    await chat.rpc("conversations.delete", id=cid)
    assert not Path(f["path"]).exists()


@pytest.mark.parametrize("chat", [{"mock": {"MOCK_AUTH_FILE": "$LLM_ROUTER_TEST_AUTH"}}], indirect=True)
async def test_login_from_the_web_terminal(chat: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_ROUTER_TEST_AUTH", str(tmp_path / "auth"))
    cid = await new(chat, provider="claude")
    assert (await chat.ask(cid, "[auth]"))["status"] == "needs_switch"
    login = await chat.rpc("providers.login", id="claude")
    assert login["command"].endswith("auth login")
    await chat.rpc("panes.view", id=login["pane_id"])
    await chat.until(lambda _: "https://example.com/login" in chat.output(login["pane_id"]))
    chat.events.clear()
    await chat.rpc("panes.write", id=login["pane_id"], data=base64.b64encode(b"\r").decode())
    await chat.until(lambda e: e["type"] == "providers" and e["providers"][0]["state"] == "ready")
    assert (await chat.ask(await new(chat, provider="claude"), "x"))["status"] == "done"


async def test_connectors_and_mcp(chat: Client) -> None:
    v = await chat.rpc("connectors.refresh")
    state = {(i["id"], p["provider"]): p["status"] for i in v["items"] for p in i["providers"]}
    assert state["slack", "claude"] == "connected" and state["notion", "claude"] == "needs_login" and state["microsoft365", "claude"] == "none"
    cid = await new(chat)
    m = await chat.ask(cid, "x", connectors=["notion"])
    assert m["status"] == "failed" and "Notion に接続していません" in m["content"]
    for bad in ({"name": "a;b", "target": "https://x"}, {"name": "a", "target": "npx x; rm"}, {"name": "a", "target": "file:///etc"}):
        assert (await chat.raw("mcp.add", provider="claude", **bad)).status_code == 400
    r = await chat.rpc("mcp.add", provider="claude", name="docs", target="https://example.com/mcp")
    assert r["command"].endswith("mcp add --transport http --scope user docs https://example.com/mcp")
    assert (await chat.raw("panes.shell", provider="claude", command="rm -rf /")).status_code == 400


async def test_settings_priority_and_limits(chat: Client) -> None:
    s = await chat.rpc("settings.get")
    s["providers"].reverse()
    s["max_resident"] = 1
    await chat.rpc("settings.set", settings=s)
    assert (await chat.http.get("/api/v1/providers", headers={"Authorization": f"Bearer {TOKEN}"})).json()[0]["name"] == "grok"
    first, second = await new(chat), await new(chat)
    assert (await chat.ask(first, "合言葉は青い鳥"))["provider"] == "grok"
    await chat.ask(second, "b")
    assert {p["conversation_id"] for p in await chat.rpc("panes.list") if p["conversation_id"]} == {second}
    await chat.ask(first, "c")
    pane = next(p["id"] for p in await chat.rpc("panes.list") if p["conversation_id"] == first)
    assert "resumed=True" in base64.b64decode((await chat.rpc("panes.view", id=pane))["replay"]).decode()
    s["proxy"] = {"mode": "socks5", "host": "", "port": 0}
    r = await chat.raw("settings.set", settings=s)
    assert r.status_code == 400 and "プロキシ" in r.json()["detail"]
    s["proxy"] = {"mode": "http", "host": "127.0.0.1", "port": 9}
    await chat.rpc("settings.set", settings=s)
    await chat.rpc("proxy.password", password="himitsu")
    m = await chat.ask(await new(chat), "[env]")
    assert "HTTPS_PROXY=http://lr:" in m["content"] and "himitsu" not in m["content"] and TOKEN not in m["content"]


async def test_web_entry_needs_a_session(chat: Client) -> None:
    from httpx import AsyncClient

    async with AsyncClient(base_url=chat.http.base_url) as anon:
        assert "API トークン" in (await anon.get("/")).text
        assert (await anon.post("/api/v1/rpc/bootstrap", json={})).status_code == 401
        assert (await anon.get("/api/v1/events")).status_code == 401
        page = await anon.get("/app/")
        assert page.status_code == 200 and "script-src 'self';" in page.headers["content-security-policy"]
        for part in ("app.js", "bridge.js", "vendor/xterm.mjs"):
            assert "javascript" in (await anon.get(f"/app/{part}")).headers["content-type"]
    assert (await chat.http.get("/")).headers["location"] == "/app/"
    del chat.http.headers["X-CSRF-Token"]
    assert (await chat.raw("bootstrap")).status_code == 403


async def test_history_survives_restart(tmp_path: Path) -> None:
    async with running(tmp_path) as (base, _):
        c = Client(base)
        await c.login()
        await c.listen()
        cid = await new(c)
        await c.ask(cid, "再起動の前")
        await c.close()
    async with running(tmp_path) as (base, _):
        c = Client(base)
        await c.login()
        await c.listen()
        assert (await c.rpc("conversations.get", id=cid))["messages"][0]["content"] == "再起動の前"
        await c.ask(cid, "後")
        pane = next(p["id"] for p in await c.rpc("panes.list") if p["conversation_id"] == cid)
        assert "resumed=True" in base64.b64decode((await c.rpc("panes.view", id=pane))["replay"]).decode()
        await c.close()


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux がない")
async def test_tmux_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 利用者の tmux に触れないよう、専用のサーバを使う
    with tempfile.TemporaryDirectory(prefix="lr-tmux-") as private:
        monkeypatch.setenv("TMUX_TMPDIR", private)
        monkeypatch.delenv("TMUX", raising=False)
        async with running(tmp_path, SESSION_BACKEND="tmux", TMUX_SESSION_NAME="lr-test") as (base, _):
            c = Client(base)
            await c.login()
            await c.listen()
            a, b = await new(c), await new(c)
            m, n = await asyncio.gather(c.ask(a, "1行目\n    2行目; $(touch pwned) 'x'\n3行目"), c.ask(b, "別の会話"))
            assert "lines=3" in m["content"] and "    2行目; $(touch pwned) 'x'" in m["content"] and "echo #1" in n["content"]
            assert "echo #2" in (await c.ask(a, "続き"))["content"]
            pane = next(p["id"] for p in await c.rpc("panes.list") if p["conversation_id"] == a)
            assert "続き" in base64.b64decode((await c.rpc("panes.view", id=pane))["replay"]).decode()
            await c.rpc("panes.write", id=pane, data=base64.b64encode("端末から\r".encode()).decode())
            await c.until(lambda e: e["type"] == "message" and e["message"]["source"] == "terminal" and e["message"]["role"] == "assistant")
            # CLI が終わればウィンドウも閉じ、続きがシェルに届かない
            x = await new(c, provider="claude")
            assert (await c.ask(x, "[exit]"))["status"] == "needs_switch"
            assert all(p["conversation_id"] != x for p in await c.rpc("panes.list"))
            await c.close()
        assert not list(tmp_path.rglob("pwned"))


async def test_attach_from_a_normal_terminal(chat: Client, tmp_path: Path) -> None:
    cid = await new(chat)
    await chat.ask(cid, "最初")
    pane = next(p["id"] for p in await chat.rpc("panes.list") if p["conversation_id"] == cid)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "scripts/attach.py", pane, "--state-dir", str(tmp_path / "s"), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    assert proc.stdin and proc.stdout
    seen = b""
    while "最初".encode() not in seen:
        seen += await asyncio.wait_for(proc.stdout.read(4096), 5)
    proc.stdin.write("外の端末から\r".encode())
    await chat.until(lambda e: e["type"] == "message" and e["message"]["source"] == "terminal" and "外の端末から" in e["message"]["content"])
    # つないだままでも、会話を消せば終わる
    await asyncio.wait_for(chat.rpc("conversations.delete", id=cid), 8)
    proc.stdin.close()
    await asyncio.wait_for(proc.wait(), 5)


async def test_about_lists_licenses_of_the_shared_ui(chat: Client) -> None:
    text = (await chat.rpc("about.licenses"))["third_party"]
    vendor = Path(__file__).resolve().parents[2] / "src/llm_router/web/static/ui/vendor"
    files = sorted(vendor.glob("LICENSE.*"))
    assert files and all(f"===== {f.suffix[1:]} =====" in text and f.read_text(encoding="utf-8") in text for f in files)
