# llm-router

複数の対話型LLM CLI（`claude` / `grok` / `agy`）を永続セッション上で維持し、CPU専用・テキストオンリーモードのローカルLLMを用いて優先度ルーティング、異常検知、自動フェイルオーバ、モデル間作業引き継ぎを行うPython製ルーティングアプリケーションです。

Windows / macOS 向けのデスクトップアプリ `app-connector`(Rust + Tauri)は [client/](client/README.md) にあります。以下はサーバの説明です。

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

- **チャット画面**: `http://127.0.0.1:8080/` を開き、`ROUTER_API_TOKEN` でログインします。会話の履歴と検索、画像・ファイルの添付、モデルと思考の深さの選択、書き込みの承認、CLI の端末、設定(優先度・プロキシ・MCP・Slack / Notion の連携)が使えます。デスクトップアプリと同じ画面です。
- **外部サービスの操作(既定はオフ)**: 「設定」→「外部サービス」で Slack・Notion・AWS を連携できます。必要な道具(.NET SDK・PowerShell 7・Notion CLI・AWS CLI)は、「インストールする」を押したときだけ公式の配布元から取り、`ROUTER_STATE_DIR/tools` に置きます。書き込みは、内容を見て承認するまで送りません。アカウント機能を使うサーバでは使えません。
- **管理ダッシュボード**: 従来の画面は `/dashboard` にあります。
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

## LLM CLI とのやり取り

- CLI は対話画面のまま常駐させ、端末(PTY / tmux)から貼り付けと Enter で入力します。`claude -p` などの単発実行は使いません。
- 会話ごとに別の CLI を動かすため、文脈は混ざりません。常駐させる会話は `ROUTER_MAX_RESIDENT`(既定 3)までで、超えた分は終了し、次に使うときに再開します。
- ログインは、設定画面の「ログイン」で開く端末から公式 CLI を操作して行います。llm-router は認証情報を読みません。
- REST API / MCP からの依頼は従来どおりで、書き込みの可否は CLI 自身の設定に従います。画面での承認を必ず求めるのはチャット画面からの依頼だけです。
- Grok のフックは、アカウント機能を使わない場合は入れません(`~/.grok` を変更しないため)。画面の読み取りで完了や制限を判定します。

## ファイル経由のコマンド実行(オプション、既定は無効)

コマンドを直接実行できない CLI のために、作業フォルダの `.handoff` に書かれた依頼をサーバが代わりに実行します。チャット画面の「設定」→「コマンド実行」でオンにします。オンの間は、依頼されたコマンドを確認なしで実行します(「実行の前に確認する」をオンにすると、そのつど確認します)。アカウント機能とは併用できません。

## アカウント機能(オプション、既定は無効)

既定ではアカウントはなく、`ROUTER_API_TOKEN` を知る人が 1 組の会話と設定を共有します。複数人で使う場合だけ有効にします。

```bash
.venv/bin/python -m pip install --only-binary=:all: "argon2-cffi>=23.1.0,<26"
ROUTER_ACCOUNTS_ENABLED=true .venv/bin/python -m llm_router.main
```

- 最初に開いた画面で `ROUTER_API_TOKEN` を入力し、管理者を作ります。それまでの会話は管理者に引き継がれます。利用者は「設定 > アカウント」で加えます。
- 会話・設定・CLI のログインは利用者ごとに分かれます。CLI は各自の契約でログインしてください。
- CLI は隔離して動かし、ほかの利用者のファイル・サーバの環境変数・ほかの端末には届きません。Linux の Landlock と seccomp を使うため、**root 権限も追加のパッケージも要りません**(サーバと同じ一般ユーザーで動きます)。Docker の既定の設定でも使えます。
- 必要なのは Landlock が有効な Linux 5.19 以降です。Amazon Linux 2023 では 2023.8.20250808 以降を使ってください(Landlock は 2023.8.20250804 で有効になりましたが、その版は別の不具合で回収されています)。`cat /sys/kernel/security/lsm` に `landlock` があれば使えます。使えない環境では起動しません。
- `ROUTER_ACCOUNTS_ISOLATION=none` で隔離を外せますが、LLM に実行させたコマンドから他人の認証情報を読めるようになります。Linux 以外ではこの指定が必要です。
- 隔離で防げないこと: Linux 6.12 より前では、ほかの利用者の CLI やサーバのプロセスを止める信号を送れます(内容は読めません)。プロセスの名前と引数は見えます。サーバの中で動くほかの TCP サービスにはつながります。
- 隔離した CLI では、Unix ソケットを使う道具(Docker、ssh-agent など)と `/tmp` は使えません。一時ファイルは `$TMPDIR`(利用者専用)に置かれます。
- 一般の利用者は自由なシェルを開けません。ただし、CLI の中でのコマンド実行(Claude の `!` など)は、その利用者の隔離された環境の中でできます。
- CLI が複数のファイルからなる場合(Node.js 版など)は、その場所を `ROUTER_ACCOUNTS_SANDBOX_RO` に指定します。
- Docker では `--build-arg INSTALL_ACCOUNTS=true` で必要なライブラリが入ります(このイメージのビルドは未検証)。
- 無効に戻してもデータは消えません。利用者別の会話は表示されなくなります。

---

## デバッグ手順（コンテナおよび各CLIセッションへの直接侵入）

### 1. コンテナ内のシェルへ入る

```bash
docker exec -it llm-router /bin/bash
```

### 2. `NativePtyBackend`（デフォルト）の実行中セッションへアタッチする

```bash
docker exec -it llm-router python3.12 /app/scripts/attach.py claude --state-dir /var/lib/llm-router
# 名前を省くと、動いているペインの一覧を表示(会話ごとのペインは claude-1a2b3c4d のような名前)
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
- [サーバ版の設計（チャット・連携・アカウント機能）](docs/design/server-edition.md)
- [開発バックログ](docs/backlogs/backlog.md)
- [プロジェクト運用ガイド (AGENTS.md)](AGENTS.md)

## ライセンス

Dual-licensed under either of:

- MIT License ([LICENSE-MIT](LICENSE-MIT))
- Apache License, Version 2.0 ([LICENSE-APACHE](LICENSE-APACHE))

Copyright (c) 2026 aofusa
