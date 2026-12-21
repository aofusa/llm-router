"""Unit tests for FEAT-002: NativePtyBackend and Unix socket attach."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from llm_router.sessions.pty_backend import NativePtyBackend, strip_ansi

MOCK_REPL = """
import sys
count = 0
print("MOCK_READY>", flush=True)
for line in sys.stdin:
    line = line.strip()
    if line == "exit":
        break
    count += 1
    print(f"\\x1b[32mTURN {count}: {line}\\x1b[0m", flush=True)
    print("MOCK_READY>", flush=True)
"""


def test_strip_ansi() -> None:
    assert strip_ansi("\x1b[32mhello\x1b[0m world") == "hello world"


@pytest.mark.asyncio
async def test_native_pty_persistent_multi_turn_and_socket_attach(tmp_path: Path) -> None:
    backend = NativePtyBackend(state_dir=tmp_path / "state")
    try:
        await backend.start(
            provider="claude",
            command=[sys.executable, "-u", "-c", MOCK_REPL],
            env={},
            cwd=str(tmp_path),
        )
        assert backend.is_alive("claude")

        # Wait for initial ready prompt
        for _ in range(40):
            if "MOCK_READY>" in await backend.read_screen("claude"):
                break
            await asyncio.sleep(0.05)
        assert "MOCK_READY>" in await backend.read_screen("claude")

        # Turn 1
        await backend.send_input("claude", "first message")
        for _ in range(40):
            if "TURN 1: first message" in await backend.read_screen("claude"):
                break
            await asyncio.sleep(0.05)
        screen = await backend.read_screen("claude")
        assert "TURN 1: first message" in screen
        assert "\x1b[" not in screen

        # Turn 2 verifies persistent state (count == 2)
        await backend.send_input("claude", "second message")
        for _ in range(40):
            if "TURN 2: second message" in await backend.read_screen("claude"):
                break
            await asyncio.sleep(0.05)
        assert "TURN 2: second message" in await backend.read_screen("claude")

        # Verify Unix Domain Socket attach works
        sock_path = backend.get_socket_path("claude")
        assert sock_path.exists()
        reader, writer = await asyncio.open_unix_connection(str(sock_path))
        writer.write(b"via socket\r")
        await writer.drain()
        received = b""
        for _ in range(40):
            try:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=0.1)
                received += chunk
                if b"TURN 3: via socket" in received:
                    break
            except asyncio.TimeoutError:
                pass
        writer.close()
        await writer.wait_closed()
        assert b"TURN 3: via socket" in received

        await backend.resize("claude", 100, 30)
    finally:
        await backend.stop_all()
        assert not backend.is_alive("claude")
