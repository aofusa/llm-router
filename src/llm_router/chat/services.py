"""外部サービスを利用者本人のアカウントで操作する(FEAT-041、FEAT-042)。app-connector の services.rs と同じ動き。

依頼は `.handoff` の `kind: service` で受け取り、同梱の PowerShell(worker.ps1)に 1 件ずつ渡す。
トークンは本人だけが読めるファイルに置き、worker の標準入力でだけ渡す。書く操作は、宛先と全文を利用者が承認してから送る。
"""

from __future__ import annotations

import asyncio
import ctypes.util
import hashlib
import json
import os
import platform
import re
import shutil
import tarfile
import time
import zipfile
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import quoteattr

import httpx

from llm_router.chat import aws
from llm_router.chat.tool_process import Refused, Unknown, run, write_private
from llm_router.sessions.pty_backend import PRIVATE_ENV

if TYPE_CHECKING:
    from llm_router.chat.engine import Engine
    from llm_router.chat.settings import ServiceSettings

SCRIPTS = Path(__file__).resolve().parent.parent / "services"
UI = Path(__file__).resolve().parent.parent / "web" / "static" / "ui"
GUIDE = UI / "service-guide.md"
PWSH_GUIDE = UI / "service-guide-pwsh.md"
RELAY = SCRIPTS / "relay.ps1"
TOOLS: dict[str, Any] = json.loads((SCRIPTS / "tools.json").read_text(encoding="utf-8"))
PWSH_MIN = (7, 6)
TITLES = {"slack": "Slack", "notion": "Notion", "aws": "AWS"}
_PREFIXES = {"slack": ("xoxp-", "xoxe.xoxp-"), "notion": ("ntn_", "secret_")}
RID = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}.get(platform.machine(), "")

# 使える操作 → (サービス, 書く操作か)
COMMANDS: dict[str, tuple[str, bool]] = {
    "Search-Slack": ("slack", False), "Get-SlackChannel": ("slack", False), "Get-SlackMessage": ("slack", False), "Get-SlackUser": ("slack", False),
    "Send-SlackMessage": ("slack", True), "Update-SlackMessage": ("slack", True), "Add-SlackReaction": ("slack", True),
    "Search-Notion": ("notion", False), "Get-NotionPage": ("notion", False), "Get-NotionData": ("notion", False),
    "New-NotionPage": ("notion", True), "Add-NotionText": ("notion", True), "Edit-NotionPage": ("notion", True), "Add-NotionComment": ("notion", True),
    # AWS は、操作ごとに aws.writes で決める
    "Invoke-Aws": ("aws", True), "Copy-AwsS3": ("aws", True),
}  # fmt: skip


def writes(name: str, args: Any) -> bool:
    """利用者の承認が要る操作か。"""
    service, change = COMMANDS[name]
    return aws.writes(name, args) if service == "aws" else change


def describe(name: str, args: Any) -> str:
    """記録に残す短い説明。"""
    if COMMANDS[name][0] == "aws":
        args = aws.masked(args)
    return f"{name} {json.dumps(args, ensure_ascii=False)}"[:1000]


def version_ok(text: str) -> bool:
    m = re.match(r"(?:PowerShell )?(\d+)\.(\d+)", text.strip())
    return bool(m) and (int(m[1]), int(m[2])) >= PWSH_MIN


def version_beside(pwsh: Path) -> str:
    """配布物に同梱の一覧から版を読む。読めなければ空。"""
    try:
        libs = json.loads((pwsh.resolve().parent / "pwsh.deps.json").read_text(encoding="utf-8"))["libraries"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return next((f"PowerShell {k.split('/')[1]}" for k in libs if k.startswith("Microsoft.PowerShell.SDK/")), "")


def _unpack(file: Path, to: Path) -> None:
    if file.suffix == ".zip":
        with zipfile.ZipFile(file) as z:
            for i in z.infolist():
                # zipfile は実行の許可を戻さない
                if (mode := i.external_attr >> 16 & 0o777) and not i.is_dir():
                    Path(z.extract(i, to)).chmod(mode | 0o600)
                else:
                    z.extract(i, to)
        return
    with tarfile.open(file) as t:
        t.extractall(to, filter="data")


def _known(service: str) -> str:
    if service not in TITLES:
        raise ValueError("知らないサービスです")
    return service


def _check_token(service: str, token: str) -> str:
    token = token.strip()
    if service not in _PREFIXES:
        raise ValueError("知らないサービスです")
    kinds = _PREFIXES[service]
    if not token.startswith(kinds) or not re.fullmatch(r"[!-~]+", token):
        raise ValueError(f"{TITLES[service]} のトークンは {kinds[0]} で始まります。ボット用(xoxb-)などは使えません")
    return token


class Services:
    def __init__(self, engine: Engine) -> None:
        self.e = engine
        base = engine.orch.settings.state_path
        self.dir, self.tools = base / "services", base / "tools"
        # 起動して確かめた pwsh の場所 → 版
        self._versions: dict[str, str] = {}
        self.view: dict[str, Any] | None = None
        self._setup: asyncio.Task[None] | None = None
        self.aws = aws.Aws(self)

    @property
    def settings(self) -> ServiceSettings:
        return self.e.settings.services

    @property
    def available(self) -> bool:
        """利用者ごとに隔離する構成では使えない(道具の実行が隔離の外になるため)。"""
        return not self.e.place.owner

    def _check(self) -> None:
        if not self.available:
            raise ValueError("アカウント機能を使うサーバでは、外部サービスを使えません")

    # ---- トークン ----

    def _file(self, service: str, kind: str) -> Path:
        return self.dir / f"{_known(service)}.{kind}"

    def _read(self, service: str, kind: str) -> str:
        try:
            return self._file(service, kind).read_text(encoding="utf-8")
        except OSError:
            return ""

    def set_token(self, service: str, token: str) -> None:
        """空なら消す。"""
        self._check()
        token = _check_token(service, token) if token.strip() else ""
        if service == "aws":
            self.aws.forget()
        # アカウント名は、接続を確かめたときに書き直す
        for kind in ("token", "account"):
            self._file(service, kind).unlink(missing_ok=True)
        if token:
            write_private(self._file(service, "token"), token)
        self.e.store.audit("", "", "service_token", f"{TITLES[service]}: {'保存' if token else '削除'}")

    async def _account(self, service: str, token: str) -> str:
        data = await self._call(f"Test-{TITLES[service]}", service, token, {}, preview=False, writes=False)
        return data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)

    async def test(self, service: str) -> dict[str, str]:
        self._check()
        if service == "aws":
            who = await self.aws.identity()
            account = f"{who['account']} {who['arn'].split(':', 5)[5]}"
            write_private(self._file(service, "account"), account)
            return {"account": account}
        token = self._read(service, "token")
        if not token:
            raise ValueError(f"{TITLES[service]} のトークンが設定されていません")
        return {"account": await self._account(service, token)}

    async def connect(self, service: str, token: str) -> dict[str, str]:
        """接続できたトークンだけを保管する。失敗しても、前のトークンはそのまま残る。"""
        self._check()
        token = _check_token(service, token)
        account = await self._account(service, token)
        self.set_token(service, token)
        write_private(self._file(service, "account"), account)
        return {"account": account}

    async def save_aws(self, a: dict[str, Any]) -> None:
        self._check()
        self.aws.save(a)
        self._file("aws", "account").unlink(missing_ok=True)
        self.e.store.audit("", "", "service_token", f"AWS: 登録({a.get('method')} {a.get('role_arn') or ''})")

    async def login_aws(self) -> str:
        """公式の CLI のログインを端末で行う。"""
        self._check()
        return await self.e.open_tool("AWS のログイン", self.aws.login_command(), self.aws.env())

    # ---- 道具を探す ----

    def _dir(self, name: str) -> Path:
        return self.tools / f"{name}-{TOOLS['tools'][name]['version']}"

    def _look_for_pwsh(self) -> tuple[list[str], str]:
        """見つけた PowerShell 7 の起動のしかたと版。起動はしない(起動すると、それだけでホームに書く)。版が読めなければ空。"""
        if self.settings.pwsh:
            found = [self.settings.pwsh]
        else:
            # dotnet tool で入れたもの。付属の起動役は PATH の dotnet を使ってしまうので、直接動かす
            v = TOOLS["tools"]["pwsh"]["version"]
            dotnet = self._dir("dotnet") / "dotnet"
            dll = self._dir("pwsh") / f".store/powershell/{v}/powershell/{v}/tools/net10.0/any/unix/pwsh.dll"
            if dotnet.is_file() and dll.is_file():
                return [str(dotnet), str(dll)], f"PowerShell {v}"
            found = [p for p in [shutil.which("pwsh")] if p]
        old = ""
        for p in found:
            if not Path(p).is_file():
                continue
            v = self._versions.get(p) or version_beside(Path(p))
            if not v or version_ok(v):
                return [p], v
            old = v
        need = f"PowerShell {PWSH_MIN[0]}.{PWSH_MIN[1]} 以上"
        raise ValueError(f"{need}が要ります(見つかったもの: {old})" if old else f"{need}が見つかりません。設定の「外部サービス」で準備してください")

    async def find_pwsh(self) -> list[str]:
        """使う直前に呼ぶ。版が読めなかったものは、ここで初めて起動して確かめる。"""
        while True:
            command, v = self._look_for_pwsh()
            if v:
                return command
            _, out, _ = await run([*command, "--version"], self.env(), self.dir, limit=30)
            self._versions[command[0]] = out.strip() or "不明"

    def _find_ntn(self) -> str:
        own = self._dir("ntn") / "ntn"
        if found := str(own) if own.is_file() else shutil.which("ntn"):
            return found
        raise ValueError("Notion の CLI(ntn)が見つかりません。設定の「外部サービス」で準備してください")

    def find_aws(self) -> str:
        own = self._dir("aws") / "aws"
        if found := str(own) if own.is_file() else shutil.which("aws"):
            return found
        raise ValueError("AWS CLI が見つかりません。設定の「外部サービス」で準備してください")

    def missing(self, service: str) -> list[str]:
        """このサービスを使うのに足りない道具。"""

        def lacks(name: str) -> bool:
            try:
                {"ntn": self._find_ntn, "aws": self.find_aws}.get(name, self._look_for_pwsh)()
            except ValueError:
                return not (name == "dotnet" and (self._dir("dotnet") / "dotnet").is_file())
            return False

        return [n for n in TOOLS["services"][_known(service)] if lacks(n)]

    @staticmethod
    def _describe(name: str) -> dict[str, Any]:
        t = TOOLS["tools"][name]
        f = t["files"].get(RID) or {"bytes": 0}
        return {"name": name, "title": t["title"], "version": t["version"], "from": t["from"], "total": f["bytes"], "state": "", "done": 0}

    def status(self) -> dict[str, Any] | None:
        if not self.available:
            return None
        # オフの間は探さない
        on = self.settings.enabled
        pwsh = error = ""
        if on:
            try:
                command, v = self._look_for_pwsh()
                pwsh = f"{v or '版は使うときに確かめます'}({command[-1]})"
            except ValueError as exc:
                error = str(exc)
        return {
            "pwsh": pwsh, "error": error, "folder": str(self.tools), "can_setup": bool(RID), "setup": self.view,
            "tokens": {s: bool(self.aws.saved()) if s == "aws" else self._file(s, "token").exists() for s in TITLES}, "aws": self.aws.saved(), "accounts": {s: self._read(s, "account") for s in TITLES},
            "missing": {s: [self._describe(n) for n in self.missing(s)] if on else [] for s in TITLES},
        }  # fmt: skip

    # ---- 操作 ----

    def runtime_env(self) -> dict[str, str]:
        """.NET を動かすのに要るもの。"""
        env = {"POWERSHELL_TELEMETRY_OPTOUT": "1", "POWERSHELL_UPDATECHECK": "Off", "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"}
        # libicu がない環境(AL2023 の最小構成)では、これがないと起動しない
        return env if ctypes.util.find_library("icuuc") else {**env, "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"}

    def env(self) -> dict[str, str]:
        """道具が設定やキャッシュをホームに作らないよう、置き場所をデータフォルダの中に向ける。"""
        home = self.dir / "home"
        env = {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV} | self.e.relay.env(self.e.settings.proxy) | self.runtime_env()
        places = {
            "HOME": home, "NOTION_HOME": home / "notion", "XDG_CONFIG_HOME": home / "config", "XDG_CACHE_HOME": home / "cache", "XDG_DATA_HOME": home / "data",
            "TMPDIR": home / "tmp", "DOTNET_CLI_HOME": home, "NUGET_PACKAGES": home / "nuget",
        }  # fmt: skip
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for p in places.values():
            p.mkdir(parents=True, exist_ok=True, mode=0o700)
        env |= {k: str(v) for k, v in places.items()}
        return {**env, "LANG": "C.UTF-8", "NO_COLOR": "1", "PSModuleAnalysisCachePath": str(home / "ModuleAnalysisCache")}

    def problem(self, name: str, args: Any) -> str:
        """依頼の不備。なければ空。"""
        s = self.settings
        if not s.enabled:
            return "external services are turned off in the app settings"
        if name not in COMMANDS:
            return f"unknown command: {name}; see .handoff/GUIDE.md"
        service = COMMANDS[name][0]
        if not getattr(s, service):
            return f"{TITLES[service]} is turned off in the app settings"
        if not isinstance(args, dict):
            return "args must be a JSON object"
        return aws.problem(name, args) if service == "aws" else ""

    def read_outside(self, conversation: str) -> bool:
        """外部の内容を読んだ会話か。読んだ後のコマンドは、設定に関係なく確認する。"""
        return self.e.store.has_audit(conversation, "service_read")

    async def call(self, name: str, args: Any, folder: Path, *, preview: bool, expect: str = "") -> Any:
        service, change = COMMANDS[name]
        if service == "aws":
            return await self.aws.call(name, args, folder, preview=preview, expect=expect)
        token = self._read(service, "token")
        if not token:
            raise Refused(f"{TITLES[service]} のトークンが設定されていません")
        return await self._call(name, service, token, args, preview=preview, writes=change and not preview)

    async def _call(self, name: str, service: str, token: str, args: Any, *, preview: bool, writes: bool) -> Any:
        pwsh = await self.find_pwsh()
        ntn = self._find_ntn() if service == "notion" else ""
        body = json.dumps({"command": name, "args": args, "token": token, "ntn": ntn, "preview": preview}, ensure_ascii=False)
        code, out, err = await run([*pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(SCRIPTS / "worker.ps1")], self.env(), self.dir, body)

        def hide(text: str) -> str:
            return text.replace(token, "***")

        for line in reversed(out.splitlines()):
            try:
                v = json.loads(line)
            except ValueError:
                continue
            if isinstance(v, dict) and isinstance(v.get("ok"), bool):
                if v["ok"]:
                    return v.get("data")
                raise (Unknown if v.get("unknown") is True else Refused)(hide(str(v.get("error") or "失敗しました")))
        why = "時間内に終わりませんでした" if code is None else f"PowerShell が結果を返しませんでした: {hide(err.strip())[:500]}"
        raise (Unknown if writes else Refused)(why)

    # ---- 道具の導入 ----

    def _busy(self) -> bool:
        return bool(self.view and self.view["running"])

    def _tell(self) -> None:
        self.e.emit("service_setup", status=self.status())

    async def setup(self, service: str) -> None:
        """足りない道具を入れる。進み具合は知らせで送る。"""
        self._check()
        if not self.settings.enabled:
            raise ValueError("外部サービスがオフになっています")
        if not RID:
            raise ValueError("この端末では自動で準備できません。PowerShell 7.6 と ntn を入れてください")
        if self._busy():
            raise ValueError("ほかの準備が動いています。終わってから始めてください")
        names = self.missing(service)
        if self.settings.pwsh and "pwsh" in names:
            raise ValueError("設定の「PowerShell 7 の場所」にあるものは使えません。空にしてから、もう一度お試しください")
        if not names:
            return
        self.e.store.audit("", "", "service_setup", ", ".join(f"{n} {TOOLS['tools'][n]['version']}" for n in names))
        self.view = {"service": service, "running": True, "error": "", "tools": [self._describe(n) for n in names]}
        self._tell()
        self._setup = asyncio.create_task(self._install(names), name="service-setup")

    async def _install(self, names: list[str]) -> None:
        assert self.view
        view = self.view
        try:
            for row in view["tools"]:
                await self._install_one(row["name"], row)
        except asyncio.CancelledError:
            view["error"] = "止めました"
        except (OSError, ValueError, httpx.HTTPError, tarfile.TarError) as exc:
            view["error"] = str(exc) or type(exc).__name__
        finally:
            view["running"] = False
            self._tell()

    async def _install_one(self, name: str, row: dict[str, Any]) -> None:
        def tell(state: str, done: int = 0) -> None:
            row.update(state=state, done=done)
            self._tell()

        t = TOOLS["tools"][name]
        f, to = t["files"][RID], self._dir(name)
        part, got, inner = (to.with_name(to.name + x) for x in (".part", ".download", ".inner"))
        if to.exists():
            return tell("done")
        try:
            for d in (part, got, inner):
                await asyncio.to_thread(shutil.rmtree, d, True)
            part.mkdir(parents=True)
            got.mkdir()
            file = got / f["url"].rsplit("/", 1)[1]
            tell("download")
            await self._download(name, f, file, tell)
            tell("install")
            env = self.env()
            if t.get("package"):
                # 照合したファイルのあるフォルダだけを配布元にする
                config = got / "nuget.config"
                config.write_text(f"<configuration><packageSources><clear/><add key=\"checked\" value={quoteattr(str(got))}/></packageSources></configuration>", encoding="utf-8")
                dotnet, pid = str(self._dir("dotnet") / "dotnet"), t["package"].lower()
                await self._must([dotnet, "tool", "install", t["package"], "--version", t["version"], "--tool-path", str(part), "--configfile", str(config)], env)
                await self._must([dotnet, str(part / f".store/{pid}/{t['version']}/{pid}/{t['version']}/tools/net10.0/any/unix/{name}.dll"), "--version"], env)
            else:
                await asyncio.to_thread(_unpack, file, part)
                if f.get("inner"):
                    (part / f["inner"]).replace(inner)
                    await asyncio.to_thread(shutil.rmtree, part)
                    inner.replace(part)
                await self._must([str(part / name), "--version"], env)
            part.replace(to)
        finally:
            for d in (part, got, inner):
                await asyncio.shield(asyncio.to_thread(shutil.rmtree, d, True))
        tell("done")

    async def _must(self, command: list[str], env: dict[str, str]) -> None:
        code, out, err = await run(command, env, self.dir, limit=600)
        if code != 0:
            raise ValueError(f"{Path(command[0]).name} {command[1]} が失敗しました({code}): {(err + out).strip()[-800:]}")

    async def _download(self, name: str, f: dict[str, Any], to: Path, tell: Any) -> None:
        proxy = self.e.relay.env(self.e.settings.proxy).get("HTTPS_PROXY")
        kind = hashlib.sha512() if len(f["hash"]) == 128 else hashlib.sha256()
        done, told = 0, time.monotonic()
        async with httpx.AsyncClient(proxy=proxy, timeout=60, follow_redirects=True) as http, http.stream("GET", f["url"]) as r:
            if not r.is_success:
                raise ValueError(f"{f['url']} を取得できません(HTTP {r.status_code})")
            with to.open("wb") as out:
                async for chunk in r.aiter_bytes(1 << 20):
                    out.write(chunk)
                    kind.update(chunk)
                    done += len(chunk)
                    if time.monotonic() - told > 0.3:
                        tell("download", done)
                        told = time.monotonic()
        tell("check")
        if kind.hexdigest() != f["hash"]:
            raise ValueError(f"{name}: 取得したファイルが公式のハッシュと一致しません")

    async def stop_setup(self) -> None:
        if self._setup and not self._setup.done():
            self._setup.cancel()
            await asyncio.wait({self._setup}, timeout=20)

    async def remove_tools(self) -> None:
        """この画面から入れた道具だけを消す。"""
        self._check()
        if self._busy():
            raise ValueError("準備が終わってから消してください")
        for name in TOOLS["tools"]:
            if (d := self._dir(name)).exists():
                await asyncio.to_thread(shutil.rmtree, d)
        self.view = None
