"""External integration adapters (GitHub Runner, Slack, Notion, Webhooks)."""

from llm_router.adapters.base import IntegrationAdapter, WebhookNotifierAdapter
from llm_router.adapters.github_runner import GitHubRunnerClient
from llm_router.adapters.notion_adapter import NotionAdapter, markdown_to_notion_blocks
from llm_router.adapters.slack_adapter import SlackAdapter

__all__ = [
    "IntegrationAdapter",
    "WebhookNotifierAdapter",
    "GitHubRunnerClient",
    "SlackAdapter",
    "NotionAdapter",
    "markdown_to_notion_blocks",
]
