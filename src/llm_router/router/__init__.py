"""Routing, rule-based fast filtering, and CPU text-only local LLM evaluation."""

from llm_router.router.local_llm import LocalRouterLLM, create_local_router_llm
from llm_router.router.model_resolver import ModelResolution, resolve_model_path
from llm_router.router.rule_detector import RuleDetector

__all__ = [
    "LocalRouterLLM",
    "ModelResolution",
    "RuleDetector",
    "create_local_router_llm",
    "resolve_model_path",
]
