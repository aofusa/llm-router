# FEAT-006: 認証状態監視・自動再認証試行・Webログイン誘導フロー

- ステータス: TODO
- 優先度: P1
- 依存: FEAT-003, FEAT-005
- 関連設計: [要件定義書 §2 FR-06](../../design/requirements.md), [システム設計書 §2.5](../../design/architecture.md)

## 概要
各LLM CLIのログイン・認証状態を監視し、可能な範囲での自動再認証を試行するとともに、対話ログイン（OAuth / Device Code）が必要な場合はWebダッシュボードへ安全に誘導・完了検知する仕組みを実装する。

## 詳細設計
- **自動再認証試行（正規手段のみ）**:
  - APIキー環境変数（`ANTHROPIC_API_KEY`, `XAI_API_KEY`）やGoogle Cloud ADC設定が存在する場合、それらを適用して認証回復を試みる。
  - サイレントトークンリフレッシュ可能な場合は非対話コマンドを実行する。
  - CAPTCHA・MFA・ブラウザOAuth同意画面の自動バイパスは一切行わない。
- **手動ログイン誘導フロー**:
  - CLI出力からOAuth URLおよびDevice Code（例: `grok login --device-auth` の認証コード）を正規表現＋ローカルLLMで抽出。
  - 対象プロバイダを `AUTH_REQUIRED` 状態に遷移させ、他プロバイダへのフェイルオーバを阻害しない。
  - WebSocketイベント（`auth_required`）をWebダッシュボードへ配信し、URLリンク・Device Code・埋め込みターミナル操作を提示。
  - ログイン完了（プロンプト復帰・`auth status` 成功）を検知次第、自動で `READY` に復帰させる。

## 受け入れ基準 (Acceptance Criteria)
- [ ] 未認証モックCLIを検知した際、自動で `AUTH_REQUIRED` へ遷移し、次プロバイダへフェイルオーバする。
- [ ] OAuth URLとDevice Codeが出力から正しく抽出され、イベントペイロードに含まれる。
- [ ] ログイン完了シミュレーション後に自動で `READY` 状態へ復帰する。
- [ ] ログイン待ちタイムアウト時にセッションがデッドロックせず安全に解除される。
