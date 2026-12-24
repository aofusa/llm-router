# FEAT-036 管理シェルと CLI の常駐

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-019

## 概要と設計
PTY / ConPTY 上のシェルで CLI を対話画面のまま常駐させる。会話 × サービスごとのペイン、待機ペイン、常駐数の上限、仮想端末、貼り付けによる tty 入力、フックの受け口、端末タブ、attach / list を作る。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] 両 OS で claude と grok の対話画面が常駐し、アプリに表示される
- [x] 複数行・日本語・長文が欠けずに届く
- [x] CLI が終了した直後の送信が、シェルで実行されない
- [x] アプリ内と外部の端末から同じペインに接続できる
- [x] 利用者の入力中にチャットの送信が割り込まない
- [x] アプリ終了時に子プロセスが残らない
- [ ] 他の OS ユーザーから接続できない
- [ ] ログイン用シェルへの入力がログに残らない

## 記録
2026-12-22

`crates/session/tests/pane.rs`、`src-tauri/tests/attach.rs`(両 OS で合格)。端末で操作した直後の応答を、待っていたチャットの答えと取り違える不具合を見つけて直した。

表示を確かめた範囲: Mac はアプリの窓で Claude、Windows は窓を使わない試験で Claude と Grok。Windows のアプリの窓と、Mac の Grok は未確認。

入力はログに書かない作りだが、ほかの OS ユーザーからの接続拒否とあわせて、専用の試験はしていない。

Windows では、入力が PowerShell の履歴に残る不具合が見つかり直した(BUG-005)。macOS のシェルの履歴は未確認。
