# app-connector

Claude などの LLM サービスを優先度順に使い分け、Slack・Notion・SharePoint・Teams などの情報を扱える、Windows / macOS 向けデスクトップアプリ(Rust + Tauri)。

Claude Code や Grok Build の公式 CLI をアプリの中で対話画面のまま常駐させ、チャットの文を端末から入力する。利用制限や認証切れのときは、履歴を引き継いで次のサービスに切り替える。

## 使い方
1. `claude` か `grok` の公式 CLI を導入する(アプリには含まない)。
2. アプリを起動し、「設定 > サービス」の「ログイン」で開く端末から、CLI の案内に従ってログインする。
3. Slack や Notion は「設定 > 連携」から接続する。書き込みは、そのつど許可を求める。

普段の端末からも、`app-connector list` で一覧を見て `app-connector attach <名前>` で同じ画面に入れる(離れるときは Ctrl+])。

### Windows で 1 つのフォルダに収めて使う
exe を `app-connector.exe` という名前で置き、`packaging/windows-portable/` の `.cmd` を同じフォルダに入れて `start.cmd` で起動する。アプリと CLI の設定・履歴・ログイン情報がすべてそのフォルダに入る。普段の CLI とは別にログインが要る。コマンドは `cli.cmd status` のように `cli.cmd` から使う。`serve.cmd` は窓なしで起動し、SSH を切っても動き続ける。

### 窓を使わずにコマンドで操作する
窓を開いたアプリか、`app-connector serve`(窓なし)が動いていれば、別の端末から操作できる。窓版につないだ場合は、送った依頼が画面にも出る。

```bash
app-connector status                            # サービスの状態
app-connector ask "この構成を要約して"            # 送って回答を待つ
app-connector ask --chat last --json < 依頼.txt   # 直前の会話に続ける。標準入力は UTF-8
app-connector approve <承認ID> <番号>            # 終了コード 4 で返った承認に答える
app-connector config set providers.claude.model=opus priority=grok,claude
```

全コマンドと終了コードは `app-connector --help` に出る。承認は自動では行わない。AI エージェントから使うときは、承認の内容を利用者に見せ、選んでもらってから `approve` を実行する。

### ファイル経由でコマンドを実行する(既定オフ)
コマンドを直接実行できない CLI のために、作業フォルダの `.handoff` に書かれた依頼をアプリが代わりに実行する。設定の「コマンド実行」か、次のコマンドで切り替える。

```bash
app-connector config set commands.enabled=true     # 使う(false で止める)
app-connector config set commands.approve=true     # 実行の前に、そのつど確認する
```

オンにすると、依頼されたコマンドは確認なしで実行される。Windows の bash には Git for Windows を使う。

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
