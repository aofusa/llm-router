# FEAT-042 画面からの連携セットアップ(PowerShell と dotnet)

- ステータス: IN_PROGRESS
- 優先度: P1
- 依存: FEAT-041

## 概要・背景
設定画面で「連携する」を押すと、そのサービスに必要な道具だけを導入し、続けてログインと接続確認まで進める。PowerShell 7 の導入もここで行う。app-connector と llm-router で同じ画面と同じ導入表を使う。

FEAT-041 の「準備する」(端末を開いて `setup.ps1` を実行する)を置き換える。

## 導入の順番
```text
OS に元からあるもの           .NET SDK 10(LTS)       dotnet tool               PowerShell 7
Windows PowerShell 5.1 ─┐
                        ├─▶ data/tools/dotnet ─▶ pwsh 7.6 ─▶ PnP.PowerShell(Save-PSResource)
Python 3.12(サーバ) ───┘                       └▶ pac
```

PowerShell 7 がまだないので、最初の .NET SDK だけは OS に元からあるもので取る。app-connector は Windows PowerShell 5.1、llm-router は Python を使う(AL2023 に PowerShell はない)。

| 道具 | 版 | 入れ方 | 取得量 | 使うサービス |
|---|---|---|---|---|
| .NET SDK | 10.0.405(2028-11-14 まで) | 公式の ZIP / tar.gz を展開 | Windows 304MB、Linux 243MB | 全部 |
| PowerShell | 7.6.11 | `dotnet tool install PowerShell` | 43MB | 全部 |
| `ntn` | 0.23.38 | 公式の配布物を展開(dotnet tool はない) | Linux 7MB | Notion |
| PnP.PowerShell | 3.5.0 | PowerShell 7 の `Save-PSResource` | 27MB | SharePoint、Teams、Copilot Studio との会話 |
| `pac` | 2.17.1 | `dotnet tool install Microsoft.PowerApps.CLI.Tool` | 111MB | Copilot Studio の編集 |

- Slack だけなら .NET SDK と PowerShell だけを入れる。2 つ目のサービスからは、足りないものだけを足す。
- ZIP を直接展開する今の方法(約 110MB)より、最初の取得は約 350MB に増える。代わりに、PowerShell と `pac` の導入・更新・削除が `dotnet tool` にそろう。
- **すでに配置済みの `pwsh-7.6.11`・`ntn-0.23.38` はそのまま使う。** 版が合えば入れ直さない。

## 導入の決まり
- 置き場所はデータフォルダの `tools/` だけ。`--global`、`winget`、`Install-Module`、`dotnet-install` による PATH の変更は使わない。管理者権限も要らない。
- **版とハッシュを固定する。** .NET SDK は公開されている SHA-512、`nupkg` と `ntn` は導入表に書いた SHA-256 と照合する。`dotnet tool` には、照合済みの `nupkg` を置いたフォルダだけを `--source` で渡し、NuGet から直接は取らせない。
- `dotnet` の書き込みをフォルダの中に収める: `DOTNET_CLI_HOME`、`NUGET_PACKAGES`、`DOTNET_ADD_GLOBAL_TOOLS_TO_PATH=false`、`DOTNET_NOLOGO=1`、`DOTNET_CLI_TELEMETRY_OPTOUT=1`、`DOTNET_GENERATE_ASPNET_CERTIFICATE=false`。
- `dotnet tool` で入れた `pwsh` は .NET の場所を必要とするので、起動時に `DOTNET_ROOT` を渡す。`run` の `shell: pwsh` にも同じものを渡す。
- 設定のプロキシを通す。
- 仮の場所に入れて動作を確かめてから本来の名前に変える。途中で止めても、次回はできていない所から始める。
- 導入は 1 つずつ順番に行う。導入中も会話は使える。

## 画面
```text
外部サービス
  Slack            未設定                         [連携する]
  Notion           接続済み(taro @ Example)     [使う ✓] [接続を試す] [解除]
  SharePoint・Teams 未設定                        [連携する]
  Copilot Studio   未設定                         [連携する]
```
「連携する」を押すと、同じ画面の中で次の順に進む。

1. **確認**: 入れるもの、配布元、大きさ、置き場所を示す。「インストールする」を押すまで何も取得しない。
2. **導入**: 道具ごとに、取得中(%)・照合中・導入中・完了を出す。止められる。失敗したら理由と「もう一度」を出し、詳しい記録を開けるようにする。
3. **ログイン**: サービスごとの方法(下の表)。必要な権限の一覧と、公式の画面を開くボタンを添える。
4. **接続確認**: アカウント名を出し、合っていればそのサービスをオンにする。

| サービス | ログイン |
|---|---|
| Slack・Notion | トークンを貼る |
| SharePoint・Teams・Copilot Studio との会話 | アプリ登録の ID とテナントを入れ、ブラウザでサインインする |
| Copilot Studio の編集 | `pac auth create` のサインイン |

- 必要な道具がそろっていれば 2 は飛ばす。
- 「解除」は資格情報を消してオフにする。道具は残し、「道具を削除」で全部を消せる。
- 道具の導入は LLM からも CLI モードからも始められない。画面で利用者が始める。CLI モードでは状態だけを見られる。

## 実装の分け方
| 部分 | 置き場所 |
|---|---|
| 導入表(版・URL・ハッシュ・依存・OS 別) | `services/tools.json`。両方で共用する |
| 導入の本体 | app-connector は `setup.ps1`(5.1 で動く)、llm-router は `chat/services.py`。どちらも進み具合を同じ形の JSON 行で出す |
| 操作 | `services.setup {service}`(開始)、`services.setup.stop`、`services.status`(道具ごとの状態)。進み具合はイベント `service_setup` で送る |
| 画面 | `web/static/ui/settings.js` を共用 |

## llm-router
FEAT-041 で予定していたサーバ側の連携(`kind: service`、承認、トークンの保管、読んだ後の確認)を Python で入れ、同じ画面を出す。

- 対象は Linux x86_64 と arm64。`pac` での Copilot Studio の編集は app-connector だけにする。
- .NET は `libicu` が要る。Docker では引数 `INSTALL_SERVICES=true` のときだけ `dnf` で入れる。直接展開の場合は、足りないことを画面で知らせ、入れるコマンドを示す。サーバは `sudo` を使わない。
- 動かす場所は EC2 または ECS を想定する。道具は `ROUTER_STATE_DIR` の下に置く。EC2 では残る。ECS では永続ボリュームがないと、タスクを入れ替えるたびに入れ直しになる。
- トークンは 0600 のファイルに置く。
- 画面はサーバ以外の端末で開くため、`http://localhost` に戻るサインインは使えない。Microsoft 系はデバイスコード方式にする。組織が条件付きアクセスで止めている場合は使えないので、その旨を示す。
- アカウント機能が有効なサーバでは使えない(FEAT-041 と同じ)。
- PowerShell も .NET も任意の機能で、入れなければ今までと同じに動く。「外部依存は AL2023 標準パッケージと Python だけ」の方針に、利用者が画面で始めたときだけの例外を加える。

## 作業予定
0. [BUG-009](../bugs/BUG-009_stale-status-at-startup.md) を直す(道具の確認の仕方が変わるため、先に行う)
1. 試作: `dotnet tool` で入れた `pwsh` がフォルダの中だけで動くか(下の「未確認の点」)
2. 導入表と、app-connector の導入の本体
3. 画面(確認 → 導入 → ログイン → 接続確認)
4. llm-router の連携と導入の本体
5. SharePoint・Teams・Copilot Studio は、FEAT-041 の作業予定 5〜7 と合わせて画面に足す

## 受け入れ基準
- [x] 「インストールする」を押すまで、通信もファイルの作成もしない
- [ ] 何もない Windows と AL2023 で、画面の操作だけで Slack と Notion の接続確認まで進む
- [x] ハッシュが合わないものを実行しない
- [x] 取得の中断・失敗の後、もう一度始めると完了する
- [x] 導入と連携の操作で、`tools/` とデータフォルダの外に書かない
- [x] 配置済みの道具をそのまま使える
- [x] オフのとき、両方とも今までと同じに動く

## 試作と試験の結果
| 対象 | 結果 |
|---|---|
| Windows で、何もない状態からの導入(公式の配布元) | 取得を途中で止めて始め直しても完了。本物の Notion に問い合わせ、不正なトークンを断られるところまで動作。`run` とジョブの `shell: pwsh` も動作 |
| Windows でフォルダの外に書かないか | `ProgramData` の目印、`~\.dotnet`、`~\.nuget`、`%LOCALAPPDATA%\Microsoft\PowerShell` の数が導入の前後で同じ |
| AL2023 のコンテナ(`libicu` なし、一般ユーザー)での導入 | 導入、Slack と Notion への問い合わせ、`run` の `shell: pwsh` まで動作 |
| 模擬の試験 | サーバ、Mac・Windows のコア、画面の自己診断で合格 |

分かったこと:
- **`dotnet` と、`dotnet tool` で入れた `pwsh` は、起動のたびに `C:\ProgramData\Microsoft\NetFramework\BreadcrumbStore` に目印を書く。** 環境変数 `ProgramData` をデータフォルダの中へ向けると書かない。`run` では起動の間だけ向け直し、利用者のスクリプトには元の値を見せる。
- 付属の起動役 `pwsh` は、`PATH` にある別の `dotnet` を使ってしまう。`dotnet pwsh.dll` の形で直接動かす。
- `libicu` がなければ `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1` で動く。日本語の読み書きには影響しない。Docker の `INSTALL_SERVICES=true` は、並べ替えなど文化圏に依存する処理が要るときだけでよい。
- 導入の進み具合の「出力の記録を開く」は作らず、失敗の理由を画面に出すだけにした。

## 残っていること
- `run` の `shell: pwsh` は利用者の環境で動かすので、PowerShell 自身の起動用キャッシュ(`%LOCALAPPDATA%\Microsoft\PowerShell`、Linux では `~/.cache/powershell`)ができる
- 組織の端末管理が、`tools/` に置いた `dotnet.exe` の実行を止めないか(配布先には ZIP 版が配置済みで、`dotnet.exe` は使わない)
- arm64 での導入
- 実物の Slack・Notion のアカウントでの接続(利用者のトークンの設定待ち)
- SharePoint・Teams・Copilot Studio の画面(FEAT-041 の残りと合わせる)

## 参考
- [dotnet tool install](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-tool-install) / [.NET の環境変数](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-environment-variables) / [配布情報](https://builds.dotnet.microsoft.com/dotnet/release-metadata/releases-index.json)
- [PowerShell(NuGet)](https://www.nuget.org/packages/PowerShell/7.6.11) / [pac(NuGet)](https://www.nuget.org/packages/Microsoft.PowerApps.CLI.Tool/2.17.1) / [Save-PSResource](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.psresourceget/save-psresource)
