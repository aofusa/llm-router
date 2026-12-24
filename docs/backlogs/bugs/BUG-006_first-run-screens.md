# BUG-006 [クライアント] CLI の初回設定とログイン待ちの画面を見分けられない

- ステータス: REVIEW
- 重大度: 中

## 内容
ログインしていない端末でチャットを送ると、60 秒待った後に「CLI の入力欄を確認できませんでした」とだけ出て、何をすればよいか分からない。

## 再現手順
設定フォルダが空の状態で CLI を起動すると、Claude 2.1.355 はテーマの選択、Grok 1.0.116 は「Approve in your browser to finish signing in.」を表示する。

## 根本原因
画面の読み取り規則(`crates/providers/src/screen.rs`)に、この 2 つの文言がなかった。

## 修正
Claude のテーマ選択は「端末で確かめる」案内、Grok のブラウザ承認待ちは「ログインが必要」として扱う。

2026-12-25: Claude 2.1.358 の「Trust this repository?」と、Grok の「Choose a sign-in method」を加えた。

## 受け入れ基準
- [x] 2 つの画面を見分ける(`first_run_screens_need_the_user`)
- [x] 実物の CLI で、コマンドに案内が返る(FEAT-039)
- [ ] 実際のアプリの窓で案内が出る
