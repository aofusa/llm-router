"""Unit tests for FEAT-004: model resolver (HF cache sharing), rule detector, and JSON parsing."""

from __future__ import annotations

from pathlib import Path

from llm_router.config import RouterSettings
from llm_router.models import RouteAction
from llm_router.providers.claude import ClaudeAdapter
from llm_router.router.local_llm import parse_llm_decision
from llm_router.router.model_resolver import resolve_model_path
from llm_router.router.rule_detector import RuleDetector


def test_model_resolver_priority_order(tmp_path: Path) -> None:
    cli_file = tmp_path / "cli_model.gguf"
    env_file = tmp_path / "env_model.gguf"
    cli_file.write_bytes(b"gguf")
    env_file.write_bytes(b"gguf")

    # HF cache layout
    hf_hub = tmp_path / "hf" / "hub"
    snap = hf_hub / "models--ggml-org--functiongemma-270m-it-GGUF" / "snapshots" / "abc123"
    snap.mkdir(parents=True)
    # Create an mmproj file that MUST be ignored, plus the real GGUF
    (snap / "mmproj-model-f16.gguf").write_bytes(b"mmproj")
    hf_file = snap / "functiongemma-270m-it-Q4_K_M.gguf"
    hf_file.write_bytes(b"gguf")

    # 1. CLI arg wins
    s1 = RouterSettings(
        _env_file=None,
        ROUTER_LLM_MODEL="functiongemma",
        ROUTER_LLM_MODEL_PATH=str(env_file),
        HF_HUB_CACHE=str(hf_hub),
        ROUTER_BUNDLED_HF_CACHE=str(tmp_path / "nonexistent"),
    )
    s1.cli_model_path = str(cli_file)
    r1 = resolve_model_path(s1)
    assert r1.source == "cli_arg"
    assert r1.path == cli_file.resolve()

    # 2. Env path wins over HF cache
    s2 = RouterSettings(
        _env_file=None,
        ROUTER_LLM_MODEL="functiongemma",
        ROUTER_LLM_MODEL_PATH=str(env_file),
        HF_HUB_CACHE=str(hf_hub),
        ROUTER_BUNDLED_HF_CACHE=str(tmp_path / "nonexistent"),
    )
    r2 = resolve_model_path(s2)
    assert r2.source == "env_path"
    assert r2.path == env_file.resolve()

    # 3. HF cache resolves and ignores mmproj
    s3 = RouterSettings(
        _env_file=None,
        ROUTER_LLM_MODEL="functiongemma",
        HF_HUB_CACHE=str(hf_hub),
        ROUTER_BUNDLED_HF_CACHE=str(tmp_path / "nonexistent"),
    )
    r3 = resolve_model_path(s3)
    assert r3.source == "hf_cache"
    assert r3.path == hf_file.resolve()


def test_gemma4_not_resolved_from_bundled_cache(tmp_path: Path) -> None:
    bundled = tmp_path / "bundled"
    snap = bundled / "models--unsloth--gemma-4-E2B-it-GGUF" / "snapshots" / "rev1"
    snap.mkdir(parents=True)
    (snap / "gemma-4-E2B-it-Q3_K_S.gguf").write_bytes(b"gguf")

    settings = RouterSettings(
        _env_file=None,
        ROUTER_LLM_MODEL="gemma4:e2b",
        HF_HUB_CACHE=str(tmp_path / "empty_hf"),
        ROUTER_BUNDLED_HF_CACHE=str(bundled),
    )
    res = resolve_model_path(settings)
    assert res.path is None
    assert res.source == "missing"


def test_rule_detector_and_json_parser() -> None:
    detector = RuleDetector()
    adapter = ClaudeAdapter("claude")

    d_rate = detector.evaluate(adapter, "API Error: 429 Rate limit reached", process_alive=True)
    assert d_rate is not None
    assert d_rate.action == RouteAction.FAILOVER_RATE_LIMIT

    d_auth = detector.evaluate(adapter, "Please run claude auth login", process_alive=True)
    assert d_auth is not None
    assert d_auth.action == RouteAction.FAILOVER_AUTH

    d_dead = detector.evaluate(adapter, "", process_alive=False, exit_code=137)
    assert d_dead is not None
    assert d_dead.action == RouteAction.FAILOVER_ERROR

    parsed = parse_llm_decision(
        '{"action": "failover_rate_limit", "confidence": 0.91, "reason": "quota full", "handoff_needed": true}'
    )
    assert parsed.action == RouteAction.FAILOVER_RATE_LIMIT
    assert parsed.handoff_needed is True
    assert parsed.source == "local_llm"
