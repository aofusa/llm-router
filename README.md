# llm-router

複数の対話型LLM CLI（`claude` / `grok` / `agy`）を永続セッション上で維持し、CPU専用・テキストオンリーモードのローカルLLMを用いて優先度ルーティング、異常検知、自動フェイルオーバ、モデル間作業引き継ぎを行うPython製ルーティングアプリケーションです。

## 主な特徴

- **永続セッション管理**: デフォルトは外部依存ゼロの `NativePtyBackend`（Python標準 `pty` + `pyte`）。`tmux` がインストールされている環境では `SESSION_BACKEND=tmux` で `TmuxBackend` へ切替可能。
- **優先度ルーティング & 自動フェイルオーバ**: デフォルト優先度 `claude > grok > gemini`。`.env`・環境変数・Webダッシュボード・REST API・MCPから動的に優先度および有効/無効を変更可能。
- **モデル間ハンドオフ & 相互通信**: レート制限・認証切れ・障害時に直前モデルの作業経過とワークスペース差分を `.llm-router/handoff/` へ記録し、次モデルへ引き継ぎ。`.llm-router/shared/` 経由のモデル間共有にも対応。
- **CPU専用・テキストオンリー ローカルLLM**:
  - デフォルト: ルールベース高速フィルタ + `ggml-org/functiongemma-270m-it-GGUF` (`functiongemma-270m-it-q8_0.gguf`, 約278MB, AL2023コンテナ全体実測RSS 約175 から 298 MiB)
  - オプション: `gemma4:e2b` テキストオンリーモード（`ggml-org/gemma-4-E2B-it-GGUF` `Q4_0`, 約2.7GB, AL2023コンテナ全体実測RSS 約513 から 537 MiB、ユーザーがHFキャッシュ等へ配置済の場合に利用可能）
  - Hugging Face CLI (`~/.cache/huggingface/hub`) とキャッシュパスを共有。解決優先順は `--model-path` 引数 -> `.env`/`ROUTER_LLM_MODEL_PATH` -> HFキャッシュ -> コンテナ同梱キャッシュ。
- **統一プロバイダ設定 (`providers.json`)**:
  - リポジトリ既定の [providers.json](providers.json) に `claude > grok > gemini` を記載。設定ファイルが存在しない・または空の場合は `local_llamacpp` の `functiongemma` のみで単体起動します。
  - [providers.example.json](providers.example.json) を参考に、ローカルLLM (`local_llamacpp`) や OpenAI互換HTTPサービス (`openai_compatible`: Ollama / `llama-server` / vLLM / OpenAI等) を任意の優先順位・`fallback_only` 付きで追加できます（APIキーは `api_key_env` による環境変数参照のみ）。
- **外部連携アダプタ**: GitHub Self-Hosted Runner (`scripts/gh-router-job.py`)、Slack、Notion、HMAC署名付きWebhookアダプタを `src/llm_router/adapters/` に収録。
- **Amazon Linux 2023 最適化（ビルド不要）**: Python 3.12 + プリビルドwheel（`--only-binary=:all:`）+ 各ネイティブCLIバイナリのみで動作。Rust/C/C++/Node.jsビルド不要で、DockerコンテナおよびEC2への直接展開の両方に対応。
- **統合インターフェース**: 管理用Webダッシュボード（ノービルド）、REST API、MCPサーバ（Streamable HTTP `/mcp/`）を単一FastAPIアプリで提供。

---

## クイックスタート

### 1. Docker (Amazon Linux 2023) での起動

```bash
cp .env.example .env
# .env の ROUTER_API_TOKEN にランダムな秘密トークンを設定してください
docker compose up -d --build
```

軽量イメージ（`functiongemma` 重み非同梱）としてビルドする場合:

```bash
docker build --build-arg INCLUDE_FUNCTIONGEMMA=false -t llm-router:slim .
```

### 2. Amazon Linux 2023 EC2 への直接展開

リポジトリをEC2へコピーし、セットアップスクリプトを実行するだけです（コンパイル不要）:

```bash
chmod +x scripts/setup-al2023.sh
./scripts/setup-al2023.sh
.venv/bin/python -m llm_router.main --host 127.0.0.1 --port 8080
```

### 3. オプションモデル (`gemma4:e2b`) の利用

`gemma4:e2b` はデフォルトではコンテナに含まれません。Hugging Face CLI または補助スクリプトで共有キャッシュへ取得するか、パスを明示指定して起動します:

```bash
# 方法A: 共有HFキャッシュへダウンロード
python3.12 scripts/download-model.py --model gemma4:e2b
ROUTER_LLM_MODEL=gemma4:e2b python3.12 -m llm_router.main

# 方法B: 起動時コマンドライン引数で明示指定
ROUTER_LLM_MODEL=gemma4:e2b python3.12 -m llm_router.main --model-path /path/to/gemma-4-E2B-it-Q3_K_S.gguf
```

---

## 利用方法 (Web / REST API / MCP)

- **Webダッシュボード**: `http://127.0.0.1:8080/` を開き、`ROUTER_API_TOKEN` でログインします。プロバイダの優先度変更、有効/無効切替、プロンプト送信、各モデルのライブセッション閲覧・手動ログイン操作が可能です。
- **REST API (`curl`)**:
  ```bash
  curl -X POST http://127.0.0.1:8080/api/v1/tasks \
    -H "Authorization: Bearer $ROUTER_API_TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"prompt": "現在のリポジトリ構成を要約してください", "session_id": "sess-01"}'
  ```
- **MCPサーバ (Streamable HTTP)**:
  - エンドポイント: `http://127.0.0.1:8080/mcp/` (`Authorization: Bearer $ROUTER_API_TOKEN`)
  - 提供ツール: `route_prompt`, `list_providers`, `update_provider_config`, `get_handoff_context`, `post_shared_message`

---

## デバッグ手順（コンテナおよび各CLIセッションへの直接侵入）

### 1. コンテナ内のシェルへ入る

```bash
docker exec -it llm-router /bin/bash
```

### 2. `NativePtyBackend`（デフォルト）の実行中セッションへアタッチする

```bash
docker exec -it llm-router python3.12 /app/scripts/attach.py claude --state-dir /var/lib/llm-router
# 対象プロバイダ: claude / grok / gemini
# デタッチ方法: Ctrl+] を押下（背後のCLIセッションは終了しません）
```

### 3. `TmuxBackend`（`tmux` を追加導入して `SESSION_BACKEND=tmux` 指定時）へアタッチする

```bash
docker exec -it llm-router tmux attach -t llm-router
# ウィンドウ切替: Ctrl+b -> n / p
# デタッチ方法:   Ctrl+b -> d
```

---

## ベースDockerfileの拡張例（将来のGitHub Runner / Slack / Notion連携向け）

```dockerfile
FROM llm-router:latest
USER root
# 例: tmux や GitHub CLI (gh) を追加導入
RUN dnf install -y tmux gh && dnf clean all
# 起動時フックの追加例
COPY my-hook.sh /etc/llm-router/entrypoint.d/10-my-hook.sh
RUN chmod +x /etc/llm-router/entrypoint.d/10-my-hook.sh
USER router
```

---

## ドキュメント

- [要件定義書](docs/design/requirements.md)
- [システム設計書](docs/design/architecture.md)
- [技術選定・比較評価マトリクス](docs/design/tech-selection.md)
- [開発バックログ](docs/backlogs/backlog.md)
- [プロジェクト運用ガイド (AGENTS.md)](AGENTS.md)

## ライセンス

Dual-licensed under either of:

- MIT License ([LICENSE-MIT](LICENSE-MIT))
- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE))

Copyright (c) 2026 aofusa
