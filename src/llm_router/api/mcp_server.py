"""FastMCP Streamable HTTP server exposing llm-router capabilities to external AI agents."""

from __future__ import annotations

from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[assignment]

from llm_router.router.orchestrator import RoutingOrchestrator


def create_mcp_server(orchestrator: RoutingOrchestrator) -> Any:
    mcp = _MCPServer("llm-router")

    @mcp.tool()
    async def route_prompt(
        prompt: str,
        session_id: str | None = None,
        preferred_provider: str | None = None,
    ) -> dict[str, Any]:
        """Submit a prompt to the highest-priority available LLM CLI with automatic failover and handoff."""
        result = await orchestrator.submit_task(
            prompt=prompt,
            session_id=session_id,
            preferred_provider=preferred_provider,
        )
        return result.model_dump(mode="json")

    @mcp.tool()
    async def list_providers() -> list[dict[str, Any]]:
        """List all LLM CLI providers with their current priority, enabled state, and status."""
        return [p.model_dump(mode="json") for p in orchestrator.list_providers()]

    @mcp.tool()
    async def update_provider_config(
        priority: list[str] | None = None,
        enabled_map: dict[str, bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Update provider priority order and/or enable/disable specific providers dynamically."""
        if priority is not None:
            await orchestrator.update_priority(priority)
        if enabled_map is not None:
            for name, flag in enabled_map.items():
                if name in ("claude", "grok", "gemini"):
                    await orchestrator.set_provider_enabled(name, bool(flag))
        return [p.model_dump(mode="json") for p in orchestrator.list_providers()]

    @mcp.tool()
    async def get_handoff_context(session_id: str) -> dict[str, Any]:
        """Retrieve cross-model handoff context and recent turn history for a session."""
        return orchestrator.handoff.get_handoff_context(session_id)

    @mcp.tool()
    async def post_shared_message(
        target_provider: str,
        message: str,
        sender: str = "mcp_client",
    ) -> dict[str, str]:
        """Write a message to another provider's shared IPC inbox."""
        path = orchestrator.handoff.post_shared_message(
            target_provider=target_provider,
            message=message,
            sender=sender,
        )
        return {"status": "written", "path": str(path)}

    return mcp
