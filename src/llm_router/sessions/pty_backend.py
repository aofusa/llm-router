"""NativePtyBackend: Zero-external-dependency PTY session manager using Python stdlib + pyte."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import logging
import os
import pty
import re
import signal
import struct
import subprocess
import tempfile
import termios
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

import pyte

from llm_router.logging_utils import mask_secrets

logger = logging.getLogger(__name__)

ANSI_ESCAPE_RE = re.compile(
    r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1B\\))"
)


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


@dataclass
class _PtyProcess:
    provider: str
    proc: subprocess.Popen[bytes]
    master_fd: int
    screen: pyte.Screen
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
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", provider):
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

        merged_env = os.environ.copy()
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

        screen = pyte.Screen(self._default_cols, self._default_rows)
        stream = pyte.ByteStream(screen)
        log_path = self._logs_dir / f"{name}.log"
        socket_path = self._sockets_dir / f"{name}.sock"
        if len(str(socket_path).encode("utf-8")) > 95:
            short_hash = hashlib.sha256(str(self._sockets_dir).encode("utf-8")).hexdigest()[:8]
            short_dir = Path(tempfile.gettempdir()) / f"lr-{short_hash}"
            short_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(short_dir, 0o700)
            except OSError:
                pass
            socket_path = short_dir / f"{name}.sock"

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
                    writer.write(bytes(sess.raw_ring[-8192:]))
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
                        await self.send_raw(sess.provider, data)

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
                sess.stream.feed(data)
            except Exception:
                pass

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
        import select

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
            sess.socket_server.close()
            try:
                await sess.socket_server.wait_closed()
            except Exception:
                pass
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

    async def send_raw(self, provider: str, data: bytes) -> None:
        name = self._safe_provider_name(provider)
        sess = self._sessions.get(name)
        if not sess or sess.closed or sess.proc.poll() is not None:
            raise RuntimeError(f"Session for provider '{name}' is not running")
        await asyncio.to_thread(os.write, sess.master_fd, data)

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
                yield bytes(sess.raw_ring[-8192:])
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
