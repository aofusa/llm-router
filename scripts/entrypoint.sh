#!/usr/bin/env bash
set -euo pipefail

# Execute user-provided extension hooks if present
if [ -d /etc/llm-router/entrypoint.d ]; then
    for hook in /etc/llm-router/entrypoint.d/*.sh; do
        if [ -f "$hook" ] && [ -x "$hook" ]; then
            "$hook"
        fi
    done
fi

exec python3.12 -m llm_router.main "$@"
