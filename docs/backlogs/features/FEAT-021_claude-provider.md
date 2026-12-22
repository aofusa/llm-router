# FEAT-021 Claude プロバイダ

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-036

## 概要と設計
常駐した claude に tty から依頼を送り、フック(Stop / StopFailure / PermissionRequest / Notification)と画面から結果を受け取る。フックは起動時の --settings で渡す。ログインはログイン用シェルで行う。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] claude の対話画面がアプリ内に表示される(実物)
- [x] 模擬 CLI で、応答・中断・承認・再開・モデルと深さの変更が動く
- [x] 模擬 CLI で、制限と認証切れを分類できる
- [x] フックが使えなくても、画面の読み取りだけで完了を検知できる
- [x] 先頭が / や ! の依頼が、コマンドやシェルとして実行されない
- [x] 別の会話と文脈が混ざらない

## 記録
2026-12-22

実物の Claude Code は、Mac ではアプリの窓の中、Windows では同じ端末部品で、対話画面の表示を確かめた(依頼は送っていない)。応答・制限・承認・再開は模擬 CLI。**実物の応答は未確認。**
