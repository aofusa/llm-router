# 技術選定と調査結果

調査日: 2026-12-22

## 設計を左右した調査結果

### Claude の認証
- 第三者アプリは、claude.ai ログインを自アプリに組み込むこと、Free / Pro / Max などの資格で利用者の要求を中継すること、認証情報を収集・保管することを許されていない。
- 一方、改変していない Claude Code に利用者が自分の契約でサインインすることは妨げられていない。製品内で Claude Code を動かす場合は商用規約への同意と条件の順守が要る。
- 「デスクトップアプリが Claude Code を常駐させ、入力を代行する形」がどちらに当たるかは明記されていない。**配布前に Anthropic への確認が必要**。
- 出典: https://code.claude.com/docs/en/legal-and-compliance , https://code.claude.com/docs/en/headless

### Cursor
- `cursor.com/docs/cli/*` は `docs.grok.com/build/*` に転送される。報道では Cursor は 2026-11-30 に Grok Build へ改称し、CLI も統合された(二次情報)。
- Grok Build は `grok agent stdio` で ACP(標準入出力の JSON-RPC)に対応し、Windows の PowerShell 用インストーラがある。
- 既存の Cursor アカウントでのサインイン可否は公式文書で確認できていない。
- 出典: https://docs.grok.com/build/overview , https://docs.grok.com/build/cli/headless-scripting.md

### ChatGPT
- Codex app-server は、モデル一覧・思考の深さ・画像・再開・承認に対応する。ただし文書に「app-server の認証は商用・ホスト型サービスには許可されたことがない」とあり、Sign in with ChatGPT への移行が勧められている。
- オープンソースアプリ向けの別経路があるが、条件は未確認。
- 出典: https://developers.openai.com/codex/app-server , https://developers.openai.com/siwc/token-sharing-open-source/sign-in

### 外部アプリ: Claude の公式コネクタ
- claude.ai で追加したコネクタは Claude Code で自動的に使える。サブスクリプションでのログイン時だけで、API キーや `setup-token` では使えない。
- 手元の Claude Code 2.1.355 で、`claude mcp login <name>` が claude.ai コネクタにも対応することをヘルプで確認した。
- 端末の対話セッションで使えることが案内されている。常駐方式はこれに当たる。
- Slack: チャンネル・スレッドの閲覧、検索、送信ができる。ワークスペース管理者の承認の要否は未確認。
- Notion: 検索、閲覧、作成、更新ができる。
- Microsoft 365: 全プランで利用できる。SharePoint・OneDrive・Outlook・Teams が対象で、Teams への投稿と SharePoint のファイル更新もできる(管理者が制限できる)。**組織の Entra 全体管理者の承認が必要**。個人アカウントでは SharePoint と Teams は使えない。
- 出典: https://code.claude.com/docs/en/mcp , https://code.claude.com/docs/en/authentication , https://claude.com/connectors/slack , https://claude.com/connectors/notion , https://support.claude.com/en/articles/12542951 , https://support.claude.com/en/articles/15183774-connect-to-microsoft-365

### 外部アプリ: Grok から使う場合
- `grok mcp add` / `grok mcp login` で、OAuth に対応した MCP サーバへログインできる。grok.com 側のコネクタが CLI で使えるかは記載がない。
- Notion の公式 MCP は動的登録に対応し、アプリ登録が要らない。
- Slack の公式 MCP は動的登録に対応せず、登録済みの Slack アプリが要る。そのため当面は Claude 経由を標準とする。
- 出典: https://docs.grok.com/build/features/mcp-servers , https://developers.notion.com/guides/mcp/build-mcp-client , https://docs.slack.dev/ai/slack-mcp-server/developing

### 常駐した CLI の状態を知る方法
- Claude Code のフックは対話画面でも動く。`Stop`(応答完了。最終回答は `last_assistant_message`)、`StopFailure`(`rate_limit`、`authentication_failed` などの分類付き)、`PermissionRequest`、`Notification`、`Interrupt` がある。
- 会話記録ファイルは書き込みが遅れることがあるとされるため、本文の取得には使わない。
- Grok Build にも `Stop`、`StopFailure`、`Notification` などがある。`Stop` に回答本文が含まれるかは記載がない。設定の置き場所は `~/.grok/hooks/*.json` のほか、信頼したフォルダの `.grok/hooks/*.json`(採用)。
- `--settings` で渡したフックが動くかは明記がなく、試作で確かめる。
- 入力: 先頭の `/` はコマンド、`!` はシェル実行。`!` で始まる文字列の貼り付けでもシェル実行になる。中断は Claude が `Esc`、Grok が `Ctrl+C`。
- 出典: https://code.claude.com/docs/en/hooks , https://code.claude.com/docs/en/interactive-mode , https://docs.grok.com/build/features/hooks , https://docs.grok.com/build/keyboard-shortcuts

### FunctionGemma
- Gemma Terms of Use が適用される。同梱時は、規約の写し、所定の文言の Notice、利用制限の引き継ぎが必要。
- モデルカードは「直接の対話用ではない」「用途ごとの追加学習を前提」としている。Q8 版は約 280〜290 MB。
- llm-router の実測では判定に約 2.6 秒かかり、利用枠超過を `failover_rate_limit` でなく `failover_error` と分類した。
- 出典: https://gemma.ai/resources/terms/ , https://gemma.ai/models/functiongemma/model-card/

### Tauri の配布
- Windows 向けのクロスビルドは可能だが「最後の手段」とされる。WebView2 は Windows 10(2018 年 4 月版以降)と 11 に標準で入っている。
- macOS の `.app` は実体がフォルダ。バンドル作成と署名は Mac 上で行う前提で、Linux からの手順は公式にない。
- 署名のない macOS アプリはダウンロード後に警告が出る。公証には有料の Apple Developer 契約が要る。
- 出典: https://v2.tauri.app/distribute/windows-installer/ , https://v2.tauri.app/distribute/sign/macos/

## 選定

| 項目 | 採用 | 理由・見送った案 |
|---|---|---|
| ログイン | 管理シェルで公式 CLI を利用者が操作 | llm-router と同じ考え方。アプリ登録・トークン保管が不要になる。独自の OAuth は不採用 |
| LLM サービスとの接続 | CLI を対話画面のまま常駐させ、tty から入力する | 利用者の指定。`claude -p` や ACP は使わない。画面読み取りの弱さはフックで補う |
| セッション管理 | アプリ内蔵の管理シェル + `attach` | tmux は Windows 標準で使えず、単一バイナリの条件に合わない |
| 端末 | `portable-pty` + `xterm.js` | macOS と Windows(ConPTY)を同じ形で扱える |
| ローカル LLM | `llama-cpp-2`、CPU のみ | GGUF をそのまま使える。ビルドに libclang が要る |
| 保存 | SQLite(FTS5) | 履歴検索と設定を 1 か所で安全に更新できる。config.json は採用しない |
| 秘密情報 | 各 CLI に任せる | アプリが持つのはプロキシのパスワードだけ(OS の資格情報ストア) |
| 画面 | ビルド不要の ES Modules | Node.js ビルドを禁じる llm-router と同じ画面を共有できる |
| 連携 | LLM の CLI の公式コネクタ / MCP | 自作の接続部と、独自の MCP ゲートウェイは不要になった |
| サーバ版 | llm-router は Python のまま改修 | Rust の共通コアにすれば二重実装は減るが、「ビルド不要・Python 中心」の方針と既存コードを捨てることになる |
