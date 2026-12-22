"""CLI から呼ばれるフック。標準入力の知らせを llm-router に渡し、返事を標準出力に書く。

CLI の応答を遅らせないよう、標準ライブラリの一部だけを使う。llm-router の管理下でなければ何もしない。
"""

import json
import os
import socket
import sys


def main() -> None:
    path, pane, token = (os.environ.get(f"LLM_ROUTER_{k}") for k in ("HOOK_SOCKET", "PANE", "HOOK_TOKEN"))
    if not (path and pane and token):
        return
    payload = sys.stdin.buffer.read()
    try:
        host, _, port = path.rpartition(":")
        tcp = host == "127.0.0.1"
        with socket.socket(socket.AF_INET if tcp else socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(15)
            s.connect((host, int(port)) if tcp else path)
            s.sendall(json.dumps({"pane": pane, "token": token}).encode() + b"\n" + payload)
            s.shutdown(socket.SHUT_WR)
            answer = b""
            while chunk := s.recv(65536):
                answer += chunk
        if answer:
            sys.stdout.buffer.write(answer)
    except OSError:
        pass  # 届かなくても CLI の動作は止めない


if __name__ == "__main__":
    main()
