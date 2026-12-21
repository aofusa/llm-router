# FEAT-010: 外部連携アダプタ共通基盤と GitHub Self-Hosted Runner 連携

- ステータス: TODO (設計済・実装待ち)
- 優先度: P2
- 依存: FEAT-007, FEAT-009
- 関連設計: [要件定義書 §5](../../design/requirements.md), [システム設計書 §1, §4](../../design/architecture.md)

## 概要・背景
`llm-router` を外部サービス（GitHub / Slack / Notion 等）と疎結合に連携させるための共通アダプタ基盤（`src/llm_router/adapters/`）を構築し、第1弾として GitHub Self-Hosted Runner からの呼び出し（PRレビュー、自動テスト、Issueからの自動PR生成）に対応する。

## 詳細設計

### 1. 共通アダプタ基盤 (`src/llm_router/adapters/base.py`)
- `IntegrationAdapter` プロトコル:
  - `startup(orchestrator)` / `shutdown()`
  - イベントフック: `on_task_completed(result)`, `on_failover(event)`, `on_auth_required(event)`
- Webhook通知オプション（`ROUTER_WEBHOOK_URL` + HMAC-SHA256署名ヘッダ `X-Router-Signature`）により、外部システムが非同期完了通知を安全に受信可能。
- セッションID規約による文脈分離（例: `gh-pr-<owner>-<repo>-<num>`, `slack-<channel>-<thread_ts>`）。

### 2. GitHub Self-Hosted Runner 連携 (`src/llm_router/adapters/github_runner.py` & CLI)
- GitHub Actions ワークフローから呼び出せる軽量Python CLI (`scripts/gh-router-job.py`) を提供:
  - `review-pr`: PR差分を取得し、`llm-router` REST API へレビュー依頼 -> 結果を構造化JSON/Markdownで出力し、`gh pr comment` で投稿可能。
  - `run-tests`: テスト失敗ログをルーターへ投入し、原因解析・修正パッチ案を生成。
  - `issue-to-pr`: Issue本文からブランチ作成・修正・PRドラフト作成を委譲（破壊的操作防止のためデフォルトはドラフトPR・許可リポジトリ限定）。
- 認証は `GITHUB_TOKEN` または GitHub App トークンを環境変数で注入し、リポジトリへハードコードしない。

## 受け入れ基準 (Acceptance Criteria)
- [ ] `IntegrationAdapter` 基底クラスとイベントディスパッチャが実装され、コアのオーケストレータを変更せずアダプタを着脱できる。
- [ ] `scripts/gh-router-job.py` がモックGitHubイベントとローカル `llm-router` API に対して `review-pr` / `issue-to-pr` フローを実行できる統合テストが通る。
- [ ] サンプル GitHub Actions ワークフロー（`.github/workflows/` 用テンプレート）がドキュメント化されている。
