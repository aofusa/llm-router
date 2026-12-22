"""オプションのアカウント機能(FEAT-017)。"""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from llm_router.accounts import UserPlace, check_isolation
from llm_router.config import RouterSettings
from llm_router.router.orchestrator import RoutingOrchestrator
from tests.support.server import TOKEN, Client, router_settings, running

# bwrap が使える環境では TEST_ACCOUNTS_ISOLATION=bwrap で、CLI を隔離した状態のまま全体を試せる
ON = {
    "ROUTER_ACCOUNTS_ENABLED": True,
    "ROUTER_ACCOUNTS_ISOLATION": os.environ.get("TEST_ACCOUNTS_ISOLATION", "none"),
    "ROUTER_ACCOUNTS_SANDBOX_RO": str(Path(__file__).parents[2]),
}
BEARER = {"Authorization": f"Bearer {TOKEN}"}
PASSWORD = "correct horse battery"


def sandbox_works() -> bool:
    try:
        check_isolation(RouterSettings(_env_file=None))
        return True
    except RuntimeError:
        return False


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


async def test_isolation_is_required_unless_waived(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("llm_router.accounts.shutil.which", lambda _n: None)
    with pytest.raises(RuntimeError, match="sandbox"):
        check_isolation(RouterSettings(_env_file=None))
    check_isolation(RouterSettings(_env_file=None, ROUTER_ACCOUNTS_ISOLATION="none"))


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
    for change in ({"shell": "/bin/sh"}, {"default_cwd": "/"}, {"providers": [{"id": "claude", "command": "/bin/sh"}]}):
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


async def test_sandbox_command_hides_the_state_directory(tmp_path: Path) -> None:
    settings = router_settings(tmp_path, ROUTER_ACCOUNTS_ENABLED=True)
    orch = RoutingOrchestrator(settings, adapters={})
    a, b = place_for(tmp_path, "a", orch), place_for(tmp_path, "b", orch)
    command, _ = a.wrap(["sh", "-c", "x"], {"K": "v"}, str(a.workspace))
    assert command[:2] == ["/usr/bin/env", "-i"] and "K=v" in command
    binds = [command[i + 1] for i, x in enumerate(command) if x in ("--bind", "--ro-bind", "--ro-bind-try", "--bind-try")]
    assert str(a.root) in binds and str(b.root) not in binds
    assert not any(Path(x) == p or settings.state_path.is_relative_to(x) for x in binds for p in (Path("/"), settings.state_path))
    for bad in (str(b.workspace), str(settings.state_path), "/", str(tmp_path)):
        with pytest.raises(ValueError):
            a.wrap(["sh"], {}, bad)
    if not sandbox_works():
        pytest.skip("この環境では bwrap が使えないため、実際の隔離は試せない")
    (b.home / "secret").write_text("himitsu")
    # リンクで入れた CLI を、端末からも名前で使える
    bin_dir, real = tmp_path / "bin", tmp_path / "real-tool"
    real.write_text("#!/bin/sh\necho tool ran\n")
    real.chmod(0o755)
    bin_dir.mkdir()
    (bin_dir / "tool").symlink_to(real)
    a.commands = lambda: [str(bin_dir / "tool")]
    command, _ = a.wrap(["sh", "-c", f"{bin_dir}/tool"], {}, str(a.workspace))
    assert (await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, check=False)).stdout == "tool ran\n"
    code = f"cat {b.home}/secret; ls {settings.state_path}/users; ls {settings.state_path}; cat /proc/1/environ; echo $HOME; echo ok > mine; cat mine"
    command, _ = a.wrap(["sh", "-c", code], {}, str(a.workspace))
    done = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "SERVER_SECRET": "himitsu"}, check=False)
    assert "himitsu" not in done.stdout + done.stderr and done.stdout.endswith("ok\n") and str(a.home) in done.stdout
    assert "router.db" not in done.stdout and (a.workspace / "mine").exists()
