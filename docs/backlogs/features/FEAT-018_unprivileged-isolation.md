# FEAT-018 ユーザー権限だけで動く隔離

- ステータス: DONE
- 優先度: P1
- 依存: FEAT-017

## 概要・背景
アカウント機能の隔離に使った bubblewrap は、非特権ユーザー名前空間を必要とする。Ubuntu 24.04 は `kernel.apparmor_restrict_unprivileged_userns=1` でこれを制限しており、`setting up uid map: Permission denied` で動かない。変更には root が要る。サーバと同じ一般ユーザーの権限だけで動くようにする。

## 設計
Landlock と seccomp に置き換える(`src/llm_router/confine.py`)。詳細: [server-edition.md](../../design/server-edition.md)

## 受け入れ基準
- [x] root・追加パッケージ・OS の設定変更なしで動く
- [x] 他人のファイル・DB・サーバの環境変数・ほかの端末・Unix ソケットに届かない
- [x] 隔離したまま、会話・フック・承認・ログイン用の端末が動く(PTY / tmux)
- [x] 使えない環境では起動を拒否する
- [x] アカウント機能が無効のときの動作が変わらない

## 確認結果(2026-12-22)
`tests/integration/test_accounts.py`(15 件中 14 件合格、1 件は対象外)。LLM CLI は模擬のもの。

- 開発端末(Ubuntu 24.04、Linux 6.8、Landlock 版 4、一般ユーザー)
- Amazon Linux 2023.12.20261219 のコンテナ(uid 1000、Docker の既定の設定、追加の権限なし)。カーネルは開発端末のもの
- Landlock 版 2(Linux 6.1 相当)に制限した動作でも、抜け道の試験に合格
- 実物の Claude Code 2.1.355 と Grok 1.0.112 が、隔離の中で初期画面まで表示される(開発端末)
- アカウント機能が無効のときの既存の試験も合格(PostgreSQL は接続先がなく省略)

未確認: Amazon Linux 2023 の実際のカーネル(EC2)、Linux 6.12 以降での信号の制限(対象外の 1 件)、ログイン後の実物の CLI、`INSTALL_ACCOUNTS=true` のイメージのビルド。
