# システム設計書 (Architecture & Detailed Design)

- 文書ID: DOC-ARC-001
- プロジェクト: llm-router
- 作成日: 2026-12-21
- 参照: [要件定義書](requirements.md), [技術選定・比較評価](tech-selection.md)

---

## 1. 全体アーキテクチャ

```mermaid
flowchart TD
    subgraph Clients["外部クライアント / 将来連携"]
        WebUI["Webダッシュボード (Browser / xterm.js)"]
        Curl["REST APIクライアント (curl / CI / GitHub Runner)"]
        MCPClient["MCPクライアント (他AIエージェント)"]
        Future["将来アダプタ (Slack / Notion / Webhook)"]
    end

    subgraph App["llm-router (Python 3.12 / FastAPI + Uvicorn)"]
        APILayer["API / Web / MCP層 (FastAPI + WebSocket + FastMCP)"]
        Orchestrator["ルーティング・オーケストレータ"]
        LocalLLM["ローカルLLM判定器 (Rule Filter + FunctionGemma / Gemma4 E2B)"]
        HandoffMgr["ハンドオフ・共有コンテキスト管理"]
        AuthMgr["認証状態監視・自動再認証 / ログイン誘導"]
        SessionMgr["セッションマネージャ (SessionBackend抽象層)"]
    end

    subgraph Backends["セッションバックエンド (切替可能)"]
        PtyBE["NativePtyBackend (推奨デフォルト: Python標準pty + pyte)"]
        TmuxBE["TmuxBackend (オプション: tmux)"]
    end

    subgraph CLIs["対象LLM CLIプロセス (永続セッション)"]
        Claude["claude (Claude Code)"]
        Grok["grok (Grok Build)"]
        Gemini["agy (Antigravity CLI)"]
    end

    subgraph Storage["永続化・共有領域"]
        StateDir[".llm-router/ (handoff / logs / shared / config)"]
        CredVol["認証ボリューム (~/.claude, ~/.grok, ~/.gemini)"]
    end

    WebUI <--> APILayer
    Curl <--> APILayer
    MCPClient <--> APILayer
    Future <--> APILayer

    APILayer --> Orchestrator
    APILayer <--> SessionMgr
    Orchestrator <--> LocalLLM
    Orchestrator <--> HandoffMgr
    Orchestrator <--> AuthMgr
    Orchestrator <--> SessionMgr

    SessionMgr --> PtyBE
    SessionMgr --> TmuxBE

    PtyBE <--> Claude
    PtyBE <--> Grok
    PtyBE <--> Gemini
    TmuxBE <--> Claude
    TmuxBE <--> Grok
    TmuxBE <--> Gemini

    HandoffMgr <--> StateDir
    Claude -.-> StateDir
    Grok -.-> StateDir
    Gemini -.-> StateDir
    CLIs <--> CredVol
```

---

## 2. コンポーネント設計

### 2.1 セッションマネージャ (`SessionBackend` 抽象層)
各LLM CLIのライフサイクル管理・入出力送受信・画面状態取得・デバッグアタッチを担う。

```python
# 概念インターフェース（実装は次フェーズ）
class SessionBackend(Protocol):
    async def start(self, provider: str, command: list[str], env: dict[str, str], cwd: str) -> None: ...
    async def stop(self, provider: str) -> None: ...
    async def send_input(self, provider: str, text: str, submit: bool = True) -> None: ...
    async def send_raw(self, provider: str, data: bytes) -> None: ...
    async def read_screen(self, provider: str) -> str: ...
    async def subscribe_output(self, provider: str) -> AsyncIterator[bytes]: ...
    async def resize(self, provider: str, cols: int, rows: int) -> None: ...
    async def is_alive(self, provider: str) -> bool: ...
```

- **NativePtyBackend（デフォルト推奨）**:
  - Python標準ライブラリ `pty`, `os`, `fcntl`, `termios`, `asyncio` で各CLIを疑似端末上で起動する。
  - `pyte`（軽量ピュアPython VT100エミュレータ）で仮想画面バッファを保持し、ANSIエスケープやTUI上書きをクリーンなテキストとして抽出する。
  - Unix Domain Socket（`/tmp/llm-router/<provider>.sock`）を開設し、`scripts/attach.py <provider>` でコンテナ内からデバッグアタッチ可能にする。
  - Webダッシュボードからは WebSocket (`/ws/terminal/{provider}`) 経由で `xterm.js` と双方向接続し、OAuthログインや対話デバッグをブラウザ上で完結させる。
- **TmuxBackend（オプション）**:
  - 環境変数 `SESSION_BACKEND=tmux` で選択可能。
  - 1つの `tmux` セッション（例: `llm-router`）内に `claude`, `grok`, `gemini` のウィンドウ/ペインを作成。
  - ルーターPythonプロセスが再起動してもCLIプロセスが生存する利点がある。Web端末表示時は `tmux attach -t llm-router:<provider>` をPTY経由でブリッジする。

### 2.2 ルーティング・オーケストレータ (`RoutingOrchestrator`)
優先度リストに従い、最適なプロバイダへユーザー指示をルーティングし、異常時にフェイルオーバとハンドオフを制御する。

#### プロバイダ状態遷移
```mermaid
stateDiagram-v2
    [*] --> STARTING
    STARTING --> READY: 起動・認証確認OK
    STARTING --> AUTH_REQUIRED: 未ログイン検知
    STARTING --> ERROR: 起動失敗

    READY --> BUSY: タスク投入
    BUSY --> READY: 応答完了
    BUSY --> RATE_LIMITED: レート制限検知
    BUSY --> AUTH_REQUIRED: 認証切れ検知
    BUSY --> ERROR: タイムアウト/クラッシュ

    RATE_LIMITED --> READY: クールダウン経過 & ヘルス回復
    AUTH_REQUIRED --> READY: 自動再認証 or Web手動ログイン完了
    ERROR --> STARTING: 自動再起動 (バックオフ)

    READY --> DISABLED: 管理者による無効化
    DISABLED --> READY: 管理者による有効化
```

#### ルーティングおよびフェイルオーバ手順
1. 有効（`enabled=True`）かつ優先度順にプロバイダ候補を列挙する。
2. 状態が `READY` の最優先プロバイダを選択（`RATE_LIMITED` でクールダウン満了済みのものは再試行候補とする）。
3. 同一セッションの直前ターンと異なるプロバイダが選ばれた場合、`HandoffManager` から引き継ぎコンテキストを生成し、先頭に付与して送信する。
4. 対象セッションへ入力を送信し、出力ストリームを監視する。
5. 応答完了または異常を **2段判定器（ルールベース + ローカルLLM）** で評価する:
   - **第1段（ルールベース、0ms）**: 明確なHTTP 429 / Rate limit / OAuth URL / Device Code / プロセス終了コード / 入力待ちプロンプト復帰を正規表現と出力静止時間で高速検知。
   - **第2段（ローカルLLM、数十〜数百ms）**: 第1段で曖昧なケース（自然言語での利用上限通知、エラーによる作業中断、不完全な応答、タスク完了判定、次モデルへの引き継ぎ要否・メタデータ抽出）を `LocalRouterLLM` のFunction Calling / JSON出力で判定する。
6. 異常（`RATE_LIMITED`, `AUTH_REQUIRED`, `ERROR`）と判定された場合:
   - プロバイダ状態を更新し、必要なら自動ログイン試行またはWebダッシュボード通知を発行。
   - 現時点までの出力・変更ファイル情報をハンドオフ領域に保存。
   - 次の優先度プロバイダへ自動的にフェイルオーバしてステップ3から再実行する。

### 2.3 ローカルLLM判定器 (`LocalRouterLLM`)
CPU専用・テキストオンリーモードで動作する抽象化レイヤ。

- **バックエンド抽象化**:
  - `LlamaCppBackend`: `llama-cpp-python` のプリビルドCPU wheelを使用。`n_gpu_layers=0`、マルチモーダルプロジェクタ非ロード（テキストオンリーGGUFのみ読込）。
  - `LiteRTLMBackend` (オプション): Gemma 4 E2B の `.litertlm` テキストAPI利用時。
- **デフォルトモデル構成**:
  - `functiongemma-270m-it` (GGUF `Q4_K_M`, 約250MB, ピークRAM 1GB未満)
  - ポータビリティと起動時スピンアップを優先し、Dockerfileのビルド引数 `INCLUDE_FUNCTIONGEMMA=true`（デフォルト）でコンテナ内のHugging Faceキャッシュ互換パスへ同梱可能とする。
  - 出力は必ず厳格なJSONスキーマ（GBNFグラマー制約）に限定し、誤パースを防止する:
    ```json
    {
      "action": "complete | failover_rate_limit | failover_auth | failover_error | wait_more",
      "confidence": 0.92,
      "reason": "Quota exceeded message detected in CLI output",
      "auth_hint": "oauth_url_or_device_code_if_any",
      "handoff_needed": true
    }
    ```
- **オプション構成（高精度ハンドオフ要約モード）**:
  - メモリに余裕がある環境（RAM 8GB以上）では `ROUTER_LLM_MODEL=gemma4:e2b`（テキストオンリーモード）を指定し、フェイルオーバ時の長文会話サマリ生成までローカルLLMで実行可能にする。
  - `gemma4:e2b` は重みサイズが大きいためコンテナへはデフォルト非同梱とし、ユーザーが事前ダウンロード・配置している場合のみ利用可能とする。
- **モデル重みファイル解決優先順（Hugging Face CLIキャッシュ共有）**:
  1. 起動時コマンドライン引数（`--model-path`, `--hf-cache-dir`）
  2. `.env` / 環境変数の明示指定（`ROUTER_LLM_MODEL_PATH`, `HF_HUB_CACHE`, `HF_HOME`）
  3. Hugging Face CLI 標準キャッシュ（`~/.cache/huggingface/hub/models--<org>--<repo>/snapshots/<rev>/`）
  4. コンテナ同梱キャッシュ（`/var/cache/huggingface/hub`、`functiongemma` のみ既定同梱対象）

### 2.4 ハンドオフ・モデル間相互通信 (`HandoffManager`)
モデル切り替え時の作業継続と、モデル間の情報共有を担う。

#### 共有ディレクトリ構造 (`.llm-router/`)
```text
.llm-router/
├── config/
│   └── runtime_state.json        # 動的変更された優先度・有効無効設定
├── handoff/
│   └── <session_id>/
│       ├── context.md            # 最新タスク概要・進捗・残課題（Markdown）
│       ├── events.jsonl          # ターンごとの実行モデル・入出力・フェイルオーバ履歴
│       └── diff_snapshot.txt     # フェイルオーバ時点の作業ディレクトリ差分（git status等）
├── shared/
│   ├── inbox/
│   │   ├── claude/               # 他モデルからclaude宛の共有ファイル
│   │   ├── grok/                 # 他モデルからgrok宛の共有ファイル
│   │   └── gemini/               # 他モデルからgemini宛の共有ファイル
│   └── board.md                  # 全モデル共通の作業掲示板
└── logs/
    ├── claude.log                # 各CLIのローテーション付きトランスクリプト
    ├── grok.log
    ├── gemini.log
    └── router.log
```

#### ハンドオフプロンプト生成方式
- FunctionGemma構成（省メモリ）では、構造化テンプレート（元のユーザー指示 + 直前モデルの末尾出力抜粋 + `context.md` パス + 変更ファイル一覧）を用いて確実に引き継ぎプロンプトを組み立てる。
- Gemma 4 E2B構成では、上記に加えてローカルLLMによる進捗要約を `context.md` に自動追記する。
- モデル間相互通信では、CLIへのシステム指示またはツール案内として `.llm-router/shared/` パスおよびルーターのローカルMCPエンドポイントを提示し、ファイルまたはMCP経由で別モデルへ確認・委譲できるようにする。

### 2.5 認証監視・自動ログイン試行・手動ログイン誘導 (`AuthManager`)
1. **起動時・定期ヘルスチェック**:
   - Claude: `claude auth status` の終了コード確認 + `ANTHROPIC_API_KEY` の有無確認。
   - Grok: `~/.grok/auth.json` の存在・有効性確認 + `XAI_API_KEY` の有無確認。
   - Gemini (`agy`): 認証状態確認 + Google Cloud ADC (`GOOGLE_APPLICATION_CREDENTIALS`) の有無確認。
2. **自動ログイン試行**:
   - 環境変数にAPIキーまたはサービスアカウントADCが設定されている場合、それらをセッション環境変数へ注入して再初期化を試みる。
   - リフレッシュ可能なトークンの場合、CLIの非対話リフレッシュを試行する。
3. **Webダッシュボード手動ログインフロー**:
   ```mermaid
   sequenceDiagram
       participant CLI as LLM CLI (例: grok)
       participant Router as llm-router
       participant Dash as Webダッシュボード
       participant User as 管理者(ブラウザ)

       CLI-->>Router: 認証切れ出力 / Device Code or OAuth URL
       Router->>Router: 状態をAUTH_REQUIREDへ遷移 & 次モデルへフェイルオーバ
       Router-->>Dash: WebSocket通知 (auth_required, url, device_code)
       Dash-->>User: アラート表示 + 認証URLリンク + xterm.js対話画面
       User->>User: 別タブでOAuth/Device Code承認を完了
       User->>Dash: 必要ならxterm.js上でEnter等の対話操作
       CLI-->>Router: 認証成功・プロンプト復帰を検知
       Router->>Router: 状態をREADYへ復帰
       Router-->>Dash: WebSocket通知 (provider_ready)
   ```

---

## 3. インターフェース設計（Webダッシュボード / REST API / MCP）

単一のPythonプロセス（FastAPI + Uvicorn）で以下を統合提供する。

### 3.1 REST API エンドポイント
| メソッド | パス | 概要 |
|---|---|---|
| `GET` | `/healthz` | Livenessチェック（プロセス生存確認） |
| `GET` | `/readyz` | Readinessチェック（ローカルLLMロード済＆最低1プロバイダ起動） |
| `POST` | `/api/v1/tasks` | ユーザー指示の送信（同期応答 or 非同期ジョブID返却） |
| `GET` | `/api/v1/tasks/{task_id}` | タスク実行状態・結果・使用モデル・フェイルオーバ履歴取得 |
| `GET` | `/api/v1/tasks/{task_id}/stream` | タスク出力のSSEストリーミング |
| `GET` | `/api/v1/providers` | 全プロバイダの状態・優先度・有効無効・認証状態一覧 |
| `PUT` | `/api/v1/providers/priority` | 優先度順序の動的変更 |
| `PATCH` | `/api/v1/providers/{name}` | 特定プロバイダの有効/無効切替、再起動、ログイン開始トリガ |
| `GET` | `/api/v1/providers/{name}/logs` | 指定プロバイダの最新ログ・仮想画面スナップショット取得 |
| `GET` | `/api/v1/sessions/{session_id}/handoff` | ハンドオフ履歴・共有コンテキスト取得 |
| `WS` | `/ws/terminal/{name}` | 指定プロバイダの双方向対話ターミナル（`xterm.js` 用） |
| `WS` | `/ws/events` | プロバイダ状態変化・ログイン要求・タスク進捗のリアルタイム配信 |

### 3.2 MCPサーバ (`/mcp`, Streamable HTTP)
`mcp` 公式Python SDK（`FastMCP`）を FastAPI の `lifespan` と統合して `/mcp` にマウントする。

公開ツール一覧:
- `route_prompt(prompt: str, session_id: str | None = None, preferred_provider: str | None = None)` -- ルーティング経由でプロンプトを実行し、結果と担当モデルを返す
- `list_providers()` -- 各プロバイダの状態・優先度・有効/無効を返す
- `update_provider_config(priority: list[str] | None = None, enabled_map: dict[str, bool] | None = None)` -- 優先度や有効/無効を変更する
- `get_handoff_context(session_id: str)` -- セッションの引き継ぎコンテキストを取得する
- `post_shared_message(target_provider: str, message: str)` -- モデル間共有インボックスへメッセージを書き込む

### 3.3 Webダッシュボード UI構成
ビルドツール（webpack/vite等）を不要にするため、FastAPIの静的ファイル配信（素のHTML + CSS + Vanilla JS / HTMX + CDNまたは同梱の `xterm.js`）で構成する。
- **上部ステータスバー**: 各プロバイダ（`claude`, `grok`, `gemini`）の状態バッジ、優先度順、有効/無効スイッチ、認証要否アラート。
- **メイン左ペイン（対話・入力）**: セッション選択、ユーザー指示入力、応答表示（どのモデルが応答したか・フェイルオーバ発生時の経路表示）。
- **メイン右ペイン（ライブターミナル＆ログ）**: タブ切替で各モデルの `xterm.js` 画面またはログを表示。「ログイン開始」「再起動」「優先度アップ/ダウン」ボタンを配置。

---

## 4. ディレクトリ構造案（実装時ターゲット）

```text
llm-router/
├── AGENTS.md
├── LICENSE-MIT
├── LICENSE-APACHE
├── README.md
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── .gitignore
├── pyproject.toml
├── requirements.txt
├── scripts/
│   ├── setup-al2023.sh           # EC2直接展開用セットアップ（ビルド不要）
│   ├── entrypoint.sh             # コンテナ起動スクリプト
│   └── attach.py                 # コンテナ/EC2内からのデバッグアタッチCLI
├── docs/
│   ├── artifacts/                # AI一時生成物（.gitignore除外）
│   ├── design/
│   │   ├── requirements.md
│   │   ├── architecture.md
│   │   └── tech-selection.md
│   └── backlogs/
│       ├── backlog.md
│       ├── features/
│       └── bugs/
├── src/
│   └── llm_router/
│       ├── main.py               # FastAPI + FastMCP エントリポイント
│       ├── config.py             # .env / 環境変数ローダ
│       ├── models.py             # Pydanticスキーマ・状態Enum
│       ├── router/
│       │   ├── orchestrator.py   # ルーティング・フェイルオーバ制御
│       │   ├── rule_detector.py  # 第1段ルールベース検知
│       │   └── local_llm.py      # 第2段ローカルLLM抽象・実装
│       ├── sessions/
│       │   ├── base.py           # SessionBackend抽象
│       │   ├── pty_backend.py    # NativePtyBackend (標準pty + pyte)
│       │   └── tmux_backend.py   # TmuxBackend (オプション)
│       ├── providers/
│       │   ├── base.py           # ProviderAdapter抽象
│       │   ├── claude.py         # Claude Code用アダプタ
│       │   ├── grok.py           # Grok Build用アダプタ
│       │   └── gemini.py         # Antigravity CLI (agy) 用アダプタ
│       ├── handoff/
│       │   └── manager.py        # 引き継ぎ・モデル間共有ファイル管理
│       ├── auth/
│       │   └── manager.py        # 認証監視・自動再認証・URL抽出
│       ├── api/
│       │   ├── routes.py         # REST API & WebSocket
│       │   └── mcp_server.py     # FastMCP ツール定義
│       ├── web/
│       │   └── static/           # ダッシュボードHTML/JS/CSS (ビルド不要)
│       └── adapters/             # 将来拡張用 (Slack / GitHub / Notion)
└── tests/
    ├── unit/
    └── integration/
```

---

## 5. 環境変数・設定設計 (`.env.example` 仕様)

| 変数名 | デフォルト値 | 説明 |
|---|---|---|
| `ROUTER_HOST` | `0.0.0.0` | Web/API/MCPバインドアドレス |
| `ROUTER_PORT` | `8080` | 待ち受けポート |
| `ROUTER_API_TOKEN` | (必須/任意設定) | Web/API/MCPアクセス用Bearerトークン |
| `ROUTER_PRIORITY` | `claude,grok,gemini` | モデルの優先度順（カンマ区切り） |
| `PROVIDER_CLAUDE_ENABLED` | `true` | Claude Codeの有効/無効 |
| `PROVIDER_GROK_ENABLED` | `true` | Grok Buildの有効/無効 |
| `PROVIDER_GEMINI_ENABLED` | `true` | Antigravity CLIの有効/無効 |
| `SESSION_BACKEND` | `pty` | `pty`（推奨・依存ゼロ）または `tmux` |
| `ROUTER_LLM_BACKEND` | `llama_cpp` | `llama_cpp`, `litert_lm`, `rule_only` |
| `ROUTER_LLM_MODEL` | `functiongemma` | 使用モデル種別（`functiongemma` または `gemma4:e2b`） |
| `ROUTER_LLM_MODEL_PATH` | (任意・未指定時はHFキャッシュ自動解決) | ローカルLLMモデルファイル明示パス（CLI引数 `--model-path` が最優先） |
| `HF_HOME` | `~/.cache/huggingface` | Hugging Face CLIと共有するキャッシュルート |
| `ROUTER_LLM_THREADS` | `2` | CPU物理コア数に合わせた推論スレッド数 |
| `ROUTER_LLM_CTX_SIZE` | `2048` | コンテキスト長（省メモリ設定） |
| `ROUTER_STATE_DIR` | `/var/lib/llm-router` | ハンドオフ・共有ファイル・ログ保存先 |
| `ROUTER_WORKSPACE_DIR` | `/workspace` | 各LLM CLIの作業ディレクトリ |
| `ROUTER_TURN_TIMEOUT_SEC` | `300` | 1ターンあたりの最大応答待機秒数 |
| `ROUTER_RATE_LIMIT_COOLDOWN_SEC` | `300` | レート制限検知後のクールダウン秒数 |
| `ANTHROPIC_API_KEY` | (任意) | Claude Codeヘッドレス自動認証用 |
| `XAI_API_KEY` | (任意) | Grok Buildヘッドレス自動認証用 |
| `GOOGLE_APPLICATION_CREDENTIALS` | (任意) | Antigravity CLI ADC認証用パス |

---

## 6. Amazon Linux 2023 コンテナおよびEC2/ECS展開設計

### 6.1 Dockerfile設計方針
- ベースイメージ: `public.ecr.aws/amazonlinux/amazonlinux:2023`
- パッケージ導入: `dnf install -y python3.12 python3.12-pip git curl tar gzip ca-certificates shadow-utils`（**デフォルトでは `tmux` をインストールしない**。拡張DockerfileまたはEC2上で `tmux` が導入されている場合のみ `SESSION_BACKEND=tmux` を選択可能）
- モデル同梱制御: `ARG INCLUDE_FUNCTIONGEMMA=true` により既定では `functiongemma-270m-it` GGUF（約250MB）をコンテナ内のHugging Faceキャッシュ互換パス（`/var/cache/huggingface/hub`）へ同梱し、`--build-arg INCLUDE_FUNCTIONGEMMA=false` 指定時は重み非同梱の軽量イメージも同一Dockerfileから生成可能とする。`gemma4:e2b` はデフォルト非同梱とする。
- Pythonパッケージ導入: `pip3.12 install --only-binary=:all: --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu -r requirements.txt`（C++コンパイラ・gcc不要！）
- LLM CLI導入: 各公式ネイティブバイナリインストーラ（`claude`, `grok`, `agy`）を実行し、Node.js不要で完結。
- 非rootユーザー（`router` UID 1000）で実行。
- 拡張性: ユーザーが `FROM llm-router:latest` で独自のツール（`gh` CLI, AWS CLI, プロジェクト固有SDK等）を追加しやすいよう、作業ディレクトリ・環境変数・カスタム起動フックスクリプト（`/etc/llm-router/entrypoint.d/*.sh`）を用意する。

### 6.2 EC2直接展開方針
- `scripts/setup-al2023.sh` により、AL2023 EC2インスタンスへリポジトリをコピーしてスクリプトを実行するだけで同一環境を構築（ソースコンパイル一切なし）。
- `systemd` サービス化テンプレートを同梱し、OS起動時の自動立ち上げとログの `journald` 連携を可能にする。

### 6.3 デバッグ・セッション直接操作設計（README記載予定内容）
1. **コンテナ内シェルへの侵入**:
   ```bash
   docker exec -it llm-router /bin/bash
   ```
2. **NativePtyBackend使用時のセッションアタッチ**:
   ```bash
   docker exec -it llm-router python3.12 /app/scripts/attach.py claude
   # デタッチ: Ctrl+] を押下（CLIプロセス自体は終了しない）
   ```
3. **TmuxBackend使用時のセッションアタッチ**:
   ```bash
   docker exec -it llm-router tmux attach -t llm-router
   # デタッチ: Ctrl+b -> d
   ```
4. **Webダッシュボードからのデバッグ**:
   ブラウザで `http://<host>:8080/` を開き、対象モデルのターミナルタブから直接操作・ログ確認を行う。

---

## 7. セキュリティ設計

1. **認証・認可**: Webダッシュボード・REST API・MCP・WebSocketすべてに `ROUTER_API_TOKEN` 認証を必須化（ローカル開発時のみ明示的に無効化可能）。EC2/ECS運用時はALB/リバースプロキシでのTLS終端を前提とする。
2. **認証情報の保護**: `~/.claude`, `~/.grok`, `~/.gemini` 等のクレデンシャルは永続ボリューム（Docker Volume / EFS）に分離し、パーミッション `0700` / `0600` を強制。ログ出力時にトークン・APIキーパターンを自動マスキングする。
3. **コマンドインジェクション防止**: シェル経由（`shell=True`）の起動を禁止し、`execve` 相当の引数配列でCLIを起動する。ユーザー入力はPTY標準入力ストリームとしてのみ渡す。
4. **OAuth/ログインの正当性**: 自動ログインは正規のAPIキー・ADC・リフレッシュトークンに限定し、CAPTCHAや対話型OAuth同意を迂回・自動化しない。

---

## 8. 拡張設計：統一プロバイダ設定（ローカルLLM / 外部HTTPサービス）と外部連携アダプタ

### 8.1 統一プロバイダ抽象化 (`ExecutionProvider` / FEAT-009)
優先順位リストの対象を従来の3つの対話型CLI（`claude`, `grok`, `gemini`）に限定せず、ローカルLLMおよび外部HTTP LLMサービスを同一の優先度・フェイルオーバ・ハンドオフ制御へ統合する。

- **設定ファイル**: `providers.json`（環境変数 `ROUTER_PROVIDERS_CONFIG` またはCLI引数 `--providers-config` で指定、既定パス `./providers.json`）。
  - リポジトリ既定の `providers.json` には `claude > grok > gemini` をデフォルト記載する。
  - `claude > grok > gemini` は設定ファイルに記載されている場合のみ有効とし、**設定ファイルが存在しない・またはプロバイダ定義が空の場合は `local_llamacpp` の `functiongemma` のみ** を唯一のデフォルトプロバイダとして動作させる。
- **秘密情報の分離**: APIキーの生値はJSONへ記載せず、`api_key_env`（例: `"OPENAI_API_KEY"`）のように環境変数名参照のみを許可する。
- **対応プロバイダ種別 (`type`)**:
  - `cli_pty`: 従来の永続PTY/tmux対話CLI（`claude`, `grok`, `agy`, 任意CLI）
  - `local_llamacpp`: ローカルCPU/GGUF直接推論（`functiongemma`, `gemma4:e2b`, 任意GGUF。HFキャッシュ共有、テキストオンリー、`fallback_only` フラグ対応）
  - `openai_compatible`: OpenAI Chat Completions 互換 HTTP/SSE 接続（Ollama, `llama-server`, vLLM, LM Studio, OpenAI, xAI, OpenRouter, LiteLLM Proxy, Bedrock Access Gateway 等へ単一実装で接続）
  - `anthropic_http`: Anthropic Messages API 直接接続（拡張スロット）

### 8.2 外部連携アダプタ基盤 (`IntegrationAdapter` / FEAT-010 から FEAT-012)
- `src/llm_router/adapters/` 配下に共通プロトコル `IntegrationAdapter`（`on_task_completed`, `on_failover`, `on_auth_required` フック + HMAC署名付きWebhook通知）を配置する。
- **GitHub Self-Hosted Runner (`FEAT-010`)**: PR単位の `session_id` マッピングと `scripts/gh-router-job.py` による PRレビュー / テスト解析 / IssueからのドラフトPR作成。
- **Slack (`FEAT-011`)**: インバウンドポート不要の Socket Mode をデフォルトとし、許可チャンネル・スレッド単位のセッション継続応答を提供。
- **Notion (`FEAT-012`)**: 完了タスクやハンドオフ履歴を `mask_secrets()` 適用後にMarkdownからNotionブロックへ変換して自動・明示書き出し。

