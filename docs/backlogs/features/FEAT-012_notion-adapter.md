# FEAT-012: Notion 連携アダプタ (調査結果・入出力の構造化自動書き出し)

- ステータス: TODO (設計済・実装待ち)
- 優先度: P2
- 依存: FEAT-010
- 関連設計: [要件定義書 §5](../../design/requirements.md)

## 概要・背景
`llm-router` で実施した調査結果やユーザー入力内容・担当モデル・ハンドオフ履歴を、Notion API 経由で指定データベースへ構造化ページとして自動書き出しできるようにする。

## 詳細設計
- **トリガ方式（2系統）**:
  1. **自動書き出しフック (`on_task_completed`)**: 環境変数 `NOTION_AUTO_EXPORT=true` 時に完了タスクを自動保存。
  2. **明示エクスポート（REST API / MCPツール）**: `POST /api/v1/integrations/notion/export` および MCPツール `export_to_notion(task_id_or_session_id, title)` により任意のタイミング・対象だけ書き出し可能。
- **データマッピング**:
  - ページプロパティ: `Title`（タスク要約）、`Session ID`、`Provider`（担当モデル）、`Handoff Used`（Checkbox）、`Created At`（Date）。
  - ページ本文ブロック: Markdown -> Notion Block（見出し・段落・箇条書き・コードブロック）変換。Notionの2000文字/ブロック制限に合わせて自動チャンク分割。
- **認証・セキュリティ**:
  - `NOTION_API_KEY`（Internal Integration Secret）および `NOTION_DATABASE_ID` を環境変数で設定。
  - 書き出し前に `mask_secrets()` を適用し、APIキーや認証トークンが誤ってNotionへ公開されないよう保護する。

## 受け入れ基準 (Acceptance Criteria)
- [ ] MarkdownからNotionブロック配列への変換（2000文字チャンク分割含む）の単体テストが通る。
- [ ] モックNotion APIサーバに対してタスク結果・ハンドオフ履歴が正しく書き出される統合テストが通る。
- [ ] 出力テキスト内のシークレット文字列がNotion送信前に確実にマスキングされる。
