# 要件定義書 (Requirements Specification)

- 文書ID: DOC-REQ-001
- プロジェクト: llm-router
- 作成日: 2026-12-21
- ステータス: Draft (設計レビュー前)
- ライセンス: MIT OR Apache-2.0 (Copyright 2026 aofusa)

---

## 1. プロジェクト概要と目的

本システム `llm-router` は、複数の対話型LLM CLIツール（Claude Code / Grok Build / Antigravity CLI）をバックグラウンドの永続セッション上で起動・維持し、ローカルLLMを用いてルーティング・状態判定・フェイルオーバ・作業引き継ぎを行うルーティングアプリケーションである。

### 解決する課題
1. **利用制限・障害による作業中断の解消**: 特定LLMサービスのレート制限（429等）、クォータ超過、認証切れ、応答不能が発生しても、次の優先度のLLMサービスへ自動的に切り替え、途中までの作業文脈を引き継いで処理を完遂する。
2. **セッション継続性の維持**: 都度ワンショット実行するのではなく、永続セッション上で各CLIを維持することで、連続したユーザー指示を同一文脈で処理可能にする。
3. **低スペック・ビルド不要な運用性**: Amazon Linux 2023（AL2023）上のCPU専用・低メモリ環境で動作し、Dockerコンテナ運用だけでなくEC2へのファイルコピーによる直接展開でもコンパイル不要で稼働させる。
4. **統合操作・外部連携の容易化**: Webダッシュボードからの監視・操作・手動ログインに加え、REST APIとMCP（Model Context Protocol）を公開し、将来のGitHub Self-Hosted Runner、Slack、Notion等との連携基盤とする。

---

## 2. 機能要件 (Functional Requirements)

### FR-01: マルチLLM CLIセッション管理
- 対象LLMサービスCLI:
  1. `claude` (Claude Code CLI)
  2. `grok` (Grok Build CLI)
  3. `gemini` (Antigravity CLI: コマンド名 `agy`)
- 各LLMサービスを永続的な疑似端末（PTY）または `tmux` セッション上で起動・常駐させる。
- ユーザー入力をテキストとして対象セッションへ送信し、同一セッションを維持したまま連続した指示を処理できる。
- セッションバックエンドは抽象化し、デフォルトの **Python標準 `pty` ベース（外部依存ゼロ）** と、オプションの **`tmux` ベース** を環境変数で切り替え可能とする。

### FR-02: 優先度制御と有効/無効切替
- デフォルト優先度: `claude > grok > gemini`
- `.env` ファイルおよび環境変数（例: `ROUTER_PRIORITY=claude,grok,gemini`, `PROVIDER_CLAUDE_ENABLED=true`）で初期設定を行える。
- 実行中でもWebダッシュボード・REST API・MCPから優先度変更および各プロバイダの有効/無効を動的に切り替えられる（変更内容は永続化可能）。

### FR-03: ローカルLLMによるルーティングと状態判定
- ルーティング判定（利用可否判定、応答異常検知、フェイルオーバ判断、ハンドオフ要否判定）をローカルLLMで実行する。
- ローカルLLMは **CPUのみ** で動作し、**テキストオンリーモード**（画像・音声エンコーダ非ロード）で省メモリ動作させる。
- 採用候補モデル（`functiongemma`, `bonsai2:2b/4b/9b`, `gemma4:e2b` 等）を比較評価し、抽象化インターフェース `LocalRouterLLM` 経由でモデルを差し替え可能にする。
  - デフォルト推奨: **2段ハイブリッド方式（ルールベース高速フィルタ + `functiongemma-270m-it` GGUF Q4_K_M）**
  - 高精度要約オプション: **`gemma4:e2b` テキストオンリーモード（GGUF Q3_K_S / Q4_0 または LiteRT-LM）**

### FR-04: 自動フェイルオーバと作業引き継ぎ（ハンドオフ）
- 優先度が高い順にリクエストを送付する。
- 以下の事由によりモデルが応答できない場合、自動的に次の優先度の有効なモデルへルーティングする:
  - レート制限 / 利用制限（429、クォータ超過、cooldownメッセージ等）
  - 認証切れ / ログイン要求（401/403、OAuth/Device Codeプロンプト等）
  - 無応答タイムアウト / プロセスクラッシュ
  - ユーザーによる手動無効化
- **モデル間引き継ぎ**: モデルをまたぐ際、直前モデルで実施していた作業内容・経過・変更ファイル情報・未完了タスクを共有ハンドオフ領域（`.llm-router/handoff/<session_id>/`）に記録し、引き継ぎプロンプトと共に次モデルへ投入する。

### FR-05: モデル間相互通信（IPC）
- 各LLMサービス間で、共有ファイル（`.llm-router/shared/`）およびルーター提供の内部API/MCPツールを通じて相互に情報受け渡し・作業委譲ができる仕組みを提供する。
- 例: あるモデルが作業途中のメモ・設計書・チェックポイントを共有ディレクトリに書き出し、別モデルがそれを読み込んで続行する。

### FR-06: 自動ログイン試行とWebダッシュボード経由の手動ログイン
- 認証切れ（`AUTH_REQUIRED`）を検知した場合:
  1. **自動ログイン試行（可能な範囲）**: 環境変数にAPIキーやADC（Application Default Credentials）が設定されている場合、またはサイレントトークン更新コマンドが利用可能な場合は自動で再認証を試行する。
  2. **手動ログイン誘導**: ブラウザOAuthやDevice Code認証（例: `grok login --device-auth`, `claude auth login`, `agy`）が必要な場合は、CLI出力からURL・Device Codeを抽出し、Webダッシュボードに通知・表示する。
  3. **セキュリティ原則**: CAPTCHAや対話型OAuth同意画面の自動バイパスは行わず、正当なユーザー操作をWebダッシュボード（URLクリック＋埋め込み対話ターミナル `xterm.js`）で完結させる。
  4. 当該モデルがログイン待ちの間も、次優先度モデルへ自動フェイルオーバしてサービスを継続する。

### FR-07: 管理用Webダッシュボード
- Python製Webアプリ（FastAPI + WebSocket + 軽量フロントエンド）として提供する。
- 主な画面・機能:
  - プロバイダ一覧・状態監視（`READY`, `BUSY`, `RATE_LIMITED`, `AUTH_REQUIRED`, `DISABLED`, `ERROR`）
  - 優先度のドラッグ/ボタン並び替え、有効/無効トグル
  - ユーザー入力フォームと応答ストリーム表示（ルーティング先モデルとフェイルオーバ履歴も可視化）
  - 各モデルのライブセッション画面・ログ閲覧（WebSocket + `xterm.js` による対話ターミナル表示およびログイン操作）
  - ログイン要求アラート（OAuth URL・Device Code表示）

### FR-08: REST APIおよびMCPサーバ公開
- **REST API** (`curl` や外部システムからの利用):
  - タスク投入（同期/非同期/SSEストリーミング）、セッション一覧、プロバイダ状態取得・優先度変更、ログ取得、ヘルスチェック（`/healthz`, `/readyz`）
- **MCPサーバ** (他のAIエージェントからの利用):
  - FastAPIに公式 `mcp` Python SDK（`FastMCP` / Streamable HTTPトランスポート）を `/mcp` でマウントし、ルーティング実行・状態確認・優先度制御・ハンドオフ取得などのツールを公開する。

---

## 3. 非機能要件 (Non-Functional Requirements)

| 区分 | 要件ID | 要件内容 | 目標値・基準 |
|---|---|---|---|
| 実行環境 | NFR-01 | Amazon Linux 2023 (AL2023) のみで動作すること | x86_64 / arm64 対応 |
| 依存最小化 | NFR-02 | 依存はAL2023標準パッケージ、Python 3.12、3つのLLM CLI、（任意で `tmux`）のみ | Node.js / Rust / C++コンパイラ不要 |
| ビルド不要 | NFR-03 | EC2へのファイルコピー＋セットアップスクリプト実行のみで動作し、ネイティブビルドを行わない | `pip --only-binary=:all:` 運用 |
| 省リソース | NFR-04 | 低スペックCPU専用サーバで動作すること | ローカルLLM単体 RAM 1GB未満（FunctionGemma構成時）、全体 2GB〜4GB RAM 目標 |
| 拡張性 | NFR-05 | Dockerfileをベースにユーザーが柔軟に拡張できる構成 | レイヤ構造の明確化、非root実行、エントリポイント拡張フック |
| 設定外部化 | NFR-06 | 環境依存情報はすべて `.env` または環境変数で設定可能（12-Factor App準拠） | ハードコード禁止 |
| デバッグ性 | NFR-07 | コンテナ内および各CLIセッションへ直接入って調査・操作できる手順をREADMEに明記 | `docker exec` + `routerctl attach` / `tmux attach` |
| セキュリティ | NFR-08 | API/Webダッシュボードの認証、認証情報のパーミッション保護、コマンドインジェクション対策 | Bearer Token / Basic認証、PTY入力サニタイズ、認証情報ボリューム分離 |
| 可用性 | NFR-09 | 単一プロバイダ障害時に別プロバイダへ自動縮退し、業務を止めない | フェイルオーバ切替目標 5秒以内（検知後） |

---

## 4. 対象LLM CLIの仕様調査サマリ（2026-12時点）

| 項目 | Claude Code (`claude`) | Grok Build (`grok`) | Antigravity CLI (`agy`) |
|---|---|---|---|
| ネイティブ導入 | `curl -fsSL https://claude.ai/install.sh \| bash` | `curl -fsSL https://x.ai/cli/install.sh \| bash` | `curl -fsSL https://antigravity.google/cli/install.sh \| bash` |
| Node.js要否 | 不要（スタンドアロンバイナリ） | 不要（シェルインストーラ版） | 不要（Go製バイナリ、glibc >= 2.28） |
| ヘッドレス認証 | `ANTHROPIC_API_KEY` または `~/.claude` 永続化 | `XAI_API_KEY` または `grok login --device-auth` (`~/.grok/auth.json`) | Google OAuth または `gcloud auth application-default login` (ADC) |
| 認証状態確認 | `claude auth status` (終了コード0/非0) | 認証ファイル / CLI出力検知 | CLI出力 / ADC確認 |
| レート制限検知 | `429` / `Rate limit` / クォータメッセージ | `429` / 利用制限メッセージ | クォータ超過 / レート制限メッセージ |

---

## 5. 将来ユースケースと拡張設計ポイント（現時点は実装不要・設計対応のみ）

1. **GitHub Self-Hosted Runner連携**:
   - PRレビュー、自動テスト実行、Issueからの自動PR生成。
   - 対応方針: REST API / CLIクライアント経由で非同期ジョブ投入・結果JSON取得が可能。ワークスペースディレクトリをタスクごとに指定可能にする。
2. **Slack連携**:
   - メンションや特定チャンネル投稿への自動応答。
   - 対応方針: `adapters/` 拡張ポイントとWebhook/イベントコールバック（タスク完了時Webhook通知）を設計に含め、SlackスレッドIDとルーターの `session_id` を1対1マッピング可能にする。
3. **Notion連携**:
   - 調査結果やユーザー入力内容のNotion書き出し。
   - 対応方針: タスク完了イベントフック（Post-Task Hook）および構造化Markdown出力により、Notion連携アダプタを後付けできる構造にする。
4. **AWS EC2 / ECS展開**:
   - EC2: `scripts/setup-al2023.sh` + `systemd` サービスユニットテンプレートを想定。
   - ECS (Fargate / EC2): ヘルスチェックエンドポイント（`/healthz`, `/readyz`）、EFSボリュームによる認証情報・状態永続化、AWS Secrets Manager / Parameter Store からの環境変数注入に対応。

---

## 6. エッジケースと異常系要件

- **全プロバイダ利用不可時**: 全モデルがレート制限・未ログイン・無効の場合、明確なエラー理由一覧とリトライ推奨時間（`Retry-After`）を返し、Webダッシュボードへアラート表示する。
- **同時リクエスト競合**: 同一セッションへの同時送信はセッション単位の非同期ロック（`asyncio.Lock`）＋キューで直列化する。
- **出力の巨大化・無限ループ**: 1ターンあたりの最大待機時間（タイムアウト）および最大出力バイト数を設定可能にし、リングバッファでメモリ枯渇（OOM）を防ぐ。
- **ANSI制御文字・TUI描画ノイズ**: 各CLIのスピナーやカラーコードを `pyte`（仮想端末エミュレータ）またはANSIストリッパで正規化してからローカルLLM判定・API応答に用いる。
- **ログイン途中でのキャンセル・タイムアウト**: 手動ログイン操作にタイムアウトを設け、未完了のまま放置されてもセッションがデッドロックしないようにする。
