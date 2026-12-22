# AGENTS.md -- llm-router プロジェクト運用ガイド

本ファイルは、`llm-router` リポジトリで作業するAIエージェントおよび開発者向けの共通ルール・構成・運用指針を定義する。

本リポジトリは、サーバ（`src/`、Python）とデスクトップアプリ `app-connector`（`client/`、Rust + Tauri）からなる。**`client/` で作業するときは、本ファイルに加えて [client/AGENTS.md](client/AGENTS.md) に従うこと。**

---

## 1. プロジェクト概要

`llm-router` は、複数の対話型LLM CLI（`claude` / `grok` / `agy`）を永続セッション上で起動・維持し、省メモリなローカルLLM（CPU専用・テキストオンリーモード）を用いて優先度ルーティング、異常検知、自動フェイルオーバ、モデル間作業引き継ぎを行うPythonベースのルーティングアプリケーションである。

- **ライセンス**: MIT License OR Apache License 2.0 デュアルライセンス（Author / Copyright: `aofusa`）
  - [LICENSE-MIT](LICENSE-MIT)
  - [LICENSE-APACHE](LICENSE-APACHE)
- **ターゲットOS（サーバ）**: Amazon Linux 2023 (AL2023) のみ（Dockerコンテナ実行およびEC2直接展開の両対応）
- **主要技術方針（サーバ。`client/` には適用しない）**:
  - Python 3.12 + シェルスクリプト中心。Rust/C/C++等のソースコンパイルやNode.jsビルドを不要にする（`pip --only-binary=:all:` 運用）。
  - 外部依存はAL2023標準パッケージ、Python 3.12、対象LLM CLI（ネイティブバイナリ版）、（任意で `tmux`）のみ。
  - セッション管理は `SessionBackend` 抽象層とし、デフォルトは `NativePtyBackend`（Python標準 `pty` + `pyte`）、オプションで `TmuxBackend` に切替可能。
  - ローカルLLMはCPU専用・テキストオンリーモードで実行（デフォルト: ルールベース + `functiongemma-270m-it` GGUF、オプション: `gemma4:e2b` テキストオンリー）。
  - Webダッシュボード・REST API・MCPサーバ（`FastMCP` Streamable HTTP）を単一FastAPIアプリで統合公開。

---

## 2. リポジトリ・ドキュメント構成

```text
llm-router/
├── AGENTS.md                     # 本ファイル（プロジェクト全体ルール）
├── LICENSE-MIT                   # MITライセンス (Copyright 2026 aofusa)
├── LICENSE-APACHE                # Apache 2.0ライセンス (Copyright 2026 aofusa)
├── Dockerfile                    # サーバ専用（クライアントは含めない）
├── src/llm_router/               # サーバ
│   └── web/static/ui/            # チャット・設定画面の原本（サーバとクライアントの両方で使う）
├── tests/                        # サーバのテスト
├── client/                       # デスクトップアプリ app-connector（Rust + Tauri）
│   ├── AGENTS.md                 # クライアント固有のルール
│   └── docker/                   # クライアントの Windows・macOS・Linux 向けビルド用 Dockerfile
├── .gitignore                    # docs/artifacts/* や秘密情報・モデル重みを除外
└── docs/
    ├── artifacts/                # AI用の一時生成物置き場 (.gitignoreで除外対象)
    │   └── .gitkeep
    ├── design/                   # 正式な設計ドキュメント
    │   ├── requirements.md       # 要件定義書
    │   ├── architecture.md       # システム設計書
    │   ├── tech-selection.md     # 技術選定・比較評価マトリクス
    │   ├── server-edition.md     # チャット画面・連携・アカウント機能の設計
    │   └── client/               # デスクトップアプリの設計書
    └── backlogs/                 # 開発チケット管理
        ├── backlog.md            # 全チケット一覧（機能開発・バグ）
        ├── features/             # 機能開発チケット詳細 (FEAT-NNN_<slug>.md)
        └── bugs/                 # バグチケット詳細 (BUG-NNN_<slug>.md)
```

---

## 3. AI一時生成物 (`docs/artifacts/`) の運用ルール

- 調査メモ、検証ログ、一時的な比較表、下書き、スクラッチ出力などの **AI用一時生成物** はすべて `docs/artifacts/` 配下に配置すること。
- `docs/artifacts/` 内の一時ファイルは `.gitignore` によりGit管理から除外される（`docs/artifacts/.gitkeep` のみ追跡）。
- 成果物として確定した設計・仕様は、`docs/design/` または該当するチケット詳細ファイル（`docs/backlogs/features/` または `docs/backlogs/bugs/`）へ正式に反映すること。

---

## 4. バックログ・チケット管理ルール (`docs/backlogs/`)

すべての機能開発およびバグ修正は、以下の手順でチケット管理と連動させること。

1. **一覧管理**: [docs/backlogs/backlog.md](docs/backlogs/backlog.md) にチケットID・タイトル・優先度/重大度・ステータス・依存関係・詳細ファイルへのリンクを記載する。
2. **詳細ドキュメント配置**:
   - 機能開発: `docs/backlogs/features/FEAT-NNN_<slug>.md`
   - バグ対応: `docs/backlogs/bugs/BUG-NNN_<slug>.md`
3. **記載必須項目**:
   - ステータス（`TODO` / `IN_PROGRESS` / `REVIEW` / `DONE` / `BLOCKED`）
   - 概要・背景
   - 調査結果・詳細設計（バグの場合は再現手順・原因仮説・根本原因・再検証結果）
   - 受け入れ基準（チェックリスト）
4. **番号**: サーバとクライアントで共通の連番とする。クライアントのチケットは、一覧のタイトルに `[クライアント]` を付ける。
5. **作業連動**:
   - 実装・修正に着手したら `backlog.md` と詳細ファイルのステータスを `IN_PROGRESS` に更新する。
   - 完了条件（テスト通過・設計整合性確認）を満たしたら `DONE` に更新し、得られた知見を詳細ファイルに追記する。

---

## 5. 実装・品質・セキュリティ原則

1. **ビルド不要の厳守（サーバと画面）**:
   - Python依存は必ずプリビルドwheel（`--only-binary=:all:`）で導入可能なパッケージを選定すること。
   - フロントエンド（Webダッシュボード）にNode.jsビルドステップを持ち込まないこと。
2. **設定の外部化**:
   - 環境依存値（優先度、有効/無効、パス、ポート、APIキー等）はコードにハードコードせず、`.env` / 環境変数から読み込むこと。
3. **セキュリティ**:
   - サブプロセス起動時に `shell=True` を使用しないこと（コマンドインジェクション防止）。
   - 認証情報（APIキー、OAuthトークン、`~/.claude`, `~/.grok`, `~/.gemini`）をGitにコミットしないこと。ログ出力時は必ずマスキングすること。
   - OAuth認証・CAPTCHA・MFAの迂回や自動突破を実装しないこと。対話認証が必要な場合は正規のWebダッシュボード誘導フローを用いること。
4. **画面の共有**:
   - `src/llm_router/web/static/ui/` を変えると、サーバとデスクトップアプリの両方に効く。通信部（`bridge.js`）以外に、片方だけで動くコードを置かないこと。
5. **テストと検証**:
   - 機能追加・修正時は必ず単体テスト/統合テストを作成・実行し、結果をチケットへ記録すること。
   - 外部LLM CLIに依存する箇所はモックCLIプロセスを用いてオフラインでも自動テストできるようにすること。

---

## 6. 参照ドキュメント

- [要件定義書](docs/design/requirements.md)
- [システム設計書](docs/design/architecture.md)
- [サーバ版の設計](docs/design/server-edition.md)（チャット画面・連携・アカウント機能）
- [デスクトップアプリの設計](docs/design/client/architecture.md)（[要件](docs/design/client/requirements.md) / [技術選定](docs/design/client/tech-selection.md) / [作業計画](docs/design/client/work-plan.md)）
- [技術選定・比較評価マトリクス](docs/design/tech-selection.md)
- [開発バックログ](docs/backlogs/backlog.md)
