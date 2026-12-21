"""Abstract session backend protocol for persistent interactive LLM CLI sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol


class SessionBackend(Protocol):
    async def start(
        self,
        provider: str,
        command: list[str],
        env: dict[str, str],
        cwd: str,
    ) -> None:
        """Start or attach to a persistent interactive session for the provider."""
        ...

    async def stop(self, provider: str) -> None:
        """Terminate the session for the provider."""
        ...

    async def stop_all(self) -> None:
        """Terminate all managed sessions."""
        ...

    async def send_input(self, provider: str, text: str, submit: bool = True) -> None:
        """Send text input to the provider session."""
        ...

    async def send_raw(self, provider: str, data: bytes) -> None:
        """Send raw bytes (e.g., terminal keystrokes from xterm.js) to the session."""
        ...

    async def read_screen(self, provider: str) -> str:
        """Return cleaned plain-text representation of the current terminal screen."""
        ...

    async def read_recent_output(self, provider: str, max_bytes: int = 16384) -> str:
        """Return recent cleaned output text from the session ring buffer."""
        ...

    def subscribe_output(self, provider: str) -> AsyncIterator[bytes]:
        """Subscribe to raw PTY output bytes for live streaming (e.g., WebSocket)."""
        ...

    async def resize(self, provider: str, cols: int, rows: int) -> None:
        """Resize the virtual terminal window."""
        ...

    def is_alive(self, provider: str) -> bool:
        """Return True if the underlying CLI process is alive."""
        ...

    def get_exit_code(self, provider: str) -> int | None:
        """Return process exit code if exited, else None."""
        ...
