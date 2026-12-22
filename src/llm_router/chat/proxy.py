"""CLI に渡すローカルの HTTP プロキシ。上流(HTTP / SOCKS5)へ中継する。

SOCKS5 に対応しない CLI でも使え、上流のパスワードを環境変数に出さずに済む。
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import os
import secrets
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from llm_router.chat.settings import ProxySettings

Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class ProxyError(Exception):
    pass


@dataclass
class Upstream:
    socks5: bool
    host: str
    port: int
    username: str = ""
    password: str = ""


def resolve(s: ProxySettings, password: str) -> Upstream | None:
    if s.mode == "none":
        return None
    if s.mode == "system":
        v = next((x for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "ALL_PROXY") if (x := os.environ.get(k))), "")
        u = urlsplit(v if "://" in v else f"http://{v}")
        if not u.hostname or not u.port:
            return None
        return Upstream(u.scheme.startswith("socks"), u.hostname, u.port, unquote(u.username or ""), unquote(u.password or ""))
    return Upstream(s.mode == "socks5", s.host.strip(), s.port, s.username, password)


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


async def dial(up: Upstream | None, host: str, port: int) -> Streams:
    """上流を通して `host:port` につなぐ。"""

    async def connect(h: str, p: int) -> Streams:
        try:
            return await asyncio.wait_for(asyncio.open_connection(h, p), 10)
        except (OSError, TimeoutError) as exc:
            raise ProxyError(f"{h}:{p} に接続できません: {exc or '時間切れ'}") from exc

    if up is None:
        return await connect(host, port)
    r, w = await connect(up.host, up.port)
    try:
        await asyncio.wait_for((_socks5 if up.socks5 else _http_connect)(r, w, up, host, port), 20)
    except (OSError, EOFError, TimeoutError, ValueError) as exc:
        w.close()
        raise ProxyError(f"プロキシから応答がありません: {exc}") from exc
    except ProxyError:
        w.close()
        raise
    return r, w


async def _http_connect(r: asyncio.StreamReader, w: asyncio.StreamWriter, up: Upstream, host: str, port: int) -> None:
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    auth = f"Proxy-Authorization: {_basic(up.username, up.password)}\r\n" if up.username else ""
    w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{auth}\r\n".encode())
    head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1").splitlines()[0]
    code = (head.split() + ["", ""])[1]
    if code == "407":
        raise ProxyError("プロキシの認証に失敗しました")
    if code != "200":
        raise ProxyError(f"プロキシが接続を拒否しました: {head}")


async def _socks5(r: asyncio.StreamReader, w: asyncio.StreamWriter, up: Upstream, host: str, port: int) -> None:
    w.write(b"\x05\x02\x00\x02" if up.username else b"\x05\x01\x00")
    _, method = await r.readexactly(2)
    if method == 2 and up.username:
        user, password = up.username.encode(), up.password.encode()
        if max(len(user), len(password)) > 255:
            raise ProxyError("プロキシの利用者名かパスワードが長すぎます")
        w.write(bytes([1, len(user)]) + user + bytes([len(password)]) + password)
        if (await r.readexactly(2))[1]:
            raise ProxyError("プロキシの認証に失敗しました")
    elif method:
        raise ProxyError("SOCKS5 の認証方式に対応していません")
    name = host.encode("idna") if not host.isascii() else host.encode()
    # 名前解決もプロキシ側に任せる
    w.write(bytes([5, 1, 0, 3, len(name)]) + name + port.to_bytes(2, "big"))
    head = await r.readexactly(4)
    if head[1]:
        raise ProxyError(f"SOCKS5 の接続に失敗しました(コード {head[1]})")
    size = {1: 4, 4: 16}.get(head[3]) or (await r.readexactly(1))[0]
    await r.readexactly(size + 2)


def _target(t: str, default: int) -> tuple[str, int]:
    u = urlsplit("//" + t)
    if not u.hostname:
        raise ValueError(t)
    return u.hostname, u.port or default


class Relay:
    def __init__(self) -> None:
        self.upstream: Upstream | None = None
        self._token = secrets.token_hex(16)
        self._server: asyncio.Server | None = None
        self._port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self._port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()

    def env(self, s: ProxySettings) -> dict[str, str]:
        if self.upstream is None:
            return {}
        # 同じ端末の他人に使われないよう、合言葉を含む
        url = f"http://lr:{self._token}@127.0.0.1:{self._port}"
        no = ",".join(["localhost", "127.0.0.1", "::1", *s.no_proxy.replace(",", " ").split()])
        return {**dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), url), "NO_PROXY": no, "no_proxy": no}

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 30)).decode("latin-1").split("\r\n")
            method, target = head[0].split()[:2]
            auth, keep = "", []
            for line in head[1:]:
                k, _, v = line.partition(":")
                if k.lower() == "proxy-authorization":
                    auth = v.strip()
                elif line and k.lower() not in ("proxy-connection", "connection"):
                    keep.append(line)
            if not hmac.compare_digest(auth.encode(), _basic("lr", self._token).encode()):
                w.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="llm-router"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                return
            try:
                if method == "CONNECT":
                    sr, sw = await dial(self.upstream, *_target(target, 443))
                    w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                else:
                    if not target.startswith("http://"):
                        raise ProxyError("対応していない要求です")
                    place, slash, path = target[7:].partition("/")
                    sr, sw = await dial(self.upstream, *_target(place, 80))
                    sw.write("\r\n".join([f"{method} {slash or '/'}{path} HTTP/1.1", *keep, "Connection: close", "", ""]).encode("latin-1"))
            except (ProxyError, ValueError) as exc:
                body = f"llm-router: {exc}".encode()
                w.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
                return
            await asyncio.gather(_pump(r, sw), _pump(sr, w))
        except (OSError, EOFError, TimeoutError, ValueError, asyncio.LimitOverrunError):
            pass
        finally:
            try:
                await w.drain()
            except OSError:
                pass
            w.close()


async def _pump(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
        if w.can_write_eof():
            w.write_eof()
    except OSError:
        w.close()
