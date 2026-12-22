# FEAT-013 会話・設定の保存(SQLite / 外部 DB)

- ステータス: TODO
- 優先度: P0
- 依存: FEAT-007

## 概要・設計
会話・添付・設定を SQLite に保存する。DATABASE_URL を設定した場合だけ PostgreSQL を使う。アカウント機能には依存しない。後から所有者を加えられる表の形にする。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [ ] 追加の設定なしで起動し、現在と同じくアカウントなしで使える
- [ ] 再起動しても会話が残る
- [ ] 既存の API トークン・REST API・MCP がそのまま使える
