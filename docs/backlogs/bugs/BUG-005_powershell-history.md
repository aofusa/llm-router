# BUG-005 [クライアント] ログイン用シェルの入力が PowerShell の履歴に残る

- ステータス: DONE
- 重大度: 中

## 内容
Windows のログイン用シェルに入力したコマンドが、PSReadLine の履歴ファイル(利用者の `%APPDATA%` 配下)に保存される。FEAT-036 の「ログイン用シェルへの入力がログに残らない」に反する。

## 根本原因
PowerShell を対話用に起動すると、PSReadLine が既定で全入力を履歴ファイルに書く。ビルド機の履歴に、アプリが入力した `auth login` が 2 行残っていた。

## 修正
ログイン用シェルの起動時に `Set-PSReadLineOption -HistorySaveStyle SaveNothing` を実行する(`crates/session/src/shell.rs`)。

## 受け入れ基準
- [x] 保存しない設定になる(`login_shell_does_not_save_powershell_history`。2 台の Windows で合格)
- [x] 全試験の前後で、履歴ファイルの更新日時が変わらない(ビルド機)

修正前の失敗は、試験を動かすと履歴に書き込むため実行していない。macOS のシェルの履歴は未対応・未確認(FEAT-036 に残す)。
