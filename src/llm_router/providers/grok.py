"""Grok Build CLI provider adapter."""

from __future__ import annotations

import os
import re
from pathlib import Path

from llm_router.providers.base import AuthProbeResult, ProviderAdapter


class GrokAdapter(ProviderAdapter):
    name = "grok"
    default_binary = "grok"
    rate_limit_patterns = ProviderAdapter.rate_limit_patterns + (
        re.compile(r"(?i)xai.*rate\s*limit"),
        re.compile(r"(?i)grok.*(?:rate|usage)\s*limit\s*(?:reached|exceeded)"),
    )
    auth_required_patterns = ProviderAdapter.auth_required_patterns + (
        re.compile(r"(?i)grok\s+login"),
        re.compile(r"(?i)auth\.x\.ai"),
        re.compile(r"(?i)xai_api_key"),
    )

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
