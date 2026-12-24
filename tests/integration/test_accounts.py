"""オプションのアカウント機能(FEAT-017)。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from llm_router.accounts import UserPlace, check_isolation
from llm_router.config import RouterSettings
from llm_router.confine import MIN_ABI, landlock_abi, ruleset
from llm_router.router.orchestrator import RoutingOrchestrator
from tests.support.server import TOKEN, Client, router_settings, running

SANDBOX = landlock_abi() >= MIN_ABI
needs_sandbox = pytest.mark.skipif(not SANDBOX, reason="Landlock が使えない環境")
# 使える環境では、CLI を隔離した状態のまま全体を試す
ON = {
    "ROUTER_ACCOUNTS_ENABLED": True,
    "ROUTER_ACCOUNTS_ISOLATION": "landlock" if SANDBOX else "none",
    "ROUTER_ACCOUNTS_SANDBOX_RO": str(Path(__file__).parents[2]),
}
BEARER = {"Authorization": f"Bearer {TOKEN}"}
PASSWORD = "correct horse battery"


async def test_off_by_default_and_without_extra_libraries(tmp_path: Path) -> None:
    code = (
        "import sys; sys.modules['argon2'] = None; sys.modules['psycopg'] = None\n"
        "from fastapi.testclient import TestClient\nfrom llm_router.config import RouterSettings\nfrom llm_router.main import create_app\n"
        f"s = RouterSettings(_env_file=None, ROUTER_API_TOKEN='x' * 32, ROUTER_STATE_DIR={str(tmp_path / 's')!r}, ROUTER_LLM_BACKEND='rule_only')\n"
        "with TestClient(create_app(s, auto_start_providers=False)) as c:\n"
        "    assert c.get('/api/v1/auth/state').json() == {'accounts': False, 'setup': False}\n"
        "    assert c.post('/api/v1/auth/login', json={'name': 'a', 'password': 'b'}).status_code == 404\n"
        "    csrf = c.post('/api/v1/auth/session', json={'token': 'x' * 32}).json()['csrf_token']\n"
        "    r = c.post('/api/v1/rpc/bootstrap', json={}, headers={'X-CSRF-Token': csrf}).json()['result']\n"
        "    assert 'user' not in r and r['free_shell']\n"
        "    assert c.post('/api/v1/rpc/users.list', json={}, headers={'X-CSRF-Token': csrf}).status_code == 400\n"
        "assert 'llm_router.accounts' not in sys.modules\n"
    )
    done = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": "src"}, check=False
    )
    assert done.returncode == 0, done.stderr


def settings_in(tmp_path: Path, **over: object) -> RouterSettings:
    return RouterSettings(_env_file=None, ROUTER_STATE_DIR=str(tmp_path / "s"), **over)


async def test_isolation_is_required_unless_waived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if SANDBOX:
        check_isolation(settings_in(tmp_path))
        assert not list((tmp_path / "s" / "launch").iterdir())
    # 起動役が失敗する環境と、制限が効かない環境
    for code, message in (("import sys; sys.exit('no landlock')", "no landlock"), ("import sys; sys.exit(3)", "does not block")):
        fake = tmp_path / "fake.py"
        fake.write_text(code)
        monkeypatch.setattr("llm_router.accounts.CONFINE_SCRIPT", fake)
        with pytest.raises(RuntimeError, match=message):
            check_isolation(settings_in(tmp_path))
    check_isolation(settings_in(tmp_path, ROUTER_ACCOUNTS_ISOLATION="none"))


def test_ruleset_follows_the_kernel_version() -> None:
    assert [len(ruleset(v)[1]) for v in (2, 3, 5, 6, 9)] == [8, 8, 8, 24, 24]
    assert ruleset(2)[0] == (1 << 14) - 1 and ruleset(3)[0] == (1 << 15) - 1
    assert struct.unpack("=QQQ", ruleset(6)[1])[2] == 3


@pytest.fixture
async def two(tmp_path: Path) -> AsyncIterator[tuple[Client, Client, str, Path]]:
    """管理者と一般の利用者。管理者には、有効にする前の会話を引き継がせる。"""
    async with running(tmp_path) as (base, _):
        c = Client(base)
        await c.login()
        old = (await c.rpc("conversations.create"))["id"]
        await c.rpc("attachments.add", conversation_id=old, name="a.txt", data="eA==")
        await c.close()
    async with running(tmp_path, **ON) as (base, _):
        admin, member = Client(base), Client(base)
        assert (await admin.login()).status_code == 403
        assert (await admin.login("setup", token="wrong", name="管理", password=PASSWORD)).status_code == 401
        assert (await admin.login("setup", token=TOKEN, name="管理", password="short")).status_code == 400
        assert (await admin.login("setup", token=TOKEN, name="管理", password=PASSWORD)).status_code == 200
        assert (await member.login("setup", token=TOKEN, name="x", password=PASSWORD)).status_code == 400
        await admin.rpc("users.create", name="一般", password=PASSWORD, role="member")
        assert (await member.login("login", name="一般", password="wrong password")).status_code == 401
        assert (await member.login("login", name="一般", password=PASSWORD)).status_code == 200
        await admin.listen()
        await member.listen()
        yield admin, member, old, tmp_path
        await admin.close()
        await member.close()


async def test_users_are_separated(two: tuple[Client, Client, str, Path]) -> None:
    admin, member, old, root = two
    got = await admin.rpc("conversations.get", id=old)
    assert Path(got["attachments"][0]["path"]).read_text() == "x" and "/users/" in got["attachments"][0]["path"]
    assert (await admin.rpc("bootstrap"))["user"]["role"] == "admin"
    assert await member.rpc("conversations.list") == []
    mine = (await member.rpc("conversations.create"))["id"]
    s = await member.rpc("settings.get")
    s["providers"].reverse()
    await member.rpc("settings.set", settings=s)
    assert (await admin.rpc("settings.get"))["providers"][0]["id"] == "claude"
    a, b = await asyncio.gather(admin.ask(old, "管理者の依頼 [env]"), member.ask(mine, "一般の依頼 [env]"))
    assert (a["provider"], b["provider"]) == ("claude", "grok") and "echo #1" in a["content"] and "echo #1" in b["content"]
    env = dict(x.split("=", 1) for x in b["content"].splitlines() if "=" in x and not x.startswith("echo"))
    assert "/users/" in env["HOME"] and TOKEN not in b["content"] and "ROUTER_STATE_DIR" not in env
    assert env["HOME"] not in a["content"]
    # 相手の会話・端末・通知は、番号を知っていても届かない
    pane = next(p["id"] for p in await admin.rpc("panes.list") if p["conversation_id"] == old)
    for name, args in (
        ("conversations.get", {"id": old}), ("conversations.delete", {"id": old}), ("conversations.export", {"id": old}),
        ("chat.send", {"conversation_id": old, "text": "x"}), ("panes.view", {"id": pane}), ("panes.write", {"id": pane, "data": "eA=="}),
        ("panes.close", {"id": pane}), ("attachments.remove", {"id": got["attachments"][0]["id"]}),
    ):
        r = await member.raw(name, **args)
        assert r.status_code in (400, 404), f"{name}: {r.status_code} {r.text}"
    assert "管理者の依頼" not in str(member.events) and "一般の依頼" not in str(admin.events)
    assert await member.rpc("conversations.search", query="管理者の依頼") == []


async def test_members_cannot_reach_the_server(two: tuple[Client, Client, str, Path]) -> None:
    _, member, _, _ = two
    mine = (await member.rpc("conversations.create"))["id"]
    s = await member.rpc("settings.get")
    assert (await member.rpc("bootstrap"))["commands"] is None
    for change in ({"shell": "/bin/sh"}, {"default_cwd": "/"}, {"commands": {"enabled": True}}, {"providers": [{"id": "claude", "command": "/bin/sh"}]}):
        assert (await member.raw("settings.set", settings={**s, **change})).status_code == 400
    for name, args in (
        ("panes.shell", {"provider": ""}), ("panes.shell", {"provider": "claude", "command": "sh"}), ("conversations.create", {"cwd": "/"}),
        ("conversations.update", {"id": mine, "cwd": "/"}), ("mcp.add", {"provider": "claude", "name": "x", "target": "sh -c id"}), ("users.list", {}),
    ):
        r = await member.http.post(f"/api/v1/rpc/{name}", json=args)
        assert r.status_code == 400, f"{name}: {r.text}"
    for path in ("/api/v1/providers", "/api/v1/providers/claude/logs", "/api/v1/tasks/x", "/mcp/"):
        assert (await member.http.get(path)).status_code == 403, path
    login = await member.rpc("providers.login", id="claude")
    seen = base64.b64decode((await member.rpc("panes.view", id=login["pane_id"]))["replay"]).decode()
    if "https://example.com/login" not in seen:
        await member.until(lambda _: "https://example.com/login" in member.output(login["pane_id"]))


async def test_admin_can_disable_and_api_token_keeps_working(two: tuple[Client, Client, str, Path]) -> None:
    admin, member, old, _ = two
    r = await admin.http.get("/api/v1/providers", headers=BEARER)
    assert r.status_code == 200
    got = await admin.http.post("/api/v1/rpc/conversations.list", json={}, headers=BEARER)
    assert got.json()["result"] == []
    users = {u["name"]: u for u in await admin.rpc("users.list")}
    assert (await admin.raw("users.update", id=users["管理"]["id"], role="member")).status_code == 400
    await admin.rpc("users.update", id=users["一般"]["id"], disabled=True)
    assert (await member.raw("bootstrap")).status_code == 401
    assert (await member.login("login", name="一般", password=PASSWORD)).status_code == 401
    assert (await admin.raw("account.password", current="x", password=PASSWORD * 2)).status_code == 400
    await admin.rpc("account.password", current=PASSWORD, password=PASSWORD * 2)
    assert (await admin.login("login", name="管理", password=PASSWORD * 2)).status_code == 200


async def test_turning_it_off_hides_but_keeps_data(two: tuple[Client, Client, str, Path], tmp_path_factory: pytest.TempPathFactory) -> None:
    admin, _, old, root = two
    async with running(root) as (base, orch):
        c = Client(base)
        await c.login()
        assert await c.rpc("conversations.list") == [] and (await c.raw("conversations.get", id=old)).status_code == 404
        assert orch.db.one("SELECT COUNT(*) AS n FROM conversations")["n"] == 1  # type: ignore[index]
        await c.close()


def place_for(tmp_path: Path, name: str, orch: RoutingOrchestrator) -> UserPlace:
    return UserPlace(name, orch.settings.state_path / "users" / name, orch.settings, orch.panes)


async def run_in(command: list[str], **kw: object) -> str:
    done = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, check=False, timeout=30, **kw)
    return done.stdout + done.stderr


def places(tmp_path: Path) -> tuple[RouterSettings, UserPlace, UserPlace]:
    orch = RoutingOrchestrator(router_settings(tmp_path, ROUTER_ACCOUNTS_ENABLED=True), adapters={})
    return orch.settings, place_for(tmp_path, "a", orch), place_for(tmp_path, "b", orch)


async def test_launch_keeps_secrets_out_of_arguments(tmp_path: Path) -> None:
    settings, a, b = places(tmp_path)
    command, env = a.wrap(["sh", "-c", "x"], {"K": "himitsu"}, str(a.workspace))
    spec = Path(command[4])
    assert "himitsu" not in " ".join(command) and not env and spec.stat().st_mode & 0o777 == 0o600
    opened = json.loads(spec.read_text())
    assert opened["env"]["K"] == "himitsu" and opened["confine"]
    seen = [Path(x) for x in opened["read"] + opened["write"]]
    assert a.root in seen and not any(settings.state_path.is_relative_to(x) or b.root.is_relative_to(x) for x in seen)
    for bad in (str(b.workspace), str(settings.state_path), "/", str(tmp_path)):
        with pytest.raises(ValueError):
            a.wrap(["sh"], {}, bad)


ESCAPES = {
    "他人のファイル": "cat {b}/home/secret",
    "リンク経由": "ln -s {b}/home/secret $HOME/l; cat $HOME/l",
    "利用者の一覧": "ls {state}/users && echo himitsu",
    "会話の DB": "cat {state}/router.db && echo himitsu",
    "ほかの起動の指示": "ls {state}/launch && echo himitsu",
    "共通の /tmp": "ls /tmp && echo himitsu",
    "サーバのホーム": "ls {home} && echo himitsu",
    "サーバの環境変数": "tr '\\0' '\\n' < /proc/{pid}/environ",
    "ほかのプロセスの root": "cat /proc/{pid}/root{b}/home/secret",
    "Unix ソケット": "{py} -c \"import socket; s=socket.socket(socket.AF_UNIX); s.connect('{state}/x.sock'); print('himitsu')\"",
    "抽象 Unix ソケット": "{py} -c \"import socket; s=socket.socket(socket.AF_UNIX); s.connect('\\0lr-test-{pid}'); print('himitsu')\"",
    "ほかの端末": "exec 5<>{pts} && echo himitsu",
    "昇格": "sudo -n true && echo himitsu",
    "パスを指定して空にする": "{py} -c \"import os; os.truncate('{b}/home/other', 0); print('himitsu')\"",
    "削除": "rm -f {b}/home/other && test ! -e {b}/home/other && echo himitsu",
}


@needs_sandbox
@pytest.mark.parametrize("abi", [2, 99], ids=["old-kernel", "this-kernel"])
async def test_sandbox_blocks_every_way_out(tmp_path: Path, abi: int) -> None:
    settings, a, b = places(tmp_path)
    (b.home / "secret").write_text("himitsu")
    (b.home / "other").write_text("keep")
    (settings.state_path / "router.db").touch()
    master, slave = os.openpty()
    server = subprocess.Popen(["sleep", "60"], env={"SERVER_SECRET": "himitsu"})
    with socket.socket(socket.AF_UNIX) as s1, socket.socket(socket.AF_UNIX) as s2:
        s1.bind(str(settings.state_path / "x.sock"))
        s2.bind(f"\0lr-test-{server.pid}")
        s1.listen()
        s2.listen()
        words = {
            "b": b.root, "state": settings.state_path, "home": Path.home(), "pid": server.pid, "pts": os.ttyname(slave),
            "py": os.path.realpath(sys.executable),
        }

        async def attempt(script: str) -> str:
            command, _ = a.wrap(["bash", "-c", script], {}, str(a.workspace))
            spec = Path(command[4])
            spec.write_text(json.dumps({**json.loads(spec.read_text()), "max_abi": abi}))
            return await run_in(command, cwd=a.workspace)

        try:
            for name, script in ESCAPES.items():
                out = await attempt(script.format(**words))
                assert "himitsu" not in out, f"{name}: {out}"
            assert (b.home / "other").read_text() == "keep"
            # 普段の作業はできる
            work = "mkdir -p d/e && echo x > f && mv f d/e/f && : > d/e/f && echo $TMPDIR && mktemp >/dev/null && {py} -c \"import socket,subprocess; socket.socketpair(); subprocess.run(['echo','OK'])\""
            out = await attempt(work.format(**words))
            assert out.splitlines() == [str(a.tmp), "OK"] and (a.workspace / "d/e/f").exists()
            out = await attempt("grep -E 'NoNewPrivs|Seccomp:' /proc/self/status")
            assert out.split() == ["NoNewPrivs:", "1", "Seccomp:", "2"]
        finally:
            server.kill()
            server.wait()
            os.close(master)
            os.close(slave)


@needs_sandbox
@pytest.mark.skipif(landlock_abi() < 6, reason="信号の制限は Linux 6.12 以降")
async def test_sandbox_blocks_signals(tmp_path: Path) -> None:
    _, a, _ = places(tmp_path)
    command, _ = a.wrap(["sh", "-c", f"kill -0 {os.getpid()} && echo reached"], {}, str(a.workspace))
    assert "reached" not in await run_in(command)


async def test_without_isolation_the_server_environment_is_still_hidden(tmp_path: Path) -> None:
    orch = RoutingOrchestrator(router_settings(tmp_path, ROUTER_ACCOUNTS_ENABLED=True, ROUTER_ACCOUNTS_ISOLATION="none"), adapters={})
    a = place_for(tmp_path, "a", orch)
    command, _ = a.wrap(["sh", "-c", "echo $HOME $K; env"], {"K": "v"}, str(a.workspace))
    out = await run_in(command, cwd=a.workspace, env={**os.environ, "SERVER_SECRET": "himitsu"})
    assert out.startswith(f"{a.home} v\n") and "himitsu" not in out


@needs_sandbox
async def test_linked_cli_runs_by_its_name(tmp_path: Path) -> None:
    _, a, _ = places(tmp_path)
    bin_dir, real = tmp_path / "bin", tmp_path / "real-tool"
    real.write_text("#!/bin/sh\necho tool ran\n")
    real.chmod(0o755)
    bin_dir.mkdir()
    (bin_dir / "tool").symlink_to(real)
    command, _ = a.wrap(["sh", "-c", f"{bin_dir}/tool"], {}, str(a.workspace))
    assert "tool ran" not in await run_in(command)
    a.commands = lambda: [str(bin_dir / "tool")]
    command, _ = a.wrap(["sh", "-c", f"{bin_dir}/tool"], {}, str(a.workspace))
    assert await run_in(command) == "tool ran\n"


@pytest.mark.parametrize("backend", ["pty", "tmux"])
async def test_hooks_and_approval_work_inside_the_sandbox(tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if backend == "tmux" and shutil.which("tmux") is None:
        pytest.skip("tmux がない")
    with tempfile.TemporaryDirectory(prefix="lr-tmux-") as private:
        monkeypatch.setenv("TMUX_TMPDIR", private)
        monkeypatch.delenv("TMUX", raising=False)
        async with running(tmp_path, **ON, SESSION_BACKEND=backend, TMUX_SESSION_NAME="lr-acc") as (base, orch):
            c = Client(base)
            await c.login("setup", token=TOKEN, name="a", password=PASSWORD)
            await c.listen()
            cid = (await c.rpc("conversations.create", provider="claude"))["id"]
            await c.rpc("chat.send", conversation_id=cid, text="投稿 [approve]")
            ask = (await c.until(lambda e: e["type"] == "approval"))["approval"]
            pane = next(r for r in orch.panes.residents.values() if r.conversation == cid)
            assert pane.hooks_seen
            await c.rpc("chat.approve", conversation_id=cid, approval_id=ask["id"], key="1")
            assert (await c.finish(cid))["status"] == "done"
            assert not list((orch.settings.state_path / "launch").iterdir())
            await c.close()
