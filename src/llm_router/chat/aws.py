"""AWS の操作(FEAT-044)。公式の AWS CLI を、引数の並びとして呼ぶ。シェルは通さない。

操作できる範囲は IAM の側で決める。ここでの承認は間違いを防ぐためのもので、権限の代わりにはならない。
資格情報は専用のフォルダに置き、AWS CLI を呼ぶときだけ渡す。
"""

from __future__ import annotations

import configparser
import io
import json
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llm_router.chat.tool_process import Refused, Unknown, run, write_private

if TYPE_CHECKING:
    from llm_router.chat.services import Services

GUIDE = Path(__file__).resolve().parent.parent / "services" / "aws-guide.md"
METHODS = ("login", "sso", "key", "role")
# 登録した資格と、そこから引き受けるロール
BASE, ROLE = "base", "assumed"

# 確認なしで行う get-*。ここにない get-* は、秘密や中身を返すかもしれないので確認する
_READ = {
    "autoscaling": "",
    "cloudformation": "get-template-summary",
    "cloudtrail": "lookup-events",
    "cloudwatch": "get-metric-data get-metric-statistics",
    "codebuild": "batch-get-builds batch-get-projects",
    "iam": "get-account-summary get-instance-profile get-policy get-policy-version get-role get-role-policy get-user",
    "logs": "filter-log-events get-log-events get-query-results",
    "resourcegroupstaggingapi": "get-resources",
    "s3api": "get-bucket-location get-bucket-tagging get-bucket-versioning head-bucket head-object",
    "service-quotas": "get-service-quota",
    "ssm": "get-automation-execution get-command-invocation",
    "stepfunctions": "get-execution-history",
    "sts": "get-caller-identity",
}
# 名前は describe-* などでも、秘密を含みうるので確認するもの
_ASK = {
    "autoscaling": "describe-launch-configurations",
    "ec2": "describe-instance-attribute describe-launch-template-versions describe-vpn-connections",
}
# 資格情報や鍵を返すので、承認があっても行わないもの。* はそのサービスのすべて
_DENY = {
    "appsync": "create-api-key list-api-keys",
    "codeartifact": "get-authorization-token",
    "cognito-identity": "get-credentials-for-identity get-open-id-token get-open-id-token-for-developer-identity",
    "cognito-idp": "admin-initiate-auth create-user-pool-client describe-user-pool-client initiate-auth",
    "dsql": "generate-db-connect-admin-auth-token generate-db-connect-auth-token",
    "ec2": "create-key-pair get-password-data",
    "ecr": "get-authorization-token get-login get-login-password",
    "ecr-public": "get-authorization-token get-login-password",
    "eks": "get-token",
    "iam": "create-access-key create-service-specific-credential reset-service-specific-credential",
    "kms": "decrypt generate-data-key generate-data-key-pair",
    "lightsail": "create-key-pair download-default-key-pair get-instance-access-details get-relational-database-master-user-password",
    "rds": "generate-db-auth-token",
    "redshift": "get-cluster-credentials get-cluster-credentials-with-iam",
    "redshift-serverless": "get-credentials",
    "secretsmanager": "batch-get-secret-value get-random-password get-secret-value",
    "signin": "*",
    "ssm": "get-parameter get-parameter-history get-parameters get-parameters-by-path",
    "sso": "*",
    "sso-oidc": "*",
}
# AWS CLI 自身の設定や、独自の動きをするもの
_NOT_API = ("configure", "history", "login", "logout", "s3", "cli-dev", "help")
_DANGER = re.compile(r"^(delete|terminate|stop|remove|detach|disable|revoke|deregister|purge|reboot|cancel|reset|release)-|-(delete|deletion)$")
_SECRET = re.compile(r"password|secret|token|private|credential", re.I)
_REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]")
_ARN = re.compile(r"arn:aws[a-z-]*:iam::[0-9]{12}:role/[\w+=,.@/-]+")


def _listed(table: dict[str, str], service: str, op: str) -> bool:
    names = table.get(service, "").split()
    return op in names or "*" in names


def writes(name: str, args: Any) -> bool:
    """確認が要るか。表で認めたもの以外は、すべて要る。"""
    if name != "Invoke-Aws" or not isinstance(args, dict):
        return True
    service, op = str(args.get("Service") or ""), str(args.get("Operation") or "")
    if _listed(_ASK, service, op):
        return True
    return not (op.startswith(("describe-", "list-")) or _listed(_READ, service, op))


def _strings(v: Any) -> list[str]:
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    if isinstance(v, list):
        return [s for x in v for s in _strings(x)]
    return [v] if isinstance(v, str) else []


def problem(name: str, args: dict[str, Any]) -> str:
    """依頼の不備と、使えない操作。なければ空。"""
    allowed = {"Invoke-Aws": {"Service", "Operation", "Params", "Region"}, "Copy-AwsS3": {"From", "To", "Region"}}[name]
    if extra := set(args) - allowed:
        return f"unknown args: {', '.join(sorted(extra))}"
    region = args.get("Region")
    if region and not (isinstance(region, str) and _REGION.fullmatch(region)):
        return "Region is not valid"
    if name == "Copy-AwsS3":
        ends = [args.get("From"), args.get("To")]
        if not all(isinstance(x, str) and x and not x.startswith("-") for x in ends) or sum(str(x).startswith("s3://") for x in ends) != 1:
            return "exactly one of From and To must be an s3:// location, the other a file in the working folder"
        remote = next(str(x) for x in ends if str(x).startswith("s3://"))
        return "" if re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/[^\x00-\x1f]*[^/\x00-\x1f]", remote) else "the s3:// location must name one object"
    service, op, params = args.get("Service"), args.get("Operation"), args.get("Params")
    if not all(isinstance(x, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,80}", x) for x in (service, op)):
        return "Service and Operation must be AWS CLI names such as ec2 and describe-instances"
    if service in _NOT_API or op in ("help", "wait"):
        return f"aws {service} {op} cannot be used here"
    if _listed(_DENY, str(service), str(op)) or (service == "sts" and op != "get-caller-identity"):
        return f"aws {service} {op} returns credentials and cannot be used"
    if params is not None and not isinstance(params, dict):
        return "Params must be a JSON object"
    if any(s.startswith(("file://", "fileb://")) for s in _strings(params)):
        return "file:// values cannot be used"
    return ""


def masked(v: Any) -> Any:
    """記録に残す形。パスワードなどの値を伏せる。"""
    if isinstance(v, dict):
        return {k: "***" if _SECRET.search(str(k)) and not isinstance(x, dict | list) else masked(x) for k, x in v.items()}
    return [masked(x) for x in v] if isinstance(v, list) else v


class Aws:
    def __init__(self, services: Services) -> None:
        self.s = services
        self.dir = services.dir / "aws"

    # ---- 登録 ----

    def saved(self) -> dict[str, str]:
        try:
            v = json.loads((self.dir / "setup.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return v if isinstance(v, dict) else {}

    def save(self, a: dict[str, Any]) -> None:
        """登録のしかたを保存する。アクセスキーは資格情報のファイルにだけ書く。"""
        method, region, role = (str(a.get(k) or "").strip() for k in ("method", "region", "role_arn"))
        key, secret = str(a.get("key_id") or "").strip(), str(a.get("secret") or "").strip()
        if method not in METHODS:
            raise ValueError("ログインの方法を選んでください")
        if not _REGION.fullmatch(region):
            raise ValueError("リージョンは ap-northeast-1 のように入力してください")
        if role and not _ARN.fullmatch(role):
            raise ValueError("ロールは arn:aws:iam::<アカウント番号>:role/<名前> の形で入力してください")
        if method == "key" and not (re.fullmatch(r"AKIA[A-Z0-9]{12,124}", key) and re.fullmatch(r"[A-Za-z0-9/+=]{30,128}", secret)):
            raise ValueError("アクセスキー(AKIA で始まる ID と、シークレット)を入力してください")
        self.forget()
        config = configparser.RawConfigParser()
        config[f"profile {BASE}"] = {"region": region, "output": "json"}
        if role:
            source = {"source_profile": BASE}
            if method == "role":
                source = {"credential_source": "EcsContainer" if self._on_ecs() else "Ec2InstanceMetadata"}
            config[f"profile {ROLE}"] = {"region": region, "output": "json", "role_arn": role, "role_session_name": "llm-router", **source}
        out = io.StringIO()
        config.write(out)
        write_private(self.dir / "config", out.getvalue())
        if method == "key":
            write_private(self.dir / "credentials", f"[{BASE}]\naws_access_key_id = {key}\naws_secret_access_key = {secret}\n")
        write_private(self.dir / "setup.json", json.dumps({"method": method, "region": region, "role_arn": role}))

    def forget(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def _on_ecs() -> bool:
        return any(os.environ.get(f"AWS_CONTAINER_CREDENTIALS_{x}_URI") for x in ("RELATIVE", "FULL"))

    def login_command(self) -> list[str]:
        method = self.saved().get("method")
        if method not in ("login", "sso"):
            raise ValueError("この方法では、端末でのログインは要りません")
        words = ["login", "--remote"] if method == "login" else ["configure", "sso", "--use-device-code"]
        return [self.s.find_aws(), *words, "--profile", BASE]

    # ---- 実行 ----

    def env(self) -> dict[str, str]:
        saved = self.saved()
        # サーバ自身の AWS の設定は引き継がない。ロールを使うときだけ、ECS が渡す場所を残す
        env = {k: v for k, v in self.s.env().items() if not k.startswith("AWS_") or (saved.get("method") == "role" and k.startswith("AWS_CONTAINER_"))}
        home = self.dir / "home"
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        env |= {
            "HOME": str(home), "AWS_CONFIG_FILE": str(self.dir / "config"), "AWS_SHARED_CREDENTIALS_FILE": str(self.dir / "credentials"),
            "AWS_PROFILE": ROLE if saved.get("role_arn") else BASE, "AWS_PAGER": "", "AWS_CLI_AUTO_PROMPT": "off", "AWS_CLI_HISTORY_FILE": os.devnull,
            "NO_PROXY": ",".join(filter(None, [env.get("NO_PROXY"), "169.254.169.254", "169.254.170.2"])), "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
        }  # fmt: skip
        # 登録した資格が切れたとき、黙ってサーバのロールに切り替わらないようにする
        return env if saved.get("method") == "role" else {**env, "AWS_EC2_METADATA_DISABLED": "true"}

    async def _run(self, words: list[str], region: str, *, writes: bool) -> str:
        # 変更は自動で送り直さない
        env = {**self.env(), "AWS_MAX_ATTEMPTS": "1" if writes else "3"}
        code, out, err = await run([self.s.find_aws(), *words, "--region", region, "--output", "json", "--no-cli-pager"], env, self.dir)
        if code == 0:
            return out
        why = "時間内に終わりませんでした" if code is None else re.sub(r"^aws: \[ERROR\]: ", "", err.strip())[:1500]
        if re.search(r"ExpiredToken|session has expired|Token has expired|Unable to locate credentials|reauthenticate|aws login|aws sso login", why, re.I):
            raise Refused(f"AWS のログインが切れています。設定の「外部サービス」から入り直してください({why[:300]})")
        # 252 と 253 は送る前の不備、254 は相手が返したエラー。相手の内部エラーと接続の失敗は、届いたか分からない
        sure = code in (252, 253) or (code == 254 and not re.search(r"InternalError|InternalFailure|ServiceUnavailable|RequestTimeout|ServerException", why))
        raise (Unknown if writes and not sure else Refused)(why)

    async def identity(self) -> dict[str, str]:
        region = self.saved().get("region")
        if not region:
            raise Refused("AWS の登録がまだです。設定の「外部サービス」で登録してください")
        who = json.loads(await self._run(["sts", "get-caller-identity"], region, writes=False))
        if str(who["Arn"]).endswith(":root"):
            raise Refused("ルートユーザーは使えません。IAM ユーザーかロールで入り直してください")
        return {"account": who["Account"], "arn": who["Arn"]}

    async def call(self, name: str, args: dict[str, Any], folder: Path, *, preview: bool, expect: str = "") -> Any:
        """preview なら、承認のために見せる内容を返す。expect は、承認されたときのアカウント。"""
        saved = self.saved()
        change = writes(name, args)
        region = args.get("Region") or saved.get("region") or ""
        if change:
            who = await self.identity()
            account = f"{who['account']}({who['arn'].split(':', 5)[5]})"
            if not preview and account != expect:
                raise Refused("承認した後で AWS のアカウントが変わったので、送りませんでした")
        elif not region:
            raise Refused("AWS の登録がまだです。設定の「外部サービス」で登録してください")
        if name == "Copy-AwsS3":
            return await self._copy(args, folder, region, preview, account)
        service, op, params = args["Service"], args["Operation"], args.get("Params") or {}
        words = [service, op, "--cli-input-json", json.dumps(params, ensure_ascii=False)]
        if preview:
            if service == "ec2":
                await self._dry_run(words, region)
            what = f"{service} {op}"
            if _DANGER.search(op) or service in ("iam", "organizations"):
                what += "(⚠ 元に戻しにくい操作)"
            return {"what": what, "account": account, "target": region, "args": {"Service": service, "Operation": op, "Region": region, "Params": params}}
        out = await self._run(words, region, writes=change)
        return json.loads(out) if out.strip() else {}

    async def _dry_run(self, words: list[str], region: str) -> None:
        """EC2 の多くの操作は、送る前に権限を確かめられる。対応していない操作では、CLI が引数の誤りとして送らずに終わる。"""
        try:
            await self._run([*words, "--dry-run"], region, writes=False)
        except Refused as exc:
            if "DryRunOperation" not in str(exc) and "Unknown options: --dry-run" not in str(exc):
                raise

    async def _copy(self, args: dict[str, Any], folder: Path, region: str, preview: bool, account: str) -> Any:
        up = args["To"].startswith("s3://")
        local = self._inside(args["From"] if up else args["To"], folder)
        if up and not local.is_file():
            raise Refused(f"ファイルがありません: {local}")
        if not up and (local.exists() or not local.parent.is_dir()):
            raise Refused(f"同じ名前のファイルがあるか、フォルダがありません: {local}")
        if preview:
            what = f"S3 へファイルを送る({local.stat().st_size:,} バイト。同じ名前のものは上書き)" if up else "S3 からファイルを取る"
            return {"what": what, "account": account, "target": args["To"] if up else args["From"], "args": {**args, "Region": region}}
        ends = [str(local), args["To"]] if up else [args["From"], str(local)]
        await self._run(["s3", "cp", *ends, "--only-show-errors", "--no-follow-symlinks"], region, writes=up)
        return {"Bytes": local.stat().st_size, "File": str(local.relative_to(folder))}

    @staticmethod
    def _inside(path: str, folder: Path) -> Path:
        try:
            full = (folder / path).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise Refused("ファイルの場所が正しくありません") from exc
        if not full.is_relative_to(folder.resolve()) or ".handoff" in full.relative_to(folder.resolve()).parts:
            raise Refused("作業フォルダの中のファイルだけを扱えます")
        return full
