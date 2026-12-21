"""Unit tests for FEAT-003: provider adapters."""

from __future__ import annotations

from llm_router.providers.claude import ClaudeAdapter
from llm_router.providers.gemini import GeminiAdapter
from llm_router.providers.grok import GrokAdapter


def test_claude_adapter_detection() -> None:
    ad = ClaudeAdapter("claude --model sonnet")
    assert ad.build_start_command() == ["claude", "--model", "sonnet"]
    assert ad.build_login_command() == ["claude", "auth", "login"]
    assert ad.detect_rate_limit("API Error: 429 Rate limit reached") is not None
    assert ad.detect_auth_required("Error: Please log in with claude auth login") is not None
    assert ad.extract_oauth_url("Visit https://claude.ai/oauth/authorize?code=123 to continue.") == (
        "https://claude.ai/oauth/authorize?code=123"
    )


def test_grok_adapter_device_code_extraction() -> None:
    ad = GrokAdapter("grok")
    assert ad.build_login_command() == ["grok", "login", "--device-auth"]
    sample = (
        "Authentication required. Visit https://auth.x.ai/device and "
        "enter Device Code: ABCD-1234 to authorize."
    )
    assert ad.detect_auth_required(sample) is not None
    assert ad.extract_oauth_url(sample) == "https://auth.x.ai/device"
    assert ad.extract_device_code(sample) == "ABCD-1234"


def test_gemini_adapter_detection() -> None:
    ad = GeminiAdapter("agy")
    assert ad.build_start_command() == ["agy"]
    assert ad.detect_rate_limit("RESOURCE_EXHAUSTED: quota exceeded") is not None
    assert ad.detect_auth_required("Select 'Continue with Google' at https://accounts.google.com/o/oauth2/auth") is not None
    assert ad.extract_oauth_url("Open https://accounts.google.com/o/oauth2/auth now") == (
        "https://accounts.google.com/o/oauth2/auth"
    )
