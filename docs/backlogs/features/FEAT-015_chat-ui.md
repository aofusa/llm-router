# FEAT-015 チャット・設定画面と履歴

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-013, FEAT-014

## 概要・設計
app-connector の画面を共有し、通信部を HTTP / SSE に差し替える。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [x] 履歴・検索・添付が動く
- [x] Node.js のビルドが不要
- [x] アカウントなしで、現在と同じトークンだけで使える

## 確認結果(2026-12-22)
確認環境: 開発端末(Ubuntu、Python 3.12)。LLM CLI は模擬のもの(`tests/support/mock_cli.py`)で、実物の応答では未確認。

`tests/integration/test_chat.py`。Mac の Chrome で実際の画面(サインイン・チャット・設定・狭い幅・暗い配色)を表示し、エラーがないことを確かめた。
