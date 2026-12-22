"""TmuxBackend: Optional session backend when tmux is installed on the host/container."""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

from llm_router.sessions.pty_backend import KEY_RE, PRIVATE_ENV, strip_ansi
from llm_router.sessions.text import strip_terminal_replies

logger = logging.getLogger(__name__)


class TmuxBackend:
    """Optional tmux-backed persistent session manager (requires tmux binary)."""

    def __init__(self, state_dir: Path, session_name: str = "llm-router") -> None:
        self._tmux_bin = shutil.which("tmux")
        if not self._tmux_bin:
            raise RuntimeError(
                "SESSION_BACKEND=tmux was requested, but 'tmux' is not installed. "
                "Install tmux or use the default SESSION_BACKEND=pty."
            )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session_name):
            raise ValueError(f"Invalid tmux session name: {session_name!r}")
        self._session_name = session_name
        self._logs_dir = state_dir.resolve() / "logs"
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._started: set[str] = set()

    def _safe_provider_name(self, provider: str) -> str:
        if not KEY_RE.fullmatch(provider):
            raise ValueError(f"Invalid provider identifier: {provider!r}")
        return provider

    async def _run_tmux(self, *args: str, check: bool = True, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        assert self._tmux_bin is not None
        proc = await asyncio.to_thread(
            subprocess.run,
            [self._tmux_bin, *args],
            capture_output=True,
            text=True,
            input=stdin,
            check=False,
        )
        if check and proc.returncode != 0:
            raise RuntimeError(f"tmux {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc

    async def _session_exists(self) -> bool:
        res = await self._run_tmux("has-session", "-t", self._session_name, check=False)
        return res.returncode == 0

    async def _window_exists(self, provider: str) -> bool:
        res = await self._run_tmux(
            "list-windows", "-t", self._session_name, "-F", "#{window_name}", check=False
        )
        if res.returncode != 0:
            return False
        return provider in res.stdout.splitlines()

    async def start(
        self,
        provider: str,
        command: list[str],
        env: dict[str, str],
        cwd: str,
    ) -> None:
        name = self._safe_provider_name(provider)
        if not command:
            raise ValueError("command must not be empty")

        if await self._window_exists(name):
            self._started.add(name)
            return

        # Build safe env prefix + command using shlex.quote
        env_args = [f"{k}={shlex.quote(v)}" for k, v in env.items() if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)]
        unset = [x for k in PRIVATE_ENV for x in ("-u", k)]
        # exec で置き換え、CLI が終わればウィンドウも閉じる(依頼文がシェルに届かない)
        cmd_str = " ".join(["exec", "env", *unset, *env_args, *[shlex.quote(c) for c in command]])

        log_path = self._logs_dir / f"{name}.log"
        log_path.write_bytes(b"")
        log_path.chmod(0o600)
        target = f"{self._session_name}:{name}"
        # 1 回の呼び出しにまとめ、起動直後の出力も記録に残す(貼り付けに対応するかをここから知る)
        pipe = ["pipe-pane", "-o", "-t", target, f"cat >> {shlex.quote(str(log_path))}"]
        if not await self._session_exists():
            size = ["-x", "120", "-y", "40"]
            await self._run_tmux("new-session", "-d", *size, "-s", self._session_name, "-n", name, "-c", cwd, cmd_str, ";", *pipe)
            await self._run_tmux("set-option", "-t", self._session_name, "default-size", "120x40", check=False)
            await self._run_tmux("set-option", "-t", self._session_name, "allow-rename", "off", check=False)
        else:
            await self._run_tmux("new-window", "-d", "-t", self._session_name, "-n", name, "-c", cwd, cmd_str, ";", *pipe)
        self._started.add(name)
        logger.info("Started TmuxBackend window %s:%s", self._session_name, name)

    async def stop(self, provider: str) -> None:
        name = self._safe_provider_name(provider)
        if await self._window_exists(name):
            await self._run_tmux("kill-window", "-t", f"{self._session_name}:{name}", check=False)
        self._started.discard(name)

    async def stop_all(self) -> None:
        if await self._session_exists():
            await self._run_tmux("kill-session", "-t", self._session_name, check=False)
        self._started.clear()

    async def send_input(self, provider: str, text: str, submit: bool = True) -> None:
        name = self._safe_provider_name(provider)
        target = f"{self._session_name}:{name}"
        await self._run_tmux("send-keys", "-t", target, "-l", text)
        if submit:
            await self._run_tmux("send-keys", "-t", target, "Enter")

    def accepts_paste(self, provider: str) -> bool:
        path = self._logs_dir / f"{self._safe_provider_name(provider)}.log"
        try:
            data = path.read_bytes()
        except OSError:
            return False
        return data.rfind(b"\x1b[?2004h") > data.rfind(b"\x1b[?2004l")

    async def paste(self, provider: str, text: str) -> None:
        """tmux のバッファ経由で貼り付ける。貼り付けに対応した CLI には 1 回の貼り付けとして届く。"""
        name = self._safe_provider_name(provider)
        if not self.accepts_paste(name):
            text = " ".join(text.split("\n"))
        buffer = f"lr-{name}"
        await self._run_tmux("load-buffer", "-b", buffer, "-", stdin=text)
        await self._run_tmux("paste-buffer", "-p", "-r", "-d", "-b", buffer, "-t", f"{self._session_name}:{name}")

    async def user_input(self, provider: str, data: bytes) -> None:
        await self.send_raw(provider, strip_terminal_replies(data))

    def is_user_typing(self, provider: str) -> bool:
        return False  # tmux attach での入力は知りようがない

    async def transcript(self, provider: str) -> str:
        name = self._safe_provider_name(provider)
        res = await self._run_tmux("capture-pane", "-p", "-S", "-5000", "-t", f"{self._session_name}:{name}", check=False)
        return res.stdout.rstrip()

    async def send_raw(self, provider: str, data: bytes) -> None:
        if not data:
            return
        text = data.decode("utf-8", errors="replace")
        if any(b < 0x20 or b == 0x7F for b in data) and text not in ("\r", "\n"):
            # 矢印や Esc などは、解釈されないよう 1 バイトずつ渡す
            name = self._safe_provider_name(provider)
            await self._run_tmux("send-keys", "-t", f"{self._session_name}:{name}", "-H", *(f"{b:02x}" for b in data))
            return
        if text == "\r" or text == "\n":
            await self.send_input(provider, "", submit=True)
        else:
            await self.send_input(provider, text, submit=False)

    async def read_screen(self, provider: str) -> str:
        name = self._safe_provider_name(provider)
        res = await self._run_tmux(
            "capture-pane", "-p", "-t", f"{self._session_name}:{name}", check=False
        )
        return strip_ansi(res.stdout).rstrip()

    async def read_recent_output(self, provider: str, max_bytes: int = 16384) -> str:
        name = self._safe_provider_name(provider)
        res = await self._run_tmux(
            "capture-pane", "-p", "-S", "-200", "-t", f"{self._session_name}:{name}", check=False
        )
        text = strip_ansi(res.stdout)
        return text[-max_bytes:]

    async def subscribe_output(self, provider: str) -> AsyncIterator[bytes]:
        name = self._safe_provider_name(provider)
        last = ""
        while await self._window_exists(name):
            res = await self._run_tmux("capture-pane", "-e", "-p", "-t", f"{self._session_name}:{name}", check=False)
            cur = res.stdout.rstrip()
            if cur != last:
                yield ("\x1b[H\x1b[2J" + cur.replace("\n", "\r\n")).encode("utf-8")
                last = cur
            await asyncio.sleep(0.5)

    async def resize(self, provider: str, cols: int, rows: int) -> None:
        name = self._safe_provider_name(provider)
        await self._run_tmux(
            "resize-window", "-t", f"{self._session_name}:{name}", "-x", str(cols), "-y", str(rows),
            check=False,
        )

    def is_alive(self, provider: str) -> bool:
        name = self._safe_provider_name(provider)
        if name not in self._started or not self._tmux_bin:
            return False
        res = subprocess.run(
            [self._tmux_bin, "list-windows", "-t", self._session_name, "-F", "#{window_name}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0 and name in res.stdout.splitlines()

    def get_exit_code(self, provider: str) -> int | None:
        return None if self.is_alive(provider) else 0
