"""試験で共有する部品。"""

from __future__ import annotations

import sys
from pathlib import Path

MOCK_CLI = Path(__file__).with_name("mock_cli.py")


def mock_command(folder: Path, name: str, **env: str) -> str:
    """模擬 CLI を呼ぶ実行ファイルを作り、その場所を返す。"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    exports = "".join(f"export {k}='{v}'\n" for k, v in env.items())
    path.write_text(f'#!/bin/sh\n{exports}exec "{sys.executable}" -u "{MOCK_CLI}" "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return str(path)
