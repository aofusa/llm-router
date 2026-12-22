# FEAT-030 Notion 連携

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-029

## 概要と設計
Claude は公式コネクタ、Grok は公式 MCP へのログインで使う。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] 検索・閲覧・作成・更新ができる
- [ ] Claude と Grok のどちらからも使える(不可なら理由を記録)

## 記録
2026-12-22

ログイン・追加・切断の操作と承認は実装済み。**Notion の実際の操作は未確認。**
