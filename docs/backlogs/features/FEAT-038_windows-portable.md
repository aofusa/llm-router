# FEAT-038 [クライアント] Windows の 1 フォルダ起動と別端末での確認

- ステータス: IN_PROGRESS
- 優先度: P1
- 依存: FEAT-033, FEAT-037

## 概要・背景
ビルド機とは別の Windows で動作を確かめる。その端末では、決めたフォルダの外を変更しない。

## 設計
`client/packaging/windows-portable/` のスクリプトを exe と同じフォルダに置く。
- `env.cmd`: アプリのデータ、WebView2、一時フォルダ、Claude(`CLAUDE_CONFIG_DIR`)、Grok(`GROK_HOME`)の保存先を、すべてそのフォルダの中に向ける。CLI の自動更新も止める。`bin\` を PATH の先頭に加える。
- `start.cmd`: アプリを起動する。
- `smoke.cmd`: 窓を開いて自己診断し、`smoke.json` に残す。

普段の CLI とは設定が別になるため、ログインもこのフォルダ用に行う。

## 受け入れ基準
- [x] 別の Windows で、試験と同梱モデルでの判定が動く
- [x] 実物の Claude と Grok の画面が出る
- [ ] アプリの窓での自己診断に合格する
- [ ] フォルダの外にファイルが増えない(窓を使わない範囲では確認済み)

## 結果(2026-12-22)
- 確認端末: Windows 11(Core i7-12700H、32 GB)。ビルドは別の Windows 機。
- 端末部品の試験 6 件と結合試験 14 件に合格(時間切れの試験 1 件は対象外)。同梱モデルの展開と判定も動いた。
- Claude 2.1.355 と Grok 1.0.116 の初回画面が出た。依頼は送っていない。
- フォルダの外で変わったのは、OS が作る PowerShell の起動キャッシュ(`StartupProfileData-NonInteractive`)。ほかの更新は常用アプリのものと見られる。
- SSH からは WebView2 の窓を作れない(0x80070578)。窓の確認はデスクトップで `smoke.cmd` を実行する。
