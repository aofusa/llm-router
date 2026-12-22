# FEAT-004 Grok Build(旧 Cursor)プロバイダ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-018

## 概要と設計
常駐した grok に tty から依頼を送り、フックと画面から結果を受け取る。フックの設定ファイルは利用者に知らせてから置き、設定から取り除ける。agent / grok / cursor-agent を版の出力で見分ける。ログインは grok login。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] Windows と macOS で対話画面が表示される
- [ ] 応答を受け取れる(実物で確かめられない場合は模擬 CLI とし、その旨を記録する)
- [ ] 旧 cursor-agent と Grok を取り違えない
- [ ] Cursor アカウントの利用可否を記録する

## 記録
(作業時に追記)
