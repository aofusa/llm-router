# FEAT-016 利用者ごとの外部連携

- ステータス: TODO
- 優先度: P1
- 依存: FEAT-013, FEAT-015

## 概要・設計
利用者専用の環境で CLI にログインし、Slack・Notion・SharePoint・Teams を承認付きで操作する。

詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [ ] 他の利用者の資格情報を、LLM が実行するコマンドからも読めない
- [ ] 一般の利用者が自由なシェルを使えない
- [ ] 承認していない書き込みが実行されない
