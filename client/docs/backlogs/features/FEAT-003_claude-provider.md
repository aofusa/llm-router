# FEAT-003 Claude プロバイダ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-018

## 概要と設計
常駐した claude に tty から依頼を送り、フック(Stop / StopFailure / PermissionRequest / Notification)と画面から結果を受け取る。フックは起動時の --settings で渡す。ログインはログイン用シェルで行う。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] claude の対話画面がアプリ内に表示される(実物)
- [ ] 模擬 CLI で、応答・中断・承認・再開・モデルと深さの変更が動く
- [ ] 模擬 CLI で、制限と認証切れを分類できる
- [ ] フックが使えなくても、画面の読み取りだけで完了を検知できる
- [ ] 先頭が / や ! の依頼が、コマンドやシェルとして実行されない
- [ ] 別の会話と文脈が混ざらない

## 記録
(作業時に追記)
