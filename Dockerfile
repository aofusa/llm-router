# Amazon Linux 2023 based container for the llm-router server (no Rust/C/Node.js build steps).
# The desktop app is not part of this image: see client/docker/ for its cross builds.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023

ARG INCLUDE_FUNCTIONGEMMA=true
ARG INSTALL_CLIS=true
# Optional accounts (ROUTER_ACCOUNTS_ENABLED=true): adds argon2-cffi
ARG INSTALL_ACCOUNTS=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    ROUTER_HOST=0.0.0.0 \
    ROUTER_PORT=8080 \
    SESSION_BACKEND=pty \
    ROUTER_LLM_BACKEND=llama_cpp \
    ROUTER_LLM_MODEL=functiongemma \
    ROUTER_BUNDLED_HF_CACHE=/var/cache/huggingface/hub \
    ROUTER_STATE_DIR=/var/lib/llm-router \
    ROUTER_WORKSPACE_DIR=/workspace \
    PATH="/home/router/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Install only AL2023 standard packages and Python 3.12 (tmux is intentionally omitted by default)
RUN dnf install -y --setopt=install_weak_deps=False \
        python3.12 \
        python3.12-pip \
        git \
        curl-minimal \
        tar \
        gzip \
        ca-certificates \
        shadow-utils \
    && dnf clean all \
    && rm -rf /var/cache/dnf

# Optional external services (Slack, Notion): the .NET runtime needs ICU for culture-aware text.
# The tools themselves are installed later from the settings screen into ROUTER_STATE_DIR.
ARG INSTALL_SERVICES=false
RUN if [ "$INSTALL_SERVICES" = "true" ]; then \
        dnf install -y --setopt=install_weak_deps=False libicu && dnf clean all && rm -rf /var/cache/dnf; \
    fi

# Create non-root runtime user and directories
RUN useradd -m -u 1000 -s /bin/bash router \
    && mkdir -p /app /workspace /var/lib/llm-router /var/cache/huggingface/hub /etc/llm-router/entrypoint.d \
    && chown -R router:router /app /workspace /var/lib/llm-router /var/cache/huggingface /etc/llm-router

WORKDIR /app

# Install prebuilt Python wheels only (no C/C++ compiler required)
COPY requirements.txt pyproject.toml ./
RUN python3.12 -m pip install --no-cache-dir --only-binary=:all: \
        --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu \
        -r requirements.txt

RUN if [ "$INSTALL_ACCOUNTS" = "true" ]; then \
        python3.12 -m pip install --no-cache-dir --only-binary=:all: "argon2-cffi>=23.1.0,<26.0.0"; \
    fi

COPY --chown=router:router src ./src
COPY --chown=router:router scripts ./scripts
COPY --chown=router:router .env.example providers.json README.md LICENSE-MIT LICENSE-APACHE ./

RUN chmod +x /app/scripts/entrypoint.sh /app/scripts/attach.py /app/scripts/download-model.py

USER router

# Optionally install native standalone LLM CLIs (Node.js not required)
RUN if [ "$INSTALL_CLIS" = "true" ]; then \
        curl -fsSL https://claude.ai/install.sh | bash || true; \
        curl -fsSL https://x.ai/cli/install.sh | bash || true; \
        curl -fsSL https://antigravity.google/cli/install.sh | bash || true; \
    fi

# Optionally bundle lightweight FunctionGemma (~250MB) into HF-compatible cache for instant spin-up
# Gemma 4 E2B is intentionally NOT bundled; mount host HF cache or pass --model-path to use it.
RUN if [ "$INCLUDE_FUNCTIONGEMMA" = "true" ]; then \
        python3.12 /app/scripts/download-model.py \
            --model functiongemma \
            --cache-dir /var/cache/huggingface/hub; \
    fi

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python3.12 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
