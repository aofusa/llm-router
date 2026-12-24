# FEAT-041 本人のアカウントで外部サービスを操作する(PowerShell、MCP なし)

- ステータス: TODO(設計のみ。実装は指示待ち)
- 優先度: P1
- 依存: FEAT-016, FEAT-032, FEAT-039, FEAT-040

## 概要・背景
Slack・Notion・SharePoint・Teams・Copilot Studio を、利用者本人のアカウントで LLM に操作させる。MCP は使わず、**PowerShell から各社の CLI・モジュール・API を呼ぶ**。app-connector(Windows)を主とし、llm-router にも同じ仕組みを入れる。

最初の設計(アプリが API を直接呼ぶ)は、利用者の指示で PowerShell を使う形に改めた。

## 使う道具(2026-12-24 に公式の配布元で確認)
Windows に付属する **Windows PowerShell 5.1** を基本にする。

| サービス | 使うもの | 理由 |
|---|---|---|
| Slack | `Invoke-RestMethod` で Slack Web API | 追加の導入が要らない。日本語・改行・引用符を崩さず送れる |
| Notion | 公式 CLI `ntn` | ページの取得・作成・編集を Markdown で行える。本文は標準入力で渡す |
| Teams・SharePoint | 公式モジュール `Microsoft.Graph.Authentication`(5.1 対応)の `Connect-MgGraph` と `Invoke-MgGraphRequest` | 1 つのモジュールで両方を扱える。既定では Microsoft の共用アプリでサインインするので、アプリ登録なしで始められる |
| Copilot Studio の編集 | 公式 CLI `pac`(`pac copilot list / clone / pull / push / publish / status`) | エージェントをファイルとして扱える |
| Copilot Studio との会話 | PowerShell から API を呼ぶ | 会話用の公式コマンドは見つからなかった。自分のアプリ登録(`CopilotStudio.Copilots.Invoke`)が要る |

### 採らないもの
| 候補 | 理由 |
|---|---|
| Slack CLI | `slack api` で投稿や閲覧もできるが、JSON を引数で渡す形で、PowerShell 5.1 では引用符が崩れやすい。必要になれば切り替えられる |
| PSSlack | 最終版が 2021 年 |
| `Notion` モジュール(コミュニティ製) | PowerShell 7 が必要。公式 CLI で足りる |
| MicrosoftTeams、Microsoft.Online.SharePoint.PowerShell | テナントの管理用。投稿やファイルの操作には向かない |
| PnP.PowerShell | PowerShell 7.4 以上と、自分のアプリ登録が必要。SharePoint のリストなどで Graph では足りないときの**追加の選択肢**とし、そのときは 1 フォルダに置ける PowerShell 7 を使う |
| `msagent` | プレビュー版で .NET 10 SDK が必要。新しいエージェントをコードで開発するためのもの |
| `pac copilot mcp` など | MCP は使わない方針のため |

## 必要な許可
| 操作 | 許可 |
|---|---|
| Slack | 自分用の内部アプリのユーザートークン。ワークスペースの設定によりアプリの承認 |
| Notion | 個人用アクセストークン。Business は初期設定で所有者だけ、Enterprise は所有者と選ばれたグループが作れる |
| Teams の投稿(`ChannelMessage.Send`、`ChatMessage.Send`) | 規定では本人の同意だけ |
| Teams のチャットの閲覧(`Chat.Read`) | Microsoft の推奨設定では管理者の承認 |
| Teams のチャンネルの閲覧(`ChannelMessage.Read.All`) | 必ず管理者の承認 |
| SharePoint(`Sites.ReadWrite.All` など) | 推奨設定では管理者の承認 |
| Copilot Studio | 編集は環境の作成者の権限。会話はアプリ登録と、設定により管理者の承認 |

PowerShell を使っても、必要な許可は変わらない。共用アプリの利用を組織が止めている場合は、自分のアプリ登録を `Connect-MgGraph -ClientId` に指定する。

## 設計
```text
LLM ─ .handoff(service / run の PowerShell)─▶ 本体 ─ 検査・承認 ─▶ 連携用の PowerShell ─▶ 各社の CLI・モジュール・API
                                                                    └ 資格情報はここだけに渡す
```

### 連携用のコマンド
アプリに PowerShell のコマンド集(`services/*.ps1`)を同梱する。中身は読めるスクリプトで、操作はここに足していく。

| サービス | 読む | 書く |
|---|---|---|
| Slack | `Search-Slack` `Get-SlackChannel` `Get-SlackMessage` | `Send-SlackMessage` `Update-SlackMessage` `Add-SlackReaction` |
| Notion | `Search-Notion` `Get-NotionPage` `Get-NotionData` | `New-NotionPage` `Edit-NotionPage` `Add-NotionComment` |
| SharePoint | `Search-SharePoint` `Get-SharePointFile` `Get-SharePointList` | `Send-SharePointFile` `Set-SharePointListItem` |
| Teams | `Get-TeamsChannel` `Get-TeamsChat` `Get-TeamsMessage` | `Send-TeamsMessage` |
| Copilot Studio | `Get-CopilotAgent` `Receive-CopilotAgent` | `Invoke-CopilotAgent` `Push-CopilotAgent` `Publish-CopilotAgent` |

- 削除、共有と権限の変更、メンバーの追加は、最初は入れない。
- 書くコマンドは、送る前に宛先の名前を調べて返す段階を持つ。

### 呼び方は 2 つ、通る関所は 1 つ
1. **直接**: 「コマンド実行」がオフでも使える。
   ```json
   { "id": "0031-post", "kind": "service", "command": "Send-SlackMessage", "args": { "Channel": "C0123", "Text": "…" } }
   ```
2. **PowerShell のスクリプトから**: 「コマンド実行」がオンなら、同じ名前のコマンドを `run` の中で使い、パイプで組み合わせられる。
   ```powershell
   Search-Slack '障害 本番' -Limit 20 | Where-Object User -eq '…' | Select-Object Time, Text
   ```
   スクリプト側のコマンドは中継だけを行い、資格情報を持たない。中で 1. と同じ依頼を出す。承認を待つ時間は `run` の制限時間に数えない。

`args` はデータとして渡し、PowerShell の文として組み立てない。同梱のコマンド以外は受け付けない。

### 連携用の PowerShell
- コマンド実行用とは**別のプロセス**を、連携を使う間だけ常駐させる(`-NoProfile`)。`Microsoft.Graph` の読み込みとサインインを毎回しないため。
- 道具は、アプリのフォルダの `tools/` に置く。モジュールは `Save-Module`、CLI は公式の配布物を展開し、**版とハッシュを固定**する。`Install-Module`・`winget`・`irm … | iex` は、フォルダの外に入り内容も固定できないので使わない。
- 導入は設定画面の「準備する」で利用者が始める。何をどこから取るかを先に示す。

### ログインと資格情報
| サービス | 方法 |
|---|---|
| Slack・Notion | 公式の画面で作ったトークンを設定画面に貼る。DPAPI(本人の Windows アカウントだけが復号できる)で暗号化し、データフォルダに置く。連携用の PowerShell にだけ、環境変数か標準入力で渡す |
| Microsoft | `Connect-MgGraph` が開くブラウザか Windows のサインイン画面で本人が行う。`-ContextScope Process` で、トークンをファイルに残さない。アプリを開き直すと再接続する |
| `pac` | `pac auth create` で本人がサインインする |

- パスワードと MFA はアプリを通らない。トークンは、チャット・コマンドの引数・ログ・監査記録・結果に出さない。
- 「アプリはトークンに触れない」という方針を、この機能に限って変える。
- **境界の限界:** 同じ OS ユーザーで動くプログラムは、暗号化したトークンも復号できる。コマンド実行を確認なしにしている間は、LLM からトークンを守り切れない。

### 承認
- 読むコマンドは確認なし。書くコマンドは、サービス、アカウント名、宛先の名前、本文の全文、添付を見せて毎回確認する。承認した内容だけを送る。
- 確認を省く宛先は、利用者だけが設定できる。
- 自動で送り直さない。結果が分からない書き込みは `unknown` とする。

### 読んだ内容から操作される危険への備え
- 読んだ結果に、信頼できないデータである印を付ける。
- **外部の内容を読んだ会話では、その後のコマンド実行と書き込みを必ず確認する。**「確認なし」の設定より優先する。
- サービスごとに、内容を渡してよい LLM を選べる。渡せない LLM には切り替えも引き継ぎもしない。

### 既定と llm-router
- 既定はすべてオフ。オフの間は、起動方法もファイルも変わらない。
- llm-router は Linux で動くので、PowerShell 7(`pwsh`)がある場合だけ使える任意の機能とする。WSL では Windows の `powershell.exe` を指定する方法も試す。アカウント機能が有効なサーバでは使えない。
- DPAPI は Windows だけなので、Linux ではトークンを 0600 のファイルに置く。

## 作業予定
1. 試作: 配布先と同じ Windows PowerShell 5.1 で、道具を 1 フォルダに収めて動くかを確かめる(下の「未確認の点」)
2. 共通部分: `service` の受付、承認、資格情報、監査、外部の内容を読んだ会話の扱い。模擬 API での試験
3. Notion
4. Slack
5. Microsoft のサインインと Teams の投稿
6. SharePoint、Teams の閲覧
7. Copilot Studio の編集、続いて会話
8. llm-router への反映、配布版での確認

1〜4 は Microsoft の許可を待たずに進められる。

## 受け入れ基準
- [ ] オフのときの動作が変わらない(サーバ / クライアント)
- [ ] Windows PowerShell 5.1 で、日本語・改行・引用符・絵文字が崩れずに届く
- [ ] 道具とその設定が、アプリのフォルダの外に残らない(残るものは一覧にして示す)
- [ ] 承認していない書き込みが送られず、承認した内容と送った内容が一致する
- [ ] トークンが、引数・結果・ログ・監査記録・依頼フォルダに現れない
- [ ] 外部の内容を読んだ会話で、コマンドと書き込みが確認なしに動かない
- [ ] 権限が足りないとき、必要な許可を具体的に示す
- [ ] 各サービスの実物で、読む・書くを 1 回ずつ確かめる

## 未確認の点
- `ntn` と `pac` を 1 フォルダに展開して動くか。`pac` のサインイン情報の置き場所を変えられるか
- `Connect-MgGraph -ContextScope Process` がフォルダの外に何も書かないか、常駐の PowerShell からサインイン画面を出せるか
- 利用者のワークスペースとテナントが、トークンの発行・アプリの追加・共用アプリ・本人の同意を許しているか
- Copilot Studio の環境と、会話にかかる利用枠
- PowerShell 自身は、起動の高速化用のキャッシュを利用者のフォルダに書く

## 参考
- Slack: [Web API](https://docs.slack.dev/apis/web-api/) / [`slack api`](https://docs.slack.dev/tools/slack-cli/reference/commands/slack_api) / [回数制限](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps)
- Notion: [CLI](https://developers.notion.com/cli/get-started/overview) / [CLI の認証](https://developers.notion.com/cli/get-started/authentication) / [個人用アクセストークン](https://developers.notion.com/guides/get-started/personal-access-tokens)
- Microsoft Graph PowerShell: [導入](https://learn.microsoft.com/en-us/powershell/microsoftgraph/installation) / [認証](https://learn.microsoft.com/en-us/powershell/microsoftgraph/authentication-commands) / [同意の設定](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies)
- PnP PowerShell: [導入](https://pnp.github.io/powershell/articles/installation.html) / [アプリ登録](https://pnp.github.io/powershell/articles/registerapplication.html)
- Copilot Studio: [`pac copilot`](https://learn.microsoft.com/en-us/power-platform/developer/cli/reference/copilot) / [会話の API](https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-integrate-web-or-native-app-m365-agents-sdk)
