"""Antigravity CLI (agy) provider adapter for Gemini."""

from __future__ import annotations

import os
import re
from pathlib import Path

from llm_router.providers.base import AuthProbeResult, ProviderAdapter


class GeminiAdapter(ProviderAdapter):
    name = "gemini"
    default_binary = "agy"
    title = "Gemini(Antigravity)"
    install_url = "https://antigravity.google/"
    rate_limit_patterns = ProviderAdapter.rate_limit_patterns + (
        re.compile(r"(?i)resource_exhausted"),
        re.compile(r"(?i)quota\s*exhausted"),
    )
    auth_required_patterns = ProviderAdapter.auth_required_patterns + (
        re.compile(r"(?i)continue\s+with\s+google"),
        re.compile(r"(?i)accounts\.google\.com"),
        re.compile(r"(?i)gcloud\s+auth\s+application-default\s+login"),
    )

    def build_login_command(self) -> list[str]:
        return self.build_start_command()

    def probe_auth_status(self) -> AuthProbeResult:
        adc_env = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        if adc_env and Path(adc_env).is_file():
            return AuthProbeResult(authenticated=True, method="adc", detail="GOOGLE_APPLICATION_CREDENTIALS set")
        default_adc = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
        if default_adc.is_file():
            return AuthProbeResult(authenticated=True, method="adc", detail="gcloud ADC present")
        gemini_dir = Path.home() / ".gemini"
        if gemini_dir.exists() and any(gemini_dir.iterdir()):
            return AuthProbeResult(authenticated=True, method="oauth", detail="~/.gemini present")
        return AuthProbeResult(authenticated=False, method="none", detail="no antigravity/google credentials found")
