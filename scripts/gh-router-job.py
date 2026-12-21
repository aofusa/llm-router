#!/usr/bin/env python3
"""CLI helper for GitHub Self-Hosted Runner jobs calling llm-router (FEAT-010).

Usage:
    python3.12 scripts/gh-router-job.py review-pr --repo org/repo --number 42 --input-file diff.txt
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from llm_router.adapters.github_runner import GitHubRunnerClient


def main() -> int:
    parser = argparse.ArgumentParser(description="Submit GitHub Actions job to llm-router.")
    parser.add_argument("job_type", choices=["review-pr", "run-tests", "issue-to-pr"])
    parser.add_argument("--repo", required=True, help="Repository slug (e.g. owner/repo)")
    parser.add_argument("--number", type=int, required=True, help="PR, Issue, or Run number")
    parser.add_argument("--input-file", default=None, help="Read body/diff from file (else stdin)")
    parser.add_argument(
        "--router-url",
        default=os.environ.get("ROUTER_URL", "http://127.0.0.1:8080"),
        help="llm-router base URL",
    )
    parser.add_argument("--preferred-provider", default=None, help="Optional preferred provider ID")
    args = parser.parse_args()

    token = os.environ.get("ROUTER_API_TOKEN", "").strip()
    if not token:
        print("ROUTER_API_TOKEN environment variable is required.", file=sys.stderr)
        return 1

    body = Path(args.input_file).read_text(encoding="utf-8") if args.input_file else sys.stdin.read()
    client = GitHubRunnerClient(router_base_url=args.router_url, api_token=token)
    result = asyncio.run(
        client.submit_job(
            job_type=args.job_type,
            repo=args.repo,
            number=args.number,
            body=body,
            preferred_provider=args.preferred_provider,
        )
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
