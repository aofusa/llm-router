# FEAT-001: プロジェクト基盤・設定管理・実行ディレクトリ構造構築

- ステータス: DONE
- 優先度: P0
- 依存: なし
- 関連設計: [システム設計書 §4-5](../../design/architecture.md)

## 概要
Python 3.12ベースのパッケージ構成（`pyproject.toml`, `requirements.txt`, `src/llm_router/`）と、`.env` / 環境変数から設定を読み込む設定管理モジュールを構築する。

## 詳細設計
- `pydantic-settings` により環境変数および `.env` を型安全に読み込み、デフォルト値（優先度 `claude,grok,gemini`、セッションバックエンド `pty` 等）を提供する。
- 実行時にWebダッシュボードやAPIから変更された動的設定（優先度・有効/無効）を `.llm-router/config/runtime_state.json` に永続化し、再起動時に復元できるようにする。
- ログ出力（構造化ログ）にAPIキー・Bearerトークン等のシークレットマスキングフィルタを組み込む。
- `.env.example` に全設定項目と説明を網羅する。

## 受け入れ基準 (Acceptance Criteria)
- [ ] `pyproject.toml` および `requirements.txt` が定義され、AL2023 Python 3.12でビルドなしインストールできる。
- [ ] `.env` と環境変数の両方で優先度・有効/無効・バックエンド設定を上書きできる。
- [ ] 動的設定の保存と再読込の単体テストが通る。
- [ ] シークレットマスキングフィルタの単体テストが通る。
