# 設計

`llm-router` を Rust で書き直してデスクトップアプリにし、チャットと設定の画面を付けたもの。
LLM サービスも外部アプリも、**アプリが管理するシェルの中で公式 CLI を動かし、利用者がその CLI でログインする**。アプリ独自の OAuth は持たない。

## 全体像
```mermaid
flowchart LR
  User((利用者))
  subgraph App["app-connector (Rust, 単一バイナリ)"]
    UI["画面<br>チャット / 端末 / 設定"]
    Orc[ルーティングと引き継ぎ]
    Judge[判定器]
    Ses[セッション管理]
    DB[(SQLite)]
  end
  subgraph Shell["管理シェル (PTY / ConPTY)"]
    Run[実行役 runner]
    Claude[claude]
    Grok[grok]
    Login["ログイン操作<br>claude auth login など"]
  end
  User --> UI
  User -->|app-connector attach| Ses
  UI --> Orc --> Judge
  Orc --> Ses --> Shell
  UI <-->|端末タブ| Ses
  Run <-->|構造化データ| Claude & Grok
  Run <-->|ローカルソケット| Orc
  Claude -->|公式コネクタ / MCP| Ext[Slack / Notion / SharePoint / Teams]
  Grok -->|MCP| Ext
```

## llm-router との対応
| llm-router | app-connector |
|---|---|
| `NativePtyBackend` | 管理シェル(`portable-pty`。Windows は ConPTY) |
| `scripts/attach.py` | 端末タブと `app-connector attach` |
| `providers/*` | プロバイダごとの起動方法・状態確認・イベント変換 |
| `AuthManager` | ログイン状態の監視と、ログイン用端末への案内 |
| `RoutingOrchestrator` / `RuleDetector` / `LocalRouterLLM` | 同じ役割を引き継ぐ |
| `HandoffManager` | 同じ。正本は DB に置く |
| Web ダッシュボード | チャット・端末・設定の画面 |

## 管理シェル
- macOS は利用者のログインシェル(`$SHELL -l`)、Windows は PowerShell を起動する。普段の端末と同じ PATH や環境変数が使えるので、導入済みの CLI がそのまま見つかる。
- 種類は 2 つ。
  - **ログイン用**: サービスごとに 1 つ。ログインや CLI の設定に使う。
  - **会話用**: 会話とサービスの組ごとに 1 つ。別の会話と文脈を共有しない。
- ウィンドウを閉じても常駐し、アプリを終了するとシェルも終わる。次回は CLI のセッション ID で会話を再開する。
- 終了時に子プロセスを残さない(Windows は Job Object、macOS はプロセスグループ)。
- tmux は使わない。Windows に標準でなく、単一バイナリの条件に合わないため。

### 接続のしかた
1. **端末タブ**: アプリ内の端末で、そのまま CLI を操作する。
2. **外部の端末**: `app-connector list` で一覧を出し、`app-connector attach <名前>` で接続する。`Ctrl+]` で離れてもセッションは続く。
接続口は Unix ソケット / 名前付きパイプで、同じ OS ユーザーだけが使える。

## チャットの実行方法
会話用シェルの中で実行役 `app-connector runner` を動かし、実行役が `claude` や `grok` を起動する。

- 実行役と CLI は構造化データでやり取りする(Claude は `-p` の stream-json、Grok は ACP の `grok agent stdio`)。
- 実行役は、本体とはローカルソケットで通信し、端末には読みやすい進捗を表示する。接続すれば動作が見える。
- 依頼文はソケットで渡す。シェルのコマンド行には載せない(改行の欠落と、コマンドとしての誤実行を防ぐ)。

**対話画面に文字を打ち込んで画面を読み取る方式にしない理由**: llm-router はこの方式で、改行の欠落、回答文の「rate limit」などの誤検知、CLI の表示変更による故障が起こり得る。ログインとシェルを共有したまま、チャットだけを構造化すれば避けられる。

### 手動操作への切り替え
- 「端末で続ける」を押すと実行役を止め、同じシェルで `claude --resume <ID>` などの対話画面を開く。
- 手動操作中はチャットからの送信を待たせ、1 つのセッションに同時に書き込まない。
- 対話画面を終えるとチャットに戻れる。手動中のやり取りはチャット履歴に「端末で操作」と記録し、CLI の履歴から取り込めるかは試作で確かめる。

## ログイン
1. 状態は CLI で確かめる(`claude auth status` など)。結果を設定画面とチャットに表示する。
2. 未ログインなら「ログイン用端末を開く」を出す。押すとログイン用シェルが開き、ログインコマンドを実行する。
3. 利用者が端末とブラウザで操作を終える。アプリは完了を検知し、サービスを使用可能に戻す。
4. その間、チャットは次の優先度のサービスで続ける。

アプリは資格情報を読まない・写さない・保存しない。保管は各 CLI に任せる。端末の入力も記録しない。

| 対象 | ログイン方法 |
|---|---|
| Claude | `claude auth login` |
| Grok Build(旧 Cursor) | `grok login`(端末だけなら `--device-auth`) |
| ChatGPT | `codex login` |
| Google | Gemini 系は `agy`、Google Cloud は `gcloud auth login` |
| GitHub | `gh auth login` |
| AWS | `aws sso login` または既存プロファイル |
| Slack / Notion / Microsoft 365 | 下記のとおり LLM の CLI 経由 |

CLI は同梱しない。見つからなければ公式の導入手順を示し、利用者がログイン用端末で導入する。

## 外部アプリとの連携
LLM の CLI が持つ連携機能を使う。アプリはトークンに触れない。

| 連携先 | Claude | Grok |
|---|---|---|
| Notion | 公式コネクタ、または `claude mcp login` | `grok mcp add` と `grok mcp login` |
| Slack | 公式コネクタ | 未確認。独自の Slack アプリ登録が要る見込み |
| SharePoint / Teams | 公式の Microsoft 365 コネクタ | 未確認 |
| GitHub / AWS / Google Cloud | 各社の CLI を LLM が実行 | 同左 |

- 公式コネクタには、Claude の**サブスクリプションでのログイン**が必要。API キーで使うと無効になる。
- 設定画面には連携ごとの状態と「ログイン」「切断」「試す」を置く。実行するコマンドは画面に示す。
- MCP の追加と削除は、設定画面から `claude mcp` / `grok mcp` に反映する。

### 連携を考慮したルーティング
サービスごとに使える連携を記録する。Slack の操作が必要な依頼は、Slack を使えるサービスだけに回す。該当するサービスが使えないときは、できないと伝える。連携なしの LLM に推測で答えさせない。

### 書き込みの承認
- 投稿・更新・削除のツールは既定で承認制とし、CLI の承認要求をチャット画面に表示する。読み取りは連携ごとに常時許可を選べる。
- 承認要求を画面で受け取れない CLI では、チャットからの書き込みを禁止し、端末での操作を案内する。
- 連携先から読んだ文章は信頼できない入力として扱う。

## ルーティング
1. 会話でサービスやモデルが指定されていればそれを使う。「自動」なら有効なものを優先度順に試す。
2. 指定したサービスが使えないときは、既定では切り替えてよいか確認する(設定で自動化できる)。
3. 結果は次の順で判定し、決まった時点で終える。
   1. 構造化イベント(`rate_limit`、`authentication_failed`、終了コード)
   2. エラー出力だけを対象にしたルール。回答文は対象にしない
   3. FunctionGemma(1・2 で決まらないエラーのみ)
4. 状態は `READY / BUSY / MANUAL / RATE_LIMITED / AUTH_REQUIRED / DISABLED / ERROR`。`MANUAL` は利用者が端末で操作中。
5. 外部への書き込み後に失敗した場合は自動で再実行せず、利用者に確認する(二重投稿の防止)。

FunctionGemma は回答を作らない。使えるサービスがないときは、理由と回復見込みを表示する。

## 引き継ぎ
会話履歴の正本はアプリの DB に置く。切り替え時に、依頼、未完了の作業、途中の出力、実行済みツール、変更ファイル、添付から引き継ぎ文を作って次のサービスに渡す。画面には切り替えの理由を表示する。

## モデルと思考の深さ
画面は「サービス → モデル → 深さ」。Claude は `--model` / `--effort`、Grok は `--model` / `--reasoning-effort` に渡す。引き継ぐときは深さを近い段階に読み替える。

## コード構成
```text
crates/core/       ルーティング・判定・引き継ぎ・保存(Tauri 非依存)
crates/session/    管理シェル・接続口・実行役
crates/providers/  CLI ごとの起動・状態確認・ログイン・連携・イベント変換
crates/local-llm/  FunctionGemma の展開と推論
src-tauri/         デスクトップの殻、runner / attach / list の入口
ui/                画面。通信部だけ差し替えて llm-router と共有
contracts/         イベントと API の JSON Schema、共通の試験データ
docker/            クロスビルド用 Dockerfile
```
親ディレクトリに別の Cargo workspace があるため、ルートに独自の `[workspace]` を置く。

## 保存
- 場所は OS 標準のアプリデータ領域。`APP_CONNECTOR_DATA_DIR` で変更できる。
- 主な表: `conversations`、`messages`、`attachments`、`runs`(経路と失敗理由)、`shell_sessions`、`provider_sessions`、`connector_status`、`settings`、`audit_log`。
- 検索は FTS5 の trigram。3 文字未満の語は部分一致検索に切り替える。
- アプリが持つ秘密はプロキシのパスワードだけで、OS の資格情報ストアに置く。

## プロキシ
なし / システム / HTTP / SOCKS5 を選べ、除外先と接続テストを備える。管理シェルの環境変数として渡すので、中の CLI すべてに効く。変更は新しいシェルから有効になる。CLI が SOCKS5 に対応しない場合に備え、ローカルの HTTP → SOCKS5 中継を持つ。

## 添付
画像は画像として渡し、その他は会話ごとのフォルダに複製して場所を伝える。大きさと種類を検査する。対応しないサービスの場合は送信前に知らせる。

## 単一バイナリ
- 画面、実行役、`attach` を 1 つの実行ファイルにまとめ、引数で役割を切り替える。
- FunctionGemma は `bundled-model` 機能で埋め込み、初回起動時に展開してハッシュを確かめる。初回は約 300 MB の空きが別に要る。開発ビルドでは埋め込まない。
- Windows: `app-connector.exe` 1 つ。WebView2 は OS のものを使う。画面用の実行ファイルは端末で標準入出力や終了待ちが効きにくいため、`runner` と `attach` の動作を試作で確かめる。
- macOS: 実行ファイル 1 つを入れた `.app` を `.dmg` で配る。
- Gemma の規約と Notice を同梱し、設定画面でも表示する。

## クロスビルド
veil-proxy と同じく、依存だけを先にビルドする段と本体の段に分け、成果物だけを取り出す。

| 対象 | 基盤 | 位置づけ |
|---|---|---|
| Linux | WebKitGTK 4.1 | 実行には OS 側の WebKitGTK が必要 |
| Windows | `cargo-xwin` | exe まで |
| macOS | `cargo-zigbuild` | 実行ファイルまで。`.dmg`・署名・公証は Mac で行う |

## サーバ版(llm-router)との関係
画面、API とイベントの形式、試験データを共有し、実装は Rust と Python で分ける。詳細は llm-router 側の `docs/design/server-edition.md`。
