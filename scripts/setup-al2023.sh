#!/usr/bin/env bash
# Amazon Linux 2023 direct EC2 setup script (no Rust/C/C++/Node.js compilation required)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

echo "[1/4] Installing Amazon Linux 2023 system packages (Python 3.12 + git + curl)..."
sudo dnf install -y --setopt=install_weak_deps=False \
    python3.12 \
    python3.12-pip \
    git \
    curl-minimal \
    tar \
    gzip \
    ca-certificates

echo "[2/4] Creating Python 3.12 virtual environment and installing prebuilt wheels..."
cd "$PROJECT_DIR"
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install --only-binary=:all: \
    --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu \
    -r requirements.txt
.venv/bin/pip install --no-deps --no-build-isolation -e .

echo "[3/4] Installing standalone LLM CLIs (skip if already installed)..."
export PATH="$HOME/.local/bin:$PATH"
command -v claude >/dev/null 2>&1 || curl -fsSL https://claude.ai/install.sh | bash
command -v grok   >/dev/null 2>&1 || curl -fsSL https://x.ai/cli/install.sh | bash
command -v agy    >/dev/null 2>&1 || curl -fsSL https://antigravity.google/cli/install.sh | bash

echo "[4/4] Downloading default FunctionGemma weight into shared Hugging Face CLI cache..."
.venv/bin/python scripts/download-model.py --model functiongemma

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example. Set ROUTER_API_TOKEN before starting."
fi

echo "Setup complete! Start server with:"
echo "  .venv/bin/python -m llm_router.main"
