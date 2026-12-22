# FEAT-017 アカウント機能(オプション)

- ステータス: DONE
- 優先度: P2
- 依存: FEAT-013, FEAT-014, FEAT-015, FEAT-016

## 概要・設計
ROUTER_ACCOUNTS_ENABLED=true のときだけ有効にする。利用者と役割、会話と CLI 環境の分離を加える。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [x] 既定では無効で、利用者の作成やログイン画面が現れない
- [x] 無効時の動作と API が、機能を加える前と変わらない(既存の試験が通る)
- [x] 無効時は追加のライブラリがなくても起動する
- [x] 有効時に、他人の会話・設定・連携を取得できない
- [x] 有効時に、他人の資格情報を LLM が実行するコマンドからも読めない
- [x] 有効時に、一般の利用者が自由なシェルを使えない
- [x] 有効から無効に戻しても、データが消えず、利用者別の会話が見えない

## 確認結果(2026-12-22)
確認環境: 開発端末(Ubuntu、Python 3.12)。LLM CLI は模擬のもの(`tests/support/mock_cli.py`)で、実物の応答では未確認。

`tests/integration/test_accounts.py`。bubblewrap による隔離は、この端末では OS の制限で動かないため、使い捨ての Docker コンテナ(python:3.12-slim、SYS_ADMIN 付き)の中で `TEST_ACCOUNTS_ISOLATION=bwrap` として全件合格。非特権ユーザーでの bubblewrap、Amazon Linux 2023 での動作、実物の CLI は未確認。

その後、bubblewrap による隔離は [FEAT-018](FEAT-018_unprivileged-isolation.md) で置き換えた。
