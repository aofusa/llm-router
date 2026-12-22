# バックログ

状態: `TODO` / `IN_PROGRESS` / `REVIEW` / `DONE` / `BLOCKED`。P0 は 1.0 に必須。順番は [作業計画](../design/work-plan.md)。

## 機能
| ID | タイトル | 優先度 | 状態 | 依存 |
|---|---|---|---|---|
| FEAT-001 | [ワークスペースの骨組みとリモートビルド手順](features/FEAT-001_project-skeleton.md) | P0 | REVIEW | なし |
| FEAT-002 | [単一バイナリと FunctionGemma 埋め込みの試作](features/FEAT-002_single-binary-spike.md) | P0 | DONE | FEAT-001 |
| FEAT-003 | [Claude プロバイダ](features/FEAT-003_claude-provider.md) | P0 | DONE | FEAT-018 |
| FEAT-004 | [Grok Build(旧 Cursor)プロバイダ](features/FEAT-004_grok-cursor-provider.md) | P0 | REVIEW | FEAT-018 |
| FEAT-005 | [保存・履歴・検索](features/FEAT-005_storage-history.md) | P0 | DONE | FEAT-001 |
| FEAT-006 | [チャット画面](features/FEAT-006_chat-ui.md) | P0 | REVIEW | FEAT-003, FEAT-005 |
| FEAT-007 | [画像とファイルの添付](features/FEAT-007_attachments.md) | P0 | DONE | FEAT-003, FEAT-006 |
| FEAT-008 | [判定器(ルール + FunctionGemma)](features/FEAT-008_local-llm-judge.md) | P0 | DONE | FEAT-002 |
| FEAT-009 | [優先度ルーティングと引き継ぎ](features/FEAT-009_orchestrator-handoff.md) | P0 | DONE | FEAT-003, FEAT-004, FEAT-008 |
| FEAT-010 | [設定画面とプロキシ](features/FEAT-010_settings-proxy.md) | P0 | REVIEW | FEAT-005 |
| FEAT-011 | [CLI ログインと連携管理の共通部分](features/FEAT-011_cli-login-connectors.md) | P0 | REVIEW | FEAT-003, FEAT-004, FEAT-010, FEAT-018 |
| FEAT-012 | [Notion 連携](features/FEAT-012_notion.md) | P0 | REVIEW | FEAT-011 |
| FEAT-013 | [Slack 連携](features/FEAT-013_slack.md) | P0 | REVIEW | FEAT-011 |
| FEAT-014 | [SharePoint / Teams 連携](features/FEAT-014_microsoft-365.md) | P0 | BLOCKED | FEAT-011 |
| FEAT-015 | [配布物とクロスビルド](features/FEAT-015_distribution.md) | P0 | REVIEW | FEAT-002 |
| FEAT-016 | [GitHub・Google・AWS 連携](features/FEAT-016_github-google-aws.md) | P2 | TODO | FEAT-011 |
| FEAT-017 | [ChatGPT プロバイダ](features/FEAT-017_chatgpt-provider.md) | P2 | TODO | FEAT-009, FEAT-018 |
| FEAT-018 | [管理シェルと CLI の常駐](features/FEAT-018_managed-shell.md) | P0 | REVIEW | FEAT-001 |

## 不具合
なし
