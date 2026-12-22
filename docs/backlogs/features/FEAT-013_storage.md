# FEAT-013 会話・設定の保存(SQLite / 外部 DB)

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-007

## 概要・設計
会話・添付・設定を SQLite に保存する。DATABASE_URL を設定した場合だけ PostgreSQL を使う。アカウント機能には依存しない。後から所有者を加えられる表の形にする。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [x] 追加の設定なしで起動し、現在と同じくアカウントなしで使える
- [x] 再起動しても会話が残る
- [x] 既存の API トークン・REST API・MCP がそのまま使える

## 確認結果(2026-12-22)
確認環境: 開発端末(Ubuntu、Python 3.12)。LLM CLI は模擬のもの(`tests/support/mock_cli.py`)で、実物の応答では未確認。

`tests/unit/test_chat_store.py`、`tests/integration/test_chat.py`。PostgreSQL は一時的に立てた実物のサーバで合格(2026-12-22)。以後の実行では `TEST_DATABASE_URL` がなければ飛ばす。
