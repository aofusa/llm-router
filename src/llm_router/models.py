"""Core data models and enums for llm-router."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ProviderName(str, Enum):
    CLAUDE = "claude"
    GROK = "grok"
    GEMINI = "gemini"


class ProviderStatus(str, Enum):
    STARTING = "STARTING"
    READY = "READY"
    BUSY = "BUSY"
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    DISABLED = "DISABLED"
    ERROR = "ERROR"


class RouteAction(str, Enum):
    COMPLETE = "complete"
    FAILOVER_RATE_LIMIT = "failover_rate_limit"
    FAILOVER_AUTH = "failover_auth"
    FAILOVER_ERROR = "failover_error"
    WAIT_MORE = "wait_more"


class RouteDecision(BaseModel):
    action: RouteAction
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str = ""
    auth_hint: str | None = None
    device_code: str | None = None
    handoff_needed: bool = False
    source: str = "rule"  # "rule" or "local_llm"


class ProviderState(BaseModel):
    name: str
    provider_type: str = "cli_pty"
    fallback_only: bool = False
    model: str | None = None
    enabled: bool = True
    priority_index: int = 0
    status: ProviderStatus = ProviderStatus.STARTING
    last_error: str | None = None
    auth_url: str | None = None
    device_code: str | None = None
    cooldown_until: datetime | None = None
    updated_at: datetime = Field(default_factory=utc_now)


class FailoverAttempt(BaseModel):
    provider: str
    status: str
    reason: str
    timestamp: datetime = Field(default_factory=utc_now)


class TaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=65536)
    session_id: str | None = Field(default=None, max_length=128)
    preferred_provider: str | None = Field(default=None, max_length=32)


class TaskResult(BaseModel):
    task_id: str
    session_id: str
    status: str  # "completed", "failed", "running"
    provider: str | None = None
    output: str = ""
    handoff_used: bool = False
    attempts: list[FailoverAttempt] = Field(default_factory=list)
    error: str | None = None
    retry_after_sec: int | None = None
    created_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None


class RuntimeDynamicConfig(BaseModel):
    priority: list[str]
    enabled: dict[str, bool]
    updated_at: datetime = Field(default_factory=utc_now)


class RouterEvent(BaseModel):
    event_type: str
    provider: str | None = None
    session_id: str | None = None
    task_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utc_now)
