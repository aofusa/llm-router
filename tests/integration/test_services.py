"""外部サービスの操作(FEAT-041)と、画面からの道具の導入(FEAT-042)。PowerShell は代役を使う。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import sys
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from llm_router.chat import services
from tests.integration.test_chat import new
from tests.integration.test_dispatch import Work, screen
from tests.support.server import Client, running

MOCK = Path(__file__).parent.parent / "support" / "mock_pwsh.py"


class Svc(Work):
    def __init__(self, c: Client, root: Path, base: Path) -> None:
        super().__init__(c, root)
        self.state, self.mock = base / "s", base / "pwsh"
        self.mock.mkdir()
        self.pwsh = self.fake()

    def fake(self, version: str = "PowerShell 7.6.11") -> str:
        p = self.mock / f"pwsh{abs(hash(version))}"
        p.write_text(f"#!/bin/sh\nexport MOCK_PWSH_DIR='{self.mock}' MOCK_PWSH_VERSION='{version}'\nexec '{sys.executable}' '{MOCK}' \"$@\"\n")
        p.chmod(0o755)
        return str(p)

    async def services(self, **change: Any) -> None:
        s = await self.c.rpc("settings.get")
        s["services"] |= change
        await self.c.rpc("settings.set", settings=s)
        async with asyncio.timeout(5):
            while s["services"]["enabled"] and "外部サービス" not in ((self.dir / "GUIDE.md").read_text() if (self.dir / "GUIDE.md").exists() else ""):
                await asyncio.sleep(0.02)

    async def ready(self) -> None:
        await self.c.rpc("services.token", service="slack", token="xoxp-test")
        await self.services(enabled=True, slack=True, pwsh=self.pwsh)

    async def asked(self, key: str = "") -> dict[str, Any]:
        a = (await self.c.until(lambda e: e["type"] == "approval"))["approval"]
        self.c.events.clear()
        if key:
            await self.c.rpc("chat.approve", conversation_id=a["conversation_id"], approval_id=a["id"], key=key)
        return a

    def post(self, rid: str, text: str, **more: Any) -> None:
        self.put(rid, "service", command="Send-SlackMessage", args={"Channel": "#general", "Text": text}, **more)

    @property
    def sent(self) -> str:
        f = self.mock / "sent.log"
        return f.read_text() if f.exists() else ""


@pytest.fixture
async def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Svc]:
    monkeypatch.setenv("ROUTER_API_TOKEN", "secret-token")
    async with running(tmp_path) as (base, _):
        c = Client(base)
        assert (await c.login()).status_code == 200
        await c.listen()
        yield Svc(c, (tmp_path / "work").resolve(), tmp_path)
        await c.close()


READ = {"command": "Get-SlackMessage", "args": {"Channel": "C1"}}


async def test_off_by_default_and_reading(w: Svc) -> None:
    info = await w.c.rpc("bootstrap")
    assert not info["settings"]["services"]["enabled"] and info["services"]["missing"] == {"slack": [], "notion": [], "aws": []}
    assert not (w.state / "services").exists() and not w.dir.exists()
    assert (await w.c.raw("services.token", service="slack", token="xoxb-bot")).status_code == 400
    await w.ready()
    st = await w.c.rpc("services.status")
    # 状態を見せるだけでは PowerShell を起動しない
    assert "確かめます" in st["pwsh"] and not (w.mock / "started.log").exists()
    assert (w.state / "services" / "slack.token").stat().st_mode & 0o777 == 0o600
    cid = await new(w.c, provider="claude")
    await w.c.ask(cid, "x")
    assert " note" in await screen(w.c, cid)
    r = await w.do("0001-a", "service", **READ)
    row = json.loads(r["stdout_tail"])[0]
    assert r["status"] == "done" and row["Text"] == "外部の文章" and row["Home"].startswith(str(w.state)) and row["Leak"] is None
    # 連携だけがオンなら、コマンドは動かない
    assert "turned off" in (await w.do("0002-b", script="touch ran"))["summary"] and not (w.root / "ran").exists()
    assert "unknown command" in (await w.do("0003-c", "service", command="Remove-All", args={}))["summary"]
    assert "Notion is turned off" in (await w.do("0004-d", "service", command="Search-Notion", args={"Query": "x"}))["summary"]
    # 読んだ後は、確認なしの設定でもコマンドを確認する
    await w.set(enabled=True)
    w.put("0005-e", script="touch ran")
    assert (await w.asked("2"))["tool"] == "コマンドの実行"
    assert (await w.result("0005-e"))["status"] == "rejected" and not (w.root / "ran").exists()
    assert "token" not in json.dumps([x["detail"] for x in await w.c.rpc("audit.list")]) and "xoxp-test" not in "".join(p.read_text() for p in w.dir.rglob("*") if p.is_file())


async def test_writes_send_only_what_was_approved(w: Svc) -> None:
    await w.ready()
    await w.c.ask(await new(w.c), "x")
    w.post("0001-a", "本文")
    a = await w.asked()
    assert a["tool"] == "Slackへの書き込み" and a["input"] == {"操作": "投稿", "アカウント": "taro @ Example", "宛先": "#general", "Channel": "C0000001", "Text": "本文"}
    assert a["options"][0][1] == "送る" and not w.sent
    await w.c.rpc("chat.approve", conversation_id=a["conversation_id"], approval_id=a["id"], key="1")
    assert (await w.result("0001-a"))["status"] == "done" and w.sent == 'Send-SlackMessage {"Channel": "C0000001", "Text": "本文"}\n'
    w.post("0002-b", "断る")
    await w.asked("2")
    assert (await w.result("0002-b"))["status"] == "rejected"
    w.post("0003-c", "lost")
    await w.asked("1")
    r = await w.result("0003-c")
    assert r["status"] == "unknown" and "not known" in r["summary"] and "断る" not in w.sent
    # 送り始めた書き込みは、オフにしても最後まで待つ
    w.post("0004-d", "slow")
    await w.asked("1")
    async with asyncio.timeout(5):
        while "slow" not in w.sent:
            await asyncio.sleep(0.02)
    await w.services(enabled=False)
    assert (await w.result("0004-d"))["status"] == "done"
    # 承認を待つ間にオフにしたら送らない
    await w.ready()
    w.post("0005-e", "後で")
    await w.asked()
    await w.services(enabled=False)
    assert (await w.result("0005-e"))["status"] == "rejected" and "後で" not in w.sent


async def test_scripts_use_services_and_wait_for_approval(w: Svc) -> None:
    await w.ready()
    await w.set(enabled=True)
    await w.c.ask(await new(w.c), "x")
    script = json.dumps({"command": "Send-SlackMessage", "args": {"Channel": "C1", "Text": "中から"}})
    w.put("0001-a", script=script, shell="pwsh", timeout_sec=2)
    await w.asked()
    await asyncio.sleep(2.5)  # 承認を待つ間は、制限時間を数えない
    a = (await w.c.rpc("bootstrap"))["approvals"][0]
    await w.c.rpc("chat.approve", conversation_id=a["conversation_id"], approval_id=a["id"], key="1")
    r = await w.result("0001-a")
    assert (r["status"], r["exit_code"], r["shell"], r["stdout_tail"]) == ("failed", 3, "pwsh", "done\n") and "中から" in w.sent
    w.post("0002-b", "x", parent="0009-z")
    assert "has ended" in (await w.result("0002-b"))["summary"]


async def test_connect_keeps_only_working_tokens(w: Svc) -> None:
    await w.ready()
    r = await w.c.raw("services.connect", service="slack", token="xoxp-wrong")
    assert r.status_code == 400 and "invalid_auth ***" in r.text
    assert (await w.c.rpc("services.test", service="slack"))["account"] == "taro @ Example"
    await w.c.rpc("services.connect", service="slack", token="xoxp-test")
    assert (await w.c.rpc("services.status"))["accounts"]["slack"] == "taro @ Example"
    st = await w.c.rpc("services.token", service="slack", token="")
    assert not st["tokens"]["slack"] and not st["accounts"]["slack"]
    await w.services(pwsh=w.fake("PowerShell 7.4.1"))
    r = await w.c.raw("services.connect", service="slack", token="xoxp-test")
    assert r.status_code == 400 and "7.4.1" in r.text


async def test_setup_downloads_checks_and_stops(w: Svc, monkeypatch: pytest.MonkeyPatch) -> None:
    """小さい配布物を手元の HTTP サーバから入れる。本物の配布元は下の試験で確かめる。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        body = b"#!/bin/sh\necho ntn 0.23.38\n"
        info = tarfile.TarInfo("inner/ntn")
        info.size, info.mode = len(body), 0o755
        t.addfile(info, io.BytesIO(body))
    data, hold = buf.getvalue(), asyncio.Event()

    async def serve(r: asyncio.StreamReader, s: asyncio.StreamWriter) -> None:
        await r.readuntil(b"\r\n\r\n")
        s.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data[:50])
        await s.drain()
        await hold.wait()
        s.write(data[50:])
        s.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    f = {"url": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/ntn.tar.gz", "bytes": len(data), "hash": "0" * 64, "inner": "inner"}
    monkeypatch.setitem(services.TOOLS["tools"]["ntn"], "files", {"linux-x64": f})
    monkeypatch.setattr(services, "RID", "linux-x64")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert (await w.c.raw("services.setup", service="notion")).status_code == 400  # オフの間は始めない
    await w.services(enabled=True, pwsh=w.pwsh)
    st = await w.c.rpc("services.status")
    assert [t["name"] for t in st["missing"]["notion"]] == ["ntn"] and st["missing"]["slack"] == []

    async def end(error: str) -> None:
        e = await w.c.until(lambda e: e["type"] == "service_setup" and not e["status"]["setup"]["running"])
        w.c.events.clear()
        assert error in e["status"]["setup"]["error"] and bool(error) == bool(e["status"]["setup"]["error"]), e
        assert [p.name for p in (w.state / "tools").iterdir()] == ([] if error else ["ntn-0.23.38"])

    await w.c.rpc("services.setup", service="notion")
    assert (await w.c.raw("services.setup", service="notion")).status_code == 400
    await w.c.rpc("services.setup.stop")
    await end("止めました")
    hold.set()
    await w.c.rpc("services.setup", service="notion")
    await end("ハッシュと一致しません")
    f["hash"] = hashlib.sha256(data).hexdigest()
    await w.c.rpc("services.setup", service="notion")
    await end("")
    assert (await w.c.rpc("services.status"))["missing"]["notion"] == []
    st = await w.c.rpc("services.tools.remove")
    assert len(st["missing"]["notion"]) == 1 and (w.state / "tools").exists()
    server.close()


@pytest.mark.skipif(not os.environ.get("LR_TEST_SETUP"), reason="LR_TEST_SETUP がない(公式の配布元から約 290MB を取る)")
async def test_real_setup(w: Svc) -> None:
    await w.services(enabled=True, notion=True)
    assert [t["name"] for t in (await w.c.rpc("services.status"))["missing"]["notion"]] == ["dotnet", "pwsh", "ntn"]
    await w.c.rpc("services.setup", service="notion")
    e = await w.c.until(lambda e: e["type"] == "service_setup" and not e["status"]["setup"]["running"], 400)
    st = e["status"]
    assert not st["setup"]["error"] and st["missing"]["notion"] == [] and ".store" in st["pwsh"], st
    # 入れた PowerShell と ntn で、本物の相手に断られるところまで進む
    r = await w.c.raw("services.connect", service="notion", token="ntn_invalid")
    assert "API token is invalid" in r.text, r.text
    r = await w.c.raw("services.connect", service="slack", token="xoxp-invalid")
    assert "invalid_auth" in r.text, r.text
    # run の中から、連携の操作をコマンドとして呼べる
    await w.set(enabled=True)
    r = await w.do("0001-a", script="cd ..; \"$($PSVersionTable.PSVersion) 日本語\"; try { Search-Notion 'x' } catch { \"$_\" }; exit 5", shell="pwsh", timeout_sec=60)
    assert "7.6.11 日本語" in r["stdout_tail"] and "トークンが設定されていません" in r["stdout_tail"] and r["exit_code"] == 5, r
    assert r["cwd_after"] == str(w.root.parent), r
    r = await w.do("0002-b", "job", name="ps", script="'起動'; Read-Host", shell="pwsh")
    await asyncio.sleep(4)
    assert "起動" in (await w.do("0003-c", "screen", name="ps"))["stdout_tail"]


def test_command_table_matches_scripts() -> None:
    worker, guide = (services.SCRIPTS / "worker.ps1").read_text(), services.GUIDE.read_text()
    read, write = worker.split("$read = @{")[1].split("$write = @{")
    commands = {k: v for k, v in services.COMMANDS.items() if v[0] != "aws"}
    for name, (_, writes) in commands.items():
        assert f"  '{name}' = " in (write if writes else read) and f"| `{name}` |" in guide, name
    assert set(re.findall(r"^function (\S+?)\(", services.RELAY.read_text(), re.M)) == {*commands, "Invoke-Service"}
    assert services.version_ok("PowerShell 7.6.11\n") and services.version_ok("8.0.0") and not services.version_ok("PowerShell 7.5.9") and not services.version_ok("1.0.0 (Mock)")
    assert os.access(MOCK, os.R_OK)
