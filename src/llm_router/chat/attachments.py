"""添付ファイルの検査と保存。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from llm_router.chat.store import new_id

MB = 1024 * 1024
LIMITS = {"application/pdf": 30 * MB, "text/plain": 10 * MB}
MAX_BYTES = 30 * MB
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"), (b"%PDF-", "application/pdf"))


def safe_name(name: str) -> str:
    """保存先で安全な名前にする。空白や日本語は残す。"""
    base = re.split(r"[/\\]", name)[-1]
    s = "".join("_" if not c.isprintable() or c in '<>:"|?*' else c for c in base)[:120]
    while len(s.encode("utf-8")) > 240:  # Linux のファイル名は 255 バイトまで
        s = s[:-1]
    return s.strip(" .") or "file"


def inspect(name: str, data: bytes) -> str:
    """中身から種類を判断し、扱えないものは送信前に断る。"""
    mime = next((m for head, m in _MAGIC if data.startswith(head)), "")
    if not mime and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    if not mime and b"\0" not in data:
        try:
            data.decode("utf-8")
            mime = "text/plain"
        except UnicodeDecodeError:
            pass
    if not mime:
        raise ValueError(f"「{name}」は対応していない種類です。画像(PNG・JPEG・GIF・WebP)、PDF、UTF-8 のテキストを添付できます")
    limit = LIMITS.get(mime, 10 * MB)
    if not data:
        raise ValueError(f"「{name}」は空のファイルです")
    if len(data) > limit:
        raise ValueError(f"「{name}」は大きすぎます({limit // MB} MB まで)")
    return mime


def save(root: Path, conversation: str, name: str, data: bytes) -> dict[str, Any]:
    mime = inspect(name, data)
    aid = new_id()
    folder = root / conversation / aid[:8]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / safe_name(name)
    path.write_bytes(data)
    return {
        "id": aid, "conversation_id": conversation, "message_id": "", "name": path.name, "path": str(path), "mime": mime, "size": len(data),
    }
