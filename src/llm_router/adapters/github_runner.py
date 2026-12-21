"""GitHub Self-Hosted Runner integration client (FEAT-010)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import httpx


class GitHubRunnerClient:
    """Submits PR review, test diagnosis, and issue-to-PR tasks to llm-router REST API."""

    def __init__(self, router_base_url: str, api_token: str, timeout_sec: float = 300.0) -> None:
        parsed = urlparse(router_base_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid router_base_url: {router_base_url!r}")
        self._base_url = router_base_url.strip().rstrip("/")
        self._api_token = api_token
        self._timeout = timeout_sec

    @staticmethod
    def build_session_id(kind: str, repo: str, number: int) -> str:
        safe_repo = re.sub(r"[^a-zA-Z0-9_-]", "-", repo)[:32].strip("-")
        safe_kind = re.sub(r"[^a-zA-Z0-9_-]", "-", kind)[:12]
        return f"gh-{safe_kind}-{safe_repo}-{int(number)}"[:64]

    async def submit_job(
        self,
        job_type: str,
        repo: str,
        number: int,
        body: str,
        preferred_provider: str | None = None,
    ) -> dict[str, Any]:
        session_id = self.build_session_id(job_type, repo, number)
        if job_type == "review-pr":
            prompt = (
                f"[GitHub PR Review] Repository: {repo} PR #{number}. "
                f"Review the following diff for bugs, security issues, and test coverage:\n{body}"
            )
        elif job_type == "run-tests":
            prompt = (
                f"[GitHub CI Test Diagnosis] Repository: {repo} Run #{number}. "
                f"Analyze the failing test log and propose a minimal fix:\n{body}"
            )
        elif job_type == "issue-to-pr":
            prompt = (
                f"[GitHub Issue to Draft PR] Repository: {repo} Issue #{number}. "
                f"Create an implementation plan, code changes, and tests for this issue:\n{body}"
            )
        else:
            raise ValueError(f"Unsupported job_type: {job_type!r}")

        headers = {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {"prompt": prompt, "session_id": session_id}
        if preferred_provider:
            payload["preferred_provider"] = preferred_provider

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(f"{self._base_url}/api/v1/tasks", headers=headers, json=payload)
            resp.raise_for_status()
            return resp.json()
