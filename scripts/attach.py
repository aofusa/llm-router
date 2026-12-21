#!/usr/bin/env python3
"""Debug attach CLI for NativePtyBackend sessions via Unix Domain Socket.

Usage:
    python3.12 scripts/attach.py claude [--state-dir .llm-router]

Press Ctrl+] to detach without terminating the underlying LLM CLI session.
"""

from __future__ import annotations

import argparse
import os
import select
import socket
import sys
import termios
import tty
from pathlib import Path

DETACH_BYTE = b"\x1d"  # Ctrl+]


def main() -> int:
    parser = argparse.ArgumentParser(description="Attach to a running llm-router PTY session.")
    parser.add_argument("provider", choices=["claude", "grok", "gemini"], help="Provider session name")
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("ROUTER_STATE_DIR", ".llm-router"),
        help="Path to llm-router state directory (default: .llm-router)",
    )
    args = parser.parse_args()

    sock_path = Path(args.state_dir).resolve() / "sockets" / f"{args.provider}.sock"
    if not sock_path.exists():
        print(f"Socket not found: {sock_path}", file=sys.stderr)
        print("Ensure llm-router is running with SESSION_BACKEND=pty.", file=sys.stderr)
        return 1

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(sock_path))

    is_tty = sys.stdin.isatty()
    old_settings = termios.tcgetattr(sys.stdin) if is_tty else None
    print(f"[Attached to '{args.provider}'. Press Ctrl+] to detach.]\r", file=sys.stderr)

    try:
        if is_tty:
            tty.setraw(sys.stdin.fileno())
        while True:
            rlist, _, _ = select.select([sock, sys.stdin], [], [])
            if sock in rlist:
                data = sock.recv(4096)
                if not data:
                    break
                os.write(sys.stdout.fileno(), data)
            if sys.stdin in rlist:
                data = os.read(sys.stdin.fileno(), 1024)
                if not data:
                    break
                if DETACH_BYTE in data:
                    break
                sock.sendall(data)
    finally:
        if is_tty and old_settings is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)
        sock.close()
        print(f"\n[Detached from '{args.provider}'.]", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
