"""AWS CLI の代わり。呼ばれた引数と環境を calls.log に残し、決まった答えを返す。"""

import json
import os
import sys
from pathlib import Path

here = Path(os.environ["MOCK_AWS_DIR"])
args = sys.argv[1:]
if args == ["--version"]:
    print("aws-cli/2.44.8 (Mock)")
    sys.exit()
with (here / "calls.log").open("a") as f:
    f.write(json.dumps({"args": args, "env": {k: v for k, v in os.environ.items() if k.startswith(("AWS_", "HOME", "ROUTER_"))}}) + "\n")


def fail(code: int, text: str) -> None:
    print(f"\naws: [ERROR]: {text}", file=sys.stderr)
    sys.exit(code)


mode = (here / "mode").read_text() if (here / "mode").exists() else ""
op = args[1]
if args[0] == "login":
    print("Open the following URL")
elif op == "get-caller-identity":
    if mode == "expired":
        fail(255, "Your session has expired. Please reauthenticate using 'aws login'.")
    user = {"root": "root", "other": "user/jiro"}.get(mode, "user/taro")
    print(json.dumps({"Account": "123456789012", "Arn": f"arn:aws:iam::123456789012:{user}"}))
elif "--dry-run" in args:
    if op == "terminate-instances":
        fail(254, "An error occurred (UnauthorizedOperation) when calling the TerminateInstances operation: no")
    fail(254, "An error occurred (DryRunOperation) when calling the operation: Request would have succeeded, but DryRun flag is set.")
elif op == "create-queue":
    fail(255, "Could not connect to the endpoint URL")
elif args[0] == "s3":
    if not args[3].startswith("s3://"):
        Path(args[3]).write_text("中身")
elif op.startswith("stop-"):
    print('{"StoppingInstances": []}')
elif op.startswith("describe-"):
    print('{"Reservations": [{"Tag": "外部の文章"}]}')
