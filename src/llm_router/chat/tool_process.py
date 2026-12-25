"""外部サービスの道具を動かすときの共通の部品。"""

from __future__ import annotations

import asyncio
import os
import signal
from contextlib import suppress
from pathlib import Path


class Refused(ValueError):
    """送る前の不備か、相手が断ったもの。"""


class Unknown(ValueError):
    """相手に届いたか分からない書き込み。"""


def _kill(pid: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


async def run(command: list[str], env: dict[str, str], cwd: Path, body: str = "", limit: float = 120.0) -> tuple[int | None, str, str]:
    """標準入力を渡して最後まで動かす。時間内に終わらなければ、終了コードは None。"""
    pipe = asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(*command, cwd=cwd, env=env, stdin=pipe, stdout=pipe, stderr=pipe, start_new_session=True)
    try:
        out, err = await asyncio.wait_for(proc.communicate(body.encode()), limit)
    except TimeoutError:
        return None, "", ""
    finally:
        # 出力を握ったままの子も残さない
        _kill(proc.pid)
        if proc.returncode is None:
            await proc.wait()
    return proc.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


def write_private(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
        f.write(body)
