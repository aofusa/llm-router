# FEAT-041 本人のアカウントで外部サービスを操作する(PowerShell 7、MCP なし)

- ステータス: IN_PROGRESS(共通部分・Notion・Slack を app-connector に実装済み。実物のアカウントでの確認待ち)
- 優先度: P1
- 依存: FEAT-016, FEAT-032, FEAT-039, FEAT-040

## 概要・背景
Slack・Notion・SharePoint・Teams・Copilot Studio を、利用者本人のアカウントで LLM に操作させる。MCP は使わず、**PowerShell 7 から各社の CLI・モジュール・API を呼ぶ**。app-connector(Windows)を主とし、llm-router にも同じ仕組みを入れる。

設計の経緯(どちらも利用者の指示による):
1. アプリが API を直接呼ぶ → PowerShell(Windows 付属の 5.1)から呼ぶ
2. 5.1 → **PowerShell 7 を導入して使う**

## PowerShell 7 の導入
- 版は **7.6(長期サポート版、2028-11-14 まで)**。2026-12-24 時点の最新は 7.6.11。7.7 のほうが新しいが、長期サポート版ではない。PnP.PowerShell も 7.6 を勧めている。
- 入れ方は 2 つに対応し、**既定は A** とする。

| | A. ZIP をアプリのフォルダに展開(既定) | B. Windows 全体に導入 |
|---|---|---|
| 場所 | `tools/pwsh/` | MSI は `Program Files`、`winget` の既定は MSIX |
| ほかのアプリや PATH への影響 | なし | ほかの端末からも `pwsh` が使える |
| 管理者権限 | 不要 | MSI は必要 |
| 更新 | アプリの「準備する」で入れ替える | 利用者が行う |
| 削除 | フォルダを消す | アンインストールする |

- A では、公式の GitHub リリースから ZIP を取り、公開されている SHA-256 と照合してから展開する。大きさは約 110MB。
- B を選ぶなら MSI にする。MSIX は隔離された環境で動き、ファイルの書き込み先が変わることがある。7.7 からは MSI がない。
- 使う `pwsh` は、設定で指定した場所 → `tools/pwsh/` → PATH の順に探し、7.6 未満なら使わずに知らせる。
- Windows PowerShell 5.1 は OS の部品なので残り、両方を同時に使える。

### 7 にして変わること
- PnP.PowerShell が使え、SharePoint の操作を作り込まずに済む。
- CLI への引数の引用符が崩れず、CLI との受け渡しの既定が UTF-8 になる。5.1 向けの回避策が要らない。
- 必要な許可と、管理者の承認が要る操作は**変わらない**。

## 使う道具(2026-12-24 に公式の配布元で確認)
| サービス | 使うもの | 理由 |
|---|---|---|
| Slack | `Invoke-RestMethod` で Slack Web API | 追加の導入が要らない |
| Notion | 公式 CLI `ntn` | ページの取得・作成・編集を Markdown で行える |
| SharePoint | **PnP.PowerShell 3.5**(コミュニティ製) | ファイル・フォルダ・リスト・検索の専用コマンドがそろう。自分のアプリ登録が必須 |
| Teams | PnP.PowerShell に同梱の MSAL(Microsoft 公式の認証部品)でサインインし、`Invoke-RestMethod` で Graph を呼ぶ | チャットとチャンネルの両方を扱え、SharePoint とサインインを共用できる。自分のアプリ登録が必須。Graph のモジュールは、読み込むだけで利用者のフォルダに `.mg` を作り、避けられなかった |
| Copilot Studio の編集 | 公式 CLI `pac`(`pac copilot list / clone / pull / push / publish / status`) | エージェントをファイルとして扱える |
| Copilot Studio との会話 | PowerShell から API を呼ぶ | 会話用の公式コマンドは見つからなかった。自分のアプリ登録(`CopilotStudio.Copilots.Invoke`)が要る |

- Teams・SharePoint・Copilot Studio との会話は、**1 つのアプリ登録と 1 回のサインイン**を共用する。PnP には `Connect-PnPOnline -AccessToken` でトークンを渡す。
- アプリ登録ができない場合は、`Microsoft.Graph.Authentication`(共用アプリでサインインできる)に替える。空のフォルダ `.mg` が利用者のフォルダに残ることを、利用者が認めたときだけ使う。

### 採らないもの
| 候補 | 理由 |
|---|---|
| Slack CLI | 7 なら `slack api` も問題なく呼べるが、API を直接呼ぶのと機能が変わらず、道具が増えるだけ |
| PSSlack | 最終版が 2021 年 |
| `Notion` モジュール(コミュニティ製) | 7 なら動くが、公式 CLI で足りる |
| MicrosoftTeams、Microsoft.Online.SharePoint.PowerShell | テナントの管理用。投稿やファイルの操作には向かない |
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

共用アプリの利用を組織が止めている場合は、自分のアプリ登録を `Connect-MgGraph -ClientId` に指定する。

## 設計
```text
LLM ─ .handoff(service / run の PowerShell)─▶ 本体 ─ 検査・承認 ─▶ 連携用の pwsh ─▶ 各社の CLI・モジュール・API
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
2. **PowerShell のスクリプトから**: 「コマンド実行」がオンなら、`run` の `shell` に **`pwsh`** を指定して、同じ名前のコマンドをパイプで組み合わせられる。
   ```powershell
   Search-Slack '障害 本番' -Limit 20 | Where-Object User -eq '…' | Select-Object Time, Text
   ```
   スクリプト側のコマンドは中継だけを行い、資格情報を持たない。中で 1. と同じ依頼を出す。承認を待つ時間は `run` の制限時間に数えない。

`shell` の今の値(`bash`、`powershell` = 5.1)の動作は変えない。`pwsh` は、PowerShell 7 が見つかるときだけ使える新しい値として足す。

`args` はデータとして渡し、PowerShell の文として組み立てない。同梱のコマンド以外は受け付けない。

### 連携用の pwsh
- コマンド実行用とは**別のプロセス**を、連携を使う間だけ動かす(`-NoProfile -NonInteractive`)。Teams 用と SharePoint 用は、モジュールの読み込みとサインインを毎回しないように常駐させる。
- モジュールは `Save-PSResource -Path` で `tools/modules/` に、CLI は公式の配布物を `tools/` に置き、**版とハッシュを固定**する。`Install-Module`・`winget`・`irm … | iex` は、フォルダの外に入り内容も固定できないので使わない。
- `PSModulePath` を `tools/modules/` と同梱モジュールに絞り、利用者のフォルダにある別の版を読み込まない。
- 利用情報の送信は環境変数で止める(`POWERSHELL_TELEMETRY_OPTOUT=1` と、PnP の同様の設定)。
- 導入は設定画面の「準備する」で利用者が始める。何をどこから取るかを先に示す。

### ログインと資格情報
| サービス | 方法 |
|---|---|
| Slack・Notion | 公式の画面で作ったトークンを設定画面に貼る。DPAPI(本人の Windows アカウントだけが復号できる)で暗号化し、データフォルダに置く。連携用の PowerShell にだけ、環境変数か標準入力で渡す |
| Teams・SharePoint・Copilot Studio との会話 | MSAL が開く既定のブラウザで本人が行う(`http://localhost`、PKCE)。トークンはメモリだけに持ち、アプリを開き直すと再接続する |
| `pac` | `pac auth create` で本人がサインインする |

- パスワードと MFA はアプリを通らない。トークンは、チャット・コマンドの引数・ログ・監査記録・結果に出さない。
- 「アプリはトークンに触れない」という方針を、この機能に限って変える。
- **境界の限界:** 同じ OS ユーザーで動くプログラムは、暗号化したトークンも復号できる。コマンド実行を確認なしにしている間は、LLM からトークンを守り切れない。

### 承認
- 読むコマンドは確認なし。書くコマンドは、サービス、アカウント名、宛先の名前、本文の全文、添付を見せて毎回確認する。承認した内容だけを送る。
- 確認を省く宛先の設定は、最初は入れない。書き込みは必ず毎回確認する。
- 自動で送り直さない。結果が分からない書き込みは `unknown` とする。

### 読んだ内容から操作される危険への備え
- 読んだ結果に、信頼できないデータである印を付ける。
- **外部の内容を読んだ会話では、その後のコマンド実行と書き込みを必ず確認する。**「確認なし」の設定より優先する。
- 任された作業(`task`)の会話からは、連携を使えない。
- サービスごとに渡してよい LLM を選ぶ設定は、必要になるまで入れない(利用者は Claude・Grok とも利用の許可を得ている)。

### 既定と llm-router
- 既定はすべてオフ。オフの間は、起動方法もファイルも変わらない。
- llm-router は Linux で動くので、Linux 版の PowerShell 7.6 がある場合だけ使える任意の機能とする。コマンド集は Windows と同じものを使う。`pac` は Linux で使えるコマンドに違いがあるため、編集は app-connector だけとする。アカウント機能が有効なサーバでは使えない。
- DPAPI は Windows だけなので、Linux ではトークンを 0600 のファイルに置く。

## 作業予定
1. 試作: PowerShell 7.6 をアプリのフォルダに展開し、道具がその中だけで動くかを確かめる(下の「未確認の点」)
2. 共通部分: `pwsh` の検出と導入、`service` の受付、承認、資格情報、監査、外部の内容を読んだ会話の扱い。模擬 API での試験
3. Notion
4. Slack
5. Microsoft のサインインと Teams の投稿
6. SharePoint、Teams の閲覧
7. Copilot Studio の編集、続いて会話
8. llm-router への反映、配布版での確認

導入とログインの画面、llm-router への反映は [FEAT-042](FEAT-042_service-setup.md) で行う。

1〜4 は Microsoft の許可を待たずに進められる。

## 実装と試作の結果(2026-12-24)
### 試作(配布先と同じ Windows、フォルダ内だけに展開)
| 道具 | 結果 |
|---|---|
| PowerShell 7.6.11 | 動作。`LOCALAPPDATA` を向け直すと、起動用のキャッシュはデータフォルダに収まるが、空の `%LOCALAPPDATA%\Microsoft\PowerShell` は作られる(2026-12-25 に訂正。BUG-009)。向け直さずに起動すると `%LOCALAPPDATA%\Microsoft\PowerShell` にできる |
| `ntn` 0.23.38 | 動作。`NOTION_HOME` で置き場所を変えられる。API の版を固定しないと、起動のたびに外部へ最新の版を聞きに行く |
| `pac` 2.17.1 | 起動と `pac copilot` の一覧まで動作。設定は `LOCALAPPDATA`、ログは自分のフォルダに置く |
| PnP.PowerShell 3.5.0 | 読み込みまで動作。フォルダの外への書き込みなし |
| Microsoft.Graph.Authentication 2.42.0 | 動作するが、`.mg` を利用者のフォルダに作る |
| MSAL(PnP に同梱) | 読み込みと準備まで動作。サインインの画面は SSH では開けないので未確認 |

### 実装(app-connector)
- `src/llm_router/services/`: `worker.ps1`(操作の本体)、`relay.ps1`(`run` の中で使うコマンド)、`setup.ps1`(道具の導入)。llm-router と共用する。
- `client/crates/core/src/services.rs`: トークンの保管(DPAPI)、道具の検出、呼び出し。受付と承認は `dispatch.rs`。
- 操作 1 件ごとに `pwsh` を起動する(1〜2 秒)。常駐は、サインインを保つ必要がある Microsoft 系で入れる。
- 承認の画面は、項目ごとの枠に全文を出す。本文に別の項目を装う行があっても見分けられる。

### 分かったこと
- PowerShell は全角の `“ ” ‘ ’` も引用符として扱う。依頼の JSON は影響を受けないが、スクリプトに書く本文は壊れうるので、案内に書いた。
- `run` の `shell: pwsh` は、利用者のスクリプトの動作を変えないよう `LOCALAPPDATA` を向け直さない。そのため起動用のキャッシュが利用者のフォルダにできる。

### 試験
| 対象 | 結果 |
|---|---|
| `tests/services/worker.test.ps1`(模擬 API と、本物の PowerShell 7.6.11・`ntn`) | Slack 12 件、Notion 11 件とも合格 |
| クライアントのコア(Windows・macOS) | 合格(以前から対象外の 1 件を除く)。Windows では本物の PowerShell 7 を使う試験も実行 |
| 画面の自己診断(macOS) | 14 項目合格 |
| `setup.ps1`(Windows PowerShell 5.1) | 取得・ハッシュの照合・展開・再実行とも動作 |
| 配布版の exe(配布先の Windows) | `pwsh` と 5.1 での `run`、連携の受付、トークンがないときの案内まで動作 |

実物の Slack・Notion のアカウントでは、まだ試していない。

## 受け入れ基準
- [ ] オフのときの動作が変わらない(BUG-009 により未達。サーバは未実装)
- [x] `shell` が `bash`・`powershell` のコマンド実行の動作が変わらない
- [x] PowerShell 7.6 で、日本語・改行・引用符・絵文字が崩れずに届く
- [ ] 道具とその設定が、アプリのフォルダの外に残らない(残るものは一覧にして示す)
- [x] 承認していない書き込みが送られず、承認した内容と送った内容が一致する
- [x] トークンが、引数・結果・ログ・監査記録・依頼フォルダに現れない
- [x] 外部の内容を読んだ会話で、コマンドと書き込みが確認なしに動かない
- [ ] 権限が足りないとき、必要な許可を具体的に示す
- [ ] 各サービスの実物で、読む・書くを 1 回ずつ確かめる

## 未確認の点
- `pac` のサインイン情報が、向け直した場所だけに置かれるか
- MSAL のサインイン画面を、窓を持たない pwsh から出せるか
- 利用者のワークスペースとテナントが、トークンの発行・アプリの追加・共用アプリ・本人の同意を許しているか
- Copilot Studio の環境と、会話にかかる利用枠
- 自分のアプリ登録を作れるか。作れないと、PnP.PowerShell と Copilot Studio との会話は使えない

## 参考
- PowerShell 7: [導入](https://learn.microsoft.com/en-us/powershell/scripting/install/install-powershell-on-windows) / [サポート期限](https://learn.microsoft.com/en-us/powershell/scripting/install/powershell-support-lifecycle) / [配布物](https://github.com/PowerShell/PowerShell/releases)
- Slack: [Web API](https://docs.slack.dev/apis/web-api/) / [`slack api`](https://docs.slack.dev/tools/slack-cli/reference/commands/slack_api) / [回数制限](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps)
- Notion: [CLI](https://developers.notion.com/cli/get-started/overview) / [CLI の認証](https://developers.notion.com/cli/get-started/authentication) / [個人用アクセストークン](https://developers.notion.com/guides/get-started/personal-access-tokens)
- Microsoft Graph PowerShell: [導入](https://learn.microsoft.com/en-us/powershell/microsoftgraph/installation) / [認証](https://learn.microsoft.com/en-us/powershell/microsoftgraph/authentication-commands) / [同意の設定](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies)
- PnP PowerShell: [導入](https://pnp.github.io/powershell/articles/installation.html) / [アプリ登録](https://pnp.github.io/powershell/articles/registerapplication.html)
- Copilot Studio: [`pac copilot`](https://learn.microsoft.com/en-us/power-platform/developer/cli/reference/copilot) / [会話の API](https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-integrate-web-or-native-app-m365-agents-sdk)
