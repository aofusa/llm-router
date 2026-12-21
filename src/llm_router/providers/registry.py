"""Unified provider registry loaded from providers.json with safe local fallback."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from llm_router.config import RouterSettings

logger = logging.getLogger(__name__)

PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


class ProviderConfig(BaseModel):
    id: str
    type: Literal["cli_pty", "local_llamacpp", "openai_compatible", "anthropic_http"] = "cli_pty"
    enabled: bool = True
    fallback_only: bool = False
    capabilities: list[str] = Field(default_factory=list)

    # cli_pty fields
    command: str = ""
    adapter: Literal["claude", "grok", "gemini", "generic"] = "generic"

    # local_llamacpp fields
    model_preset: Literal["functiongemma", "gemma4:e2b"] = "functiongemma"
    model_path: str = ""
    n_ctx: int = Field(default=2048, ge=512, le=32768)
    n_threads: int = Field(default=2, ge=1, le=64)
    text_only: bool = True

    # openai_compatible / anthropic_http fields
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    timeout_sec: float = Field(default=120.0, gt=0.0, le=600.0)

    @field_validator("id")
    @classmethod
    def validate_id(cls, v: str) -> str:
        val = v.strip().lower()
        if not PROVIDER_ID_RE.fullmatch(val):
            raise ValueError(f"Invalid provider id: {v!r}")
        return val

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str) -> str:
        val = v.strip()
        if not val:
            return ""
        parsed = urlparse(val)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Provider base_url must use http or https with host: {v!r}")
        return val.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def validate_api_key_env(cls, v: str) -> str:
        val = v.strip()
        if val and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", val):
            raise ValueError(
                "api_key_env must be an environment variable name, never a raw secret literal"
            )
        return val


class ProvidersFileConfig(BaseModel):
    version: int = 1
    default_priority: list[str] = Field(default_factory=list)
    providers: list[ProviderConfig] = Field(default_factory=list)


def default_local_only_config(settings: RouterSettings) -> ProvidersFileConfig:
    """Fallback config when providers.json is missing or empty: local functiongemma only."""
    return ProvidersFileConfig(
        version=1,
        default_priority=["local-functiongemma"],
        providers=[
            ProviderConfig(
                id="local-functiongemma",
                type="local_llamacpp",
                enabled=True,
                fallback_only=False,
                model_preset="functiongemma",
                model_path=settings.cli_model_path or settings.router_llm_model_path,
                n_ctx=settings.router_llm_ctx_size,
                n_threads=settings.router_llm_threads,
                text_only=True,
                capabilities=["offline", "local"],
            )
        ],
    )


def load_providers_config(settings: RouterSettings) -> ProvidersFileConfig:
    """Load providers from JSON file; if absent or empty, use local_llamacpp functiongemma only."""
    cfg_path_raw = settings.cli_providers_config or settings.router_providers_config
    if not cfg_path_raw or not cfg_path_raw.strip():
        logger.info("No providers config path specified; defaulting to local_llamacpp functiongemma only.")
        return default_local_only_config(settings)

    path = Path(cfg_path_raw).expanduser()
    if not path.is_file():
        logger.info(
            "Providers config file '%s' not found; defaulting to local_llamacpp functiongemma only.",
            path,
        )
        return default_local_only_config(settings)

    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed = ProvidersFileConfig.model_validate(raw)
    if not parsed.providers:
        logger.info(
            "Providers config file '%s' has no providers; defaulting to local_llamacpp functiongemma only.",
            path,
        )
        return default_local_only_config(settings)

    # Normalize priority list against defined provider IDs
    known_ids = [p.id for p in parsed.providers]
    prio = [pid for pid in parsed.default_priority if pid in known_ids]
    for pid in known_ids:
        if pid not in prio:
            prio.append(pid)
    parsed.default_priority = list(dict.fromkeys(prio))
    return parsed
