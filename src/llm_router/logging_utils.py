"""Logging utilities with secret redaction filter."""

from __future__ import annotations

import logging
import re

SECRET_PATTERNS = [
    re.compile(r"(sk-ant-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(xai-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(AIza[0-9A-Za-z\-_]{16,})"),
    re.compile(r"(hf_[A-Za-z0-9]{12,})"),
    re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-._~+/]+=*)"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)([^\s,;\"']{6,})"),
]


def mask_secrets(text: str) -> str:
    masked = text
    for pat in SECRET_PATTERNS:
        if pat.groups == 2:
            masked = pat.sub(r"\1***REDACTED***", masked)
        else:
            masked = pat.sub("***REDACTED***", masked)
    return masked


class SecretMaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            formatted = record.getMessage()
            record.msg = mask_secrets(formatted)
            record.args = None
        except Exception:
            if isinstance(record.msg, str):
                record.msg = mask_secrets(record.msg)
        return True


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] %(message)s"
        )
        handler.setFormatter(formatter)
        handler.addFilter(SecretMaskingFilter())
        root.addHandler(handler)
    else:
        for h in root.handlers:
            h.addFilter(SecretMaskingFilter())
