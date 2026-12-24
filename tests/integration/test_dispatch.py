"""ファイル経由のコマンド実行(FEAT-040)。オフのとき何も変わらないことと、依頼から結果までを試す。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from llm_router.chat.dispatch import NOTE, key_bytes, load, problem
from llm_router.providers.base import Launch
from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.grok import GrokAdapter
from tests.integration.test_chat import new
from tests.support.server import Client, running


class Work:
    """サーバと、その作業フォルダの .handoff。"""

    def __init__(self, c: Client, root: Path) -> None:
        self.c, self.root, self.dir = c, root, root / ".handoff"

    async def set(self, **change: Any) -> None:
        s = await self.c.rpc("settings.get")
        s["commands"] |= change
        await self.c.rpc("settings.set", settings=s)

    async def on(self, **change: Any) -> None:
        await self.set(enabled=True, **change)
        async with asyncio.timeout(5):
            while not (self.dir / "GUIDE.md").exists():
                await asyncio.sleep(0.02)

    def put(self, rid: str, kind: str = "run", **fields: Any) -> None:
        (self.dir / "queue" / f"{rid}.json").write_text(json.dumps({"id": rid, "kind": kind, **fields}, ensure_ascii=False), encoding="utf-8")

    async def result(self, rid: str, limit: float = 15) -> dict[str, Any]:
        f = self.dir / "done" / f"{rid}.result.json"
        async with asyncio.timeout(limit):
            while not f.exists():
                await asyncio.sleep(0.02)
        return json.loads(f.read_text(encoding="utf-8"))

    async def do(self, rid: str, kind: str = "run", **fields: Any) -> dict[str, Any]:
        self.put(rid, kind, **fields)
        return await self.result(rid)


@pytest.fixture
async def w(tmp_path: Path) -> AsyncIterator[Work]:
    async with running(tmp_path) as (base, orch):
        c = Client(base)
        c.orch = orch  # type: ignore[attr-defined]
        assert (await c.login()).status_code == 200
        await c.listen()
        yield Work(c, (tmp_path / "work").resolve())
        await c.close()


async def screen(c: Client, cid: str) -> str:
    pane = next(p for p in await c.rpc("panes.list") if p["conversation_id"] == cid)
    return base64.b64decode((await c.rpc("panes.view", id=pane["id"]))["replay"]).decode()


async def test_off_by_default_changes_nothing(w: Work) -> None:
    info = await w.c.rpc("bootstrap")
    assert info["settings"]["commands"]["enabled"] is False
    cid = await new(w.c)
    await w.c.ask(cid, "x")
    assert " note" not in await screen(w.c, cid) and not w.dir.exists()
    # 依頼を置いても動かない
    (w.dir / "queue").mkdir(parents=True)
    w.put("0001-a", script="touch ran")
    await asyncio.sleep(1)
    assert list((w.dir / "queue").iterdir()) and not (w.root / "ran").exists() and not (w.dir / "done").exists()
    assert "--append-system-prompt" not in ClaudeAdapter("claude").launch_command(Launch(permission_mode="plan"))
    grok = GrokAdapter("grok")
    assert "--always-approve" not in grok.launch_command(Launch()) and "--permission-mode" not in grok.launch_command(Launch(permission_mode="plan", auto_approve=True))
    assert NOTE in ClaudeAdapter("claude").launch_command(Launch(note=NOTE)) and not set("'\"\n") & set(NOTE)


async def test_run_keeps_state_and_reports_results(w: Work, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROUTER_API_TOKEN", "secret-token")
    await w.on()
    (w.root / "sub dir").mkdir()
    r = await w.do("0001-a", script="echo 日本語; echo err >&2; cd 'sub dir'; export A='x y'\nB=1; exit 3\n")
    assert (r["status"], r["exit_code"], r["stdout_tail"], r["stderr_tail"]) == ("failed", 3, "日本語\n", "err\n")
    assert r["cwd_after"] == str(w.root / "sub dir") and r["shell"] == "bash" and r["stdout_path"] == ".handoff/done/0001-a.stdout.txt"
    r = await w.do("0002-b", script='echo "$A|$B|$PWD|$ROUTER_API_TOKEN|$CCWORK_REQUEST_ID"')
    assert r["stdout_tail"].strip() == f"x y||{w.root}/sub dir||0002-b" and r["status"] == "done"
    assert (await w.do("0003-c", script="pwd", cwd=".."))["status"] == "rejected"
    # 秘密になりうる状態を、ファイルに残さない
    assert not list((w.dir / "active").iterdir()) and not any("x y" in p.read_text() for p in (w.dir / "done").glob("0002*") if "stdout" not in p.name and "result" not in p.name)
    assert (await w.do("0004-d", "reset-shell"))["status"] == "done"
    assert (await w.do("0005-e", script='echo "[$A]$PWD"'))["stdout_tail"].strip() == f"[]{w.root}"
    # 同じ id は、結果を変えずに断る
    w.put("0005-e", script="echo again")
    async with asyncio.timeout(5):
        while not list((w.dir / "rejected").glob("0005-e.*.reason.txt")):
            await asyncio.sleep(0.02)
    assert "again" not in (await w.result("0005-e"))["stdout_tail"]
    (w.dir / "queue" / "0006-f.json").write_text("{", encoding="utf-8")
    assert "invalid JSON" in (await w.result("0006-f"))["summary"]
    assert any(x["action"] == "command" for x in await w.c.rpc("audit.list"))


async def test_timeout_order_parallel_and_stop(w: Work) -> None:
    await w.on()
    t = time.monotonic()
    r = await w.do("0001-a", script="echo 途中; sleep 60 & echo $! > pid; wait", timeout_sec=1)
    assert (r["status"], r["exit_code"], r["stdout_tail"]) == ("timeout", 124, "途中\n") and time.monotonic() - t < 9
    await gone(w.root / "pid")
    # 裏に残したものも、終わりに止める
    await w.do("0002-b", script="sleep 60 & echo $! > pid")
    await gone(w.root / "pid")
    # 順番どおり。すぐに終わる種類は追い越せる
    w.put("0003-c", script="sleep 1.5; echo c >> order")
    w.put("0004-d", script="echo d >> order")
    w.put("0005-e", "jobs")
    await w.result("0005-e")
    assert not (w.root / "order").exists()
    await w.result("0004-d")
    assert (w.root / "order").read_text() == "c\nd\n"
    # parallel 同士は同時に動く(互いを待ち合わせる)
    for a, b in (("6", "7"), ("7", "6")):
        w.put(f"000{a}-p", script=f"touch m{a}; until [ -e m{b} ]; do sleep 0.05; done", parallel=True, timeout_sec=10)
    assert [(await w.result(f"000{i}-p"))["status"] for i in (6, 7)] == ["done", "done"]
    (w.dir / "STOP").touch()
    await asyncio.sleep(0.6)
    w.put("0008-s", script="echo s")
    await asyncio.sleep(1)
    assert not (w.dir / "done" / "0008-s.result.json").exists()
    (w.dir / "STOP").unlink()
    assert (await w.result("0008-s"))["status"] == "done"
    # オフにすると、実行中のものを止める
    w.put("0009-t", script="echo $$ > pid; sleep 60")
    async with asyncio.timeout(5):
        while not (w.dir / "active" / "0009-t.cwd").exists() and (w.root / "pid").read_text() == "":
            await asyncio.sleep(0.05)
        while not (w.dir / "active" / "0009-t.json").exists():
            await asyncio.sleep(0.05)
    await asyncio.sleep(0.5)
    await w.set(enabled=False)
    assert (await w.result("0009-t"))["status"] == "error"
    await gone(w.root / "pid")


async def gone(pid_file: Path) -> None:
    pid = int(pid_file.read_text())
    async with asyncio.timeout(5):
        while os.path.exists(f"/proc/{pid}") and " Z " not in Path(f"/proc/{pid}/stat").read_text():
            await asyncio.sleep(0.05)


async def test_jobs(w: Work) -> None:
    await w.on()
    assert (await w.do("0001-a", "jobs"))["stdout_tail"] == "no jobs"
    r = await w.do("0002-b", "job", name="cat", script="echo 起動; trap 'echo 割り込み' INT; while read -r x; do echo \"got $x\"; done; exit 4")
    assert r["status"] == "done" and "起動" in r["stdout_tail"]
    assert (await w.do("0003-c", "job", name="cat", script="ls"))["status"] == "failed"
    r = await w.do("0004-d", "keys", name="cat", text="こんにちは", enter=True, wait_ms=300)
    assert "got こんにちは" in r["stdout_tail"]
    assert "cat\trunning" in (await w.do("0005-e", "jobs"))["stdout_tail"]
    panes = await w.c.rpc("panes.list")
    assert [(p["id"], p["kind"], p["title"]) for p in panes if p["kind"] == "job"] == [("job-cat", "job", "ジョブ cat")]
    # 入力の終わりでジョブが終わっても、画面と終了コードを読める
    await w.do("0006-f", "keys", name="cat", keys=["C-d"], wait_ms=600)
    r = await w.do("0007-g", "screen", name="cat", lines=5)
    assert "[job cat exited with code 4]" in r["stdout_tail"] and "got こんにちは" in r["stdout_tail"]
    assert "exited(4)" in (await w.do("0008-h", "jobs"))["stdout_tail"]
    assert (await w.do("0009-i", "keys", name="cat", text="x"))["status"] == "failed"
    assert "got" in (await w.do("0010-j", "kill", name="cat"))["stdout_tail"]
    assert "was not running" in (await w.do("0011-k", "kill", name="cat"))["stdout_tail"]
    r = await w.do("0012-l", "job", name="loop", script="echo $$ > pid; sleep 600")
    r = await w.do("0013-m", "keys", name="loop", keys=["C-c"], wait_ms=600)
    assert "exited with code 130" in r["stdout_tail"]
    await w.do("0014-n", "job", name="other", script="echo $$ > pid; sleep 600")
    await w.set(enabled=False)
    await gone(w.root / "pid")
    assert not [p for p in await w.c.rpc("panes.list") if p["kind"] == "job"]


async def test_conversations_have_their_own_state_and_get_told(w: Work) -> None:
    await w.on(notify_after_sec=1)
    a, b = await new(w.c), await new(w.c)

    async def ask(cid: str, tags: str, **q: Any) -> str:
        return (await w.c.ask(cid, f"{tags}[request] {json.dumps({'kind': 'run', **q})}"))["content"]

    text = await ask(a, "", id="0001-a", script="export WHO=a; echo ok")
    assert "write=allow" in text and '"status": "done"' in text and " note" in await screen(w.c, a)
    assert "[]" in await ask(b, "", id="0002-b", script='echo "[$WHO]"')
    assert "[a]" in await ask(a, "", id="0003-c", script='echo "[$WHO]"')
    # 時間のかかった依頼は、頼んだ会話に知らせる。読み終えた結果は知らせない
    await ask(b, "", id="0004-d", script="sleep 1.5")
    await ask(a, "[nowait] ", id="0005-e", script="sleep 1.5; exit 7")
    m = await w.c.until(lambda e: e["type"] == "message" and e["message"]["role"] == "user" and e["message"]["content"].startswith("[dispatch]"))
    assert m["message"]["conversation_id"] == a
    assert m["message"]["content"] == "[dispatch] 0005-e finished: status=failed exit=7. Read .handoff/done/0005-e.result.json and continue."
    await asyncio.sleep(1)
    assert not [x for x in (await w.c.rpc("conversations.get", id=b))["messages"] if "[dispatch]" in x["content"]]


async def test_approval(w: Work) -> None:
    await w.on(approve=True)
    cid = await new(w.c)
    await w.c.ask(cid, "[nowait] [request] " + json.dumps({"id": "0001-a", "kind": "run", "script": "touch yes"}))
    a = (await w.c.until(lambda e: e["type"] == "approval"))["approval"]
    assert a["conversation_id"] == cid and a["input"] == {"kind": "run", "script": "touch yes"} and a["pane_id"] == ""
    assert (await w.c.rpc("bootstrap"))["approvals"][0]["id"] == a["id"] and not (w.root / "yes").exists()
    assert (await w.c.raw("chat.approve", conversation_id=cid, approval_id=a["id"], key="3")).status_code == 400
    await w.c.rpc("chat.approve", conversation_id=cid, approval_id=a["id"], key="1")
    assert (await w.result("0001-a"))["status"] == "done" and (w.root / "yes").exists()
    w.c.events.clear()
    w.put("0002-b", script="touch no")
    a = (await w.c.until(lambda e: e["type"] == "approval"))["approval"]
    await w.c.rpc("chat.approve", conversation_id=cid, approval_id=a["id"], key="2")
    r = await w.result("0002-b")
    assert (r["status"], r["summary"]) == ("rejected", "not approved by the user") and not (w.root / "no").exists()


async def test_task_goes_to_another_service(w: Work) -> None:
    await w.on()
    cid = await new(w.c, provider="claude")
    await w.c.ask(cid, "x")
    r = await w.do("0001-a", "task", task="調べて", timeout_sec=20)
    assert r["status"] == "done" and "調べて" in r["summary"]
    task = next(c for c in await w.c.rpc("conversations.list") if c["title"] == "任された作業")
    assert task["provider"] == "grok" and " auto" in await screen(w.c, task["id"])
    await w.c.finish(task["id"])
    # 任された側は、さらに任せられない
    text = (await w.c.ask(task["id"], "[request] " + json.dumps({"id": "0002-b", "kind": "task", "task": "y"})))["content"]
    assert "cannot delegate further" in text
    assert (await w.do("0003-c", "task", task="[crash:grok] だめ", timeout_sec=20))["status"] == "failed"


async def test_recovers_and_leaves_foreign_folders_alone(w: Work) -> None:
    (w.dir / "queue").mkdir(parents=True)
    await w.set(enabled=True)
    e = await w.c.until(lambda e: e["type"] == "commands")
    assert "別の仕組み" in e["status"]["error"] and list(w.dir.iterdir()) == [w.dir / "queue"]
    await w.set(enabled=False)
    (w.dir / "queue").rmdir()
    w.dir.rmdir()
    await w.on()
    await w.set(enabled=False)
    (w.dir / "active" / "0001-a.json").write_text("{}")
    await w.on()
    r = await w.result("0001-a")
    assert r["status"] == "error" and "not completed" in r["summary"] and not list((w.dir / "active").iterdir())


@pytest.mark.parametrize(("body", "part"), [
    ("[1]", "not a JSON object"),
    ('{"id":"x","kind":"run","script":"ls"}', "must equal the file name"),
    ('{"id":"0001-a","kind":"nope"}', "kind must be"),
    ('{"id":"0001-a","kind":"run"}', "script is required"),
    ('{"id":"0001-a","kind":"run","script":"ls","shell":"powershell"}', "only available on Windows"),
    ('{"id":"0001-a","kind":"run","script":"ls","timeout_sec":"300秒"}', "timeout_sec"),
    ('{"id":"0001-a","kind":"run","script":"ls","timeout_sec":3601}', "timeout_sec"),
    ('{"id":"0001-a","kind":"run","script":"ls","executor":"agent-tmux"}', "executor must be"),
    ('{"id":"0001-a","kind":"job","name":"A b","script":"ls"}', "name must match"),
    ('{"id":"0001-a","kind":"keys","name":"web"}', "keys needs"),
    ('{"id":"0001-a","kind":"keys","name":"web","keys":["Nope"]}', "invalid key"),
    ('{"id":"0001-a","kind":"script","script":"ls","timeout_sec":"20"}', ""),
    ('{"id":"0001-a","kind":"keys","name":"web","keys":["C-c","Up","M-x"],"enter":1}', ""),
])  # fmt: skip
def test_request_checks(tmp_path: Path, body: str, part: str) -> None:
    try:
        why = problem(load(body), "0001-a", tmp_path, tmp_path)
    except TypeError as exc:
        why = str(exc)
    assert part in why if part else why == ""
    assert (key_bytes("C-c"), key_bytes("F5")) == (b"\x03", b"\x1b[15~")


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux がない")
async def test_jobs_on_tmux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 利用者の tmux に触れないよう、専用のサーバを使う
    with tempfile.TemporaryDirectory(prefix="lr-tmux-") as private:
        monkeypatch.setenv("TMUX_TMPDIR", private)
        monkeypatch.delenv("TMUX", raising=False)
        async with running(tmp_path, SESSION_BACKEND="tmux", TMUX_SESSION_NAME="lr-job") as (base, _):
            c = Client(base)
            assert (await c.login()).status_code == 200
            w = Work(c, (tmp_path / "work").resolve())
            await w.on()
            r = await w.do("0001-a", "job", name="cat", script='echo 起動; while read -r x; do echo "got $x"; done; exit 4')
            assert "起動" in r["stdout_tail"], r
            assert "got こんにちは" in (await w.do("0002-b", "keys", name="cat", text="こんにちは", enter=True))["stdout_tail"]
            assert "exited with code 4" in (await w.do("0003-c", "keys", name="cat", keys=["C-d"]))["stdout_tail"]
            assert "got" in (await w.do("0004-d", "kill", name="cat"))["stdout_tail"]
            await c.close()
