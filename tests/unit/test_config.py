"""Unit tests for FEAT-001: configuration, dynamic persistence, and secret masking."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from llm_router.config import RouterSettings
from llm_router.logging_utils import SecretMaskingFilter, mask_secrets
from llm_router.models import RuntimeDynamicConfig


def test_default_settings_priority_and_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ROUTER_PRIORITY", raising=False)
    monkeypatch.delenv("PROVIDER_GROK_ENABLED", raising=False)
    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
        ROUTER_WORKSPACE_DIR=str(tmp_path),
    )
    assert settings.get_priority_list() == ["claude", "grok", "gemini"]
    assert settings.get_enabled_map() == {"claude": True, "grok": True, "gemini": True}
    assert settings.session_backend == "pty"
    assert settings.router_llm_model == "functiongemma"


def test_env_override_priority_and_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROUTER_PRIORITY", "gemini,claude")
    monkeypatch.setenv("PROVIDER_GROK_ENABLED", "false")
    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
    )
    assert settings.get_priority_list() == ["gemini", "claude", "grok"]
    assert settings.get_enabled_map()["grok"] is False


def test_dynamic_config_save_and_reload(tmp_path: Path) -> None:
    settings = RouterSettings(
        _env_file=None,
        ROUTER_STATE_DIR=str(tmp_path / "state"),
    )
    new_cfg = RuntimeDynamicConfig(
        priority=["grok", "gemini", "claude"],
        enabled={"claude": False, "grok": True, "gemini": True},
    )
    settings.save_dynamic_config(new_cfg)
    loaded = settings.load_dynamic_config()
    assert loaded.priority == ["grok", "gemini", "claude"]
    assert loaded.enabled == {"claude": False, "grok": True, "gemini": True}


def test_ephemeral_token_generation(tmp_path: Path) -> None:
    settings = RouterSettings(
        _env_file=None,
        ROUTER_API_TOKEN="",
        ROUTER_STATE_DIR=str(tmp_path / "state"),
    )
    token = settings.ensure_api_token()
    assert len(token) >= 32
    assert settings.ensure_api_token() == token


def test_secret_masking() -> None:
    raw = (
        "ANTHROPIC_API_KEY=sk-ant-1234567890abcdef "
        "XAI_API_KEY=xai-abcdef1234567890 "
        "Authorization: Bearer super_secret_token_value "
        "HF_TOKEN=hf_1234567890abcdef"
    )
    masked = mask_secrets(raw)
    assert "sk-ant-1234567890abcdef" not in masked
    assert "xai-abcdef1234567890" not in masked
    assert "super_secret_token_value" not in masked
    assert "hf_1234567890abcdef" not in masked
    assert "***REDACTED***" in masked


def test_secret_masking_filter() -> None:
    filt = SecretMaskingFilter()
    rec = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed with token=%s",
        args=("my_secret_value_123",),
        exc_info=None,
    )
    filt.filter(rec)
    assert "my_secret_value_123" not in rec.getMessage()
