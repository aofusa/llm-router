"""NativePtyBackend: Zero-external-dependency PTY session manager using Python stdlib + pyte."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import logging
import os
import pty
import re
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import pyte

from llm_router.logging_utils import mask_secrets
from llm_router.sessions.text import PASTE_CLOSE, PASTE_OPEN, EscapeFilter, strip_terminal_replies

logger = logging.getLogger(__name__)

ANSI_ESCAPE_RE = re.compile(
    r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1B\\))"
)


# LLM が実行するコマンドに渡さない、サーバ自身の秘密
PRIVATE_ENV = ("ROUTER_API_TOKEN", "DATABASE_URL", "SLACK_BOT_TOKEN", "NOTION_API_TOKEN")
KEY_RE = re.compile(r"[a-z0-9_-]{1,64}")
_BRACKETED = 2004 << 5
_COLORS = {"black": 0, "red": 1, "green": 2, "brown": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7}


def short_socket_path(directory: Path, filename: str) -> Path:
    """Unix ソケットの長さの上限を超える場所なら、自分専用の短い一時フォルダに置く。"""
    path = directory / filename
    if len(str(path).encode("utf-8")) <= 95:
        return path
    digest = hashlib.sha256(str(directory).encode("utf-8")).hexdigest()[:8]
    short = Path(tempfile.gettempdir()) / f"lr-{os.getuid()}-{digest}"
    short.mkdir(mode=0o700, exist_ok=True)
    st = short.lstat()
    if st.st_uid != os.getuid() or short.is_symlink():
        raise RuntimeError(f"{short} is not owned by this user")
    short.chmod(0o700)
    return short / filename


def _line_text(line: dict[int, pyte.screens.Char], cols: int) -> str:
    # 全角文字の右半分は空文字で入っている
    return "".join(line[x].data for x in range(cols)).rstrip()


def _line_ansi(line: dict[int, pyte.screens.Char], cols: int) -> str:
    out, last = [], ""
    for x in range(cols):
        c = line[x]
        codes = ["0"]
        codes += [code for on, code in ((c.bold, "1"), (c.italics, "3"), (c.underscore, "4"), (c.reverse, "7")) if on]
        for color, base in ((c.fg, 30), (c.bg, 40)):
            name = color.removeprefix("bright")
            if name in _COLORS:
                codes.append(str(base + _COLORS[name] + (60 if color != name else 0)))
            elif re.fullmatch(r"[0-9a-f]{6}", color):
                codes.append(f"{base + 8};2;" + ";".join(str(int(color[i : i + 2], 16)) for i in (0, 2, 4)))
        style = ";".join(codes)
        if style != last:
            out.append(f"\x1b[{style}m")
            last = style
        out.append(c.data)
    return "".join(out).rstrip() + "\x1b[0m"


class _Screen(pyte.HistoryScreen):
    """流れて消えた行を、文字列としても覚えておく(読み取りのたびに組み立て直さない)。"""

    def reset(self) -> None:
        super().reset()
        self.past: deque[str] = deque(maxlen=5000)

    def index(self) -> None:
        top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
        if self.cursor.y == bottom:
            self.past.append(_line_text(self.buffer[top], self.columns))
        super().index()

    def resize(self, lines: int | None = None, columns: int | None = None) -> None:
        """縮めるときは、下の空きを先に使い、あふれた上の行は流れた行として残す(pyte は上から捨てる)。"""
        rows = lines or self.lines
        if rows < self.lines:
            self.margins = None
            while self.cursor.y >= rows:
                y, self.cursor.y = self.cursor.y, self.lines - 1
                self.index()
                self.cursor.y = y - 1
            for y in range(rows, self.lines):
                self.buffer.pop(y, None)
            self.lines = rows
        super().resize(rows, columns)

    def erase_in_display(self, how: int = 0, *args: object, **kwargs: object) -> None:
        super().erase_in_display(how, *args, **kwargs)
        if how == 3:
            self.past.clear()


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


@dataclass
class _PtyProcess:
    provider: str
    proc: subprocess.Popen[bytes]
    master_fd: int
    screen: _Screen
    stream: pyte.ByteStream
    log_path: Path
    socket_path: Path
    max_buffer_bytes: int
    raw_ring: bytearray = field(default_factory=bytearray)
    subscribers: set[asyncio.Queue[bytes]] = field(default_factory=set)
    reader_task: asyncio.Task[None] | None = None
    socket_server: asyncio.AbstractServer | None = None
    last_output_time: float = 0.0
    closed: bool = False
    filter: EscapeFilter = field(default_factory=EscapeFilter)
    typing: bool = False
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class NativePtyBackend:
    """Manages persistent interactive CLI sessions directly via POSIX PTYs."""

    def __init__(
        self,
        state_dir: Path,
        max_buffer_bytes: int = 524288,
        cols: int = 120,
        rows: int = 40,
    ) -> None:
        self._state_dir = state_dir.resolve()
        self._logs_dir = self._state_dir / "logs"
        self._sockets_dir = self._state_dir / "sockets"
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._sockets_dir.mkdir(parents=True, exist_ok=True)
        self._max_buffer_bytes = max_buffer_bytes
        self._default_cols = cols
        self._default_rows = rows
        self._sessions: dict[str, _PtyProcess] = {}

    def _safe_provider_name(self, provider: str) -> str:
        if not KEY_RE.fullmatch(provider):
            raise ValueError(f"Invalid provider identifier: {provider!r}")
        return provider

    async def start(
        self,
        provider: str,
        command: list[str],
        env: dict[str, str],
        cwd: str,
    ) -> None:
        name = self._safe_provider_name(provider)
        if name in self._sessions and self.is_alive(name):
            return
        if name in self._sessions:
            await self.stop(name)

        if not command:
            raise ValueError("command must not be empty")

        master_fd, slave_fd = pty.openpty()
        self._set_winsize(master_fd, self._default_cols, self._default_rows)

        merged_env = {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV}
        merged_env.update(env)
        merged_env.setdefault("TERM", "xterm-256color")
        merged_env.setdefault("COLUMNS", str(self._default_cols))
        merged_env.setdefault("LINES", str(self._default_rows))

        try:
            proc = subprocess.Popen(
                command,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=cwd,
                env=merged_env,
                close_fds=True,
                start_new_session=True,
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass

        # Set non-blocking mode on master_fd
        flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
        fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        screen = _Screen(self._default_cols, self._default_rows, history=5000)
        stream = pyte.ByteStream(screen)
        log_path = self._logs_dir / f"{name}.log"
        socket_path = short_socket_path(self._sockets_dir, f"{name}.sock")

        sess = _PtyProcess(
            provider=name,
            proc=proc,
            master_fd=master_fd,
            screen=screen,
            stream=stream,
            log_path=log_path,
            socket_path=socket_path,
            max_buffer_bytes=self._max_buffer_bytes,
            last_output_time=asyncio.get_running_loop().time(),
        )
        # CLI が端末に投げる問い合わせ(カーソル位置など)に、画面を開いていなくても答える
        screen.write_process_input = lambda text: self._write_now(sess, text.encode("utf-8"))
        self._sessions[name] = sess

        sess.reader_task = asyncio.create_task(self._read_loop(sess), name=f"pty-read-{name}")
        await self._start_unix_socket(sess)
        logger.info("Started NativePtyBackend session for provider=%s pid=%d", name, proc.pid)

    async def _start_unix_socket(self, sess: _PtyProcess) -> None:
        if sess.socket_path.exists():
            try:
                sess.socket_path.unlink()
            except OSError:
                pass

        async def handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
            sess.subscribers.add(q)
            try:
                # Replay recent ring buffer slice for immediate context on attach
                if sess.raw_ring:
                    writer.write(self._replay(sess))
                    await writer.drain()

                async def pump_out() -> None:
                    while True:
                        chunk = await q.get()
                        if not chunk:
                            break
                        writer.write(chunk)
                        await writer.drain()

                async def pump_in() -> None:
                    while True:
                        data = await reader.read(4096)
                        if not data:
                            break
                        await self.user_input(sess.provider, data)

                out_task = asyncio.create_task(pump_out())
                in_task = asyncio.create_task(pump_in())
                done, pending = await asyncio.wait(
                    {out_task, in_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for t in pending:
                    t.cancel()
            except (ConnectionError, asyncio.CancelledError, OSError):
                pass
            finally:
                sess.subscribers.discard(q)
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        try:
            sess.socket_server = await asyncio.start_unix_server(
                handle_client, path=str(sess.socket_path)
            )
            os.chmod(sess.socket_path, 0o600)
        except OSError as exc:
            logger.warning("Unix attach socket unavailable for %s: %s", sess.provider, exc)

    async def _read_loop(self, sess: _PtyProcess) -> None:
        loop = asyncio.get_running_loop()
        while not sess.closed:
            try:
                data = await asyncio.to_thread(self._read_blocking, sess.master_fd)
            except OSError:
                break
            if not data:
                if sess.proc.poll() is not None:
                    break
                await asyncio.sleep(0.02)
                continue

            sess.last_output_time = loop.time()
            try:
                sess.stream.feed(sess.filter.feed(data))
            except Exception as exc:
                logger.debug("screen emulation error: %s", exc)

            sess.raw_ring.extend(data)
            if len(sess.raw_ring) > sess.max_buffer_bytes:
                del sess.raw_ring[: len(sess.raw_ring) - sess.max_buffer_bytes]

            # Persist masked text log
            try:
                decoded = mask_secrets(strip_ansi(data.decode("utf-8", errors="replace")))
                with sess.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(decoded)
            except OSError:
                pass

            # Fan-out to live subscribers
            for q in list(sess.subscribers):
                try:
                    q.put_nowait(data)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(data)
                    except Exception:
                        pass

        # Signal EOF to subscribers
        for q in list(sess.subscribers):
            try:
                q.put_nowait(b"")
            except asyncio.QueueFull:
                pass

    @staticmethod
    def _read_blocking(fd: int) -> bytes:
        rlist, _, _ = select.select([fd], [], [], 0.2)
        if not rlist:
            return b""
        try:
            return os.read(fd, 4096)
        except BlockingIOError:
            return b""
        except OSError:
            return b""

    async def stop(self, provider: str) -> None:
        name = self._safe_provider_name(provider)
        sess = self._sessions.pop(name, None)
        if not sess:
            return
        sess.closed = True

        if sess.socket_server is not None:
            # つないでいる端末が残っていても待たない(wait_closed は全員が離れるまで戻らない)
            sess.socket_server.close()
        if sess.socket_path.exists():
            try:
                sess.socket_path.unlink()
            except OSError:
                pass

        if sess.proc.poll() is None:
            try:
                os.killpg(sess.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.to_thread(sess.proc.wait, 3.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(sess.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        try:
            os.close(sess.master_fd)
        except OSError:
            pass

        if sess.reader_task is not None and not sess.reader_task.done():
            sess.reader_task.cancel()
            try:
                await sess.reader_task
            except asyncio.CancelledError:
                pass

    async def stop_all(self) -> None:
        for name in list(self._sessions.keys()):
            await self.stop(name)

    async def send_input(self, provider: str, text: str, submit: bool = True) -> None:
        payload = text.encode("utf-8")
        if submit:
            payload += b"\r"
        await self.send_raw(provider, payload)

    def accepts_paste(self, provider: str) -> bool:
        sess = self._sessions.get(self._safe_provider_name(provider))
        return bool(sess and _BRACKETED in sess.screen.mode)

    async def paste(self, provider: str, text: str) -> None:
        """1 回の貼り付けとして渡す。改行で途中送信されない。Enter は送らない。"""
        if self.accepts_paste(provider):
            await self.send_raw(provider, PASTE_OPEN + text.encode("utf-8") + PASTE_CLOSE)
        else:
            # 貼り付けに対応しない CLI では、改行がそのまま送信になってしまう
            await self.send_raw(provider, " ".join(text.split("\n")).encode("utf-8"))

    async def user_input(self, provider: str, data: bytes) -> None:
        """利用者が端末から打った入力。書きかけの間はチャットの送信を待たせる。"""
        data = strip_terminal_replies(data)
        if not data:
            return
        sess = self._sessions.get(self._safe_provider_name(provider))
        if sess:
            if data[-1:] in (b"\r", b"\n", b"\x03", b"\x15") or data == b"\x1b":
                sess.typing = False
            elif not data.startswith(b"\x1b[") or data.startswith(PASTE_OPEN):
                sess.typing = True
        await self.send_raw(provider, data)

    def is_user_typing(self, provider: str) -> bool:
        sess = self._sessions.get(self._safe_provider_name(provider))
        return bool(sess and sess.typing)

    def _write_now(self, sess: _PtyProcess, data: bytes) -> None:
        try:
            os.write(sess.master_fd, data)
        except OSError:
            pass

    @staticmethod
    def _write_all(sess: _PtyProcess, data: bytes) -> None:
        view = memoryview(data)
        while view and not sess.closed:
            if not select.select([], [sess.master_fd], [], 5.0)[1]:
                raise TimeoutError("CLI is not reading its input")
            try:
                view = view[os.write(sess.master_fd, view[:1024]) :]
            except BlockingIOError:
                time.sleep(0.01)

    async def send_raw(self, provider: str, data: bytes) -> None:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess or sess.closed or sess.proc.poll() is not None:
            raise RuntimeError(f"Session for provider '{name}' is not running")
        async with sess.write_lock:
            await asyncio.to_thread(self._write_all, sess, data)

    async def transcript(self, provider: str) -> str:
        """流れて消えた行も含む全文。"""
        sess = self._sessions.get(self._safe_provider_name(provider))
        if not sess:
            return ""
        scr = sess.screen
        return "\n".join([*scr.past, *(_line_text(scr.buffer[y], scr.columns) for y in range(scr.lines))]).rstrip()

    def _replay(self, sess: _PtyProcess) -> bytes:
        """今の画面を描き直すデータ。"""
        scr = sess.screen
        rows = [*scr.history.top, *(scr.buffer[y] for y in range(scr.lines))]
        modes = "\x1b[?2004h" if _BRACKETED in scr.mode else ""
        body = "\r\n".join(_line_ansi(x, scr.columns) for x in rows)
        return f"\x1b[H\x1b[2J\x1b[3J{body}\x1b[{scr.cursor.y + 1};{scr.cursor.x + 1}H{modes}".encode()

    async def read_screen(self, provider: str) -> str:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess:
            return ""
        lines = [line.rstrip() for line in sess.screen.display]
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)

    async def read_recent_output(self, provider: str, max_bytes: int = 16384) -> str:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess:
            return ""
        raw = bytes(sess.raw_ring[-max_bytes:])
        return strip_ansi(raw.decode("utf-8", errors="replace"))

    def get_buffer_length(self, provider: str) -> int:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        return len(sess.raw_ring) if sess else 0

    def get_last_output_time(self, provider: str) -> float:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        return sess.last_output_time if sess else 0.0

    def get_socket_path(self, provider: str) -> Path:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if sess is not None:
            return sess.socket_path
        return self._sockets_dir / f"{name}.sock"

    async def subscribe_output(self, provider: str) -> AsyncIterator[bytes]:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess:
            return
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        sess.subscribers.add(q)
        try:
            if sess.raw_ring:
                yield self._replay(sess)
            while not sess.closed:
                chunk = await q.get()
                if not chunk:
                    break
                yield chunk
        finally:
            sess.subscribers.discard(q)

    async def resize(self, provider: str, cols: int, rows: int) -> None:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess or sess.closed:
            return
        cols = max(20, min(cols, 500))
        rows = max(5, min(rows, 200))
        self._set_winsize(sess.master_fd, cols, rows)
        sess.screen.resize(rows, cols)

    @staticmethod
    def _set_winsize(fd: int, cols: int, rows: int) -> None:
        try:
            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
        except OSError:
            pass

    def is_alive(self, provider: str) -> bool:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        return bool(sess and not sess.closed and sess.proc.poll() is None)

    def get_exit_code(self, provider: str) -> int | None:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess:
            return None
        return sess.proc.poll()
