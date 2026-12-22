# 設計

## 全体像
```mermaid
flowchart LR
  UI["画面 (WebView)<br>チャット / 設定"] <-->|Tauri IPC| Core
  subgraph Core["app-connector (Rust, 1 プロセス)"]
    Orc[ルーティングと引き継ぎ]
    Judge[判定器: 構造化イベント → ルール → FunctionGemma]
    Ses[セッション管理]
    GW[MCP ゲートウェイ + 承認]
    DB[(SQLite)]
  end
  Orc --> Judge
  Orc --> Ses
  Ses <-->|stream-json| Claude[claude CLI]
  Ses <-->|ACP| Grok["grok CLI (旧 Cursor)"]
  Ses <-->|HTTPS| API[API キー接続]
  Claude -->|MCP| GW
  Grok -->|MCP| GW
  GW --> Notion & Slack & Graph["Microsoft Graph"] & UserMCP[利用者の MCP]
```

## コード構成
```text
crates/core/        ルーティング・セッション・判定・引き継ぎ・保存(Tauri 非依存)
crates/connectors/  OAuth・MCP ゲートウェイ・各サービス
crates/local-llm/   FunctionGemma の展開と推論
src-tauri/          デスクトップの殻と IPC
ui/                 画面。通信部だけ差し替えて llm-router と共有
contracts/          イベントと API の JSON Schema、共通の試験データ
docker/             クロスビルド用 Dockerfile
```
親ディレクトリに別の Cargo workspace があるため、ルートに独自の `[workspace]` を置く。

## セッション
- 会話と LLM サービスの組ごとに CLI プロセスを 1 つ持つ。別の会話と文脈を共有しない。
- CLI 側のセッション ID を保存し、アプリの再起動後は再開機能で続ける。一定時間使わないプロセスは止める。
- 終了時に子プロセスを残さない(Windows は Job Object、macOS はプロセスグループ)。
- 「端末」タブで公式 CLI の対話画面を開き、ログインや手動操作ができる。

## ルーティング
1. 会話でサービスやモデルが指定されていればそれを使う。「自動」なら有効なものを優先度順に試す。
2. 指定したサービスが使えないときは、既定では切り替えてよいか確認する(設定で自動化できる)。
3. 結果は次の順で判定する。前の段階で決まれば後は使わない。
   1. 構造化イベント(`rate_limit`、`authentication_failed`、HTTP 状態、終了コード)
   2. エラー出力だけを対象にしたルール。通常の回答文は対象にしない
   3. FunctionGemma(1・2 で決まらないエラーのみ)
4. 状態は `READY / BUSY / RATE_LIMITED / AUTH_REQUIRED / DISABLED / ERROR`。回復時刻が分かればそれまで待つ。
5. 外部への書き込みを実行した後に失敗した場合は自動で再実行せず、利用者に確認する(二重投稿の防止)。

FunctionGemma は回答を作らない。使えるサービスが 1 つもないときは、理由と回復見込みを表示する。

## 引き継ぎ
会話履歴の正本はアプリの DB に置く。切り替え時に、依頼、未完了の作業、途中の出力、実行済みツール、変更ファイル、添付から引き継ぎ文を組み立てて次のサービスに渡す。画面には切り替わった理由を表示する。

## モデルと思考の深さ
- 画面は「サービス → モデル → 深さ」。サービスごとに対応する値だけを出す。
- Claude は `--model` / `--effort`(low〜max)、Grok は `--model` / `--reasoning-effort`。
- 切り替えて引き継ぐときは、深さを近い段階に読み替える。

## 外部連携
- アプリ自身が MCP ゲートウェイになり、`127.0.0.1` の任意ポートで待つ。会話ごとの使い捨てトークンで認証し、`Host` / `Origin` も検査する。
- LLM の CLI に渡すのはゲートウェイの接続先だけで、Slack などのトークンは渡さない。
- ツールは読み取りと書き込みに分ける。書き込みは送信先と内容を画面に出して承認を得る。操作は記録に残す。
- OAuth は既定のブラウザ + PKCE + ループバックで受け取る。

| 連携先 | 方式 | 事前準備 |
|---|---|---|
| Notion | 公式 MCP | なし(動的登録) |
| Slack | 公式 MCP。通らなければ Web API | Slack アプリの登録 |
| SharePoint / Teams | Microsoft Graph | Entra ID のアプリ登録、管理者の同意 |
| GitHub | 公式 MCP | OAuth アプリの登録 |
| Google | REST | Google Cloud の登録と審査(権限による) |
| AWS | IAM Identity Center または既存プロファイル | IAM には OAuth ログインがない |

## 保存
- 場所は OS 標準のアプリデータ領域。`APP_CONNECTOR_DATA_DIR` で変更できる。
- 主な表: `conversations`、`messages`、`attachments`、`runs`(経路と失敗理由)、`provider_sessions`、`accounts`、`mcp_servers`、`settings`、`audit_log`。
- 検索は FTS5 の trigram。3 文字未満の語は部分一致検索に切り替える(日本語の 2 文字語のため)。
- トークンは暗号化して保存し、鍵は OS の資格情報ストアに置く。

## プロキシ
- なし / システム / HTTP / SOCKS5 を選べ、除外先と接続テストを備える。
- アプリの通信と子プロセスの両方に適用する。CLI が SOCKS5 に対応しない場合に備え、ローカルの HTTP → SOCKS5 中継を持つ。

## 添付
画像は画像として渡し、その他は会話ごとのフォルダに複製して場所を伝える。大きさと種類を検査する。対応しないサービスの場合は送信前に知らせる。

## 単一バイナリ
- FunctionGemma は `bundled-model` 機能で実行ファイルに埋め込み、初回起動時にデータ領域へ展開してハッシュを確かめる(llama.cpp がファイルからの読み込みを前提とするため)。初回は約 300 MB の空きが別に要る。
- 開発ビルドでは埋め込まない。
- Windows: `app-connector.exe` 1 つ。WebView2 は OS のものを使い、なければ案内を出す。
- macOS: 実行ファイル 1 つを入れた `.app` を `.dmg` で配る。
- Gemma の規約と Notice を同梱し、設定画面でも表示する。
- **LLM の CLI は同梱しない。** 検出し、なければ公式の導入手順を案内する。

## クロスビルド
veil-proxy と同じく、依存だけを先にビルドする段と本体の段に分け、成果物だけを取り出す。

| 対象 | 基盤 | 位置づけ |
|---|---|---|
| Linux | WebKitGTK 4.1 | 実行には OS 側の WebKitGTK が必要 |
| Windows | `cargo-xwin` | exe まで |
| macOS | `cargo-zigbuild` | 実行ファイルまで。`.dmg`・署名・公証は Mac で行う |

## サーバ版(llm-router)との関係
画面、API とイベントの形式、試験データを `contracts/` と `ui/` で共有し、実装は Rust と Python で分ける。詳細は llm-router 側の `docs/design/server-edition.md`。
