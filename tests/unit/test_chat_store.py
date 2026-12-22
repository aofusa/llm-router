"""会話の保存・検索・所有者の分離、設定、添付、引き継ぎ文、プロキシ中継。"""

from __future__ import annotations

import asyncio
import base64
import os
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from llm_router.chat import attachments, handoff
from llm_router.chat.proxy import Relay, Upstream, dial, resolve
from llm_router.chat.settings import ChatSettings, ProxySettings
from llm_router.chat.store import Database, NotFound, Store, recover


def test_history_survives_restart_and_is_searchable(tmp_path: Path) -> None:
    path = tmp_path / "s" / "router.db"
    db = Database(path)
    s = Store(db)
    c = s.create_conversation("天気の話")
    s.add_message(c["id"], "user", "明日の東京の天気は? 50%_x")
    m = s.add_message(c["id"], "assistant", "", "streaming")
    db.close()
    assert path.stat().st_mode & 0o777 == 0o600

    db = Database(path)
    recover(db)
    s = Store(db)
    assert s.message(m["id"])["status"] == "stopped"
    s.finish_message(m["id"], "Tomorrow will be Sunny です", "done", "claude")
    for q, n in (("東京の天気", 1), ("東京", 1), ("sunny", 1), ("東京 天気は", 1), ("0%_", 1), ("50", 1), ('"', 0), ("雪", 0), ("天気の話", 1)):
        assert len(s.search(q)) == n, q
    s.delete_conversation(c["id"])
    assert s.search("東京の天気") == [] and s.conversations() == []


def test_other_owners_rows_do_not_exist(tmp_path: Path) -> None:
    db = Database(tmp_path / "r.db")
    a, b = Store(db, "a"), Store(db, "b")
    c = a.create_conversation("秘密")
    m = a.add_message(c["id"], "user", "合言葉は青い鳥")
    att = attachments.save(tmp_path / "f", c["id"], "a.txt", b"x")
    a.add_attachment(att)
    a.set_value("k", {"v": 1})
    a.audit(c["id"], "claude", "x", "y")
    a.set_connector("claude", "slack", "connected", "")
    assert b.conversations() == [] and b.search("青い鳥") == [] and b.search("秘密") == []
    assert b.value("k") is None and b.audit_list() == [] and b.connectors() == []
    for f in (
        lambda: b.conversation(c["id"]), lambda: b.messages(c["id"]), lambda: b.message(m["id"]), lambda: b.runs(c["id"]),
        lambda: b.attachments(c["id"]), lambda: b.add_message(c["id"], "user", "x"), lambda: b.remove_unsent_attachment(att["id"]),
    ):
        with pytest.raises(NotFound):
            f()
    b.delete_conversation(c["id"])
    assert a.conversation(c["id"])["title"] == "秘密"


def test_speed_with_many_messages(tmp_path: Path) -> None:
    s = Store(Database(tmp_path / "r.db"))
    c = s.create_conversation("x")
    s.db.run("BEGIN")
    for i in range(5000):
        s.add_message(c["id"], "user", f"{i} 番目の長い本文です " * 5)
    s.db.run("COMMIT")
    t = time.monotonic()
    assert s.search("4321 番目") and s.search("番目")
    assert time.monotonic() - t < 1


def test_settings_are_checked(tmp_path: Path) -> None:
    assert ChatSettings(max_resident=99).checked().max_resident == 20
    for bad in ({"permission_mode": "bypassPermissions"}, {"providers": [{"id": "claude", "model": "--x"}]}, {"providers": [{"id": "a", "model": "a b"}]}):
        with pytest.raises(ValidationError):
            ChatSettings.model_validate(bad)
    for bad2 in ({"proxy": {"mode": "http"}}, {"default_cwd": str(tmp_path / "none")}, {"shell": "sh -c x"}):
        with pytest.raises(ValueError):
            ChatSettings.model_validate(bad2).checked()


def test_attachments_and_handoff(tmp_path: Path) -> None:
    assert attachments.safe_name("../../会議 メモ.txt") == "会議 メモ.txt" and attachments.safe_name("..") == "file"
    a = attachments.save(tmp_path, "c", "長" * 200 + ".txt", "本文".encode())
    assert Path(a["path"]).read_text() == "本文" and a["mime"] == "text/plain"
    for name, data in (("a.exe", b"MZ\0\0"), ("a.txt", b""), ("b.txt", b"a" * (10 * attachments.MB + 1))):
        with pytest.raises(ValueError):
            attachments.inspect(name, data)
    assert handoff.build("やあ", [], []) == "やあ"
    old = [{"role": "user", "content": "合言葉は青い鳥", "provider": ""}, {"role": "assistant", "content": "長" * 50_000, "provider": "claude"}]
    s = handoff.build("続けて", old, [a], handoff.Partial("Claude", "制限", "途中です", ["Read"]))
    assert "青い鳥" in s and "途中です" in s and "Read" in s and a["path"] in s and len(s) < 31_500


async def _echo_http(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    head = await r.readuntil(b"\r\n\r\n")
    w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok" + head)
    await w.drain()
    w.close()


async def _socks(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    await r.readexactly((await r.readexactly(2))[1])
    w.write(b"\x05\x02")
    n = (await r.readexactly(2))[1]
    user = await r.readexactly(n)
    password = await r.readexactly((await r.readexactly(1))[0])
    good = (user, password) == (b"u", b"p")
    w.write(b"\x01" + (b"\0" if good else b"\x01"))
    if good:
        head = await r.readexactly(5)
        host = await r.readexactly(head[4])
        port = int.from_bytes(await r.readexactly(2), "big")
        sr, sw = await asyncio.open_connection(host.decode(), port)
        w.write(b"\x05\0\0\x01" + b"\0" * 6)
        sw.write(await r.readuntil(b"\r\n\r\n"))
        w.write(await sr.read())
        sw.close()
    await w.drain()
    w.close()


async def test_proxy_relay_reaches_socks5_upstream() -> None:
    web = await asyncio.start_server(_echo_http, "127.0.0.1", 0)
    socks = await asyncio.start_server(_socks, "127.0.0.1", 0)
    port, sport = (x.sockets[0].getsockname()[1] for x in (web, socks))
    relay = Relay()
    await relay.start()
    assert relay.env(ProxySettings()) == {}
    relay.upstream = resolve(ProxySettings(mode="socks5", host="127.0.0.1", port=sport, username="u"), "p")
    url = relay.env(ProxySettings(no_proxy="a.example"))["HTTPS_PROXY"]
    cred, place = url[7:].split("@")
    assert "u:p" not in url

    async def ask(auth: str) -> bytes:
        r, w = await asyncio.open_connection("127.0.0.1", int(place.split(":")[1]))
        w.write(f"GET http://127.0.0.1:{port}/a?b HTTP/1.1\r\nHost: x\r\nProxy-Authorization: Basic {auth}\r\n\r\n".encode())
        return await r.read()

    good = base64.b64encode(cred.encode()).decode()
    got = await ask(good)
    assert b"200 OK" in got and b"GET /a?b" in got and b"Proxy-Authorization" not in got
    assert b"407" in await ask("eDp5")
    relay.upstream = Upstream(True, "127.0.0.1", sport, "u", "wrong")
    assert b"502" in await ask(good)
    with pytest.raises(Exception, match="接続できません"):
        await dial(None, "127.0.0.1", 1)
    for x in (web, socks):
        x.close()
    await relay.stop()


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL がない")
def test_postgres(tmp_path: Path) -> None:
    db = Database(tmp_path / "unused", os.environ["TEST_DATABASE_URL"])
    s = Store(db, "pytest")
    c = s.create_conversation("天気の話")
    s.add_message(c["id"], "user", "明日の東京の天気は? 50%_x")
    assert len(s.search("東京")) == 1 and len(s.search("0%_")) == 1
    s.set_value("k", 1)
    s.save_cli_session(c["id"], "claude", "x", 3)
    s.save_cli_session(c["id"], "claude", "x", 5)
    assert s.cli_session(c["id"], "claude") == {"session_id": "x", "turns": 2, "last_seq": 5}
    s.delete_conversation(c["id"])
    assert s.conversations() == []
