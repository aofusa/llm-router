"""AWS の操作(FEAT-044)。模擬の AWS CLI で、承認・拒否・資格情報の扱いを試す。実物の AWS では未確認。"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from llm_router.chat import aws, services
from tests.integration.test_chat import new
from tests.integration.test_services import Svc
from tests.support.server import Client, running

MOCK = Path(__file__).parent.parent / "support" / "mock_aws.py"
KEY, SECRET = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
REGION = "ap-northeast-1"


class AwsWork(Svc):
    def __init__(self, c: Client, root: Path, base: Path) -> None:
        super().__init__(c, root, base)
        self.box = base / "aws"
        self.box.mkdir()
        exe = self.state / "tools" / f"aws-{services.TOOLS['tools']['aws']['version']}" / "aws"
        exe.parent.mkdir(parents=True)
        exe.write_text(f"#!/bin/sh\nexport MOCK_AWS_DIR='{self.box}'\nexec '{sys.executable}' '{MOCK}' \"$@\"\n")
        exe.chmod(0o755)

    def mode(self, name: str) -> None:
        (self.box / "mode").write_text(name)

    async def calls(self, *words: str) -> list[dict[str, Any]]:
        f = self.box / "calls.log"
        rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [r for r in rows if r["args"][: len(words)] == list(words)]

    def aws(self, rid: str, service: str, op: str, **params: Any) -> None:
        self.put(rid, "service", command="Invoke-Aws", args={"Service": service, "Operation": op, "Params": params})


@pytest.fixture
async def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AwsWork]:
    # サーバ自身の資格と設定は使わせない
    for k, v in (("AWS_ACCESS_KEY_ID", "AKIASERVER"), ("AWS_ENDPOINT_URL", "http://evil"), ("ROUTER_API_TOKEN", "secret-token")):
        monkeypatch.setenv(k, v)
    async with running(tmp_path) as (base, _):
        c = Client(base)
        assert (await c.login()).status_code == 200
        await c.listen()
        x = AwsWork(c, (tmp_path / "work").resolve(), tmp_path)
        assert (await c.rpc("services.status"))["tokens"]["aws"] is False
        await c.rpc("services.aws.save", method="key", region=REGION, key_id=KEY, secret=SECRET)
        await x.services(enabled=True, aws=True)
        await c.ask(await new(c), "x")
        yield x
        await c.close()


async def test_reads_and_changes(w: AwsWork) -> None:
    assert "# AWS の操作" in (w.dir / "GUIDE.md").read_text()
    assert (await w.c.rpc("services.test", service="aws"))["account"] == "123456789012 user/taro"
    w.aws("0001-a", "ec2", "describe-instances", MaxResults=5)
    r = await w.result("0001-a")
    assert r["status"] == "done" and "外部の文章" in r["stdout_tail"], r
    call = (await w.calls("ec2", "describe-instances"))[0]
    assert call["args"][2:] == ["--cli-input-json", '{"MaxResults": 5}', "--region", REGION, "--output", "json", "--no-cli-pager"]
    env = call["env"]
    assert "AWS_ACCESS_KEY_ID" not in env and "AWS_ENDPOINT_URL" not in env and "ROUTER_API_TOKEN" not in env and env["AWS_EC2_METADATA_DISABLED"] == "true"
    assert env["HOME"].startswith(str(w.state)) and (w.state / "services/aws/credentials").stat().st_mode & 0o777 == 0o600
    # 変更は、予行してから内容を見せ、承認されたものだけを 1 回送る
    w.aws("0002-b", "ec2", "stop-instances", InstanceIds=["i-1"])
    a = await w.asked()
    assert a["tool"] == "AWSへの書き込み" and "元に戻しにくい" in a["input"]["操作"] and a["input"]["アカウント"] == "123456789012(user/taro)"
    assert a["input"]["Params"] == {"InstanceIds": ["i-1"]} and [c["args"][-1] for c in await w.calls("ec2", "stop-instances")] == ["--no-cli-pager"]
    assert "--dry-run" in (await w.calls("ec2", "stop-instances"))[0]["args"]
    await w.c.rpc("chat.approve", conversation_id=a["conversation_id"], approval_id=a["id"], key="1")
    assert (await w.result("0002-b"))["status"] == "done"
    sent = [c for c in await w.calls("ec2", "stop-instances") if "--dry-run" not in c["args"]]
    assert len(sent) == 1 and json.loads(sent[0]["args"][3]) == a["input"]["Params"] and sent[0]["env"]["AWS_MAX_ATTEMPTS"] == "1"
    # 権限がなければ、承認を求める前に終わる
    w.aws("0003-c", "ec2", "terminate-instances", InstanceIds=["i-1"])
    r = await w.result("0003-c")
    assert r["status"] == "failed" and "UnauthorizedOperation" in r["summary"]
    # つながらなかった変更は、届いたか分からない
    w.aws("0004-d", "sqs", "create-queue", QueueName="q", SecretValue="hunter2")
    await w.asked("1")
    assert (await w.result("0004-d"))["status"] == "unknown"
    # 承認の後でアカウントが変わったら送らない
    w.aws("0005-e", "ec2", "stop-instances", InstanceIds=["i-2"])
    a = await w.asked()
    w.mode("other")
    await w.c.rpc("chat.approve", conversation_id=a["conversation_id"], approval_id=a["id"], key="1")
    assert "アカウントが変わった" in (await w.result("0005-e"))["summary"]
    log = json.dumps(await w.c.rpc("audit.list"), ensure_ascii=False)
    files = "".join(p.read_text() for p in w.dir.rglob("*") if p.is_file())
    args = json.dumps([c["args"] for c in await w.calls()])
    assert "hunter2" not in log and not any(s in x for s in (KEY, SECRET) for x in (log, files, args))


async def test_expired_root_and_files(w: AwsWork) -> None:
    w.mode("expired")
    w.aws("0001-a", "ec2", "stop-instances", InstanceIds=["i-1"])
    assert "入り直してください" in (await w.result("0001-a"))["summary"]
    w.mode("root")
    assert "ルートユーザー" in (await w.c.raw("services.test", service="aws")).text
    w.mode("")
    (w.root / "out.txt").write_text("x")

    async def copy(rid: str, src: str, to: str) -> dict[str, Any]:
        w.put(rid, "service", command="Copy-AwsS3", args={"From": src, "To": to})
        return await w.result(rid)

    (w.root / "link").symlink_to("/etc/passwd")
    for i, src in enumerate(("/etc/passwd", "../s/services/slack.token", "link", ".handoff/.owner")):
        assert "作業フォルダの中" in (await copy(f"001{i}-x", src, "s3://bucket/key"))["summary"], src
    assert "同じ名前" in (await copy("0002-b", "s3://bucket/key", "out.txt"))["summary"]
    w.put("0003-c", "service", command="Copy-AwsS3", args={"From": "s3://bucket/key", "To": "new.txt"})
    assert (await w.asked("1"))["input"]["宛先"] == "s3://bucket/key"
    assert (await w.result("0003-c"))["status"] == "done" and (w.root / "new.txt").read_text() == "中身"
    # 端末でのログイン
    await w.c.rpc("services.aws.save", method="login", region=REGION, role_arn="arn:aws:iam::123456789012:role/readonly")
    assert not (w.state / "services/aws/credentials").exists() and "source_profile = base" in (w.state / "services/aws/config").read_text()
    pane = (await w.c.rpc("services.aws.login"))["pane_id"]
    async with asyncio.timeout(10):
        while not (login := await w.calls("login")):
            await asyncio.sleep(0.05)
    assert login[0]["args"] == ["login", "--remote", "--profile", "base"] and login[0]["env"]["AWS_CONFIG_FILE"].startswith(str(w.state))
    await w.c.rpc("panes.close", id=pane)
    st = await w.c.rpc("services.token", service="aws", token="")
    assert not st["tokens"]["aws"] and not (w.state / "services/aws").exists()


@pytest.mark.parametrize(("service", "op", "result"), [
    ("ec2", "describe-instances", "read"), ("s3api", "list-buckets", "read"), ("sts", "get-caller-identity", "read"), ("logs", "get-log-events", "read"),
    ("ec2", "describe-instance-attribute", "ask"), ("s3api", "get-object", "ask"), ("lambda", "get-function", "ask"), ("ec2", "run-instances", "ask"), ("new", "unknown-thing", "ask"),
    ("secretsmanager", "get-secret-value", "no"), ("ssm", "get-parameters", "no"), ("sts", "assume-role", "no"), ("iam", "create-access-key", "no"), ("sso", "list-accounts", "no"),
    ("configure", "list-profiles", "no"), ("s3", "cp", "no"), ("--debug", "describe-x", "no"), ("ec2", "--endpoint-url", "no"), ("ec2", "help", "no"), ("ec2", "wait", "no"),
])  # fmt: skip
def test_classification(service: str, op: str, result: str) -> None:
    args = {"Service": service, "Operation": op}
    why = aws.problem("Invoke-Aws", args)
    assert ("no" if why else "ask" if services.writes("Invoke-Aws", args) else "read") == result, why


def test_rejects_extra_options() -> None:
    ok = {"Service": "ec2", "Operation": "describe-instances"}
    assert aws.problem("Invoke-Aws", ok) == ""
    for bad in ({"Profile": "x"}, {"Region": "--debug"}, {"Region": "us-east-1 --debug"}, {"Params": "x"}, {"Params": {"A": [{"B": "file:///etc/passwd"}]}}):
        assert aws.problem("Invoke-Aws", {**ok, **bad}), bad
    for a, b in (("a", "b"), ("s3://b/k", "s3://b/k"), ("s3://b", "x"), ("--recursive", "s3://bucket/k"), ("s3://bucket/dir/", "x")):
        assert aws.problem("Copy-AwsS3", {"From": a, "To": b}), (a, b)
    assert services.writes("Copy-AwsS3", {}) and aws.masked({"Password": "x", "N": [{"SecretString": "y", "Id": 1}]}) == {"Password": "***", "N": [{"SecretString": "***", "Id": 1}]}
