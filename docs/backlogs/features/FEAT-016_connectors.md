# FEAT-016 外部アプリ連携の管理

- ステータス: REVIEW
- 優先度: P1
- 依存: FEAT-014, FEAT-015

## 概要・設計
Web 画面の端末で CLI にログインし、Slack・Notion を承認付きで操作する。SharePoint・Teams は環境の用意まで保留。アカウントなしで動くようにする。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [x] アカウント機能が無効のままログインと連携ができる
- [x] 承認していない書き込みが実行されない(模擬 CLI)

## 確認結果(2026-12-22)
確認環境: 開発端末(Ubuntu、Python 3.12)。LLM CLI は模擬のもの(`tests/support/mock_cli.py`)で、実物の応答では未確認。

模擬 CLI では、端末からのログイン、承認、拒否、監査の記録まで合格。**Slack・Notion の実際の操作は未確認。** SharePoint・Teams は保留。
