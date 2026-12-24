# FEAT-041 本人のアカウントで外部サービスを操作する(MCP なし)

- ステータス: TODO(設計のみ。実装は指示待ち)
- 優先度: P1
- 依存: FEAT-016, FEAT-032, FEAT-039, FEAT-040

## 概要・背景
Slack・Notion・SharePoint・Teams・Copilot Studio を、利用者本人のアカウントで LLM に操作させる。MCP は使わない。app-connector(Windows)を主とし、llm-router にも同じ機能を入れる。

## 調査結果(2026-12-24)
| サービス | 本人として操作する公式の方法 | 必要な許可 |
|---|---|---|
| Slack | 自分のワークスペース用の内部アプリに付くユーザートークン | ワークスペースの設定により、アプリの承認 |
| Notion | 個人用アクセストークン(PAT)。本人のページ権限で動く | Business は初期設定で所有者だけが作れる。Enterprise は所有者と選ばれたグループ。ゲストは作れない |
| Teams の投稿 | Microsoft Graph の委任権限(`ChannelMessage.Send`、`ChatMessage.Send`) | 規定では本人の同意だけ |
| Teams のチャットの閲覧 | 同 `Chat.Read` | 本人の同意で足りる権限だが、Microsoft の推奨設定では管理者の承認が要る |
| Teams のチャンネルの閲覧 | 同 `ChannelMessage.Read.All` | **必ず管理者の承認** |
| SharePoint | 同 `Sites.ReadWrite.All` / `Files.ReadWrite.All` | 推奨設定では管理者の承認が要る |
| Copilot Studio のエージェントと会話 | `CopilotStudio.Copilots.Invoke` の委任権限 | テナントの設定により管理者の承認 |
| Copilot Studio のエージェントの編集 | 公式の Power Platform CLI(`pac copilot clone / pull / push / publish`) | 環境の作成者の権限 |

- Microsoft の各操作には Entra のアプリ登録が 1 つ要る。初期設定では一般の利用者も登録できるが、組織が止めていることがある。
- Slack の内部アプリは、2025 年に厳しくなった閲覧回数の制限の対象外。API 規約の LLM 学習と一括取得の禁止は組織外向けのアプリについての定めだが、取得は必要な範囲にとどめる。
- Microsoft Graph CLI は 2026 年 8 月に廃止された。公式 CLI は Slack(`slack api`)と Notion(`ntn api`)にもあるが、下の理由で使わない。

### 比べた方法
| 方法 | 判断 |
|---|---|
| **A. アプリが公式 API を直接呼ぶ** | **採用。** 結果が確実で、宛先と本文を承認の前に確かめられる |
| B. Power Automate のフローに頼む | Microsoft 系で A の許可が下りないときの代わり。OneDrive・Teams・SharePoint のコネクタは標準の範囲。依頼ファイルを OneDrive に置いてフローを起動する。反応は遅く、組織の DLP に従う |
| C. 専用プロファイルのブラウザを操作する | 最後の手段。画面の変更に弱く、宛先の取り違えを防ぎにくい。Slack と Notion には使わない |
| 各社の CLI を LLM に実行させる | 不採用。資格情報が LLM の実行するコマンドに渡り、承認の前に内容を確かめられない |
| デスクトップアプリやブラウザから Cookie・トークンを取り出す | **行わない。** 認証の迂回にあたる |

## 設計
```text
LLM の CLI ─ .handoff/queue/<id>.json(kind: service)─▶ 本体 ─ 検査・承認 ─▶ 各サービスの公式 API
                                                         └ 資格情報は本体だけが読む
```

### 依頼の形
FEAT-040 の仕組みに `service` を加える。コマンド実行とは別の設定にし、**コマンド実行をオフにしたままでも使える。**

```json
{ "id": "0031-post", "kind": "service", "service": "slack", "action": "message.post", "args": { "channel": "C0123", "text": "…" } }
```
利用者とエージェントのために、同じ入口を `app-connector service slack message.post …` としても用意する。どちらも同じ検査と承認を通る。

### 操作
| サービス | 読む | 書く |
|---|---|---|
| Slack | 検索、チャンネル一覧、履歴、スレッド、利用者の検索 | 投稿、返信、更新、リアクション、ファイル |
| Notion | 検索、ページ、データソースの照会、コメント | ページの作成・更新・追記、コメント |
| SharePoint | サイトとファイルの検索、一覧、取得、リスト | アップロード、更新、フォルダ、リスト項目 |
| Teams | チーム・チャンネル・チャットの一覧、メッセージ | 投稿、返信、チャットの開始 |
| Copilot Studio | エージェントの一覧、差分の取得 | 会話、変更の反映、公開 |

- 削除、共有設定と権限の変更、メンバーの追加は、最初は入れない。
- 決めた操作だけを通す。任意の API を呼ぶ口は作らない。

### ログインと資格情報
- Slack と Notion は、利用者が公式の画面で作ったトークンを設定画面に貼る。チャットと端末には貼らない。
- Microsoft は、既定のブラウザで本人がサインインする(認可コード + PKCE、`http://localhost`)。パスワードと MFA はアプリを通らない。権限は使う機能の分だけ、段階的に求める。
- 保存は、Windows では本人の Windows アカウントで暗号化(DPAPI)したファイルをデータフォルダに置く。サーバはファイル(0600)。どちらも LLM・ログ・監査記録・結果のファイルに出さない。
- **境界の限界:** 同じ OS ユーザーで動くプログラムは、暗号化したファイルも復号できる。コマンド実行を確認なしにしている間は、LLM からトークンを守り切れない。
- これまでの「アプリはトークンに触れない」という方針を、この機能に限って変える。

### 承認
- 読む操作は確認なし。書く操作は、**サービス、アカウント名、宛先の名前、本文の全文、添付**を見せて、毎回確認する。内容は承認後に変えられない。
- 「この宛先は確認しない」を、サービスと宛先の組ごとに設定できる。設定できるのは利用者だけで、LLM からは変えられない。
- 自動で送り直さない。結果が分からない書き込みは `unknown` とし、相手側を見てから決める。
- 監査記録に、操作・宛先・結果・リンクを残す。

### 読んだ内容から操作される危険への備え
Slack の投稿などに「このコマンドを実行せよ」と書かれていると、LLM が従うおそれがある。
- 外部から読んだ結果には、信頼できないデータである印を付ける。
- **外部の内容を読んだ会話では、その後のコマンド実行と書き込みを必ず確認する。** 「確認なし」の設定より優先する。
- サービスごとに、内容を渡してよい LLM を選べる(例: Microsoft は Claude だけ)。渡せない LLM には自動切り替えも引き継ぎもしない。

### 既定と範囲
- 既定はすべてオフ。オフの間は、起動方法もファイルも変わらない。
- サーバのアカウント機能が有効なときは使えない(FEAT-040 と同じ)。
- 同じ画面と設定を両方で使う。Copilot Studio の編集(`pac`)は app-connector だけ。

## 作業予定
1. 共通部分: `service` の受付、承認、資格情報の保存、監査、外部の内容を読んだ会話の扱い。模擬 API での試験
2. Notion
3. Slack
4. Microsoft のサインインと Teams の投稿
5. SharePoint、Teams の閲覧(管理者の承認が要る場合あり)
6. Copilot Studio との会話、続いて編集
7. llm-router への反映。配布版での確認

1〜3 は Microsoft の許可を待たずに進められる。

## 受け入れ基準
- [ ] オフのときの動作が変わらない(サーバ / クライアント)
- [ ] 承認していない書き込みが送られず、承認した内容と送った内容が一致する
- [ ] トークンが LLM への結果・ログ・監査記録・依頼フォルダに現れない
- [ ] 外部の内容を読んだ会話で、コマンドと書き込みが確認なしに動かない
- [ ] 権限が足りないとき、必要な許可を具体的に示す
- [ ] 各サービスの実物で、読む・書くを 1 回ずつ確かめる

## 未確認の点
- 利用者の各ワークスペースとテナントが、アプリの追加・PAT・アプリ登録・本人の同意を許しているか
- Copilot Studio の環境と、会話にかかる利用枠
- `pac` を 1 つのフォルダに収めて使えるか
- 公式の仕様は実装の直前に確かめ直す

## 参考
- Slack: [PKCE](https://docs.slack.dev/authentication/using-pkce) / [検索 API](https://docs.slack.dev/apis/web-api/real-time-search-api) / [回数制限](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps) / [API 規約](https://slack.com/terms-of-service/api)
- Notion: [個人用アクセストークン](https://developers.notion.com/guides/get-started/personal-access-tokens)
- Microsoft: [同意の設定](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies) / [アプリ登録の初期設定](https://learn.microsoft.com/en-us/entra/fundamentals/users-default-permissions) / [Copilot Studio への接続](https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-integrate-web-or-native-app-m365-agents-sdk) / [pac copilot](https://learn.microsoft.com/en-us/power-platform/developer/cli/reference/copilot)
- Power Automate: [Teams](https://learn.microsoft.com/en-us/connectors/teams/) / [OneDrive](https://learn.microsoft.com/en-us/connectors/onedriveforbusiness/) / [SharePoint](https://learn.microsoft.com/en-us/connectors/sharepointonline/)
