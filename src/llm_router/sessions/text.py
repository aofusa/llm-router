"""tty に流す文字列の整形と、仮想端末に渡す前の制御列の整理。"""

from __future__ import annotations

import re
import unicodedata

PASTE_OPEN, PASTE_CLOSE = b"\x1b[200~", b"\x1b[201~"


def sanitize(text: str) -> str:
    """依頼文から制御文字を除く。貼り付けの終端記号も ESC を失って無害になる。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")


def guard_leading(text: str) -> str:
    """先頭が `/` `!` などの依頼文は CLI がコマンドやシェル実行として扱うので、前置きを付けて文章にする。"""
    t = text.lstrip()
    return f"依頼: {t}" if t[:1] in tuple("/!#&?") else t


def _squash(s: str) -> str:
    return "".join(c for c in s if not c.isspace() and c not in "│|┃")


def paste_visible(before: str, after: str, prompt: str) -> bool:
    """貼り付けた文が画面に現れたか。長文は CLI が `[Pasted text #1 +N lines]` のように畳む。"""
    b, a = _squash(before), _squash(after)
    if a.count("[Pasted") > b.count("[Pasted") or a.count("lines]") > b.count("lines]"):
        return True
    lines = [s for x in prompt.splitlines() if (s := _squash(x))]
    # 欄が小さいと先頭か末尾のどちらかしか見えない
    return any(a.count(n) > b.count(n) for n in (lines[0][:16], lines[-1][-16:])) if lines else True


_REPLY = re.compile(
    rb"\x1b\[[?>][0-9;]*c|\x1b\[\?[0-9;]*\$?[uy]|\x1b\[0n|\x1b\[[0-9]+;[0-9]+R|\x1b\]1[01];[^\x07\x1b]*(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\"
)


def strip_terminal_replies(data: bytes) -> bytes:
    """画面側の端末が自動で返す応答を取り除く(サーバ側の仮想端末がすでに答えているため)。"""
    return _REPLY.sub(b"", data)


_SEQUENCE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]P_^X][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]+[0-~]|[^\[\]P_^X])")


class EscapeFilter:
    """pyte が知らない制御列を除く。渡すと例外や文字化けになり、画面の再現が崩れる。"""

    def __init__(self) -> None:
        self._rest = b""

    def feed(self, data: bytes) -> bytes:
        data = self._rest + data
        self._rest = b""
        out, i = [], 0
        while (j := data.find(b"\x1b", i)) >= 0:
            out.append(data[i:j])
            m = _SEQUENCE.match(data, j)
            if m is None:
                if len(data) - j < 65536:
                    self._rest = data[j:]
                    return b"".join(out)
                i = j + 1
                continue
            out.append(self._keep(m[0]))
            i = m.end()
        out.append(data[i:])
        return b"".join(out)

    @staticmethod
    def _keep(s: bytes) -> bytes:
        if s[1:2] in (b"P", b"_", b"^", b"X", b"]"):
            return b""
        if s[1:2] == b"[":
            body, end = s[2:-1], s[-1:]
            if body[:1] in (b"<", b"=", b">") or re.search(rb"[ -/]", body):
                return b""
            if body[:1] == b"?" and end not in b"hlJKn":
                return b""
            if end == b"m":
                # 4:3 のような細かい指定は、下線・色の基本形に直す
                return b"\x1b[" + b";".join(p.split(b":")[0] if not p.startswith((b"38:", b"48:")) else p.replace(b"::", b":").replace(b":", b";") for p in body.split(b";")) + b"m"
        return s
