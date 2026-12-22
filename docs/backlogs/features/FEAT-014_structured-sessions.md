# FEAT-014 構造化接続と会話ごとのセッション

- ステータス: TODO
- 優先度: P0
- 依存: FEAT-013

## 概要・設計
Claude は stream-json、Grok は ACP。利用者 × 会話 × サービスごとにプロセスを分ける。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [ ] 同時に使っても会話が混ざらない
- [ ] モデルと思考の深さを選べる
