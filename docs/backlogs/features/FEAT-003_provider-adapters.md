# FEAT-003: LLM CLIプロバイダアダプタ (`claude` / `grok` / `agy`) 実装

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-002
- 関連設計: [要件定義書 §4](../../design/requirements.md), [システム設計書 §2.5](../../design/architecture.md)

## 概要
3つの対象LLM CLI（Claude Code, Grok Build, Antigravity CLI）ごとの起動コマンド、プロンプト待機検知、レート制限パターン、認証要求パターン、ログインコマンドをカプセル化した `ProviderAdapter` を実装する。

## 調査済み仕様と設計ポイント
1. **Claude Code (`claude`)**:
   - 認証確認: `claude auth status`（終了コード 0/非0）
   - ヘッドレス認証: `ANTHROPIC_API_KEY` または `~/.claude` 永続ボリューム
   - 制限検知: `429`, `Rate limit`, `usage limit`, `quota` 等
2. **Grok Build (`grok`)**:
   - ヘッドレスログイン: `grok login --device-auth`（RFC 8628 Device Code + URL出力）
   - 認証保存先: `~/.grok/auth.json` または `XAI_API_KEY`
3. **Antigravity CLI (`agy`)**:
   - 起動: `agy`
   - 認証: Google OAuth または Google Cloud ADC (`gcloud auth application-default login`)
   - 制限検知: クォータ超過・認証切れ出力パターン

## 受け入れ基準 (Acceptance Criteria)
- [ ] `ProviderAdapter` 基底クラスと `ClaudeAdapter`, `GrokAdapter`, `GeminiAdapter` が実装されている。
- [ ] 各アダプタにモックCLI出力を与えた単体テストで、応答完了・レート制限・認証要求・OAuth URL/Device Code抽出が正しく機能する。
- [ ] 各CLIの起動オプションやカスタムパスを環境変数で上書きできる。
