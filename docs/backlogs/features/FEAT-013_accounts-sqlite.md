# FEAT-013 アカウント管理と SQLite / 外部 DB

- ステータス: TODO
- 優先度: P0
- 依存: FEAT-007

## 概要・設計
利用者・権限・会話の保存。既定は SQLite、DATABASE_URL で PostgreSQL。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [ ] 設定なしで起動し管理者を作れる
- [ ] 他人の会話や連携を取得できない
- [ ] 既存の API トークンが使える
