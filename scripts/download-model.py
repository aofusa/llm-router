#!/usr/bin/env python3
"""Download local routing LLM GGUF weights into the shared Hugging Face CLI cache.

Usage:
    python3.12 scripts/download-model.py --model functiongemma
    python3.12 scripts/download-model.py --model gemma4:e2b --cache-dir ~/.cache/huggingface/hub
"""

from __future__ import annotations

import argparse
import sys

from huggingface_hub import hf_hub_download

DEFAULT_FILES: dict[str, tuple[str, str]] = {
    "functiongemma": (
        "ggml-org/functiongemma-270m-it-GGUF",
        "functiongemma-270m-it-Q4_K_M.gguf",
    ),
    "gemma4:e2b": (
        "unsloth/gemma-4-E2B-it-GGUF",
        "gemma-4-E2B-it-Q3_K_S.gguf",
    ),
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Download local LLM weights into HF CLI cache.")
    parser.add_argument(
        "--model",
        choices=list(DEFAULT_FILES.keys()),
        default="functiongemma",
        help="Model preset to download (default: functiongemma)",
    )
    parser.add_argument("--repo-id", default=None, help="Optional override Hugging Face repo ID")
    parser.add_argument("--filename", default=None, help="Optional override GGUF filename")
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="Optional HF hub cache directory (defaults to HF_HUB_CACHE / ~/.cache/huggingface/hub)",
    )
    args = parser.parse_args()

    default_repo, default_file = DEFAULT_FILES[args.model]
    repo_id = args.repo_id or default_repo
    filename = args.filename or default_file

    print(f"Downloading {repo_id}/{filename} ...", file=sys.stderr)
    local_path = hf_hub_download(
        repo_id=repo_id,
        filename=filename,
        cache_dir=args.cache_dir,
    )
    print(local_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
