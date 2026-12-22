# FEAT-016 外部アプリ連携の管理

- ステータス: TODO
- 優先度: P1
- 依存: FEAT-014, FEAT-015

## 概要・設計
Web 画面の端末で CLI にログインし、Slack・Notion を承認付きで操作する。SharePoint・Teams は環境の用意まで保留。アカウントなしで動くようにする。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [ ] アカウント機能が無効のままログインと連携ができる
- [ ] 承認していない書き込みが実行されない
