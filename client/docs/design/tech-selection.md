# 技術選定と調査結果

調査日: 2026-12-22

## 設計を左右した調査結果

### Claude の認証
- 第三者アプリは、claude.ai ログインを自アプリに組み込むこと、Free / Pro / Max などの資格で利用者の要求を中継すること、認証情報を収集・保管することを許されていない。
- 一方、改変していない Claude Code に利用者が自分の契約でサインインすることは妨げられていない。製品内で Claude Code を動かす場合は商用規約への同意と条件の順守が要る。
- 「デスクトップアプリが `claude -p` を起動する形」がどちらに当たるかは明記されていない。**配布前に Anthropic への確認が必要**。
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

### Notion
- 公式 MCP(`https://mcp.notion.com/mcp`)が動的クライアント登録と PKCE に対応し、事前のアプリ登録が要らない。
- 更新トークンは毎回入れ替わる。古いものを再使用すると許可全体が失効するため、更新を直列化する。
- localhost への戻り先の可否は明記がなく、試作で確かめる。
- 出典: https://developers.notion.com/guides/mcp/build-mcp-client

### Slack
- PKCE によりシークレットなしのデスクトップアプリが可能(ユーザー権限のみ)。更新トークンは 30 日で切れる。
- 公式 MCP は Marketplace 掲載アプリか社内アプリしか使えず、動的登録もない。**Slack アプリの登録が必須**。
- MCP の説明ではシークレットが必要とされ、PKCE の説明と食い違う。MCP で通らなければ Web API を直接使う。
- 出典: https://docs.slack.dev/ai/slack-mcp-server/developing , https://docs.slack.dev/authentication/using-pkce

### SharePoint / Teams(Microsoft Graph)
- Entra ID へのアプリ登録が必須。チャネルの読み取り(`ChannelMessage.Read.All`)は**組織の管理者の同意が必要**。送信(`ChannelMessage.Send`)とチャット(`Chat.Read`)は不要とされる(要約経由の確認)。
- チャネルの読み書きとサイト検索は個人用 Microsoft アカウントでは使えない。`Sites.Read.All` の同意要否は未確認。
- 出典: https://learn.microsoft.com/en-us/graph/api/channel-list-messages , https://learn.microsoft.com/en-us/graph/api/site-search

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
| Claude との接続 | `claude` を stream-json で起動 | 進捗・エラー種別を構造化して受け取れる。画面文字列の解析は誤判定しやすい |
| Grok / Cursor との接続 | ACP | 同上。旧 `cursor-agent` は互換で扱う |
| セッション管理 | アプリ内の管理機構 | tmux は Windows 標準で使えず、単一バイナリの条件に合わない |
| 端末 | `portable-pty` + `xterm.js` | ログインと手動操作用。Windows は ConPTY |
| ローカル LLM | `llama-cpp-2`、CPU のみ | GGUF をそのまま使える。ビルドに libclang が要る |
| 保存 | SQLite(FTS5) | 履歴検索と設定を 1 か所で安全に更新できる。config.json は採用しない |
| 秘密情報 | OS の資格情報ストアに主鍵、トークンは暗号化して SQLite | Windows の資格情報は 1 件の大きさに上限があり、長いトークンが入らない恐れがある |
| 画面 | ビルド不要の ES Modules | Node.js ビルドを禁じる llm-router と同じ画面を共有できる |
| 連携 | 公式 MCP を優先、なければ REST | 自作部分を減らす |
| サーバ版 | llm-router は Python のまま改修 | Rust の共通コアにすれば二重実装は減るが、「ビルド不要・Python 中心」の方針と既存コードを捨てることになる |
