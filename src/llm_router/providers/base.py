"""Base provider adapter for interactive LLM CLIs."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass

from llm_router.config import RouterSettings

URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
DEVICE_CODE_RE = re.compile(
    r"(?i)(?:device\s*code|verification\s*code|enter\s*code|code)\s*[:=]\s*([A-Z0-9]{4,12}(?:-[A-Z0-9]{4,12})?)"
)


@dataclass
class Launch:
    """CLI を対話画面で起動するときの条件。"""

    model: str = ""
    effort: str = ""
    session_id: str = ""
    resume: bool = False
    permission_mode: str = ""
    settings_file: str = ""
    add_dirs: tuple[str, ...] = ()
    trust_project: bool = False
    # CLI への追加の指示(Claude)
    note: str = ""
    # ツールの使用を確認なしで進める(Grok。ファイル経由で任した作業だけに使う)
    auto_approve: bool = False


@dataclass
class AuthProbeResult:
    authenticated: bool
    method: str
    detail: str = ""


class ProviderAdapter:
    name: str = "base"
    default_binary: str = ""
    rate_limit_patterns: tuple[re.Pattern[str], ...] = (
        re.compile(r"(?i)\b429\b"),
        re.compile(r"(?i)rate\s*limit"),
        re.compile(r"(?i)quota\s*(?:exceeded|reached|limit)"),
        re.compile(r"(?i)too\s*many\s*requests"),
        re.compile(r"(?i)usage\s*limit\s*(?:reached|exceeded)"),
        re.compile(r"(?i)try\s*again\s*later"),
    )
    auth_required_patterns: tuple[re.Pattern[str], ...] = (
        re.compile(r"(?i)\b(?:401|403)\b.*(?:unauth|forbidden|token|login|auth)"),
        re.compile(r"(?i)not\s*logged\s*in"),
        re.compile(r"(?i)please\s*(?:log\s*in|sign\s*in|authenticate)"),
        re.compile(r"(?i)authentication\s*(?:required|failed|expired)"),
        re.compile(r"(?i)invalid\s*(?:api\s*key|token|credentials)"),
        re.compile(r"(?i)session\s*expired"),
        re.compile(r"(?i)device\s*code"),
    )
    prompt_ready_patterns: tuple[re.Pattern[str], ...] = (
        re.compile(r"(?m)^\s*[>❯›]\s*$"),
        re.compile(r"(?m)READY>\s*$"),
    )

    title: str = ""
    models: tuple[str, ...] = ()
    efforts: tuple[str, ...] = ()
    install_url: str = ""
    interrupt_key: bytes = b"\x03"
    # 会話の番号を指定して再開できるか
    resumable: bool = False

    def __init__(self, command_spec: str) -> None:
        self._command_spec = command_spec.strip() or self.default_binary

    def build_start_command(self) -> list[str]:
        parts = shlex.split(self._command_spec)
        if not parts:
            raise ValueError(f"Empty command specification for provider {self.name}")
        return parts

    def launch_command(self, launch: Launch) -> list[str]:
        """対話画面で起動するコマンド。1 回だけ答えて終わる使い方(`-p` など)はしない。"""
        return self.build_start_command()

    @staticmethod
    def _with_options(base: list[str], options: list[tuple[str, str]]) -> list[str]:
        # 設定のコマンドに同じ指定があれば、そちらを優先する
        return base + [x for k, v in options if v and k not in base for x in (k, v)]

    def map_effort(self, effort: str) -> str:
        """引き継ぎ先で使えない深さを、近い段階に読み替える。"""
        order = ("low", "medium", "high", "xhigh", "max")
        if not effort or effort in self.efforts:
            return effort
        if effort not in order:
            return ""
        return next((e for e in reversed(order[: order.index(effort) + 1]) if e in self.efforts), "")

    def build_login_command(self) -> list[str] | None:
        return None

    def build_env(self) -> dict[str, str]:
        return {}

    def is_binary_available(self) -> bool:
        cmd = self.build_start_command()[0]
        return shutil.which(cmd) is not None or os.path.isfile(cmd)

    def probe_auth_status(self) -> AuthProbeResult:
        """Check whether credentials appear configured without bypassing interactive auth."""
        return AuthProbeResult(authenticated=True, method="unknown", detail="no probe configured")

    def detect_rate_limit(self, text: str) -> str | None:
        for pat in self.rate_limit_patterns:
            m = pat.search(text)
            if m:
                return m.group(0)
        return None

    def detect_auth_required(self, text: str) -> str | None:
        for pat in self.auth_required_patterns:
            m = pat.search(text)
            if m:
                return m.group(0)
        return None

    def detect_prompt_ready(self, text: str) -> bool:
        tail = text[-400:] if len(text) > 400 else text
        return any(pat.search(tail) for pat in self.prompt_ready_patterns)

    def extract_oauth_url(self, text: str) -> str | None:
        urls = URL_RE.findall(text)
        for u in urls:
            low = u.lower()
            if any(k in low for k in ("auth", "login", "oauth", "device", "verify", "claude", "x.ai", "google")):
                return u.rstrip(".,;:")
        return urls[0].rstrip(".,;:") if urls else None

    def extract_device_code(self, text: str) -> str | None:
        m = DEVICE_CODE_RE.search(text)
        return m.group(1) if m else None

    @staticmethod
    def _run_probe_cmd(cmd: list[str], timeout: float = 5.0) -> int | None:
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return res.returncode
        except (OSError, subprocess.TimeoutExpired):
            return None


def create_provider_adapters(settings: RouterSettings) -> dict[str, ProviderAdapter]:
    from llm_router.providers.claude import ClaudeAdapter
    from llm_router.providers.gemini import GeminiAdapter
    from llm_router.providers.grok import GrokAdapter

    return {
        "claude": ClaudeAdapter(settings.provider_claude_cmd),
        "grok": GrokAdapter(settings.provider_grok_cmd),
        "gemini": GeminiAdapter(settings.provider_gemini_cmd),
    }
