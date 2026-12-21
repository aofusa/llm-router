# 開発バックログ (Backlog)

本ファイルは `llm-router` の機能開発チケットおよびバグチケットの一覧を管理する。
各チケットの詳細な設計・調査内容・受け入れ基準は、機能開発であれば `docs/backlogs/features/`、バグであれば `docs/backlogs/bugs/` に配置する。

## ステータス定義
- `TODO`: 未着手（設計済・実装待ち）
- `IN_PROGRESS`: 実装・調査中
- `REVIEW`: レビュー・検証中
- `DONE`: 完了
- `BLOCKED`: 依存待ち・要確認

---

## 機能開発チケット一覧 (Features)

| チケットID | タイトル | 優先度 | ステータス | 依存チケット | 詳細ファイル |
|---|---|---|---|---|---|
| FEAT-001 | プロジェクト基盤・設定管理・実行ディレクトリ構造構築 | P0 | DONE | なし | [FEAT-001_core-config.md](features/FEAT-001_core-config.md) |
| FEAT-002 | セッション管理抽象層 (`NativePtyBackend` / `TmuxBackend`) とデバッグアタッチCLI | P0 | DONE | FEAT-001 | [FEAT-002_session-backend.md](features/FEAT-002_session-backend.md) |
| FEAT-003 | LLM CLIプロバイダアダプタ (`claude` / `grok` / `agy`) 実装 | P0 | DONE | FEAT-002 | [FEAT-003_provider-adapters.md](features/FEAT-003_provider-adapters.md) |
| FEAT-004 | ローカルLLM判定器 (ルールフィルタ + FunctionGemma / Gemma4 E2B テキストオンリー) | P0 | DONE | FEAT-001 | [FEAT-004_local-llm-router.md](features/FEAT-004_local-llm-router.md) |
| FEAT-005 | ルーティング・フェイルオーバ制御とハンドオフ・モデル間共有機構 | P0 | DONE | FEAT-003, FEAT-004 | [FEAT-005_orchestrator-handoff.md](features/FEAT-005_orchestrator-handoff.md) |
| FEAT-006 | 認証状態監視・自動再認証試行・Webログイン誘導フロー | P1 | DONE | FEAT-003, FEAT-005 | [FEAT-006_auth-login-flow.md](features/FEAT-006_auth-login-flow.md) |
| FEAT-007 | FastAPI REST API・FastMCPサーバ・管理用Webダッシュボード | P1 | DONE | FEAT-005, FEAT-006 | [FEAT-007_web-api-mcp.md](features/FEAT-007_web-api-mcp.md) |
| FEAT-008 | Amazon Linux 2023 Dockerfile・EC2セットアップ・運用/デバッグREADME | P1 | DONE | FEAT-007 | [FEAT-008_al2023-docker-ec2.md](features/FEAT-008_al2023-docker-ec2.md) |
| FEAT-009 | 統一プロバイダ設定 (`providers.json`) とローカルLLM / 外部HTTPサービス対応 | P1 | TODO | FEAT-005, FEAT-007 | [FEAT-009_unified-providers-local-external.md](features/FEAT-009_unified-providers-local-external.md) |
| FEAT-010 | 外部連携アダプタ共通基盤と GitHub Self-Hosted Runner 連携 | P2 | TODO | FEAT-007, FEAT-009 | [FEAT-010_adapter-base-github-runner.md](features/FEAT-010_adapter-base-github-runner.md) |
| FEAT-011 | Slack 連携アダプタ (メンション・チャンネル・スレッド継続応答) | P2 | TODO | FEAT-010 | [FEAT-011_slack-adapter.md](features/FEAT-011_slack-adapter.md) |
| FEAT-012 | Notion 連携アダプタ (調査結果・入出力の構造化自動書き出し) | P2 | TODO | FEAT-010 | [FEAT-012_notion-adapter.md](features/FEAT-012_notion-adapter.md) |

---

## バグチケット一覧 (Bugs)

| チケットID | タイトル | 重大度 | ステータス | 関連チケット | 詳細ファイル |
|---|---|---|---|---|---|
| (現在登録なし) | - | - | - | - | - |

---

## チケット運用ルール
1. 新規機能やバグが発生したら、まず本 `backlog.md` に採番（`FEAT-NNN` / `BUG-NNN`）して追記し、対応する詳細ファイルを `features/` または `bugs/` に作成する。
2. 設計変更・調査結果・検証ログは該当チケットファイルへ随時追記し、完了時にステータスを `DONE` へ更新する。
3. 関連設計書: [要件定義書](../design/requirements.md) / [システム設計書](../design/architecture.md) / [技術選定・比較評価](../design/tech-selection.md)
