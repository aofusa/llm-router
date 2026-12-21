# FEAT-009: 統一プロバイダ設定 (`providers.json`) とローカルLLM / 外部HTTPサービス対応

- ステータス: TODO (設計済・実装待ち)
- 優先度: P1
- 依存: FEAT-005, FEAT-007
- 関連設計: [システム設計書](../../design/architecture.md), [技術選定・比較評価](../../design/tech-selection.md)

## 概要・背景
現状のルーティング対象は3つの対話型CLI（`claude`, `grok`, `gemini`）に固定されている。
クラウドCLIが全滅した際やオフライン環境でも処理を継続でき、かつ Ollama / llama-server / vLLM / OpenAI互換外部API とも柔軟に連携できるよう、**ローカルLLMおよび外部HTTPサービスを優先順位リストの対等なプロバイダとして組み込める統一プロバイダ設定・実行基盤**を設計・実装する。

## 設定方式の比較と推奨案

| 方式 | 動的更新(Web/API) | 秘密情報分離 | 可読性・検証 | 判定 |
|---|---|---|---|---|
| **JSON (`providers.json`) + Pydantic/JSON Schema + `api_key_env` 参照** | **高（標準 `json` で読み書き可）** | **高（キー値は `.env` に分離）** | **高** | **採用推奨** |
| YAML (`providers.yaml`) | 中（PyYAML依存・型誤解釈リスク） | 高 | 高 | 不採用 |
| TOML (`providers.toml`) | 低（書込に別ライブラリ要） | 高 | 高 | 不採用 |
| `.env` のみで全プロバイダ定義 | 低（環境変数が爆発） | 中 | 低 | 不採用 |
| SQLite DB | 高 | 中 | 低（テキスト編集不可） | 不採用 |

## 詳細設計

### 1. 統一 `ExecutionProvider` 抽象層
全プロバイダを以下の4種別（`type`）に分類し、`RoutingOrchestrator` からは単一の非同期インターフェースで扱う:

1. **`cli_pty`**: 既存の永続PTY / tmux 対話CLI（`claude`, `grok`, `agy`, 任意CLI）
2. **`local_llamacpp`**: ローカルCPU/GGUF直接推論（`llama-cpp-python` テキストオンリー。HFキャッシュ共有および `model_path` 指定対応。セッション単位の会話履歴を `.llm-router/sessions/<session_id>.jsonl` で維持）
3. **`openai_compatible`**: OpenAI Chat Completions 互換 HTTP/SSE クライアント（Ollama `http://host:11434/v1`, `llama-server`, vLLM, LM Studio, OpenAI, xAI, OpenRouter, LiteLLM Proxy, Bedrock Access Gateway 等へ単一実装で接続可能）
4. **`anthropic_http`** (将来拡張スロット): Anthropic Messages API 直接接続用

### 2. 設定ファイルスキーマ案 (`providers.json`)
- 環境変数 `ROUTER_PROVIDERS_CONFIG`（またはCLI引数 `--providers-config`）でJSONパスを指定（既定パス: `./providers.json`）。
- リポジトリ同梱の既定 `providers.json` には `claude > grok > gemini` をデフォルト記載する。
- **設定ファイルが存在しない、または `providers` 配列が空の場合は、`claude > grok > gemini` を自動生成せず、`local_llamacpp` の `functiongemma` のみ** を唯一のプロバイダとして起動する。
- **セキュリティ原則**: APIキーの生値をJSONに書かせず、`api_key_env` で環境変数名のみを指定する（GitHub公開時の秘密情報漏えい防止）。接続先URLは SSRF 対策として許可スキーム（`http`/`https`）と設定ベース許可リストで検証する。

```json
{
  "version": 1,
  "default_priority": ["claude", "grok", "gemini", "local-gemma4", "ollama-qwen"],
  "providers": [
    {
      "id": "claude",
      "type": "cli_pty",
      "enabled": true,
      "command": "claude",
      "adapter": "claude",
      "capabilities": ["coding", "agent"]
    },
    {
      "id": "grok",
      "type": "cli_pty",
      "enabled": true,
      "command": "grok",
      "adapter": "grok",
      "capabilities": ["coding", "agent"]
    },
    {
      "id": "gemini",
      "type": "cli_pty",
      "enabled": true,
      "command": "agy",
      "adapter": "gemini",
      "capabilities": ["coding", "agent"]
    },
    {
      "id": "local-gemma4",
      "type": "local_llamacpp",
      "enabled": true,
      "fallback_only": true,
      "model_preset": "gemma4:e2b",
      "model_path": "",
      "n_ctx": 4096,
      "n_threads": 4,
      "text_only": true,
      "capabilities": ["chat", "offline", "summary"]
    },
    {
      "id": "ollama-qwen",
      "type": "openai_compatible",
      "enabled": false,
      "base_url": "http://127.0.0.1:11434/v1",
      "model": "qwen2.5-coder:7b",
      "api_key_env": "OLLAMA_API_KEY",
      "timeout_sec": 120,
      "capabilities": ["coding", "chat", "local_http"]
    },
    {
      "id": "external-openai",
      "type": "openai_compatible",
      "enabled": false,
      "base_url": "https://api.openai.com/v1",
      "model": "gpt-4o",
      "api_key_env": "OPENAI_API_KEY",
      "timeout_sec": 120,
      "capabilities": ["coding", "chat", "cloud_http"]
    }
  ]
}
```

### 3. 追加の設計提案（よりよい運用性のため）
- **`fallback_only` フラグ**: ローカルLLM（例: `local-gemma4`）を「通常時は使わず、上位のクラウドCLIがすべてレート制限・未ログインのときだけ自動フォールバック先として使う」運用を可能にする。
- **フェイルオーバ判定の統一**: `openai_compatible` では HTTP 429 / 401 / 403 / 5xx / タイムアウトを直接 `RouteDecision` にマップし、CLIと同一のクールダウン・ハンドオフ制御へ統合する。
- **Webダッシュボード / API / MCP 対応**: 動的プロバイダID（固定の3種制限を解除）に対応し、Web画面からローカルLLMや外部HTTPプロバイダの優先度変更・有効/無効切替・疎通テストを行えるようにする。

## 受け入れ基準 (Acceptance Criteria)
- [ ] リポジトリ既定の `providers.json` に `claude > grok > gemini` がデフォルト記載されており、読み込み時にその優先順位で動作する。
- [ ] 設定ファイルが存在しない・または空の場合は `claude > grok > gemini` を自動登録せず、`local_llamacpp` の `functiongemma` のみで起動・応答する。
- [ ] `local_llamacpp` プロバイダ（`functiongemma` / `gemma4:e2b` / 任意GGUF）が優先順位リストに含められ、上位CLIの429発生時に自動でハンドオフ・応答できる。
- [ ] `openai_compatible` プロバイダ（モックHTTPサーバおよびOllama互換API）へのルーティング・429フェイルオーバ・会話継続が動作する。
- [ ] `api_key_env` 経由の秘密情報読み込みとログマスキングが機能し、生キーをJSONに保存しない。
- [ ] Webダッシュボード・REST API・MCPのすべてで動的プロバイダIDの優先度変更・有効/無効切替ができる。
- [ ] `scripts/download-model.py` の `functiongemma` デフォルト取得元を `llama.cpp` 公式組織の `ggml-org/functiongemma-270m-it-GGUF` (`functiongemma-270m-it-q8_0.gguf`) へ切り替える。
