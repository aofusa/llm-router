# FEAT-022 Grok Build(旧 Cursor)プロバイダ

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-036

## 概要と設計
常駐した grok に tty から依頼を送り、フックと画面から結果を受け取る。フックの設定ファイルは利用者に知らせてから置き、設定から取り除ける。agent / grok / cursor-agent を版の出力で見分ける。ログインは grok login。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] Windows と macOS で対話画面が表示される
- [ ] 応答を受け取れる(実物で確かめられない場合は模擬 CLI とし、その旨を記録する)
- [x] 旧 cursor-agent と Grok を取り違えない
- [ ] Cursor アカウントの利用可否を記録する

## 記録
2026-12-22

Windows で実物の Grok の対話画面と、複数行の貼り付けを確かめた。応答は模擬 CLI のみ。**Cursor アカウントでの利用可否と、実物のフックは未確認。**
