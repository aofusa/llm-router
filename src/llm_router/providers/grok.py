"""Grok Build CLI provider adapter."""

from __future__ import annotations

import os
import re
from pathlib import Path

from llm_router.providers.base import AuthProbeResult, Launch, ProviderAdapter


class GrokAdapter(ProviderAdapter):
    name = "grok"
    default_binary = "grok"
    title = "Grok Build(旧 Cursor)"
    efforts = ("low", "medium", "high")
    install_url = "https://docs.x.ai/build/overview"
    resumable = True
    rate_limit_patterns = ProviderAdapter.rate_limit_patterns + (
        re.compile(r"(?i)xai.*rate\s*limit"),
        re.compile(r"(?i)grok.*(?:rate|usage)\s*limit\s*(?:reached|exceeded)"),
    )
    auth_required_patterns = ProviderAdapter.auth_required_patterns + (
        re.compile(r"(?i)grok\s+login"),
        re.compile(r"(?i)auth\.x\.ai"),
        re.compile(r"(?i)xai_api_key"),
    )

    def launch_command(self, launch: Launch) -> list[str]:
        options = [
            ("--resume" if launch.resume else "--session-id", launch.session_id),
            ("--model", launch.model),
            ("--effort", launch.effort),
            ("--permission-mode", "" if launch.auto_approve else launch.permission_mode),
        ]
        cmd = self._with_options(self.build_start_command(), options) + [x for d in launch.add_dirs for x in ("--add-dir", d)]
        # 流れた応答も読み取れるよう、代替画面を使わない
        return [*cmd, "--no-alt-screen", *(["--trust"] if launch.trust_project else []), *(["--always-approve"] if launch.auto_approve else [])]

    def build_login_command(self) -> list[str]:
        base = self.build_start_command()[0]
        return [base, "login", "--device-auth"]

    def probe_auth_status(self) -> AuthProbeResult:
        if os.environ.get("XAI_API_KEY", "").strip():
            return AuthProbeResult(authenticated=True, method="api_key", detail="XAI_API_KEY set")
        auth_file = Path.home() / ".grok" / "auth.json"
        if auth_file.is_file() and auth_file.stat().st_size > 2:
            return AuthProbeResult(authenticated=True, method="oauth", detail="~/.grok/auth.json present")
        return AuthProbeResult(authenticated=False, method="none", detail="no grok credentials found")
