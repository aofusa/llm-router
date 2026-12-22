"""Configuration loader and runtime dynamic settings persistence."""

from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from llm_router.models import RuntimeDynamicConfig

logger = logging.getLogger(__name__)

VALID_PROVIDERS = ("claude", "grok", "gemini")


class RouterSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    router_host: str = Field(default="127.0.0.1", alias="ROUTER_HOST")
    router_port: int = Field(default=8080, ge=1, le=65535, alias="ROUTER_PORT")
    router_api_token: str = Field(default="", alias="ROUTER_API_TOKEN")
    router_cookie_secure: bool = Field(default=False, alias="ROUTER_COOKIE_SECURE")

    # Priority & enabled flags
    router_providers_config: str = Field(default="providers.json", alias="ROUTER_PROVIDERS_CONFIG")
    router_priority: str = Field(default="claude,grok,gemini", alias="ROUTER_PRIORITY")
    provider_claude_enabled: bool = Field(default=True, alias="PROVIDER_CLAUDE_ENABLED")
    provider_grok_enabled: bool = Field(default=True, alias="PROVIDER_GROK_ENABLED")
    provider_gemini_enabled: bool = Field(default=True, alias="PROVIDER_GEMINI_ENABLED")

    # Provider CLI commands
    provider_claude_cmd: str = Field(default="claude", alias="PROVIDER_CLAUDE_CMD")
    provider_grok_cmd: str = Field(default="grok", alias="PROVIDER_GROK_CMD")
    provider_gemini_cmd: str = Field(default="agy", alias="PROVIDER_GEMINI_CMD")

    # Session backend
    session_backend: Literal["pty", "tmux"] = Field(default="pty", alias="SESSION_BACKEND")
    tmux_session_name: str = Field(default="llm-router", alias="TMUX_SESSION_NAME")

    # Local LLM
    router_llm_backend: Literal["llama_cpp", "litert_lm", "rule_only"] = Field(
        default="llama_cpp", alias="ROUTER_LLM_BACKEND"
    )
    router_llm_model: Literal["functiongemma", "gemma4:e2b"] = Field(
        default="functiongemma", alias="ROUTER_LLM_MODEL"
    )
    router_llm_model_path: str = Field(default="", alias="ROUTER_LLM_MODEL_PATH")
    router_llm_threads: int = Field(default=2, ge=1, le=64, alias="ROUTER_LLM_THREADS")
    router_llm_ctx_size: int = Field(default=2048, ge=512, le=32768, alias="ROUTER_LLM_CTX_SIZE")

    # Hugging Face cache sharing
    hf_home: str = Field(default="", alias="HF_HOME")
    hf_hub_cache: str = Field(default="", alias="HF_HUB_CACHE")
    bundled_hf_cache: str = Field(
        default="/var/cache/huggingface/hub", alias="ROUTER_BUNDLED_HF_CACHE"
    )

    # Directories
    router_state_dir: str = Field(default=".llm-router", alias="ROUTER_STATE_DIR")
    router_workspace_dir: str = Field(default=".", alias="ROUTER_WORKSPACE_DIR")

    # Chat history (SQLite under ROUTER_STATE_DIR unless a PostgreSQL URL is given)
    database_url: str = Field(default="", alias="DATABASE_URL")
    # Optional accounts (off by default; changing it needs a restart)
    router_accounts_enabled: bool = Field(default=False, alias="ROUTER_ACCOUNTS_ENABLED")
    router_accounts_isolation: Literal["landlock", "none"] = Field(default="landlock", alias="ROUTER_ACCOUNTS_ISOLATION")
    router_accounts_sandbox_ro: str = Field(default="", alias="ROUTER_ACCOUNTS_SANDBOX_RO")
    router_max_resident: int = Field(default=3, ge=1, le=100, alias="ROUTER_MAX_RESIDENT")

    # Timeouts / limits
    router_turn_timeout_sec: float = Field(default=300.0, gt=0, alias="ROUTER_TURN_TIMEOUT_SEC")
    router_idle_settle_sec: float = Field(default=2.0, gt=0, alias="ROUTER_IDLE_SETTLE_SEC")
    router_rate_limit_cooldown_sec: int = Field(
        default=300, ge=1, alias="ROUTER_RATE_LIMIT_COOLDOWN_SEC"
    )
    router_auth_wait_timeout_sec: int = Field(
        default=600, ge=10, alias="ROUTER_AUTH_WAIT_TIMEOUT_SEC"
    )
    router_max_output_bytes: int = Field(
        default=524288, ge=4096, alias="ROUTER_MAX_OUTPUT_BYTES"
    )

    # CLI override slots (populated from argparse)
    cli_model_path: str | None = Field(default=None, exclude=True)
    cli_hf_cache_dir: str | None = Field(default=None, exclude=True)
    cli_providers_config: str | None = Field(default=None, exclude=True)

    @field_validator("router_priority")
    @classmethod
    def validate_priority(cls, v: str) -> str:
        items = [p.strip().lower() for p in v.split(",") if p.strip()]
        if not items:
            return "claude,grok,gemini"
        for item in items:
            if item not in VALID_PROVIDERS:
                raise ValueError(f"Unsupported provider in ROUTER_PRIORITY: {item}")
        return ",".join(dict.fromkeys(items))

    def get_priority_list(self) -> list[str]:
        items = [p.strip().lower() for p in self.router_priority.split(",") if p.strip()]
        for p in VALID_PROVIDERS:
            if p not in items:
                items.append(p)
        return items

    def get_enabled_map(self) -> dict[str, bool]:
        return {
            "claude": self.provider_claude_enabled,
            "grok": self.provider_grok_enabled,
            "gemini": self.provider_gemini_enabled,
        }

    def get_provider_cmd(self, provider: str) -> str:
        mapping = {
            "claude": self.provider_claude_cmd,
            "grok": self.provider_grok_cmd,
            "gemini": self.provider_gemini_cmd,
        }
        if provider not in mapping:
            raise ValueError(f"Unknown provider: {provider}")
        return mapping[provider]

    @property
    def state_path(self) -> Path:
        return Path(self.router_state_dir).resolve()

    @property
    def workspace_path(self) -> Path:
        return Path(self.router_workspace_dir).resolve()

    @property
    def runtime_state_file(self) -> Path:
        return self.state_path / "config" / "runtime_state.json"

    def ensure_api_token(self) -> str:
        """Return configured API token or generate a cryptographically strong ephemeral token."""
        if self.router_api_token.strip():
            return self.router_api_token.strip()
        ephemeral = secrets.token_urlsafe(32)
        self.router_api_token = ephemeral
        logger.warning(
            "ROUTER_API_TOKEN is not set. Generated an ephemeral token for this instance. "
            "Set ROUTER_API_TOKEN in .env or environment variables for production use."
        )
        return ephemeral

    def ensure_directories(self) -> None:
        base = self.state_path
        for rel in (
            "config",
            "handoff",
            "logs",
            "sockets",
            "shared/inbox/claude",
            "shared/inbox/grok",
            "shared/inbox/gemini",
        ):
            d = base / rel
            d.mkdir(parents=True, exist_ok=True)
            if rel in ("config", "sockets"):
                try:
                    os.chmod(d, 0o700)
                except OSError:
                    pass

    def load_dynamic_config(
        self,
        default_priority: list[str] | None = None,
        default_enabled: dict[str, bool] | None = None,
    ) -> RuntimeDynamicConfig:
        """Load persisted dynamic priority/enabled state if present, else use provided defaults."""
        known_priority = list(default_priority) if default_priority is not None else self.get_priority_list()
        known_enabled = (
            dict(default_enabled) if default_enabled is not None else self.get_enabled_map()
        )
        default_cfg = RuntimeDynamicConfig(
            priority=known_priority,
            enabled=known_enabled,
        )
        path = self.runtime_state_file
        if not path.is_file():
            return default_cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            loaded = RuntimeDynamicConfig.model_validate(raw)
            known_set = set(known_priority)
            prio = [p for p in loaded.priority if p in known_set]
            for p in known_priority:
                if p not in prio:
                    prio.append(p)
            enabled = {p: bool(loaded.enabled.get(p, known_enabled.get(p, True))) for p in known_priority}
            return RuntimeDynamicConfig(priority=prio, enabled=enabled)
        except Exception as exc:
            logger.warning("Failed to load runtime_state.json, falling back to defaults: %s", exc)
            return default_cfg

    def save_dynamic_config(self, cfg: RuntimeDynamicConfig) -> None:
        self.ensure_directories()
        path = self.runtime_state_file
        tmp_path = path.with_suffix(".json.tmp")
        tmp_path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        tmp_path.replace(path)
