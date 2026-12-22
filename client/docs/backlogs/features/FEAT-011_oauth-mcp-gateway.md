# FEAT-011 OAuth 基盤と MCP ゲートウェイ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-003, FEAT-005, FEAT-010

## 概要と設計
PKCE・トークンの暗号化と更新・ゲートウェイ・承認・操作記録・利用者の MCP 登録。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] トークンが画面・ログ・子プロセスに出ない
- [ ] 承認していない書き込みが実行されない
- [ ] 他のローカルプロセスから使えない

## 記録
(作業時に追記)
