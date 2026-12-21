# FEAT-007: FastAPI REST API・FastMCPサーバ・管理用Webダッシュボード

- ステータス: DONE
- 優先度: P1
- 依存: FEAT-005, FEAT-006
- 関連設計: [システム設計書 §3](../../design/architecture.md), [技術選定 §4-5](../../design/tech-selection.md)

## 概要
単一のPythonアプリ（FastAPI + Uvicorn）上に、REST API、WebSocket、MCPサーバ（`FastMCP` Streamable HTTP）、およびノービルド構成の管理用Webダッシュボードを統合実装する。

## 詳細設計
- **REST API**:
  - `/healthz`, `/readyz`
  - `/api/v1/tasks`, `/api/v1/tasks/{task_id}`, `/api/v1/tasks/{task_id}/stream` (SSE)
  - `/api/v1/providers`, `/api/v1/providers/priority`, `/api/v1/providers/{name}`, `/api/v1/providers/{name}/logs`
  - `/api/v1/sessions/{session_id}/handoff`
  - `ROUTER_API_TOKEN` によるBearer認証ミドルウェア。
- **MCPサーバ (`/mcp`)**:
  - `mcp.server.fastmcp.FastMCP` の `streamable_http_app()` をFastAPIへマウントし、`lifespan` を共有する。
  - ツール: `route_prompt`, `list_providers`, `update_provider_config`, `get_handoff_context`, `post_shared_message`。
- **管理用Webダッシュボード (`/`)**:
  - ノービルド（HTML + CSS + Vanilla JS + 同梱 `xterm.js`）。
  - 機能: プロバイダ状態監視、優先度並び替え、有効/無効トグル、プロンプト送信＆応答表示、ライブターミナル（`/ws/terminal/{name}`）でのログ確認＆手動ログイン操作、認証要求アラート表示。

## 受け入れ基準 (Acceptance Criteria)
- [ ] `curl` からタスク投入・状態取得・優先度変更・有効/無効切替が動作する。
- [ ] MCPクライアントから `/mcp` 経由でツール一覧取得および `route_prompt` 実行ができる。
- [ ] Webダッシュボードから入力送信、優先度切替、各モデルのライブターミナル閲覧・ログイン操作ができる。
- [ ] APIトークン未付与時のアクセスが401で拒否される。
