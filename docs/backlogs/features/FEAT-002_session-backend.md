# FEAT-002: セッション管理抽象層 (`NativePtyBackend` / `TmuxBackend`) とデバッグアタッチCLI

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-001
- 関連設計: [システム設計書 §2.1](../../design/architecture.md), [技術選定 §3](../../design/tech-selection.md)

## 概要
各LLM CLIを永続対話セッションとして起動・制御するための `SessionBackend` 抽象層と、外部依存ゼロの `NativePtyBackend`（デフォルト）および `TmuxBackend`（オプション）、さらにコンテナ・EC2内から直接セッションを操作できるデバッグアタッチCLIを実装する。

## 詳細設計
- **NativePtyBackend**:
  - Python標準 `pty.openpty()` + `asyncio` による非同期読み書き。
  - `pyte` による仮想端末画面バッファの維持（ANSIエスケープ・スピナー・TUI再描画を正規化）。
  - 出力リングバッファ（上限バイト数設定可）およびファイルログ保存。
  - Unix Domain Socket（`/tmp/llm-router/<provider>.sock`）を開設し、複数クライアント（WebSocket xterm.js および `scripts/attach.py`）からの同時監視・操作をサポート。
  - ウィンドウサイズ変更（`TIOCSWINSZ`）対応。
- **TmuxBackend**:
  - `SESSION_BACKEND=tmux` 指定時に有効化。
  - `tmux` セッション `llm-router` 配下に各プロバイダのウィンドウを生成し、`send-keys` / `pipe-pane` / `capture-pane` で制御。
- **デバッグアタッチCLI (`scripts/attach.py`)**:
  - `python3.12 scripts/attach.py <provider>` で対象PTYへ直接アタッチし、`Ctrl+]` でプロセスを終了させずにデタッチできる。

## 受け入れ基準 (Acceptance Criteria)
- [ ] `NativePtyBackend` で対話型シェル/モックCLIを起動し、連続した複数ターンの入力と文脈維持ができる。
- [ ] `pyte` 経由でANSI制御文字を含まないクリーンな画面テキストを取得できる。
- [ ] `scripts/attach.py` で実行中セッションへアタッチ・入力・デタッチできる。
- [ ] `TmuxBackend` でも同一インターフェースで動作する（tmux導入環境でのテスト）。
