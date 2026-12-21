"""Model path resolver sharing cache layout with Hugging Face CLI."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from llm_router.config import RouterSettings


@dataclass(frozen=True)
class ModelPreset:
    key: str
    repo_ids: tuple[str, ...]
    preferred_filename_substrs: tuple[str, ...]
    allow_bundled: bool


MODEL_PRESETS: dict[str, ModelPreset] = {
    "functiongemma": ModelPreset(
        key="functiongemma",
        repo_ids=(
            "ggml-org/functiongemma-270m-it-GGUF",
            "unsloth/functiongemma-270m-it-GGUF",
        ),
        preferred_filename_substrs=("q8_0", "Q4_K_M", "Q4_0", "bf16"),
        allow_bundled=True,
    ),
    "gemma4:e2b": ModelPreset(
        key="gemma4:e2b",
        repo_ids=(
            "unsloth/gemma-4-E2B-it-GGUF",
            "ggml-org/gemma-4-E2B-it-GGUF",
        ),
        preferred_filename_substrs=("Q3_K_S", "UD-IQ2_M", "Q4_K_M", "Q4_0"),
        allow_bundled=False,
    ),
}


@dataclass(frozen=True)
class ModelResolution:
    model_key: str
    path: Path | None
    source: str  # "cli_arg", "env_path", "hf_cache", "bundled_cache", "missing"
    searched_locations: tuple[str, ...] = ()


def get_hf_hub_cache_dirs(settings: RouterSettings) -> list[tuple[str, Path]]:
    """Return ordered (source_label, hub_cache_dir) pairs compatible with huggingface-cli."""
    dirs: list[tuple[str, Path]] = []

    if settings.cli_hf_cache_dir:
        p = Path(settings.cli_hf_cache_dir).expanduser().resolve()
        dirs.append(("hf_cache", p / "hub" if (p / "hub").is_dir() else p))

    hf_hub = settings.hf_hub_cache.strip() or os.environ.get("HF_HUB_CACHE", "").strip()
    if hf_hub:
        dirs.append(("hf_cache", Path(hf_hub).expanduser().resolve()))

    hf_home = settings.hf_home.strip() or os.environ.get("HF_HOME", "").strip()
    if hf_home:
        dirs.append(("hf_cache", (Path(hf_home).expanduser().resolve()) / "hub"))

    # Default Hugging Face CLI cache path
    default_hub = Path.home() / ".cache" / "huggingface" / "hub"
    dirs.append(("hf_cache", default_hub))

    # Container bundled HF-compatible cache path
    if settings.bundled_hf_cache.strip():
        dirs.append(("bundled_cache", Path(settings.bundled_hf_cache).expanduser().resolve()))

    # Deduplicate while preserving order
    seen: set[Path] = set()
    unique: list[tuple[str, Path]] = []
    for label, path in dirs:
        if path not in seen:
            seen.add(path)
            unique.append((label, path))
    return unique


def _find_text_only_gguf_in_dir(directory: Path, preferred_substrs: tuple[str, ...]) -> Path | None:
    """Find a text-only GGUF file in directory, strictly excluding multimodal mmproj files."""
    if not directory.is_dir():
        return None
    candidates = [
        p
        for p in sorted(directory.rglob("*.gguf"))
        if p.is_file() and "mmproj" not in p.name.lower()
    ]
    if not candidates:
        return None
    for substr in preferred_substrs:
        for c in candidates:
            if substr.lower() in c.name.lower():
                return c
    return candidates[0]


def _search_hf_cache_for_preset(hub_dir: Path, preset: ModelPreset) -> Path | None:
    if not hub_dir.is_dir():
        return None
    for repo_id in preset.repo_ids:
        repo_folder = hub_dir / f"models--{repo_id.replace('/', '--')}" / "snapshots"
        if not repo_folder.is_dir():
            continue
        snapshots = sorted(
            [p for p in repo_folder.iterdir() if p.is_dir()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for snap in snapshots:
            found = _find_text_only_gguf_in_dir(snap, preset.preferred_filename_substrs)
            if found is not None:
                return found
    return None


def resolve_model_path(settings: RouterSettings) -> ModelResolution:
    """Resolve local LLM weight path with strict priority:

    1. CLI argument (--model-path)
    2. .env / environment variable (ROUTER_LLM_MODEL_PATH)
    3. Hugging Face CLI shared cache (HF_HUB_CACHE / HF_HOME / ~/.cache/huggingface/hub)
    4. Container bundled cache (/var/cache/huggingface/hub) -- functiongemma only
    """
    model_key = settings.router_llm_model
    preset = MODEL_PRESETS[model_key]
    searched: list[str] = []

    # 1. CLI argument override
    if settings.cli_model_path:
        p = Path(settings.cli_model_path).expanduser().resolve()
        searched.append(f"cli_arg:{p}")
        if p.is_file():
            return ModelResolution(model_key=model_key, path=p, source="cli_arg", searched_locations=tuple(searched))

    # 2. Explicit env/.env path
    if settings.router_llm_model_path.strip():
        p = Path(settings.router_llm_model_path).expanduser().resolve()
        searched.append(f"env_path:{p}")
        if p.is_file():
            return ModelResolution(model_key=model_key, path=p, source="env_path", searched_locations=tuple(searched))

    # 3 & 4. Hugging Face CLI shared cache and optional bundled cache
    for label, hub_dir in get_hf_hub_cache_dirs(settings):
        if label == "bundled_cache" and not preset.allow_bundled:
            continue
        searched.append(f"{label}:{hub_dir}")
        found = _search_hf_cache_for_preset(hub_dir, preset)
        if found is not None:
            return ModelResolution(
                model_key=model_key,
                path=found,
                source=label,
                searched_locations=tuple(searched),
            )

    return ModelResolution(
        model_key=model_key,
        path=None,
        source="missing",
        searched_locations=tuple(searched),
    )
