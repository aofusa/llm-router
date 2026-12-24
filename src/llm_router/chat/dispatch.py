"""ファイル経由のコマンド実行(FEAT-040)。app-connector の dispatch.rs と同じ動き。

作業フォルダの `.handoff/queue/<id>.json` に書かれた依頼を実行し、`.handoff/done/<id>.result.json` に結果を返す。
依頼と結果の形式は ccwork と同じ。端末は SessionBackend のペインを使う。設定がオフの間は何も動かさない。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llm_router.chat.store import NotFound, new_id, now_ms
from llm_router.providers.hooks import HookEvent
from llm_router.sessions.pty_backend import PRIVATE_ENV

if TYPE_CHECKING:
    from llm_router.chat.engine import Engine
    from llm_router.chat.settings import CommandSettings
    from llm_router.router.panes import Resident

logger = logging.getLogger(__name__)

TAIL = 30_000
TASK_GRACE = 120
TASK_ROTATE = 100
OWNER = "llm-router"
GUIDE = Path(__file__).resolve().parent.parent / "web" / "static" / "ui" / "command-guide.md"
NOTE = (
    "To run shell commands, start servers or delegate work, use the request files described in .handoff/GUIDE.md "
    "in the working directory. Read that guide before the first command and follow it."
)
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
KINDS = ("run", "task", "job", "screen", "keys", "kill", "jobs", "reset-shell")
ASKED = ("run", "task", "job", "keys")
_KEYS = {
    "Enter": "\r", "Escape": "\x1b", "Tab": "\t", "BTab": "\x1b[Z", "Space": " ", "BSpace": "\x7f",
    "Up": "\x1b[A", "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D", "Home": "\x1b[H", "End": "\x1b[F",
    "IC": "\x1b[2~", "Insert": "\x1b[2~", "DC": "\x1b[3~", "Delete": "\x1b[3~",
    "PPage": "\x1b[5~", "PageUp": "\x1b[5~", "PgUp": "\x1b[5~", "NPage": "\x1b[6~", "PageDown": "\x1b[6~", "PgDn": "\x1b[6~",
    "F1": "\x1bOP", "F2": "\x1bOQ", "F3": "\x1bOR", "F4": "\x1bOS",
    **{f"F{n}": f"\x1b[{c}~" for n, c in zip(range(5, 13), (15, 17, 18, 19, 20, 21, 23, 24), strict=True)},
}  # fmt: skip


def key_bytes(name: str) -> bytes | None:
    """tmux と同じ名前のキーを、端末に送る文字に直す。"""
    if name in _KEYS:
        return _KEYS[name].encode()
    if name.startswith("M-"):
        rest = key_bytes(name[2:])
        return b"\x1b" + rest if rest else None
    if re.fullmatch(r"C-[a-zA-Z\[\\\]]", name):
        return bytes([ord(name[2].lower()) & 0x1F])
    return name.encode() if len(name) == 1 and name.isprintable() else None


def number(text: str, default: int, low: int, high: int) -> int | None:
    if not text:
        return default
    if not re.fullmatch(r"[0-9]{1,9}", text):
        return None
    return int(text) if low <= int(text) <= high else None


@dataclass
class Request:
    """依頼 1 件。項目の型の揺れは ccwork と同じように受け入れる。"""

    id: str = ""
    kind: str = ""
    script: str = ""
    task: str = ""
    shell: str = ""
    executor: str = ""
    cwd: str = ""
    name: str = ""
    text: str = ""
    keys: list[str] = field(default_factory=list)
    enter: bool = False
    parallel: bool = False
    timeout: str = ""
    lines: str = ""
    wait: str = ""
    reason: str = ""


def load(body: str) -> Request:
    v = json.loads(body.removeprefix("\ufeff"))
    if not isinstance(v, dict):
        raise TypeError("not a JSON object")

    def one(x: Any) -> str:
        return "" if x is None else x if isinstance(x, str) else json.dumps(x)

    def text(k: str) -> str:
        return one(v.get(k))

    def flag(k: str) -> bool:
        return text(k) not in ("", "false", "0")

    keys = v.get("keys")
    kind = text("kind")
    return Request(
        id=text("id"), kind="run" if kind == "script" else kind, script=text("script").replace("\r", ""), task=text("task"),
        shell=text("shell"), executor=text("executor"), cwd=text("cwd"), name=text("name"), text=text("text"),
        keys=[k for k in map(one, keys if isinstance(keys, list) else [keys]) if k], enter=flag("enter"), parallel=flag("parallel"),
        timeout=text("timeout_sec"), lines=text("lines"), wait=text("wait_ms"), reason=text("reason"),
    )


def resolve_cwd(cwd: str, folder: Path, root: Path) -> Path | None:
    """実行場所。リンクをたどった先が範囲の外なら断る。"""
    try:
        full = (folder / Path(cwd).expanduser()).resolve(strict=True)
        return full if full.is_dir() and full.is_relative_to(root.resolve(strict=True)) else None
    except (OSError, RuntimeError, ValueError):
        return None


def problem(q: Request, file_id: str, folder: Path, root: Path) -> str:
    """依頼の不備。なければ空。"""
    if q.id != file_id:
        return f"id field ({q.id}) must equal the file name ({file_id})"
    if q.kind not in KINDS:
        return "kind must be run, task, job, screen, keys, kill, jobs or reset-shell"
    if q.kind in ("job", "screen", "keys", "kill") and not NAME_RE.fullmatch(q.name):
        return "name must match ^[a-z0-9][a-z0-9-]{0,31}$"
    if q.kind in ("run", "job"):
        if not q.script.strip():
            return f"script is required for kind={q.kind}"
        if q.shell == "powershell":
            return "shell=powershell is only available on Windows; use bash"
        if q.shell not in ("", "bash"):
            return "shell must be bash or powershell"
    if q.kind == "run" and q.executor not in ("", "direct"):
        return "executor must be direct; use kind=task to delegate"
    if q.kind == "task" and not q.task.strip():
        return "task is required for kind=task"
    if q.kind == "keys":
        if not (q.text or q.keys or q.enter):
            return "keys needs text, keys or enter"
        if bad := next((k for k in q.keys if key_bytes(k) is None), None):
            return f"invalid key name: {bad}"
    if q.kind in ("run", "task") and number(q.timeout, 300, 1, 3600) is None:
        return "timeout_sec must be an integer 1..3600"
    if q.cwd and resolve_cwd(q.cwd, folder, root) is None:
        return f"cwd must be an existing folder under {root}"
    return ""


@dataclass
class Done:
    status: str
    code: int | None = None
    summary: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Running:
    conversation: str
    task: bool
    parallel: bool
    cancel: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Waiting:
    view: dict[str, Any]
    answer: bool | None = None


def utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as f:
            f.seek(max(path.stat().st_size - TAIL * 4, 0))
            return f.read().decode("utf-8", errors="replace")[-TAIL:]
    except OSError:
        return ""


def _write(path: Path, body: str, private: bool = False) -> None:
    """途中まで書かれた内容を読まれないよう、別名で書いてから置き換える。"""
    tmp = path.with_name(f"{path.name}.tmp-{new_id()[:8]}")
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600 if private else 0o644), "w", encoding="utf-8") as f:
        f.write(body)
    tmp.replace(path)


def _kill(pid: int, sig: signal.Signals) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


class Dispatcher:
    """1 つの作業フォルダの依頼を受け付ける。Engine ごとに 1 つ。"""

    def __init__(self, engine: Engine) -> None:
        self.e = engine
        self.folder: Path | None = None
        self.error = ""
        self.claims: dict[str, str] = {}
        self.running: dict[str, Running] = {}
        # 会話 → 次に引き継ぐ状態。値に秘密が入りうるので、ファイルには残さない
        self.shells: dict[str, str] = {}
        self.notices: list[tuple[str, str, str]] = []
        self.seen: set[str] = set()
        self.waiting: dict[str, Waiting] = {}
        self.task: tuple[str, int] | None = None
        self.jobs: set[str] = set()
        self._loop: asyncio.Task[None] | None = None

    # ---- 起動と終了 ----

    @property
    def settings(self) -> CommandSettings:
        return self.e.settings.commands

    @property
    def available(self) -> bool:
        """利用者ごとに隔離する構成では使えない(依頼の実行が隔離の外になるため)。"""
        return not self.e.place.owner

    @property
    def enabled(self) -> bool:
        return self.available and self.settings.enabled

    def target(self) -> Path:
        return Path(self.e.settings.default_cwd or self.e.place.workspace).resolve()

    def offers(self, cwd: str) -> bool:
        return self.enabled and Path(cwd).resolve() == self.target()

    def unattended(self, conversation: str) -> bool:
        """ファイル経由で任された作業を、確認なしで進めるか。"""
        return self.enabled and not self.settings.approve and self.is_task(conversation)

    def is_task(self, conversation: str) -> bool:
        return self.task is not None and self.task[0] == conversation

    def status(self) -> dict[str, str] | None:
        return {"folder": str(self.target()), "error": self.error if self.enabled else ""} if self.available else None

    async def apply(self) -> None:
        """設定に合わせて、見張りを始めるか止める。"""
        if self.enabled and self._loop is None:
            self._loop = asyncio.create_task(self._watch(), name="dispatch")
        elif not self.enabled:
            await self.stop()

    async def stop(self) -> None:
        if self._loop:
            self._loop.cancel()
            with suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None
        await self._reset()

    async def _reset(self) -> None:
        """実行中のものとジョブを終わらせ、覚えていることを消す。"""
        for r in self.running.values():
            r.cancel.set()
        if self.task:
            cid, self.task = self.task[0], None
            self.e.stop_turn(cid)
            await self.e.panes.close_where(lambda r: r.owner == self.e.place.owner and r.conversation == cid)
        for w in self.waiting.values():
            self._approval_done(w)
        for job in list(self.jobs):
            await self.e.close_pane(f"job-{job}")
        end = time.monotonic() + 8
        while self.running and time.monotonic() < end:
            await asyncio.sleep(0.02)
        self.jobs.clear()
        for known in (self.claims, self.shells, self.notices, self.seen, self.waiting):
            known.clear()
        self.folder = None

    def forget(self, conversation: str) -> None:
        self.shells.pop(conversation, None)
        self.notices = [n for n in self.notices if n[0] != conversation]
        for r in self.running.values():
            if r.conversation == conversation:
                r.cancel.set()
        for w in self.waiting.values():
            if w.view["conversation_id"] == conversation:
                w.answer = False
        if self.is_task(conversation):
            self.task = None

    async def _watch(self) -> None:
        while True:
            try:
                wait = await self._once()
            except (OSError, ValueError) as exc:
                # 次の回に、フォルダの用意からやり直す
                self.folder, wait = None, 2.0
                self._tell(str(exc))
            except Exception:
                logger.exception("dispatch failed")
                wait = 2.0
            await asyncio.sleep(wait)

    # ---- フック ----

    def on_hook(self, r: Resident, ev: HookEvent) -> bool:
        """依頼の書き込みと結果の読み取りを見る。戻り値が True なら、依頼の書き込みを確認なしで許可する。"""
        if self.folder is None or not r.gate or not r.conversation or ev.kind not in ("tool_starting", "tool_finished") or ev.tool not in ("Write", "Read"):
            return False
        path = ev.input.get("file_path")
        if not isinstance(path, str) or ".." in Path(path).parts:
            return False
        full, base = self.folder / path, self.folder / ".handoff"
        try:
            parent = full.parent.resolve()
        except (OSError, RuntimeError):
            return False
        if ev.tool == "Write" and ev.kind == "tool_starting" and parent == base / "queue":
            if full.suffix != ".json" or not ID_RE.fullmatch(full.stem):
                return False
            self.claims[full.stem] = r.conversation
            return True
        if ev.tool == "Read" and ev.kind == "tool_finished" and parent == base / "done" and full.name.endswith(".result.json") and full.exists():
            # もう読んだ結果は知らせない
            rid = full.name.removesuffix(".result.json")
            self.notices = [n for n in self.notices if n[1] != rid]
            self.seen.add(rid)
        return False

    # ---- 承認 ----

    def approvals(self) -> list[dict[str, Any]]:
        return [w.view for w in self.waiting.values() if w.answer is None]

    def answer(self, approval_id: str, key: str) -> None:
        w = next((w for w in self.waiting.values() if w.view["id"] == approval_id and w.answer is None), None)
        if w is None:
            raise ValueError("この承認はすでに終わっています")
        if key not in ("1", "2"):
            raise ValueError("選択肢がありません")
        w.answer = key == "1"
        self.e.store.audit(w.view["conversation_id"], w.view["provider"], "approval", f"{w.view['tool']}: {'実行する' if w.answer else '断る'}")
        self._approval_done(w)

    def _approval_done(self, w: Waiting) -> None:
        self.e.emit("approval_done", conversation_id=w.view["conversation_id"], approval_id=w.view["id"])

    def _approved(self, q: Request, conversation: str) -> bool | None:
        """利用者の答え。まだなら None。"""
        if w := self.waiting.get(q.id):
            if w.answer is not None:
                del self.waiting[q.id]
            return w.answer
        shown = {k: getattr(q, k) for k in ("kind", "script", "task", "name", "text", "keys", "shell", "cwd", "reason")}
        view = {
            "id": f"cmd-{new_id()}", "conversation_id": conversation, "pane_id": "", "provider": self._provider(conversation), "tool": "コマンドの実行",
            "input": {k: v for k, v in shown.items() if v}, "question": "この内容を実行しますか?", "options": [["1", "実行する"], ["2", "断る"]],
        }
        self.waiting[q.id] = Waiting(view)
        self.e.store.audit(conversation, view["provider"], "approval_requested", f"{view['tool']} {json.dumps(view['input'], ensure_ascii=False)}")
        self.e.emit("approval", approval=view)
        return None

    # ---- 見張り ----

    def _at(self, sub: str, name: str = "") -> Path:
        assert self.folder
        return self.folder / ".handoff" / sub / name

    def _event(self, **v: Any) -> None:
        with suppress(OSError), self._at("events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({**v, "ts": utc(now_ms())}, ensure_ascii=False) + "\n")

    def _prepare(self, folder: Path) -> None:
        base = folder / ".handoff"
        mark = base / ".owner"
        # ほかの仕組みが使っているフォルダの依頼を横取りしない
        if base.is_symlink() or (base.exists() and not (mark.is_file() and mark.read_text(encoding="utf-8") == OWNER)):
            raise ValueError(f"{base} は別の仕組みが使っています。既定の作業フォルダを変えてください")
        for d in ("queue", "active", "done", "rejected", "jobs"):
            (base / d).mkdir(parents=True, exist_ok=True)
        base.chmod(0o700)
        mark.write_text(OWNER, encoding="utf-8")
        (base / ".gitignore").write_text("*\n", encoding="utf-8")
        shutil.copyfile(GUIDE, base / "GUIDE.md")
        self.folder = folder
        for p in list((base / "active").iterdir()):
            if p.suffix == ".json" and not self._at("done", f"{p.stem}.result.json").exists():
                self._finish(p.stem, "", now_ms(), Done("error", summary="the app was restarted while this request was running; it was not completed"))
                self._event(event="recovered", id=p.stem)
            p.unlink(missing_ok=True)
        if days := self.e.settings.history_days:
            for p in [*(base / "done").iterdir(), *(base / "rejected").iterdir()]:
                if time.time() - p.lstat().st_mtime > days * 86_400:
                    p.unlink(missing_ok=True)
        self._tell("")

    def _tell(self, error: str) -> None:
        if error != self.error:
            self.error = error
            self.e.emit("commands", status=self.status())

    def _finish(self, rid: str, kind: str, started: int, d: Done) -> None:
        out, err = self._at("done", f"{rid}.stdout.txt"), self._at("done", f"{rid}.stderr.txt")
        for p in (out, err):
            p.touch()
        # 結果が見えた時点で片付いているよう、依頼を先に移す
        with suppress(OSError):
            self._at("active", f"{rid}.json").replace(self._at("done", f"{rid}.request.json"))
        result = {
            "id": rid, "kind": kind, "status": d.status, "exit_code": d.code, "summary": d.summary,
            "stdout_path": f".handoff/done/{rid}.stdout.txt", "stderr_path": f".handoff/done/{rid}.stderr.txt",
            "stdout_tail": _tail(out), "stderr_tail": _tail(err), "started_at": utc(started), "finished_at": utc(now_ms()), **d.extra,
        }
        _write(self._at("done", f"{rid}.result.json"), json.dumps(result, ensure_ascii=False, indent=2))
        self._event(event="finish", id=rid, kind=kind, status=d.status, exit_code=d.code, seconds=(now_ms() - started) / 1000)

    def _reject(self, file: Path, rid: str, kind: str, reason: str, answer: bool = True) -> None:
        to = self._at("rejected", f"{file.stem}.{now_ms()}.json")
        file.replace(to)
        to.with_name(f"{to.name}.reason.txt").write_text(reason, encoding="utf-8")
        if answer:
            self._at("done", f"{rid}.stderr.txt").write_text(reason, encoding="utf-8")
            self._finish(rid, kind, now_ms(), Done("rejected", summary=reason))
        self._event(event="rejected", id=rid, file=to.name, reason=reason)

    async def _once(self) -> float:
        s, folder = self.settings, self.target()
        if self.folder != folder:
            if self.folder:
                await self._reset()
            self._prepare(folder)
        self._send_notices(s)
        if self._at("STOP").exists():
            return 0.5
        root = Path(s.root) if s.root else folder
        blocked: set[str] = set()
        for file in sorted(p for p in self._at("queue").iterdir() if p.suffix == ".json" and p.is_file() and not p.is_symlink()):
            queued = int(file.stat().st_mtime * 1000)
            if now_ms() - queued <= 300:
                continue  # 書きかけを読まないよう、少し置く
            rid = file.stem
            if not ID_RE.fullmatch(rid):
                self._reject(file, "", "", f"file name '{rid}' is not a valid id (^[a-z0-9][a-z0-9-]{{0,63}}$)", answer=False)
                continue
            conversation = self.claims.get(rid) or self._recent(folder)
            if self._at("done", f"{rid}.result.json").exists() or self._at("active", f"{rid}.json").exists():
                why = f"id {rid} was already used; choose a new id"
                self._reject(file, rid, "", why, answer=False)
                self._notice(conversation, "", f"[dispatch] request {rid} rejected: {why}")
                continue
            try:
                q = load(file.read_text(encoding="utf-8"))
            except TypeError as exc:
                self._reject(file, rid, "", str(exc))
                continue
            except (ValueError, RecursionError) as exc:
                if now_ms() - queued >= 5000:
                    self._reject(file, rid, "", f"invalid JSON: {exc}")
                continue
            why = problem(q, rid, folder, root)
            # フックのない CLI では依頼元が分からない。任された側からの依頼かもしれないので、応答中は断る
            unknown = rid not in self.claims and self.task is not None and self.task[0] in self.e.turns
            if not why and q.kind == "task" and (unknown or self.is_task(conversation)):
                why = "a delegated task cannot delegate further"
            if why:
                self._reject(file, rid, q.kind, why)
                continue
            # run と task は会話ごとに順番を守る。ほかは待っている run を追い越せる
            ordered = q.kind in ("run", "task")
            if ordered and (conversation in blocked or not self._can_start(q, conversation, s.max_parallel)):
                blocked.add(conversation)
                continue
            if s.approve and q.kind in ASKED:
                answer = self._approved(q, conversation)
                if answer is None:
                    blocked.add(conversation)
                    continue
                if not answer:
                    self._reject(file, rid, q.kind, "not approved by the user")
                    continue
            file.replace(self._at("active", f"{rid}.json"))
            self.claims.pop(rid, None)
            if q.kind in ASKED:
                self.e.store.audit(conversation, self._provider(conversation), "command", f"{rid} {q.kind} {q.name} {(q.script or q.task or q.text)[:500]}".strip())
            if ordered:
                if not q.parallel:
                    blocked.add(conversation)
                self.running[rid] = Running(conversation, q.kind == "task", q.parallel)
                self._event(event="start", id=rid, kind=q.kind)
                self.e.spawn(self._execute(q, conversation, queued, folder, root))
            else:
                at = now_ms()
                d, text = await self._immediate(q, conversation, folder, root)
                self._at("done", f"{rid}.stdout.txt").write_text(text, encoding="utf-8")
                self._finish(rid, q.kind, at, d)
        return 0.1

    def _can_start(self, q: Request, conversation: str, limit: int) -> bool:
        if q.kind == "task" and any(r.task for r in self.running.values()):
            return False
        mine = [r for r in self.running.values() if r.conversation == conversation]
        return not mine or (q.parallel and all(r.parallel for r in mine) and len(self.running) < limit)

    async def _execute(self, q: Request, conversation: str, queued: int, folder: Path, root: Path) -> None:
        started = now_ms()
        run = self.running[q.id]
        try:
            try:
                work = self._run_script if q.kind == "run" else self._run_task
                d = await work(q, run, folder, root)
            except (OSError, ValueError, NotFound) as exc:
                d = Done("error", summary=str(exc))
            except asyncio.CancelledError:
                self._finish(q.id, q.kind, started, Done("error", summary="stopped because the server was closed"))
                raise
            self._finish(q.id, q.kind, started, d)
        finally:
            self.running.pop(q.id, None)
        s = self.settings
        if self.enabled and s.notify and now_ms() - queued >= s.notify_after_sec * 1000:
            code = "" if d.code is None else d.code
            self._notice(conversation, q.id, f"[dispatch] {q.id} finished: status={d.status} exit={code}. Read .handoff/done/{q.id}.result.json and continue.")

    # ---- 知らせ ----

    def _notice(self, conversation: str, rid: str, text: str) -> None:
        if rid in self.seen:
            self.seen.discard(rid)
        elif conversation and not self.is_task(conversation):
            self.notices.append((conversation, rid, text))

    def _send_notices(self, s: CommandSettings) -> None:
        """応答中でない会話に、たまった知らせをまとめて送る。"""
        from llm_router.chat.engine import SendOptions

        for cid in dict.fromkeys(n[0] for n in self.notices) if s.notify else ():
            # 利用者が端末で入力している間は待つ
            if cid in self.e.turns or any(r.conversation == cid and self.e.backend.is_user_typing(r.pane) for r in self.e.panes.residents.values()):
                continue
            text = " / ".join(n[2] for n in self.notices if n[0] == cid)
            self.notices = [n for n in self.notices if n[0] != cid]
            with suppress(NotFound, ValueError):
                self.e.send(cid, text, [], SendOptions())

    def _recent(self, folder: Path) -> str:
        """このフォルダで最後に使った会話(作業を任せるための会話は除く)。"""
        mine = [r for r in self.e.panes.residents.values() if r.owner == self.e.place.owner and r.gate and r.conversation and not self.is_task(r.conversation)]
        for r in sorted(mine, key=lambda r: r.last_used, reverse=True):
            with suppress(NotFound):
                if self.offers(self.e._cwd(self.e.store.conversation(r.conversation or ""))):
                    return r.conversation or ""
        return ""

    def _provider(self, conversation: str) -> str:
        """会話で最後に答えたサービス。まだなければ、会話で指定したもの。"""
        try:
            last = next((m["provider"] for m in reversed(self.e.store.messages(conversation)) if m["role"] == "assistant" and m["provider"]), "")
            return last or self.e.store.conversation(conversation)["provider"]
        except NotFound:
            return ""

    # ---- 実行 ----

    def _env(self, rid: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV}
        env |= self.e.relay.env(self.e.settings.proxy)
        return {"LANG": "C.UTF-8", **env, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "CCWORK_REQUEST_ID": rid}

    async def _run_script(self, q: Request, run: Running, folder: Path, root: Path) -> Done:
        limit = number(q.timeout, 300, 1, 3600) or 300
        user, wrap, state, place = (self._at("active", q.id + x) for x in (".user.sh", ".wrap.sh", ".state", ".cwd"))
        cwd = resolve_cwd(q.cwd, folder, root) if q.cwd else None
        if q.cwd and cwd is None:
            raise ValueError("cwd is outside the allowed folder")
        bash = shutil.which("bash")
        if not bash:
            raise ValueError("bash was not found")
        at = {k: shlex.quote(str(p)) for k, p in (("state", state), ("place", place), ("user", user))}
        user.write_text(q.script, encoding="utf-8")
        _write(state, self.shells.get(run.conversation, ""), private=True)
        wrap.write_text(
            f"""__ccw_state={at["state"]}
. "$__ccw_state"
rm -f "$__ccw_state"
{f"cd {shlex.quote(str(cwd))} || exit 97" if cwd else ""}
__ccw_save() {{ __ccw_rc=$?; trap - EXIT; pwd > {at["place"]}; ( umask 077; {{ printf 'cd %q\\n' "$PWD"; export -p | grep -v -E '^declare -x (PWD|OLDPWD|SHLVL|_|BASHOPTS|SHELLOPTS|BASH_[A-Z_]*|(CCWORK|LLM_ROUTER)_[A-Z_]*)(=|$)'; }} > "$__ccw_state" ); exit $__ccw_rc; }}
trap __ccw_save EXIT
trap 'exit 143' TERM
. {at["user"]}
""",
            encoding="utf-8",
        )
        proc = None
        asked = False
        try:
            with self._at("done", f"{q.id}.stdout.txt").open("wb") as out, self._at("done", f"{q.id}.stderr.txt").open("wb") as err:
                proc = await asyncio.create_subprocess_exec(
                    bash, "--noprofile", "--norc", str(wrap), cwd=folder, env=self._env(q.id), stdin=asyncio.subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True,
                )  # fmt: skip
            ended, cancelled = asyncio.create_task(proc.wait()), asyncio.create_task(run.cancel.wait())
            await asyncio.wait({ended, cancelled}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
            cancelled.cancel()
            if not ended.done():
                asked = True
                _kill(proc.pid, signal.SIGTERM)
                await asyncio.wait({ended}, timeout=5)
                _kill(proc.pid, signal.SIGKILL)
            code = await ended
        finally:
            if proc:
                # 裏で動かしたままのプロセスを残さない
                _kill(proc.pid, signal.SIGKILL)
            after = place.read_text(encoding="utf-8").strip() if place.exists() else ""
            if after and state.exists():
                self.shells[run.conversation] = state.read_text(encoding="utf-8")
            for p in (user, wrap, state, place):
                p.unlink(missing_ok=True)
        extra = {"shell": "bash", "cwd_after": after}
        if run.cancel.is_set():
            return Done("error", summary="stopped because the server or the conversation was closed", extra=extra)
        if asked:
            return Done("timeout", 124, f"no result within {limit} s", extra)
        return Done("failed" if code else "done", code, extra=extra)

    async def _run_task(self, q: Request, run: Running, folder: Path, root: Path) -> Done:
        """別のサービスの会話に任せる。様子は会話の一覧から見られ、承認もそこで行う。"""
        from llm_router.chat.engine import SendOptions

        e = self.e
        ready = [p["id"] for p in e.statuses() if p["state"] == "ready" and e.adapter(p["id"])]
        source = self._provider(run.conversation)
        if want := self.settings.task_provider:
            to = want if want in ready else ""
        else:
            to = next((p for p in ready if p != source), ready[0] if ready else "")
        if not to:
            return Done("failed", 1, "作業を任せられるサービスがありません")
        cid, count = self.task or ("", TASK_ROTATE)
        with suppress(NotFound):
            if count >= TASK_ROTATE or e.store.conversation(cid)["provider"] != to:
                cid = ""
        if not cid:
            c = e.store.create_conversation("任された作業", "")
            c["provider"] = to
            e.store.save_conversation(c)
            e.emit("conversations")
            cid, count = c["id"], 0
        self.task = (cid, count + 1)
        place = resolve_cwd(q.cwd, folder, root) if q.cwd else None
        text = (
            f"[dispatch] 依頼 {q.id}(ほかの LLM から任された作業)\n\n{q.task}\n" + (f"\n作業する場所: {place}" if place else "") + "\n\n"
            "質問はせずに最後まで進め、分からない点は自分で判断して、その判断も書いてください。\n"
            "最後に日本語で結果を要約し、最後の行に、できたら RESULT: done、できなければ RESULT: failed と書いてください。"
        )
        limit = (number(q.timeout, 300, 1, 3600) or 300) + TASK_GRACE
        end = time.monotonic() + limit
        while cid in e.turns and time.monotonic() < end and not run.cancel.is_set():
            await asyncio.sleep(0.05)
        user = e.send(cid, text, [], SendOptions())
        stopped = 0.0
        while cid in e.turns:
            if not stopped and (run.cancel.is_set() or time.monotonic() > end):
                e.stop_turn(cid)
                stopped = time.monotonic()
            if stopped and time.monotonic() - stopped > 15:
                await e.panes.close_where(lambda r: r.owner == e.place.owner and r.conversation == cid)
                break
            await asyncio.sleep(0.05)
        reply = next((m for m in e.store.messages(cid) if m["role"] == "assistant" and m["seq"] > user["seq"]), None)
        answer = reply["content"] if reply else ""
        self._at("done", f"{q.id}.stdout.txt").write_text(answer, encoding="utf-8")
        if stopped:
            return Done("timeout", None, f"no result within {limit} s; the task was interrupted")
        lines = answer.splitlines()
        marks = [x.strip().strip("*`").strip() for x in lines]
        failed = reply is None or reply["status"] != "done" or "RESULT: failed" in marks[-6:]
        summary = "\n".join(x for x, m in zip(lines, marks, strict=True) if m not in ("RESULT: done", "RESULT: failed")).strip()
        return Done("failed" if failed else "done", int(failed), summary)

    # ---- すぐに終わる操作 ----

    async def _immediate(self, q: Request, conversation: str, folder: Path, root: Path) -> tuple[Done, str]:
        backend, pane = self.e.backend, f"job-{q.name}"

        def ok(text: str) -> tuple[Done, str]:
            return Done("done", 0), text

        def bad(text: str) -> tuple[Done, str]:
            return Done("failed", 1, text), text

        def exited(name: str) -> str:
            f = self._at("jobs", f"{name}.exit")
            if f.is_file():
                return f.read_text(encoding="utf-8").strip()
            return "" if backend.is_alive(f"job-{name}") else "?"

        async def shown(lines: int) -> str:
            code = exited(q.name)
            text = "\n".join((await backend.transcript(pane)).rstrip().splitlines()[-lines:])
            return text + (f"\n[job {q.name} exited with code {code}]" if code else "")

        # 利用者が画面で閉じたジョブは忘れる
        self.jobs = {j for j in self.jobs if f"job-{j}" in self.e.shells}
        known = q.name in self.jobs
        if q.kind == "reset-shell":
            self.shells.pop(conversation, None)
            return ok("shell state cleared (cwd and exported variables reset)")
        if q.kind == "jobs":
            rows = [f"{j}\t" + (f"exited({c})" if (c := exited(j)) else "running") for j in sorted(self.jobs)]
            return ok("name\tstate\n" + "\n".join(rows) if rows else "no jobs")
        if q.kind == "job":
            if known:
                return bad(f"job {q.name} already exists (kill it first or use another name)")
            cwd = resolve_cwd(q.cwd, folder, root) if q.cwd else folder
            script, code = self._at("jobs", f"{q.name}.sh"), self._at("jobs", f"{q.name}.exit")
            script.write_text(q.script, encoding="utf-8")
            code.unlink(missing_ok=True)
            # Ctrl+C はジョブだけに届かせ、終わったあとも画面を読めるようにしておく
            keep = 'trap : INT; bash --noprofile --norc "$1"; echo $? > "$2.tmp"; mv "$2.tmp" "$2"; while :; do sleep 3600; done'
            try:
                await self.e.open_job(q.name, ["bash", "--noprofile", "--norc", "-c", keep, "job", str(script), str(code)], {**self._env(q.id), "CCWORK_JOB": q.name}, str(cwd or folder))
            except (OSError, ValueError, RuntimeError) as exc:
                return Done("error", None, str(exc)), ""
            self.jobs.add(q.name)
            await asyncio.sleep(1.5)
            return ok(f"started job {q.name}\n--- screen ---\n{await shown(40)}")
        if q.kind == "kill":
            if not known:
                return ok(f"job {q.name} was not running")
            last = await shown(100)
            await self.e.close_pane(pane)
            self.jobs.discard(q.name)
            return ok(f"killed job {q.name}\n--- last screen ---\n{last}")
        if not known:
            return bad(f"job {q.name} is not running")
        if q.kind == "screen":
            return ok(await shown(min(number(q.lines, 200, 1, 10**9) or 200, 5000)))
        if exited(q.name):
            return bad(f"job {q.name} has already exited")
        data = q.text.encode() + b"".join(key_bytes(k) or b"" for k in q.keys) + (b"\r" if q.enter else b"")
        await backend.send_raw(pane, data)
        wait = number(q.wait, 1000, 0, 10**9)
        await asyncio.sleep(min(1000 if wait is None else wait, 30_000) / 1000)
        return ok(f"sent to job {q.name}\n--- screen ---\n{await shown(100)}")
