# app-connector

Claude などの LLM サービスを優先度順に使い分け、Slack・Notion・SharePoint・Teams などの情報を扱える、Windows / macOS 向けデスクトップアプリ(Rust + Tauri)。

Claude Code や Grok Build の公式 CLI をアプリの中で対話画面のまま常駐させ、チャットの文を端末から入力する。利用制限や認証切れのときは、履歴を引き継いで次のサービスに切り替える。

## 使い方
1. `claude` か `grok` の公式 CLI を導入する(アプリには含まない)。
2. アプリを起動し、「設定 > サービス」の「ログイン」で開く端末から、CLI の案内に従ってログインする。
3. Slack や Notion は「設定 > 連携」から接続する。書き込みは、そのつど許可を求める。

普段の端末からも、`app-connector list` で一覧を見て `app-connector attach <名前>` で同じ画面に入れる(離れるときは Ctrl+])。

### Windows で 1 つのフォルダに収めて使う
exe を `app-connector.exe` という名前で置き、`packaging/windows-portable/` の 3 つの `.cmd` を同じフォルダに入れて `start.cmd` で起動する。アプリと CLI の設定・履歴・ログイン情報がすべてそのフォルダに入る。普段の CLI とは別にログインが要る。

## ビルド
コマンドは `client/` で実行する。画面は `../src/llm_router/web/static/ui/` を使うため、リポジトリ全体が必要。

| 対象 | コマンド |
|---|---|
| 判定用モデルの取得 | `scripts/fetch-model.sh` |
| macOS(Mac で実行) | `packaging/build-macos.sh aarch64` / `x86_64` |
| Windows(Windows で実行) | `powershell -File packaging/build-windows.ps1` |
| Docker でのクロスビルド(未検証) | `docker/build-cross.sh linux` / `windows` / `macos` |

署名用の証明書を指定しない場合、初回の起動時に OS の警告が出る。

## 現在の状態
SharePoint / Teams は未対応(試験環境の用意待ち)。実物の CLI の応答と、Slack・Notion の実際の操作は未確認。詳しくはバックログを参照。

## 文書

- [要件](../docs/design/client/requirements.md) / [設計](../docs/design/client/architecture.md) / [技術選定と調査結果](../docs/design/client/tech-selection.md) / [作業計画](../docs/design/client/work-plan.md)
- [バックログ](../docs/backlogs/backlog.md)

ライセンス: MIT OR Apache-2.0(同梱する FunctionGemma には Gemma Terms of Use が別途適用される)
