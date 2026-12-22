"""アカウント機能(オプション)。`ROUTER_ACCOUNTS_ENABLED=true` のときだけ読み込む。

利用者ごとに会話・設定・連携と、CLI を動かす場所(ホームと作業フォルダ)を分ける。
CLI は Landlock と seccomp で隔離し(`confine.py`)、LLM が実行するコマンドからほかの利用者の資格情報を見えなくする。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from llm_router.chat.hub import Hub
from llm_router.chat.engine import Engine
from llm_router.chat.store import Database, Store, new_id, now_ms
from llm_router.config import RouterSettings
from llm_router.providers.hooks import HOOK_SCRIPT
from llm_router.router.panes import PaneManager

ROLES = ("admin", "member")
CONFINE_SCRIPT = Path(__file__).resolve().parent / "confine.py"
_ETC = (
    "ssl", "pki", "ca-certificates", "crypto-policies", "hosts", "host.conf", "gai.conf", "resolv.conf", "nsswitch.conf", "services", "protocols",
    "passwd", "group", "localtime", "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives", "terminfo", "os-release", "gitconfig",
    "bashrc", "bash.bashrc", "profile", "profile.d", "inputrc",
)
# どの利用者の CLI にも見せる場所
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys/devices/system/cpu", "/sys/fs/cgroup", *(f"/etc/{x}" for x in _ETC))
SYSTEM_WRITE = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty")


class Forbidden(ValueError):
    pass


class UserPlace:
    """1 人の利用者の CLI を動かす場所。ほかの利用者のファイルは見えない。"""

    def __init__(self, uid: str, root: Path, settings: RouterSettings, panes: PaneManager) -> None:
        self.owner = uid
        self.root = root
        self.home = root / "home"
        self.workspace = root / "workspace"
        # /tmp は全員に共通なので見せない
        self.tmp = root / "tmp"
        self._settings = settings
        self._panes = panes
        # 端末からも使う CLI のコマンド
        self.commands: Callable[[], list[str]] = list
        for d in (self.root, self.home, self.workspace, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)

    def base_env(self) -> dict[str, str]:
        return {}

    def _env(self) -> dict[str, str]:
        # サーバの環境変数(API キーなど)は渡さない
        keep = {k: v for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS") if (v := os.environ.get(k))}
        tmp = {"TMPDIR": str(self.tmp), "CLAUDE_CODE_TMPDIR": str(self.tmp)}
        return {"LANG": "C.UTF-8", **keep, **tmp, "HOME": str(self.home), "TERM": "xterm-256color", "COLORTERM": "truecolor", "SHELL": "/bin/sh"}

    def wrap(self, command: list[str], env: dict[str, str], cwd: str) -> tuple[list[str], dict[str, str]]:
        """起動役 `confine.py` 越しのコマンド。返したコマンドは 1 回だけ実行できる。"""
        found = shutil.which(command[0])
        program = os.path.realpath(found) if found else command[0]
        read, write = self._visible(program, cwd)
        return launcher(self._settings, {**self._env(), **env}, read, write, [program, *command[1:]]), {}

    def _visible(self, program: str, cwd: str) -> tuple[list[str], list[str]]:
        state = self._settings.state_path
        folder = Path(cwd).resolve()
        if not folder.is_relative_to(self.root) and (folder.is_relative_to(state) or state.is_relative_to(folder)):
            raise ValueError("この作業フォルダは使えません")
        # リンクで入れた CLI も、許可が要るのは実体だけ
        clis = [os.path.realpath(found) for c in self.commands() if (found := shutil.which(c))]
        extra = [p for p in self._settings.router_accounts_sandbox_ro.split(":") if p]
        read = [*SYSTEM_READ, program, *clis, str(HOOK_SCRIPT), str(self._panes.hook_file), sys.base_prefix, *extra]
        return list(dict.fromkeys(read)), [*SYSTEM_WRITE, str(self.root), str(folder)]


def launcher(settings: RouterSettings, env: dict[str, str], read: list[str], write: list[str], command: list[str]) -> list[str]:
    spec = {"env": env, "read": read, "write": write, "confine": settings.router_accounts_isolation == "landlock"}
    folder = settings.state_path / "launch"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 環境変数には合い言葉が入るので、引数には載せない。mkstemp は本人だけが読める形で作る
    fd, path = tempfile.mkstemp(dir=folder, suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(spec, f)
    return [sys.executable, "-I", "-S", str(CONFINE_SCRIPT), path, *command]


def check_isolation(settings: RouterSettings) -> None:
    """隔離が本当に効くかを、許可していないファイルを読ませて確かめる。"""
    shutil.rmtree(settings.state_path / "launch", ignore_errors=True)
    if settings.router_accounts_isolation == "none":
        return
    settings.state_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=settings.state_path) as secret:
        script = 'cat "$1" >/dev/null 2>&1 && exit 3; exit 0'
        command = launcher(settings, {"PATH": "/usr/bin:/bin"}, list(SYSTEM_READ), list(SYSTEM_WRITE), ["/bin/sh", "-c", script, "sh", secret.name])
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, check=False)
    if done.returncode == 0:
        return
    error = "it does not block access" if done.returncode == 3 else done.stderr.strip() or f"exit={done.returncode}"
    raise RuntimeError(
        f"ROUTER_ACCOUNTS_ENABLED=true needs a working sandbox so that users cannot read each other's credentials: {error}. "
        "Set ROUTER_ACCOUNTS_ISOLATION=none only when every user trusts every other user."
    )


class Accounts:
    def __init__(self, db: Database, settings: RouterSettings, hub: Hub) -> None:
        try:
            from argon2 import PasswordHasher
        except ImportError as exc:
            raise RuntimeError("ROUTER_ACCOUNTS_ENABLED=true needs argon2-cffi: pip install 'llm-router[accounts]'") from exc
        check_isolation(settings)
        self.db = db
        self.settings = settings
        self.hub = hub
        self._hasher = PasswordHasher()
        self._dummy = self._hasher.hash(new_id())
        self._lock = asyncio.Lock()

    # ---- 利用者 ----

    def needs_setup(self) -> bool:
        return self.db.one("SELECT id FROM users LIMIT 1") is None

    def user(self, uid: str) -> dict[str, Any] | None:
        u = self.db.one("SELECT id,name,role,disabled FROM users WHERE id=?", (uid,))
        return u if u and not u["disabled"] else None

    async def verify(self, name: str, password: str) -> dict[str, Any] | None:
        u = self.db.one("SELECT id,name,role,disabled,password FROM users WHERE name=?", (name.strip(),))
        # 利用者がいないときも同じだけ時間をかけ、名前の有無を悟らせない
        ok = await asyncio.to_thread(self._matches, u["password"] if u else self._dummy, password)
        return self.user(u["id"]) if u and ok else None

    def _matches(self, hashed: str, password: str) -> bool:
        from argon2.exceptions import Argon2Error, InvalidHashError

        try:
            return self._hasher.verify(hashed, password)
        except (Argon2Error, InvalidHashError):
            return False

    async def _hash(self, password: str) -> str:
        if not 12 <= len(password) <= 1024:
            raise ValueError("パスワードは 12 文字以上にしてください")
        return await asyncio.to_thread(self._hasher.hash, password)

    async def create(self, name: str, password: str, role: str) -> dict[str, Any]:
        name = name.strip()
        if not 1 <= len(name) <= 64 or not name.isprintable():
            raise ValueError("利用者名は 1〜64 文字にしてください")
        if role not in ROLES:
            raise ValueError("役割が正しくありません")
        hashed = await self._hash(password)
        if self.db.one("SELECT id FROM users WHERE name=?", (name,)):
            raise ValueError("その利用者名は使われています")
        uid = new_id()
        self.db.run("INSERT INTO users(id,name,password,role,created_at) VALUES(?,?,?,?,?)", (uid, name, hashed, role, now_ms()))
        return {"id": uid, "name": name, "role": role, "disabled": 0}

    async def setup(self, name: str, password: str) -> dict[str, Any]:
        """最初の管理者を作り、これまでの会話を引き継ぐ。"""
        async with self._lock:
            if not self.needs_setup():
                raise ValueError("管理者はすでに作られています")
            u = await self.create(name, password, "admin")
            self._adopt(u["id"])
            return u

    def _adopt(self, uid: str) -> None:
        old, new = self.settings.state_path / "attachments", self._root(uid) / "attachments"
        rows = self.db.all("SELECT id FROM conversations WHERE owner=''")
        for r in rows:
            for a in self.db.all("SELECT id,path FROM attachments WHERE conversation_id=?", (r["id"],)):
                if Path(a["path"]).is_relative_to(old):
                    self.db.run("UPDATE attachments SET path=? WHERE id=?", (str(new / Path(a["path"]).relative_to(old)), a["id"]))
            if (old / r["id"]).is_dir():
                new.mkdir(parents=True, exist_ok=True)
                shutil.move(old / r["id"], new / r["id"])
        self.db.run("UPDATE conversations SET owner=? WHERE owner=''", (uid,))
        self.db.run("UPDATE audit_log SET owner=? WHERE owner=''", (uid,))
        # CLI のセッションは元のホームにあり再開できないので、次の依頼で履歴として伝える
        self.db.run("DELETE FROM cli_sessions WHERE owner='' AND conversation_id NOT LIKE 'task:%'")

    # ---- 利用者ごとのチャット ----

    def _root(self, uid: str) -> Path:
        return self.settings.state_path / "users" / uid

    async def engine(self, user: dict[str, Any]) -> Engine:
        uid, admin = user["id"], user["role"] == "admin"
        async with self._lock:
            e = self.hub.engines.get(uid)
            if e is None:
                place = UserPlace(uid, self._root(uid), self.settings, self.hub.orch.panes)
                self._install_hooks(place)
                e = Engine(self.hub.orch, Store(self.db, uid), place, place.root / "attachments", trusted=admin)
                e.attachments_dir.mkdir(exist_ok=True)
                place.commands = lambda: [e.command_of(p.id) for p in e.settings.providers]
                await e.start()
                self.hub.engines[uid] = e
            e.trusted = admin
            return e

    def _install_hooks(self, place: UserPlace) -> None:
        """Grok は起動引数でフックを渡せないので、利用者専用の作業フォルダに置く。"""
        folder = place.workspace / ".grok" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.hub.orch.panes.hook_file, folder / "llm-router.json")

    async def _end(self, uid: str) -> None:
        async with self._lock:
            if e := self.hub.engines.pop(uid, None):
                await e.stop()

    # ---- 画面からの操作 ----

    async def call(self, me: dict[str, Any], name: str, a: dict[str, Any], sessions: Any) -> Any:
        if name == "account.password":
            if await self.verify(me["name"], str(a.get("current") or "")) is None:
                raise ValueError("今のパスワードが違います")
            self.db.run("UPDATE users SET password=? WHERE id=?", (await self._hash(str(a.get("password") or "")), me["id"]))
            return None
        if me["role"] != "admin":
            raise Forbidden("管理者だけが使える操作です")
        if name == "users.list":
            return [{**u, "disabled": bool(u["disabled"])} for u in self.db.all("SELECT id,name,role,disabled,created_at FROM users ORDER BY created_at")]
        if name == "users.create":
            return await self.create(str(a.get("name") or ""), str(a.get("password") or ""), str(a.get("role") or "member"))
        if name == "users.update":
            uid = str(a.get("id") or "")
            u = self.db.one("SELECT id,role,disabled FROM users WHERE id=?", (uid,))
            if u is None:
                raise ValueError("利用者が見つかりません")
            role, disabled = a.get("role", u["role"]), int(bool(a.get("disabled", u["disabled"])))
            if role not in ROLES:
                raise ValueError("役割が正しくありません")
            if uid == me["id"] and (role != "admin" or disabled):
                raise ValueError("自分自身の権限は外せません")
            if password := a.get("password"):
                self.db.run("UPDATE users SET password=? WHERE id=?", (await self._hash(str(password)), uid))
            self.db.run("UPDATE users SET role=?,disabled=? WHERE id=?", (role, disabled, uid))
            if disabled or password or role != u["role"]:
                sessions.drop_user(uid)
                await self._end(uid)
            return None
        raise ValueError(f"知らない操作です: {name}")
