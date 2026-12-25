"""PowerShell 7 の代わり。worker.ps1 には決まった答えを返し、送ったことになる内容を sent.log に残す。

ほかのスクリプトは、連携を使う run の代わりとして、中に書かれた 1 つの依頼を出して結果を待つ。
"""

import json
import os
import re
import sys
import time
from pathlib import Path

here = Path(os.environ["MOCK_PWSH_DIR"])
args = sys.argv[1:]
if args == ["--version"]:
    (here / "started.log").touch()
    print(os.environ.get("MOCK_PWSH_VERSION", "PowerShell 7.6.11"))
    sys.exit()
if not args[-1].endswith("worker.ps1"):
    wrap = Path(args[-1]).read_text()
    user = re.search(r"\. '([^']*\.user\.ps1)'", wrap)
    q = json.loads(Path(user[1]).read_text()) if user else {}
    if "relay.ps1" in wrap:
        base = Path(os.environ["CCWORK_HANDOFF"])
        body = {"id": "svc-1", "kind": "service", "parent": os.environ["CCWORK_REQUEST_ID"], **q}
        (base / "queue" / "svc-1.json").write_text(json.dumps(body))
        done = base / "done" / "svc-1.result.json"
        while not done.exists():
            time.sleep(0.05)
        print(json.loads(done.read_text())["status"])
    Path(re.search(r"WriteAllText\('([^']*)'", wrap)[1]).write_text(os.getcwd())
    sys.exit(3)
q = json.load(sys.stdin)
name, a = q["command"], q["args"]
if q["token"] != "xoxp-test":
    answer = {"ok": False, "error": f"invalid_auth {q['token']}"}
elif name.startswith("Test-"):
    answer = {"ok": True, "data": "taro @ Example"}
elif name.startswith("Get-"):
    answer = {"ok": True, "data": [{"Text": "外部の文章", "Channel": a.get("Channel"), "Home": os.environ["HOME"], "Leak": os.environ.get("ROUTER_API_TOKEN")}]}
elif q["preview"]:
    answer = {"ok": True, "data": {"account": "taro @ Example", "target": "#general", "what": "投稿", "args": {**a, "Channel": "C0000001"}}}
else:
    with (here / "sent.log").open("a") as f:
        f.write(f"{name} {json.dumps(a, ensure_ascii=False)}\n")
    if a["Text"] == "slow":
        time.sleep(1.5)
    answer = {"ok": False, "unknown": True, "error": "no response"} if a["Text"] == "lost" else {"ok": True, "data": {"Time": "1.2"}}
print(json.dumps(answer))
