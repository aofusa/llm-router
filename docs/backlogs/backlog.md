# 開発バックログ (Backlog)

本ファイルは `llm-router`(サーバと、`client/` のデスクトップアプリ)の機能開発チケットおよびバグチケットの一覧を管理する。
デスクトップアプリのチケットはタイトルに `[クライアント]` を付ける。番号はサーバと共通の連番とする。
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
| FEAT-009 | 統一プロバイダ設定 (`providers.json`) とローカルLLM / 外部HTTPサービス対応 | P1 | DONE | FEAT-005, FEAT-007 | [FEAT-009_unified-providers-local-external.md](features/FEAT-009_unified-providers-local-external.md) |
| FEAT-010 | 外部連携アダプタ共通基盤と GitHub Self-Hosted Runner 連携 | P2 | DONE | FEAT-007, FEAT-009 | [FEAT-010_adapter-base-github-runner.md](features/FEAT-010_adapter-base-github-runner.md) |
| FEAT-011 | Slack 連携アダプタ (メンション・チャンネル・スレッド継続応答) | P2 | DONE | FEAT-010 | [FEAT-011_slack-adapter.md](features/FEAT-011_slack-adapter.md) |
| FEAT-012 | Notion 連携アダプタ (調査結果・入出力の構造化自動書き出し) | P2 | DONE | FEAT-010 | [FEAT-012_notion-adapter.md](features/FEAT-012_notion-adapter.md) |
| FEAT-013 | 会話・設定の保存(SQLite / 外部 DB) | P0 | DONE | FEAT-007 | [FEAT-013_storage.md](features/FEAT-013_storage.md) |
| FEAT-014 | 会話ごとの常駐セッションと tty 入出力の改善 | P0 | DONE | FEAT-013 | [FEAT-014_resident-tty-sessions.md](features/FEAT-014_resident-tty-sessions.md) |
| FEAT-015 | チャット・設定画面と履歴 | P0 | DONE | FEAT-013, FEAT-014 | [FEAT-015_chat-ui.md](features/FEAT-015_chat-ui.md) |
| FEAT-016 | 外部アプリ連携の管理 | P1 | REVIEW | FEAT-014, FEAT-015 | [FEAT-016_connectors.md](features/FEAT-016_connectors.md) |
| FEAT-017 | アカウント機能(オプション) | P2 | DONE | FEAT-013, FEAT-014, FEAT-015, FEAT-016 | [FEAT-017_optional-accounts.md](features/FEAT-017_optional-accounts.md) |
| FEAT-018 | ユーザー権限だけで動く隔離 | P1 | DONE | FEAT-017 | [FEAT-018_unprivileged-isolation.md](features/FEAT-018_unprivileged-isolation.md) |
| FEAT-019 | [クライアント] ワークスペースの骨組みとリモートビルド手順 | P0 | REVIEW | なし | [FEAT-019_project-skeleton.md](features/FEAT-019_project-skeleton.md) |
| FEAT-020 | [クライアント] 単一バイナリと FunctionGemma 埋め込みの試作 | P0 | DONE | FEAT-019 | [FEAT-020_single-binary-spike.md](features/FEAT-020_single-binary-spike.md) |
| FEAT-021 | [クライアント] Claude プロバイダ | P0 | DONE | FEAT-036 | [FEAT-021_claude-provider.md](features/FEAT-021_claude-provider.md) |
| FEAT-022 | [クライアント] Grok Build(旧 Cursor)プロバイダ | P0 | REVIEW | FEAT-036 | [FEAT-022_grok-cursor-provider.md](features/FEAT-022_grok-cursor-provider.md) |
| FEAT-023 | [クライアント] 保存・履歴・検索 | P0 | DONE | FEAT-019 | [FEAT-023_storage-history.md](features/FEAT-023_storage-history.md) |
| FEAT-024 | [クライアント] チャット画面 | P0 | REVIEW | FEAT-021, FEAT-023 | [FEAT-024_chat-ui.md](features/FEAT-024_chat-ui.md) |
| FEAT-025 | [クライアント] 画像とファイルの添付 | P0 | DONE | FEAT-021, FEAT-024 | [FEAT-025_attachments.md](features/FEAT-025_attachments.md) |
| FEAT-026 | [クライアント] 判定器(ルール + FunctionGemma) | P0 | DONE | FEAT-020 | [FEAT-026_local-llm-judge.md](features/FEAT-026_local-llm-judge.md) |
| FEAT-027 | [クライアント] 優先度ルーティングと引き継ぎ | P0 | DONE | FEAT-021, FEAT-022, FEAT-026 | [FEAT-027_orchestrator-handoff.md](features/FEAT-027_orchestrator-handoff.md) |
| FEAT-028 | [クライアント] 設定画面とプロキシ | P0 | REVIEW | FEAT-023 | [FEAT-028_settings-proxy.md](features/FEAT-028_settings-proxy.md) |
| FEAT-029 | [クライアント] CLI ログインと連携管理の共通部分 | P0 | REVIEW | FEAT-021, FEAT-022, FEAT-028, FEAT-036 | [FEAT-029_cli-login-connectors.md](features/FEAT-029_cli-login-connectors.md) |
| FEAT-030 | [クライアント] Notion 連携 | P0 | REVIEW | FEAT-029 | [FEAT-030_notion.md](features/FEAT-030_notion.md) |
| FEAT-031 | [クライアント] Slack 連携 | P0 | REVIEW | FEAT-029 | [FEAT-031_slack.md](features/FEAT-031_slack.md) |
| FEAT-032 | [クライアント] SharePoint / Teams 連携 | P0 | BLOCKED | FEAT-029 | [FEAT-032_microsoft-365.md](features/FEAT-032_microsoft-365.md) |
| FEAT-033 | [クライアント] 配布物とクロスビルド | P0 | REVIEW | FEAT-020 | [FEAT-033_distribution.md](features/FEAT-033_distribution.md) |
| FEAT-034 | [クライアント] GitHub・Google・AWS 連携 | P2 | TODO | FEAT-029 | [FEAT-034_github-google-aws.md](features/FEAT-034_github-google-aws.md) |
| FEAT-035 | [クライアント] ChatGPT プロバイダ | P2 | TODO | FEAT-027, FEAT-036 | [FEAT-035_chatgpt-provider.md](features/FEAT-035_chatgpt-provider.md) |
| FEAT-036 | [クライアント] 管理シェルと CLI の常駐 | P0 | REVIEW | FEAT-019 | [FEAT-036_managed-shell.md](features/FEAT-036_managed-shell.md) |
| FEAT-037 | デスクトップアプリ app-connector のリポジトリ統合 | P1 | DONE | FEAT-015, FEAT-033 | [FEAT-037_integrate-client.md](features/FEAT-037_integrate-client.md) |
| FEAT-038 | [クライアント] Windows の 1 フォルダ起動と別端末での確認 | P1 | DONE | FEAT-033, FEAT-037 | [FEAT-038_windows-portable.md](features/FEAT-038_windows-portable.md) |
| FEAT-039 | [クライアント] CLI 専用モード | P1 | REVIEW | FEAT-036, FEAT-038 | [FEAT-039_cli-mode.md](features/FEAT-039_cli-mode.md) |
| FEAT-040 | ファイル経由のコマンド実行・常駐ジョブ・作業の委任(ccwork の取り込み、既定オフ) | P1 | DONE | FEAT-014, FEAT-036, FEAT-039 | [FEAT-040_command-jobs.md](features/FEAT-040_command-jobs.md) |
| FEAT-041 | 本人のアカウントで外部サービスを操作する(PowerShell 7、MCP なし。Slack・Notion・SharePoint・Teams・Copilot Studio) | P1 | IN_PROGRESS | FEAT-016, FEAT-032, FEAT-039, FEAT-040 | [FEAT-041_account-services.md](features/FEAT-041_account-services.md) |
| FEAT-042 | 画面からの連携セットアップ(PowerShell と dotnet。app-connector・llm-router 共通) | P1 | IN_PROGRESS | FEAT-041 | [FEAT-042_service-setup.md](features/FEAT-042_service-setup.md) |
| FEAT-043 | GitHub セルフホストランナーと、AWS 上での自動テスト(llm-router、既定オフ) | P2 | TODO | FEAT-010, FEAT-018, FEAT-040, FEAT-042, FEAT-044 | [FEAT-043_github-runner.md](features/FEAT-043_github-runner.md) |
| FEAT-044 | AWS の操作(llm-router、既定オフ) | P2 | IN_PROGRESS | FEAT-041, FEAT-042 | [FEAT-044_aws-operations.md](features/FEAT-044_aws-operations.md) |

---

## バグチケット一覧 (Bugs)

| チケットID | タイトル | 重大度 | ステータス | 関連チケット | 詳細ファイル |
|---|---|---|---|---|---|
| BUG-001 | 全会話が 1 つの CLI セッションを共有している | 高 | DONE | FEAT-014 | [BUG-001_shared-session-context.md](bugs/BUG-001_shared-session-context.md) |
| BUG-002 | 回答文の語句を制限と誤判定する | 高 | DONE | FEAT-014 | [BUG-002_rate-limit-false-positive.md](bugs/BUG-002_rate-limit-false-positive.md) |
| BUG-003 | プロンプトの改行が失われる | 中 | DONE | FEAT-014 | [BUG-003_prompt-newlines-lost.md](bugs/BUG-003_prompt-newlines-lost.md) |
| BUG-004 | SSE が途中経過を流さない | 中 | DONE | FEAT-014 | [BUG-004_sse-not-streaming.md](bugs/BUG-004_sse-not-streaming.md) |
| BUG-005 | [クライアント] ログイン用シェルの入力が PowerShell の履歴に残る | 中 | DONE | FEAT-036 | [BUG-005_powershell-history.md](bugs/BUG-005_powershell-history.md) |
| BUG-006 | [クライアント] CLI の初回設定とログイン待ちの画面を見分けられない | 中 | REVIEW | FEAT-036 | [BUG-006_first-run-screens.md](bugs/BUG-006_first-run-screens.md) |
| BUG-007 | [クライアント] 答えた承認がもう一度出る | 中 | DONE | FEAT-036 | [BUG-007_repeated-approval.md](bugs/BUG-007_repeated-approval.md) |
| BUG-008 | [クライアント] Grok への依頼の記号が消え、回答に画面の飾りが混ざる | 高 | DONE | FEAT-036 | [BUG-008_grok-answers.md](bugs/BUG-008_grok-answers.md) |
| BUG-009 | [クライアント] 起動後、Claude と Grok が「確認中」のまま変わらない | 中 | IN_PROGRESS | FEAT-041 | [BUG-009_stale-status-at-startup.md](bugs/BUG-009_stale-status-at-startup.md) |

---

## チケット運用ルール
1. 新規機能やバグが発生したら、まず本 `backlog.md` に採番（`FEAT-NNN` / `BUG-NNN`）して追記し、対応する詳細ファイルを `features/` または `bugs/` に作成する。
2. 設計変更・調査結果・検証ログは該当チケットファイルへ随時追記し、完了時にステータスを `DONE` へ更新する。
3. クライアントの P0 は、クライアントの 1.0 に必須のもの。順番は [作業計画](../design/client/work-plan.md) に従う。
4. 関連設計書: [要件定義書](../design/requirements.md) / [システム設計書](../design/architecture.md) / [技術選定・比較評価](../design/tech-selection.md)
