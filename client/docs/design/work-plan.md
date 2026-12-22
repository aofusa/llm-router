# 作業計画

実装は確認後に始める。各段階の終わりに Windows と macOS で動作を確かめる。

| 段階 | 内容 | チケット | 完了の目安 |
|---|---|---|---|
| 0 | 不確かな点の試作 | FEAT-001, 002, 018 | 両 OS で単一バイナリが起動し、管理シェルの中で CLI を操作できる |
| 1 | Claude とチャットできる最小版 | FEAT-003, 005, 006, 007 | 端末でログインし、会話・履歴・検索・添付・モデル選択が動く |
| 2 | ルーティング | FEAT-004, 008, 009 | 制限や認証切れを模擬し、もう一方へ引き継げる |
| 3 | 設定と外部アプリ連携 | FEAT-010〜014 | Slack・Notion・SharePoint・Teams を承認付きで操作できる |
| 4 | 配布 | FEAT-015 | 配布物と Dockerfile がそろう(1.0) |
| 5 | llm-router の改修 | llm-router 側のチケット | Web で同じことができる |
| 6 | 追加の連携 | FEAT-016, 017 | GitHub・Google・AWS・ChatGPT |

段階 5 の不具合修正は、アプリ側と独立しているため先に進められる。

## 段階 0 で確かめること
1. ConPTY と macOS の PTY で `claude` / `grok` の対話画面とログインが正しく動くか
2. **`claude -p` で Slack・Notion・Microsoft 365 のコネクタが使えるか。** 使えなければ、連携を使う依頼だけ対話セッションで実行する案に切り替える
3. stream-json と ACP で、ツールの承認要求を画面に出せるか
4. Windows で、画面用の実行ファイルを `runner` / `attach` としても使えるか
5. `llama-cpp-2` と Tauri を一緒にビルドできるか(Windows 機では clang が見つかっていない)
6. 約 290 MB の埋め込みで、ビルド時間・起動時間・ウイルス対策ソフトに問題が出ないか
7. Cursor アカウントで Grok Build にサインインできるか
8. FunctionGemma の分類精度。ルールのみより良くならなければ、用途を絞るか追加学習を検討する

## 事前に必要なもの
- コネクタを使える Claude のサブスクリプション
- Microsoft 365 の職場アカウントと、Entra 全体管理者の承認
- 試験用の Slack ワークスペースと Notion ワークスペース
- Claude Code を使う形についての Anthropic への確認(配布前まで)
- Apple Developer 契約(macOS で警告なしに配る場合)

Slack と Entra ID への独自のアプリ登録は不要になった。
