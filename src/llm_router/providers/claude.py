"""Claude Code CLI provider adapter."""

from __future__ import annotations

import os
import re
from pathlib import Path

from llm_router.providers.base import AuthProbeResult, ProviderAdapter


class ClaudeAdapter(ProviderAdapter):
    name = "claude"
    default_binary = "claude"
    rate_limit_patterns = ProviderAdapter.rate_limit_patterns + (
        re.compile(r"(?i)anthropic.*rate\s*limit"),
        re.compile(r"(?i)claude.*limit\s*reached"),
        re.compile(r"(?i)overloaded_error"),
    )
    auth_required_patterns = ProviderAdapter.auth_required_patterns + (
        re.compile(r"(?i)claude\s+auth\s+login"),
        re.compile(r"(?i)anthropic_api_key"),
    )

    def build_login_command(self) -> list[str]:
        base = self.build_start_command()[0]
        return [base, "auth", "login"]

    def probe_auth_status(self) -> AuthProbeResult:
        if os.environ.get("ANTHROPIC_API_KEY", "").strip():
            return AuthProbeResult(authenticated=True, method="api_key", detail="ANTHROPIC_API_KEY set")
        base = self.build_start_command()[0]
        if self.is_binary_available() and Path(base).name == "claude":
            rc = self._run_probe_cmd([base, "auth", "status"])
            if rc == 0:
                return AuthProbeResult(authenticated=True, method="oauth", detail="claude auth status ok")
            if rc is not None:
                return AuthProbeResult(
                    authenticated=False, method="oauth", detail=f"claude auth status exit={rc}"
                )
        claude_dir = Path.home() / ".claude"
        if claude_dir.exists() and any(claude_dir.iterdir()):
            return AuthProbeResult(authenticated=True, method="config_dir", detail="~/.claude present")
        return AuthProbeResult(authenticated=False, method="none", detail="no claude credentials found")
