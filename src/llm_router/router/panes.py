"""常駐する CLI のペインを「会話 × サービス」ごとに管理し、tty から依頼を渡して応答を読む。"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from llm_router.chat.store import Store, new_id
from llm_router.providers.base import Launch, ProviderAdapter
from llm_router.providers.hooks import HookEvent, hook_settings, is_external_write, parse_hook
from llm_router.providers.screen import (
    ApprovalPrompt,
    FailKind,
    ScreenState,
    classify_error_text,
    classify_known_error,
    extract_answer,
    parse_approval,
    screen_state,
)
from llm_router.sessions.base import SessionBackend
from llm_router.sessions.pty_backend import short_socket_path
from llm_router.sessions.text import guard_leading, paste_visible, sanitize

logger = logging.getLogger(__name__)


class Place(Protocol):
    """CLI を動かす場所。アカウント機能が有効なら利用者ごとに分かれる。"""

    @property
    def owner(self) -> str: ...
    @property
    def workspace(self) -> Path: ...
    def base_env(self) -> dict[str, str]: ...
    def wrap(self, command: list[str], env: dict[str, str], cwd: str) -> tuple[list[str], dict[str, str]]: ...


@dataclass
class Resident:
    pane: str
    owner: str
    provider: str
    adapter: ProviderAdapter
    key: tuple[Any, ...]
    session_id: str
    conversation: str | None = None
    title: str = ""
    # 外部への書き込みの前に必ず承認を求める(画面のチャット)
    gate: bool = False
    hooks_seen: bool = False
    terminal_turn: bool = False
    turn: Turn | None = None
    last_used: float = field(default_factory=time.monotonic)


@dataclass
class Approval:
    pane_id: str
    provider: str
    tool: str
    input: Any
    question: str
    options: list[list[str]]
    id: str = field(default_factory=new_id)


@dataclass
class Turn:
    """実行中の 1 回の依頼。通知先は呼び出し側が差し込む。"""

    stop: asyncio.Event = field(default_factory=asyncio.Event)
    hooks: asyncio.Queue[HookEvent] = field(default_factory=asyncio.Queue)
    approval: Approval | None = None
    # 依頼を CLI に送ったか。それより前に届いた知らせは、利用者が端末から行ったやり取りのもの
    sent: bool = False
    message_id: str = ""
    on_text: Callable[[str], None] = lambda _t: None
    on_tool: Callable[[str, str], None] = lambda _n, _s: None
    on_attention: Callable[[str, str], None] = lambda _p, _t: None
    on_approval: Callable[[Approval], None] = lambda _a: None
    on_approval_done: Callable[[str], None] = lambda _i: None
    on_write: Callable[[str, dict[str, Any]], None] = lambda _n, _i: None


@dataclass
class Attempt:
    """`kind` が None なら完了。止められたときは stopped。"""

    text: str = ""
    kind: FailKind | None = None
    detail: str = ""
    stopped: bool = False
    tools: list[str] = field(default_factory=list)
    wrote: bool = False
    # 依頼文を CLI に渡したか
    sent: bool = False


class PaneManager:
    def __init__(self, backend: SessionBackend, state_dir: Path, hook_tcp: bool = False) -> None:
        self.backend = backend
        self.residents: dict[str, Resident] = {}
        self.on_terminal: Callable[[Resident, HookEvent], None] = lambda _r, _e: None
        self.on_change: Callable[[str], None] = lambda _owner: None
        # ファイル経由の依頼の書き込みなら True(確認なしで許可する)
        self.on_request_file: Callable[[Resident, HookEvent], bool] = lambda _r, _e: False
        self._state = state_dir.resolve()
        self._secret = secrets.token_bytes(32)
        self._assign: dict[str, asyncio.Lock] = {}
        self._server: asyncio.Server | None = None
        self.hook_socket = short_socket_path(self._state / "sockets", "hooks.sock")
        # 隔離した CLI は Unix ソケットを使えないので、この端末の中だけの TCP で受ける
        self._hook_tcp = hook_tcp
        self.hook_file = self._state / "cli-hooks.json"

    async def start(self) -> None:
        if self._server:
            return
        self.hook_socket.unlink(missing_ok=True)
        limit = 16 * 1024 * 1024
        if self._hook_tcp:
            self._server = await asyncio.start_server(self._hook_client, "127.0.0.1", 0, limit=limit)
        else:
            self._server = await asyncio.start_unix_server(self._hook_client, path=str(self.hook_socket), limit=limit)
            self.hook_socket.chmod(0o600)
        self.hook_file.write_text(json.dumps(hook_settings(), indent=2), encoding="utf-8")

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            self._server = None
            self.hook_socket.unlink(missing_ok=True)
        for r in self.residents.values():
            if r.turn:
                r.turn.stop.set()
        self.residents.clear()

    # ---- 起動と割り当て ----

    def _hook_address(self) -> str:
        if self._hook_tcp and self._server:
            return f"127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return str(self.hook_socket)

    def _token(self, pane: str) -> str:
        return hmac.new(self._secret, pane.encode(), "sha256").hexdigest()

    @staticmethod
    def key(adapter: ProviderAdapter, launch: Launch, cwd: str, env: dict[str, str]) -> tuple[Any, ...]:
        """起動条件。これが変わったら CLI を起動し直す。"""
        return (*adapter.build_start_command(), launch.model, launch.effort, launch.permission_mode, launch.note, launch.auto_approve, cwd, *sorted(env.items()))

    async def launch(
        self, place: Place, provider: str, adapter: ProviderAdapter, launch: Launch, cwd: str, env: dict[str, str],
        conversation: str | None = None, title: str = "", gate: bool = False, pane: str = "",
    ) -> Resident:
        if not Path(cwd).is_dir():
            raise ValueError(f"作業フォルダが見つかりません: {cwd}")
        if not adapter.is_binary_available():
            raise FileNotFoundError(f"CLI binary not found: {adapter.build_start_command()[0]}")
        key = self.key(adapter, launch, cwd, env)
        launch.session_id = launch.session_id or _session_uuid()
        launch.settings_file = str(self.hook_file) if self._server else ""
        pane = pane or f"{provider}-{new_id()[:8]}"
        full = {
            **adapter.build_env(), **env,
            "LLM_ROUTER_PANE": pane, "LLM_ROUTER_PROVIDER": provider,
            "LLM_ROUTER_HOOK_SOCKET": self._hook_address(), "LLM_ROUTER_HOOK_TOKEN": self._token(pane),
        }
        command, wrapped = place.wrap(adapter.launch_command(launch), full, cwd)
        r = Resident(pane, place.owner, provider, adapter, key, launch.session_id, conversation, title, gate)
        self.residents[pane] = r
        try:
            await self.backend.start(provider=pane, command=command, env=wrapped, cwd=cwd)
        except Exception:
            self.residents.pop(pane, None)
            raise
        self.on_change(place.owner)
        return r

    async def close(self, pane: str) -> None:
        r = self.residents.pop(pane, None)
        await self.backend.stop(pane)
        if r:
            self.on_change(r.owner)

    async def close_where(self, test: Callable[[Resident], bool]) -> None:
        for r in [r for r in self.residents.values() if test(r)]:
            await self.close(r.pane)

    async def acquire(
        self, place: Place, store: Store, provider: str, adapter: ProviderAdapter, launch: Launch, cwd: str, env: dict[str, str],
        conversation: str, title: str = "", gate: bool = False, limit: int = 3, primary: bool = False,
    ) -> tuple[Resident, bool]:
        """会話用のペインを用意する。2 つ目の値は、これまでの文脈を CLI が持っているか。"""
        async with self._assign.setdefault(place.owner, asyncio.Lock()):
            key = self.key(adapter, launch, cwd, env)
            mine = [r for r in self.residents.values() if r.owner == place.owner and r.provider == provider]
            for r in mine:
                if r.conversation == conversation:
                    if r.key == key and self.backend.is_alive(r.pane):
                        r.last_used = time.monotonic()
                        return r, True
                    await self.close(r.pane)
            saved = store.cli_session(conversation, provider)
            if saved and saved["turns"] > 0 and adapter.resumable:
                launch.session_id, launch.resume = saved["session_id"], True
                r = await self.launch(place, provider, adapter, launch, cwd, env, conversation, title, gate)
            else:
                spare = next(
                    (r for r in mine if r.conversation is None and r.key == key and self.backend.is_alive(r.pane) and not self.backend.is_user_typing(r.pane)),
                    None,
                )
                if spare:
                    r = spare
                    r.conversation, r.title, r.gate, r.last_used = conversation, title, gate, time.monotonic()
                    self.on_change(place.owner)
                else:
                    name = provider if primary and provider not in self.residents and not self.backend.is_alive(provider) else ""
                    r = await self.launch(place, provider, adapter, launch, cwd, env, conversation, title, gate, name)
            await self._evict(place.owner, conversation, limit)
            return r, launch.resume

    async def _evict(self, owner: str, keep: str, limit: int) -> None:
        """常駐の上限を超えた分を、使っていない順に終える。続きは `--resume` か履歴で再開できる。"""
        groups: dict[str, list[Resident]] = {}
        for r in self.residents.values():
            if r.owner == owner and r.conversation:
                groups.setdefault(r.conversation, []).append(r)
        idle = [
            (max(r.last_used for r in rs), c) for c, rs in groups.items()
            if c != keep and not any(r.turn or self.backend.is_user_typing(r.pane) for r in rs)
        ]
        for _, c in sorted(idle)[: max(len(groups) - limit, 0)]:
            for r in groups[c]:
                await self.close(r.pane)

    # ---- 1 回の依頼 ----

    async def attempt(self, r: Resident, prompt: str, turn: Turn, *, settle: float, idle: float, total: float | None = None) -> Attempt:
        """依頼を渡し、応答が終わるまで待つ。`settle` はフックがないときに完了とみなす静けさの長さ。"""
        turn.hooks = asyncio.Queue()
        turn.sent = False
        r.turn = turn
        try:
            return await self._attempt(r, guard_leading(sanitize(prompt)), turn, settle, idle, total)
        finally:
            r.turn = None
            r.last_used = time.monotonic()
            if turn.approval:
                turn.on_approval_done(turn.approval.id)
                turn.approval = None

    async def _wait_ready(self, r: Resident, turn: Turn, settle: float) -> Attempt | None:
        """CLI の入力欄が空いているのを確かめる。"""
        start = changed = time.monotonic()
        limit, told, last = 60.0, False, None
        while True:
            if turn.stop.is_set():
                return Attempt(stopped=True)
            now = time.monotonic()
            screen = await self.backend.read_screen(r.pane)
            if not self.backend.is_alive(r.pane):
                tail = next((x.strip() for x in reversed(screen.splitlines()) if x.strip()), "")
                await self.close(r.pane)
                return Attempt(kind=classify_known_error(screen) or FailKind.CRASHED, detail=f"CLI が起動直後に終了しました {tail}")
            if screen != last:
                last, changed = screen, now
            if self.backend.is_user_typing(r.pane):
                if not told:
                    turn.on_attention(r.pane, "端末で入力中のため、送信を待っています。端末側の入力を送るか消すと続行します。")
                    told, limit = True, 1800.0
            else:
                state = screen_state(r.adapter.name, screen)
                quiet = now - changed
                if state is ScreenState.READY and quiet > 0.25:
                    return None
                # 入力欄の形を知らない CLI は、表示が落ち着いたら受け付けるとみなす
                if state is ScreenState.UNKNOWN and r.adapter.name not in ("claude", "grok") and screen.strip() and quiet > max(settle, 1.5):
                    return None
                if state is ScreenState.LOGIN:
                    return Attempt(kind=FailKind.AUTH_REQUIRED, detail="ログインが必要です", text=screen)
                if state in (ScreenState.TRUST, ScreenState.MENU) and not told:
                    turn.on_attention(r.pane, f"{r.adapter.title or r.provider} が確認を求めています。端末タブで内容を確かめて選んでください。")
                    told, limit = True, 1800.0
            if now - start > limit:
                return Attempt(kind=FailKind.UNAVAILABLE, detail="CLI の入力欄を確認できませんでした")
            await asyncio.sleep(0.1)

    async def _submit(self, r: Resident, text: str) -> bool:
        """貼り付けが画面に現れたのを確かめてから Enter を送る。"""
        before = await self.backend.transcript(r.pane)
        await self.backend.paste(r.pane, text)
        end = time.monotonic() + 8
        shown = text if self.backend.accepts_paste(r.pane) else " ".join(text.split("\n"))
        while time.monotonic() < end:
            await asyncio.sleep(0.06)
            if paste_visible(before, await self.backend.transcript(r.pane), shown):
                break
        else:
            return False
        await asyncio.sleep(0.1)
        if r.turn:
            r.turn.sent = True
        await self.backend.send_raw(r.pane, b"\r")
        return True

    async def _answer(self, r: Resident, before: str, prompt: str) -> str:
        text = await self.backend.transcript(r.pane)
        if found := extract_answer(r.adapter.name, text, prompt):
            return found
        if self.backend.accepts_paste(r.pane):
            return ""
        # 行ごとに読むだけの CLI。送った後に増えた分から、入力の写しと入力待ちの印を除く
        same = 0
        old, new = before.splitlines(), text.splitlines()
        while same < min(len(old), len(new)) and old[same] == new[same]:
            same += 1
        body = "\n".join(new[same:])
        flat, i = " ".join(prompt.split("\n")), 0
        for c in flat:
            if c.isspace():
                continue
            i = body.find(c, i) + 1
            if i == 0:
                return ""
        lines = body[i:].splitlines()
        while lines and (not lines[-1].strip() or screen_state("", lines[-1]) is ScreenState.READY):
            lines.pop()
        return "\n".join(lines).strip()

    async def _attempt(self, r: Resident, prompt: str, turn: Turn, settle: float, idle: float, total: float | None) -> Attempt:
        if at := await self._wait_ready(r, turn, settle):
            return at
        before = await self.backend.transcript(r.pane)
        try:
            shown = await self._submit(r, prompt)
        except (RuntimeError, OSError) as exc:
            shown = False
            logger.warning("Failed to write to pane=%s: %s", r.pane, exc)
        if not shown:
            await self.close(r.pane)
            return Attempt(kind=FailKind.UNAVAILABLE, detail="依頼文が入力欄に現れませんでした")
        at = await self._watch(r, prompt, before, turn, settle, idle, total)
        if at.kind in (FailKind.CRASHED, FailKind.TIMEOUT):
            await self.close(r.pane)
        # エラー表示そのものを途中の出力として引き継がない
        if at.kind and classify_error_text(at.text):
            at.detail = at.detail or at.text
            at.text = ""
        return at

    async def _watch(self, r: Resident, prompt: str, before: str, turn: Turn, settle: float, idle: float, total: float | None) -> Attempt:
        at = Attempt(sent=True)
        sent = changed = polled = time.monotonic()
        last, stopping = "", 0.0
        permission: tuple[str, Any, float] | None = None

        def fail(kind: FailKind, detail: str) -> Attempt:
            at.kind, at.detail = kind, detail
            return at

        while True:
            try:
                ev = await asyncio.wait_for(turn.hooks.get(), 0.1)
            except TimeoutError:
                ev = HookEvent("other")
            now = time.monotonic()
            match ev.kind:
                case "completed":
                    at.text = ev.text.strip() or await self._answer(r, before, prompt)
                    return at
                case "failed":
                    at.text = at.text or await self._answer(r, before, prompt)
                    return fail(ev.fail or FailKind.UNKNOWN, ev.text)
                case "permission":
                    permission = (ev.tool, ev.input, now)
                case "tool_starting":
                    turn.on_tool(ev.tool, "running")
                case "tool_finished":
                    if is_external_write(ev.tool, ev.input):
                        at.wrote = True
                        turn.on_write(ev.tool, ev.input)
                    turn.on_tool(ev.tool, "done")
                    at.tools.append(ev.tool)
            if not turn.hooks.empty():
                continue
            if not self.backend.is_alive(r.pane):
                return fail(FailKind.CRASHED, f"CLI が終了しました(コード {self.backend.get_exit_code(r.pane)})")
            if turn.stop.is_set() and not stopping:
                await self.backend.send_raw(r.pane, r.adapter.interrupt_key)
                stopping = now
            if now - polled < 0.3 and not stopping:
                continue
            polled = now
            screen = await self.backend.read_screen(r.pane)
            if screen != last:
                last, changed = screen, now
            state = screen_state(r.adapter.name, screen)
            if stopping:
                if now - stopping > 5 or (now - stopping > 1 and state is ScreenState.READY):
                    at.stopped = True
                    return at
                continue
            permission = self._track_approval(r, turn, state, screen, permission, now)
            if total and now - sent > total:
                return fail(FailKind.TIMEOUT, "応答がありません")
            if turn.approval:
                continue
            text = await self._answer(r, before, prompt)
            if text and text != at.text:
                at.text = text
                turn.on_text(text)
            quiet = now - changed
            # フックが動いているなら知らせを待ち、時間切れの間際まで画面だけでは決めない
            need = idle if r.hooks_seen else settle
            known = r.adapter.name in ("claude", "grok")
            if at.text and now - sent > need and quiet > need and (state is ScreenState.READY or (state is ScreenState.UNKNOWN and not known)):
                if kind := classify_error_text(at.text):
                    return fail(kind, at.text)
                return at
            if state is ScreenState.LOGIN:
                return fail(FailKind.AUTH_REQUIRED, "ログインが必要です")
            if quiet > idle and not self.backend.is_user_typing(r.pane):
                return fail(FailKind.TIMEOUT, "応答がありません")

    @staticmethod
    def _track_approval(
        r: Resident, turn: Turn, state: ScreenState, screen: str, permission: tuple[str, Any, float] | None, now: float
    ) -> tuple[str, Any, float] | None:
        shown: ApprovalPrompt | None = parse_approval(screen) if state is ScreenState.MENU else None
        if cur := turn.approval:
            same = shown is not None and (shown.options, shown.question) == (cur.options, cur.question)
            unread = not cur.options and shown is None and state not in (ScreenState.READY, ScreenState.BUSY)
            if same or unread:
                return permission
            # 端末側で答えた、または別の確認に変わった
            turn.on_approval_done(cur.id)
            turn.approval = None
        if shown is None and not (permission and now - permission[2] > 3):
            return permission
        if shown is None and state in (ScreenState.READY, ScreenState.BUSY):
            return None  # 規則により、表示なしで許可・拒否された
        tool, args = permission[:2] if permission else ("", None)
        turn.approval = Approval(r.pane, r.provider, tool, args, shown.question if shown else "", shown.options if shown else [])
        turn.on_approval(turn.approval)
        return None

    async def answer_approval(self, turn: Turn, approval_id: str, key: str) -> str:
        """利用者が選んだ選択肢だけを送る。画面に今その選択肢が出ていることを確かめる。"""
        a = turn.approval
        if a is None or a.id != approval_id:
            raise ValueError("この承認はすでに終わっています")
        label = next((x[1] for x in a.options if x[0] == key), None)
        if label is None:
            raise ValueError("選択肢がありません")
        shown = parse_approval(await self.backend.read_screen(a.pane_id))
        if shown is None or (shown.options, shown.question) != (a.options, a.question) or turn.approval is not a:
            raise ValueError("画面の内容が変わりました。もう一度確認してください")
        turn.approval = None
        await self.backend.send_raw(a.pane_id, key.encode())
        turn.on_approval_done(a.id)
        return label

    # ---- フック ----

    async def _hook_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = json.loads(await asyncio.wait_for(reader.readline(), 10))
            pane = str(head.get("pane", ""))
            if hmac.compare_digest(str(head.get("token", "")).encode(), self._token(pane).encode()):
                payload = json.loads(await asyncio.wait_for(reader.read(), 10) or b"{}")
                if answer := self.on_hook(pane, payload):
                    writer.write(json.dumps(answer).encode())
                    await writer.drain()
        except (OSError, ValueError, TimeoutError, AttributeError) as exc:
            logger.debug("hook ignored: %s", exc)
        finally:
            writer.close()

    def on_hook(self, pane: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """戻り値は、そのまま CLI に返す JSON。"""
        r = self.residents.get(pane)
        if r is None:
            return None
        r.hooks_seen = True
        ev = parse_hook(payload)
        if r.turn and r.turn.sent:
            r.turn.hooks.put_nowait(ev)
        else:
            self.on_terminal(r, ev)
        if ev.kind == "tool_starting" and r.gate and ev.tool.startswith("mcp__") and is_external_write(ev.tool, ev.input):
            # 利用者の CLI 設定が自動承認でも、外部サービスへの書き込みは必ず確認する
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": "外部サービスへの書き込みには利用者の承認が必要です",
                }
            }
        if r.gate and self.on_request_file(r, ev):
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "ファイル経由のコマンド実行が設定で有効です",
                }
            }
        return None


def _session_uuid() -> str:
    h = new_id()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def describe(kind: FailKind, detail: str) -> str:
    head = {
        FailKind.RATE_LIMITED: "利用制限に達しました",
        FailKind.AUTH_REQUIRED: "ログインが必要です",
        FailKind.CRASHED: "CLI が異常終了しました",
        FailKind.TIMEOUT: "時間内に応答がありませんでした",
        FailKind.UNAVAILABLE: "CLI を使えませんでした",
    }.get(kind, "エラーが発生しました")
    d = " ".join(detail.split())[:200]
    return head if not d or d == head else f"{head}({d})"
