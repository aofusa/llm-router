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

    def __init__(self, command_spec: str) -> None:
        self._command_spec = command_spec.strip() or self.default_binary

    def build_start_command(self) -> list[str]:
        parts = shlex.split(self._command_spec)
        if not parts:
            raise ValueError(f"Empty command specification for provider {self.name}")
        return parts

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
