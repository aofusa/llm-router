"""チャットの進行役。サービスの選択、送信、結果の判定、切り替え、履歴への記録を行う(app-connector の Engine と同じ流れ)。"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shlex
import shutil
import time
from collections.abc import AsyncIterator, Coroutine
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from llm_router.chat import connectors, handoff
from llm_router.chat.dispatch import Dispatcher
from llm_router.chat.proxy import Relay, resolve
from llm_router.chat.services import Services
from llm_router.chat.settings import ChatSettings, ProviderChoice
from llm_router.chat.store import NotFound, Store, new_id, now_ms
from llm_router.models import ProviderState, ProviderStatus, RouteAction, utc_now
from llm_router.providers.base import Launch, ProviderAdapter
from llm_router.providers.hooks import HookEvent
from llm_router.providers.screen import FailKind
from llm_router.router.orchestrator import RoutingOrchestrator
from llm_router.router.panes import Approval, Attempt, Place, Resident, Turn, describe

logger = logging.getLogger(__name__)

NEW_TITLE = "新しい会話"
_STATE = {
    ProviderStatus.RATE_LIMITED: "rate_limited",
    ProviderStatus.AUTH_REQUIRED: "auth_required",
    ProviderStatus.ERROR: "error",
}


@dataclass
class SendOptions:
    # 必ず使える必要がある連携
    connectors: list[str] = field(default_factory=list)
    # 会話の指定に関係なく、使えるサービスに切り替える
    any_provider: bool = False


@dataclass
class Shell:
    pane: str
    title: str
    provider: str
    kind: str = "login"


class Engine:
    """1 人の利用者のチャット。アカウント機能が無効なら、全体で 1 つだけ作る。"""

    def __init__(self, orch: RoutingOrchestrator, store: Store, place: Place, attachments_dir: Path, *, trusted: bool = True) -> None:
        self.orch = orch
        self.store = store
        self.place = place
        self.attachments_dir = attachments_dir
        # 自由なシェルや任意のフォルダを使ってよい利用者か
        self.trusted = trusted
        self.panes = orch.panes
        self.backend = orch.backend
        self.turns: dict[str, Turn] = {}
        self.shells: dict[str, Shell] = {}
        # 会話ごとの、いま依頼しているサービス
        self._running: dict[str, str] = {}
        self.relay = Relay()
        self._versions: dict[str, str] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._viewers: dict[str, tuple[asyncio.Task[None], int]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        # アカウントなしなら、REST API と同じ状態を共有する
        self._states: dict[str, ProviderState] = (
            orch.provider_states if not place.owner else {k: v.model_copy(update={"status": ProviderStatus.READY, "last_error": None}) for k, v in orch.provider_states.items()}
        )
        self._settings = self._load_settings()
        self.services = Services(self)
        self.dispatcher = Dispatcher(self)

    # ---- 起動と終了 ----

    async def start(self) -> None:
        await self.relay.start()
        self._reload_proxy()
        await self.prune_history()
        await self.dispatcher.apply()
        self.spawn(self.refresh_providers())

    async def stop(self) -> None:
        await self.services.stop_setup()
        await self.dispatcher.stop()
        for t in self.turns.values():
            t.stop.set()
        for task in [*self._tasks, *(t for t, _ in self._viewers.values())]:
            task.cancel()
        for q in self._subscribers:
            q.put_nowait(None)
        await self.relay.stop()
        for s in list(self.shells):
            await self.backend.stop(s)
        await self.panes.close_where(lambda r: r.owner == self.place.owner and r.gate)

    def spawn(self, work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception():
                logger.error("background work failed", exc_info=t.exception())

        task.add_done_callback(done)

    # ---- 画面への通知 ----

    def emit(self, kind: str, **data: Any) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait({"type": kind, **data})
            except asyncio.QueueFull:
                # 遅すぎる画面は切り離す。つなぎ直したときに全体を読み直す
                self._subscribers.discard(q)
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(None)

    async def events(self) -> AsyncIterator[dict[str, Any] | None]:
        """None は、つながっていることを示すための合図。"""
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=4000)
        self._subscribers.add(q)
        try:
            yield None
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 15)
                except TimeoutError:
                    yield None
                    continue
                if ev is None:
                    return
                yield ev
        finally:
            self._subscribers.discard(q)
            if not self._subscribers:
                for task, _ in self._viewers.values():
                    task.cancel()
                self._viewers.clear()

    # ---- 設定 ----

    def _load_settings(self) -> ChatSettings:
        saved = ChatSettings.model_validate(self.store.value("settings") or {})
        known = self.orch.provider_configs
        # 並び順と有効・無効は、アカウントなしなら REST API の設定(runtime_state.json)と共通
        order = [p.name for p in self.orch.list_providers()] if not self.place.owner else [p.id for p in saved.providers if p.id in known]
        order += [p for p in known if p not in order]
        by_id = {p.id: p for p in saved.providers}
        saved.providers = [by_id.get(p) or ProviderChoice(id=p, enabled=known[p].enabled) for p in order]
        if not self.place.owner:
            for p in saved.providers:
                p.enabled = self._states[p.id].enabled
        return saved

    @property
    def settings(self) -> ChatSettings:
        return self._settings

    async def update_settings(self, raw: Any) -> ChatSettings:
        s = ChatSettings.model_validate(raw).checked()
        for p in s.providers:
            if p.id not in self.orch.provider_configs:
                raise ValueError(f"知らないサービスです: {p.id}")
        if s.commands.enabled and not self.dispatcher.available:
            raise ValueError("アカウント機能を使うサーバでは、ファイル経由のコマンド実行を使えません")
        if s.services.enabled and not self.services.available:
            raise ValueError("アカウント機能を使うサーバでは、外部サービスを使えません")
        if not self.trusted and (s.shell or s.services.pwsh or s.default_cwd or any(p.command for p in s.providers)):
            raise ValueError("CLI の場所・シェル・作業フォルダは管理者だけが変えられます")
        self.store.set_value("settings", s.model_dump(mode="json"))
        if not self.place.owner:
            await self.orch.update_priority([p.id for p in s.providers])
            for p in s.providers:
                if self._states[p.id].enabled != p.enabled:
                    await self.orch.set_provider_enabled(p.id, p.enabled)
        self._settings = self._load_settings()
        self._reload_proxy()
        await self.panes.close_where(lambda r: r.owner == self.place.owner and r.gate and r.conversation is None)
        await self.prune_history()
        await self.dispatcher.apply()
        self.spawn(self.refresh_providers())
        self.emit("settings", settings=self.settings.model_dump(mode="json"))
        return self.settings

    @property
    def _password_file(self) -> Path:
        return self.attachments_dir.parent / ".proxy-password"

    def proxy_password(self) -> str:
        try:
            return self._password_file.read_text(encoding="utf-8")
        except OSError:
            return ""

    def set_proxy_password(self, value: str) -> None:
        self._password_file.unlink(missing_ok=True)
        if value:
            fd = os.open(self._password_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(value)
        self._reload_proxy()

    def _reload_proxy(self) -> None:
        self.relay.upstream = resolve(self.settings.proxy, self.proxy_password())

    async def prune_history(self) -> None:
        if days := self.settings.history_days:
            for cid in self.store.conversations_older_than(now_ms() - days * 86_400_000):
                await self.delete_conversation(cid)

    async def delete_conversation(self, cid: str) -> None:
        self.store.conversation(cid)
        self.stop_turn(cid)
        self.dispatcher.forget(cid)
        await self.panes.close_where(lambda r: r.owner == self.place.owner and r.conversation == cid)
        self.store.delete_conversation(cid)
        await asyncio.to_thread(shutil.rmtree, self.attachments_dir / cid, True)
        for f in (self.orch.settings.state_path / "sessions").glob(f"{cid}__*.jsonl"):
            f.unlink(missing_ok=True)

    # ---- サービスの状態 ----

    def adapter(self, pid: str) -> ProviderAdapter | None:
        """画面で CLI の場所を変えていれば、それを使う。"""
        base = self.orch.adapters.get(pid)
        chosen = next((p.command for p in self.settings.providers if p.id == pid), "")
        return type(base)(shlex.quote(chosen)) if base and chosen else base

    def title_of(self, pid: str) -> str:
        cfg = self.orch.provider_configs.get(pid)
        ad = self.orch.adapters.get(pid)
        if ad and ad.title:
            return ad.title
        return f"{pid}({cfg.model or cfg.model_preset})" if cfg and cfg.type != "cli_pty" else pid

    def command_of(self, pid: str) -> str:
        ad = self.adapter(pid)
        return ad.build_start_command()[0] if ad else ""

    def statuses(self) -> list[dict[str, Any]]:
        now, out = utc_now(), []
        for p in self.settings.providers:
            st = self._states[p.id]
            state, reason, until = _STATE.get(st.status, "ready"), st.last_error or "", 0
            ad = self.adapter(p.id)
            if state in ("rate_limited", "error") and st.cooldown_until:
                if st.cooldown_until <= now:
                    state, reason = "ready", ""
                else:
                    until = int(st.cooldown_until.timestamp() * 1000)
            if ad and not ad.is_binary_available():
                state, reason, until = "missing", "CLI が見つかりません", 0
            elif state == "error" and ad and not until:
                state = "ready"  # 前回の失敗だけなら、次の依頼で試し直す
            if not p.enabled:
                state, reason, until = "disabled", "設定で無効", 0
            out.append({
                "id": p.id, "state": state, "reason": reason if state != "ready" else "", "until": until,
                "command": self.command_of(p.id), "version": self._versions.get(p.id, ""),
            })
        return out

    def _set_status(self, pid: str, status: ProviderStatus, reason: str = "", minutes: float = 0) -> None:
        st = self._states[pid]
        st.status, st.last_error, st.updated_at = status, reason or None, utc_now()
        st.cooldown_until = utc_now() + timedelta(minutes=minutes) if minutes else None
        if status is ProviderStatus.READY:
            st.auth_url = st.device_code = None
        self.emit("providers", providers=self.statuses())

    def reset_status(self, pid: str) -> None:
        if pid not in self._states:
            raise ValueError("知らないサービスです")
        self._set_status(pid, ProviderStatus.READY)

    async def run_cli(self, pid: str, *args: str, limit: float = 20) -> tuple[bool, str]:
        """会話以外の短いコマンド(版の確認、MCP の一覧など)。LLM への依頼には使わない。"""
        cwd = str(self.place.workspace)
        env = {**self.place.base_env(), **self.relay.env(self.settings.proxy)}
        command, env = self.place.wrap([self.command_of(pid), *args], env, cwd)
        proc = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), limit)
        except TimeoutError as exc:
            raise ValueError(f"{pid} が時間内に終わりませんでした") from exc
        finally:
            if proc.returncode is None:
                proc.kill()
        return proc.returncode == 0, (out if out.strip() else err).decode("utf-8", "replace")

    async def refresh_providers(self) -> None:
        async def version(pid: str) -> None:
            ad = self.adapter(pid)
            self._versions.pop(pid, None)
            if ad and ad.is_binary_available():
                try:
                    ok, text = await self.run_cli(pid, "--version", limit=15)
                    self._versions[pid] = text.strip().splitlines()[0][:100] if ok and text.strip() else ""
                except (OSError, ValueError) as exc:
                    logger.info("version check failed provider=%s: %s", pid, exc)

        await asyncio.gather(*(version(p.id) for p in self.settings.providers if p.enabled))
        self.emit("providers", providers=self.statuses())
        if self.settings.prewarm:
            await self._prewarm()

    async def _prewarm(self) -> None:
        """有効な CLI を 1 つずつ、入力待ちの状態で用意しておく。"""
        ready = {s["id"] for s in self.statuses() if s["state"] == "ready"}
        spare = {r.provider for r in self.panes.residents.values() if r.owner == self.place.owner and r.gate and r.conversation is None}
        for p in self.settings.providers:
            ad = self.adapter(p.id)
            if ad and p.id in ready - spare:
                cwd = self.settings.default_cwd or str(self.place.workspace)
                try:
                    await self.panes.launch(self.place, p.id, ad, self._launch(p.model, ad.map_effort(p.effort), cwd), cwd, self.relay.env(self.settings.proxy), gate=True)
                except (OSError, ValueError, RuntimeError) as exc:
                    logger.warning("prewarm failed provider=%s: %s", p.id, exc)

    def _launch(self, model: str, effort: str, cwd: str, conversation: str = "") -> Launch:
        inside = self.attachments_dir.is_relative_to(cwd)
        return Launch(
            model=model, effort=effort, permission_mode=self.settings.permission_mode,
            add_dirs=() if inside else (str(self.attachments_dir),), trust_project=bool(self.place.owner) and cwd == str(self.place.workspace),
            note=self.dispatcher.note(cwd), auto_approve=self.dispatcher.unattended(conversation),
        )

    async def check_login(self, pid: str) -> bool | None:
        """対話せずにログイン状態だけを聞く。資格情報は読まない。"""
        ad = self.adapter(pid)
        if ad is None or not ad.is_binary_available():
            return None
        try:
            if ad.name == "claude":
                _, text = await self.run_cli(pid, "auth", "status")
                return bool(json.loads(text[text.index("{") :]).get("loggedIn"))
            if ad.name == "grok":
                ok, text = await self.run_cli(pid, "models")
                return ok and "not authenticated" not in text.lower()
        except (OSError, ValueError):
            return None
        return None if self.place.owner else (await asyncio.to_thread(ad.probe_auth_status)).authenticated

    def catalog(self) -> list[dict[str, Any]]:
        out = []
        for p in self.settings.providers:
            ad, cfg = self.orch.adapters.get(p.id), self.orch.provider_configs[p.id]
            models = list(dict.fromkeys([*(ad.models if ad else ()), *p.extra_models]))
            out.append({
                "id": p.id, "title": self.title_of(p.id), "models": models, "efforts": list(ad.efforts) if ad else [],
                "install_url": ad.install_url if ad else "", "cli": cfg.type == "cli_pty",
            })
        return out

    # ---- 端末 ----

    def owned_pane(self, pane: str) -> str:
        r = self.panes.residents.get(pane)
        if pane not in self.shells and not (r and r.owner == self.place.owner):
            raise ValueError("端末が閉じています")
        return pane

    def list_panes(self) -> list[dict[str, Any]]:
        out = []
        for r in self.panes.residents.values():
            if r.owner != self.place.owner:
                continue
            chat = r.conversation if r.gate else None
            name = r.title
            if chat:
                try:
                    name = self.store.conversation(chat)["title"]
                except NotFound:
                    continue
            out.append({"id": r.pane, "title": name or "待機中", "provider": r.provider, "kind": "cli", "conversation_id": chat})
        out += [{"id": s.pane, "title": s.title, "provider": s.provider, "kind": s.kind, "conversation_id": None} for s in self.shells.values()]
        return [{**p, "alive": self.backend.is_alive(p["id"]), "rows": 40, "cols": 120} for p in out]

    def _login_args(self, pid: str) -> list[str]:
        ad = self.adapter(pid)
        args = ad.build_login_command() if ad else None
        if not args:
            raise ValueError("このサービスはログインの操作に対応していません")
        return args

    def allowed_commands(self) -> dict[str, list[str]]:
        """一般の利用者が実行できるコマンド。画面に出している操作だけに限る。"""
        out = {}
        for p in self.settings.providers:
            ad = self.adapter(p.id)
            if ad is None:
                continue
            for d in connectors.DEFS:
                for a in connectors.actions(ad.name, d.id, self.command_of(p.id)):
                    if "command" in a:
                        out[a["command"]] = shlex.split(a["command"])
        return out

    async def open_shell(self, pid: str, command: list[str] | None = None) -> str:
        """ログインや設定のための端末。自由なシェルは trusted のときだけ開く。"""
        pane = f"shell-{new_id()[:8]}"
        cwd = str(self.place.workspace)
        if self.trusted:
            shell = self.settings.shell or os.environ.get("SHELL") or "/bin/sh"
            program = [shell, "-l"]
        else:
            if not command:
                raise ValueError("シェルを開けるのは管理者だけです")
            # 決めたコマンドだけを実行し、終わったら結果を読めるようにして閉じる
            program = ["/bin/sh", "-c", '"$@"; printf "\\n終わりました。Enter で閉じます。"; read -r _', "sh", *command]
        program, env = self.place.wrap(program, self.relay.env(self.settings.proxy), cwd)
        await self.backend.start(provider=pane, command=program, env=env, cwd=cwd)
        self.shells[pane] = Shell(pane, f"{self.title_of(pid)} の操作" if pid in self.orch.provider_configs else "シェル", pid)
        self.emit("panes")
        if self.trusted and command:
            line = shlex.join(command)
            if not line.isprintable():
                raise ValueError("コマンドが正しくありません")
            self.spawn(self._type_when_ready(pane, line))
        self.spawn(self._watch_shell(pane, pid))
        return pane

    async def open_tool(self, title: str, command: list[str], env: dict[str, str]) -> str:
        """決めたコマンドだけを端末で実行し、終わったら結果を読めるようにして閉じる。"""
        pane = f"shell-{new_id()[:8]}"
        program = ["/bin/sh", "-c", '"$@"; printf "\\n終わりました。Enter で閉じます。"; read -r _', "sh", *command]
        await self.backend.start(provider=pane, command=program, env=env, cwd=str(self.place.workspace))
        self.shells[pane] = Shell(pane, title, "")
        self.emit("panes")
        self.spawn(self._watch_shell(pane, ""))
        return pane

    async def open_job(self, name: str, program: list[str], env: dict[str, str], cwd: str) -> None:
        """常駐ジョブの端末。終わった後も、閉じるまで画面を読める。"""
        pane = f"job-{name}"
        await self.backend.start(provider=pane, command=program, env=env, cwd=cwd)
        self.shells[pane] = Shell(pane, f"ジョブ {name}", "", "job")
        self.emit("panes")

    async def _type_when_ready(self, pane: str, line: str) -> None:
        start = changed = time.monotonic()
        last = ""
        while (now := time.monotonic()) - start < 12:
            screen = await self.backend.read_screen(pane)
            if screen != last:
                last, changed = screen, now
            if screen.strip() and now - changed > 0.7:
                break
            await asyncio.sleep(0.1)
        await self.backend.send_raw(pane, line.encode() + b"\r")

    async def _watch_shell(self, pane: str, pid: str) -> None:
        """利用者がログインを終えたら、使える状態に戻す。"""
        end = time.monotonic() + self.orch.settings.router_auth_wait_timeout_sec
        while self.backend.is_alive(pane):
            await asyncio.sleep(3)
            waiting = pid in self._states and self._states[pid].status is ProviderStatus.AUTH_REQUIRED
            if waiting and time.monotonic() < end and await self.check_login(pid):
                self.reset_status(pid)
        if pid in self._states and self._states[pid].status is ProviderStatus.AUTH_REQUIRED and await self.check_login(pid):
            self.reset_status(pid)
        await self.close_pane(pane)

    async def close_pane(self, pane: str) -> None:
        if self.shells.pop(pane, None):
            await self.backend.stop(pane)
            self.emit("panes")
        elif pane in self.panes.residents:
            await self.panes.close(self.owned_pane(pane))

    async def view_pane(self, pane: str) -> str:
        """端末タブへの出力を始める。戻り値は現在の画面を描き直すデータ。"""
        self.owned_pane(pane)
        old = self._viewers.pop(pane, None)
        if old:
            old[0].cancel()
        stream = self.backend.subscribe_output(pane)
        try:
            first = await asyncio.wait_for(anext(stream, b""), 3)
        except TimeoutError:
            first, stream = b"", self.backend.subscribe_output(pane)

        async def pump() -> None:
            async for chunk in stream:
                self.emit("pane_output", pane_id=pane, data=base64.b64encode(chunk).decode())
            self.emit("pane_closed", pane_id=pane)

        self._viewers[pane] = (asyncio.create_task(pump()), (old[1] if old else 0) + 1)
        return base64.b64encode(first).decode()

    def unview_pane(self, pane: str) -> None:
        if v := self._viewers.get(pane):
            if v[1] > 1:
                self._viewers[pane] = (v[0], v[1] - 1)
            else:
                self._viewers.pop(pane)[0].cancel()

    # ---- 会話 ----

    def stop_turn(self, cid: str) -> None:
        if t := self.turns.get(cid):
            t.stop.set()

    def _approval_view(self, cid: str, a: Approval) -> dict[str, Any]:
        return {
            "id": a.id, "conversation_id": cid, "pane_id": a.pane_id, "provider": a.provider, "tool": a.tool,
            "input": a.input, "question": a.question, "options": a.options,
        }

    def approvals(self) -> list[dict[str, Any]]:
        return [self._approval_view(c, t.approval) for c, t in self.turns.items() if t.approval] + self.dispatcher.approvals()

    async def approve(self, cid: str, approval_id: str, key: str) -> None:
        if approval_id.startswith("cmd-"):
            return self.dispatcher.answer(approval_id, key)
        turn = self.turns.get(cid)
        if turn is None or turn.approval is None:
            raise ValueError("承認待ちはありません")
        a = turn.approval
        label = await self.panes.answer_approval(turn, approval_id, key)
        self.store.audit(cid, a.provider, "approval", f"{a.tool}: {label}")

    def send(self, cid: str, text: str, attachments: list[str], options: SendOptions) -> dict[str, Any]:
        if not text.strip() and not attachments:
            raise ValueError("依頼を入力してください")
        c = self.store.conversation(cid)
        if cid in self.turns:
            raise ValueError("前の依頼に応答中です")
        waiting = {a["id"] for a in self.store.attachments(cid) if not a["message_id"]}
        if not set(attachments) <= waiting:
            raise NotFound("添付が見つかりません")
        user = self.store.add_message(cid, "user", text)
        for a in attachments:
            self.store.bind_attachment(a, cid, user["id"])
        if c["title"] == NEW_TITLE:
            c["title"] = next(iter(text.strip().splitlines()), "")[:40] or "添付ファイル"
            self.store.save_conversation(c)
        self.emit("message", message=user)
        self._start(cid, user, options)
        return user

    def retry(self, message_id: str, options: SendOptions) -> None:
        """同じ依頼をもう一度送る。書き込み後に失敗したものも、利用者が選んだときだけここを通る。"""
        reply = self.store.message(message_id)
        cid = reply["conversation_id"]
        user = next((m for m in reversed(self.store.messages(cid)) if m["role"] == "user" and m["seq"] <= reply["seq"]), None)
        if user is None:
            raise NotFound("元の依頼がありません")
        self._start(cid, user, options)

    def _start(self, cid: str, user: dict[str, Any], options: SendOptions) -> None:
        if cid in self.turns:
            raise ValueError("前の依頼に応答中です")
        reply = self.store.add_message(cid, "assistant", "", "streaming")
        mid = reply["id"]

        def approval(a: Approval) -> None:
            self.store.audit(cid, a.provider, "approval_requested", f"{a.tool} {json.dumps(a.input, ensure_ascii=False)}")
            self.emit("approval", approval=self._approval_view(cid, a))

        def wrote(tool: str, args: dict[str, Any]) -> None:
            self.store.audit(cid, self._running.get(cid, ""), "external_write", f"{tool} {json.dumps(args, ensure_ascii=False)}")

        turn = Turn(
            message_id=mid,
            on_tool=lambda name, state: self.emit("tool", conversation_id=cid, message_id=mid, name=name, state=state),
            on_attention=lambda pane, text: self.emit("attention", conversation_id=cid, pane_id=pane, text=text),
            on_approval=approval,
            on_write=wrote,
            on_approval_done=lambda aid: self.emit("approval_done", conversation_id=cid, approval_id=aid),
        )
        self.turns[cid] = turn
        self.emit("message", message=reply)
        self.spawn(self._run(cid, user, turn, options))

    async def _run(self, cid: str, user: dict[str, Any], turn: Turn, options: SendOptions) -> None:
        try:
            await self._run_turn(cid, user, turn, options)
        except asyncio.CancelledError:
            self.store.finish_message(turn.message_id, "", "stopped")
            raise
        except NotFound:
            pass  # 応答中に会話が消された
        except Exception as exc:
            logger.exception("turn failed")
            self.store.finish_message(turn.message_id, str(exc), "failed")
        finally:
            self.turns.pop(cid, None)
            self._running.pop(cid, None)
        if self.settings.prewarm:
            self.spawn(self._prewarm())
        try:
            self.emit("message", message=self.store.message(turn.message_id))
            self.emit("turn_done", conversation_id=cid, runs=self.store.runs(cid))
        except NotFound:
            pass

    def candidates(self, c: dict[str, Any], o: SendOptions, text: str) -> tuple[list[ProviderChoice], list[str]]:
        """使う順番と、使えないものの理由。"""
        s = self.settings
        connected = {(x["provider"], x["connector"]) for x in self.store.connectors() if x["status"] == "connected"}
        # 本文で触れた連携は、使えるサービスを優先するだけにとどめる(話題にしただけかもしれないため)
        hints = connectors.mentioned(text)
        configs = self.orch.provider_configs
        order = sorted(s.providers, key=lambda p: (configs[p.id].fallback_only, not all((p.id, k) in connected for k in hints)))
        if c["provider"] and not o.any_provider:
            order.sort(key=lambda p: p.id != c["provider"])
            if not s.switch_when_pinned:
                order = order[:1]
        states = {x["id"]: x for x in self.statuses()}
        ok, why = [], []
        for p in order:
            st, name = states[p.id], self.title_of(p.id)
            lacking = next((k for k in o.connectors if (p.id, k) not in connected), None)
            if lacking:
                why.append(f"{name}: {connectors.title(lacking)} に接続していません")
            elif st["state"] != "ready":
                wait = f"(約 {max((st['until'] - now_ms()) // 60_000, 0) + 1} 分後に再び試します)" if st["until"] else ""
                why.append(f"{name}: {st['reason']}{wait}")
            else:
                ok.append(p)
        return ok, why

    def _cwd(self, c: dict[str, Any]) -> str:
        return c["cwd"] or self.settings.default_cwd or str(self.place.workspace)

    async def _attempt(self, p: ProviderChoice, c: dict[str, Any], model: str, effort: str, turn: Turn, compose: Any) -> tuple[Attempt, str]:
        """1 つのサービスで試す。戻り値の 2 つ目は CLI のセッション番号。"""
        saved = self.store.cli_session(c["id"], p.id)
        ad = self.adapter(p.id)
        if ad is None:
            prompt = compose(saved["last_seq"] if saved else 0)
            text, decision = await self.orch.execute_api(p.id, c["id"], prompt)
            if decision.action is RouteAction.COMPLETE:
                return Attempt(text=text, sent=True), "api"
            kind = {
                RouteAction.FAILOVER_RATE_LIMIT: FailKind.RATE_LIMITED,
                RouteAction.FAILOVER_AUTH: FailKind.AUTH_REQUIRED,
            }.get(decision.action, FailKind.ERROR)
            return Attempt(kind=kind, detail=decision.reason), ""
        cwd = self._cwd(c)
        launch = self._launch(model, effort, cwd, c["id"])
        try:
            r, known = await self.panes.acquire(
                self.place, self.store, p.id, ad, launch, cwd, self.relay.env(self.settings.proxy), c["id"], c["title"],
                gate=True, limit=self.settings.max_resident,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return Attempt(kind=FailKind.UNAVAILABLE, detail=str(exc)), ""
        prompt = compose(saved["last_seq"] if saved and known else 0)
        at = await self.panes.attempt(r, prompt, turn, settle=3.0, idle=self.settings.idle_timeout_min * 60)
        at.kind = await self.orch.fail_kind(p.id, prompt, at) if at.kind and self.settings.local_llm else at.kind
        return at, r.session_id

    async def _run_turn(self, cid: str, user: dict[str, Any], turn: Turn, o: SendOptions) -> None:
        conv = self.store.conversation(cid)
        files = [a for a in self.store.attachments(cid) if a["message_id"] == user["id"]]
        order, why = self.candidates(conv, o, user["content"])
        previous: tuple[str, str, Attempt] | None = None
        mid = turn.message_id
        for p in order:
            ad, name = self.adapter(p.id), self.title_of(p.id)
            model = conv["model"] if conv["provider"] == p.id and conv["model"] else p.model
            effort = ad.map_effort(conv["effort"] or p.effort) if ad else ""
            if previous:
                self.emit("switched", conversation_id=cid, message_id=mid, **{"from": previous[0]}, to=name, reason=previous[1])
            self._running[cid] = p.id
            here = {"conversation_id": cid, "message_id": mid, "provider": p.id}
            self.emit("progress", **here, model=model, effort=effort, text="")
            turn.on_text = lambda text, here=here: self.emit("progress", **here, text=text)
            partial = handoff.Partial(previous[0], previous[1], previous[2].text, previous[2].tools) if previous else None

            def compose(last_seq: int, partial: handoff.Partial | None = partial) -> str:
                past = [m for m in self.store.messages(cid) if last_seq < m["seq"] < user["seq"] and m["status"] in ("done", "stopped")]
                return handoff.build(user["content"], past, files, partial)

            started = now_ms()
            at, session = await self._attempt(p, conv, model, effort, turn, compose)
            reason = describe(at.kind, at.detail) if at.kind else ""
            outcome = at.kind.value if at.kind else "stopped" if at.stopped else "completed"
            self.store.add_run(cid, {
                "id": new_id(), "message_id": mid, "provider": p.id, "outcome": outcome, "reason": reason, "wrote": at.wrote,
                "started_at": started, "ended_at": now_ms(),
            })
            if at.kind is None:
                self.store.finish_message(mid, at.text, "stopped" if at.stopped else "done", p.id, model, effort)
                # 渡す前に止めた依頼は、次のときに履歴として伝える
                if at.sent:
                    self.store.save_cli_session(cid, p.id, session, self.store.message(mid)["seq"])
                return
            if at.kind is FailKind.RATE_LIMITED:
                self._set_status(p.id, ProviderStatus.RATE_LIMITED, reason, self.settings.cooldown_min)
            elif at.kind is FailKind.AUTH_REQUIRED:
                self._set_status(p.id, ProviderStatus.AUTH_REQUIRED, reason)
            elif at.kind in (FailKind.TIMEOUT, FailKind.CRASHED):
                self._set_status(p.id, ProviderStatus.ERROR, reason, 1)
            why.append(f"{name}: {reason}")
            if at.wrote:
                # 二重の投稿を避けるため、自動では送り直さない
                note = (
                    f"外部サービスへの書き込みを行った後に失敗しました({reason})。二重に実行しないよう、自動では送り直していません。"
                    "結果を確かめてから、必要なら再試行してください。"
                )
                self.store.finish_message(mid, f"{at.text}\n\n{note}".strip(), "needs_confirm", p.id, model, effort)
                return
            previous = (name, reason, at)
        pinned = bool(conv["provider"]) and not o.any_provider and not self.settings.switch_when_pinned
        head = "指定したサービスを使えませんでした。" if pinned else "使えるサービスがありませんでした。"
        self.store.finish_message(mid, "\n".join([head, *(f"- {w}" for w in why)]), "needs_switch" if pinned else "failed")

    def on_terminal(self, r: Resident, ev: HookEvent) -> None:
        """端末から直接行ったやり取りも履歴に残す。"""
        cid = r.conversation
        if not cid or not r.gate:
            return
        try:
            if ev.kind == "prompt" and ev.text.strip():
                r.terminal_turn = True
                self.emit("message", message=self.store.add_message(cid, "user", ev.text, source="terminal"))
            elif ev.kind == "completed" and r.terminal_turn:
                r.terminal_turn = False
                m = self.store.add_message(cid, "assistant", ev.text, provider=r.provider, source="terminal")
                self.store.save_cli_session(cid, r.provider, r.session_id, m["seq"])
                self.emit("message", message=m)
        except NotFound:
            pass

    # ---- 連携 ----

    def _cli_providers(self) -> list[tuple[str, str, str]]:
        return [(p.id, ad.name, self.command_of(p.id)) for p in self.settings.providers if p.enabled and (ad := self.adapter(p.id))]

    def connector_view(self) -> dict[str, Any]:
        return connectors.view(self.store.connectors(), self.store.value("mcp_servers") or [], self._cli_providers())

    async def refresh_connectors(self) -> dict[str, Any]:
        """各 CLI に MCP の一覧を聞き、連携ごとの状態を更新する。"""

        async def one(pid: str, kind: str) -> list[dict[str, Any]]:
            if kind not in ("claude", "grok"):
                return []
            try:
                ok, text = await self.run_cli(pid, "mcp", "list", limit=60)
            except (OSError, ValueError) as exc:
                return [{"provider": pid, "error": str(exc)}]
            if not ok:
                return [{"provider": pid, "error": next(iter(text.strip().splitlines()), "一覧を取得できません")}]
            found = connectors.parse_list(kind, text)
            for d in connectors.DEFS:
                hits = [(s, t) for n, s, t in found if connectors.connector_of(n) == d.id]
                # 同じ連携が複数あれば、使えるものを優先する
                best = next((h for h in hits if h[0] == "connected"), hits[0] if hits else ("none", ""))
                self.store.set_connector(pid, d.id, *best)
            return [{"provider": pid, "name": n, "status": s, "detail": t} for n, s, t in found]

        lists = await asyncio.gather(*(one(pid, kind) for pid, kind, _ in self._cli_providers()))
        self.store.set_value("mcp_servers", [x for xs in lists for x in xs])
        v = self.connector_view()
        self.emit("connectors", connectors=v)
        return v

    async def mcp_command(self, pid: str, action: str, name: str, target: str = "") -> dict[str, str]:
        command = [self.command_of(pid), *connectors.mcp_arguments(action, name, target, self.trusted)]
        pane = await self.open_shell(pid, command)
        self.store.audit("", pid, "mcp", shlex.join(command))
        return {"pane_id": pane, "command": shlex.join(command)}
