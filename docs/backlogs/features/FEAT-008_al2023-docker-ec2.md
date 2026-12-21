# FEAT-008: Amazon Linux 2023 Dockerfile・EC2セットアップ・運用/デバッグREADME

- ステータス: DONE
- 優先度: P1
- 依存: FEAT-007
- 関連設計: [システム設計書 §6](../../design/architecture.md), [要件定義書 §3](../../design/requirements.md)

## 概要
Amazon Linux 2023 ベースの拡張可能な `Dockerfile`、`docker-compose.yml`、EC2直接展開用のビルド不要セットアップスクリプト（`scripts/setup-al2023.sh`）、およびコンテナ/セッションへのデバッグ侵入方法を明記した `README.md` を作成する。

## 詳細設計
- **Dockerfile (`public.ecr.aws/amazonlinux/amazonlinux:2023`)**:
  - Python 3.12、`pip --only-binary=:all:` によるプリビルドwheel導入（gcc/Rust/Node.js不要）。
  - `tmux` はデフォルトでインストールしない（追加導入された環境でのみ `SESSION_BACKEND=tmux` を選択可能）。
  - `ARG INCLUDE_FUNCTIONGEMMA=true` により既定で `functiongemma-270m-it` GGUF（約250MB）をコンテナ内HFキャッシュ互換パスへ同梱し、`false` 指定で非同梱イメージもビルド可能にする。`gemma4:e2b` はデフォルト非同梱とする。
  - `claude`, `grok`, `agy` 各ネイティブCLIの導入。
  - 非rootユーザー（`router`）実行、認証ボリュームマウント先（`~/.claude`, `~/.grok`, `~/.gemini`）と状態ディレクトリ（`/var/lib/llm-router`）の分離。
  - ユーザー独自拡張用フック（`/etc/llm-router/entrypoint.d/*.sh`）。
- **EC2直接展開 (`scripts/setup-al2023.sh`)**:
  - ファイルをEC2へコピーして実行するだけで同一環境を再現。`systemd` サービス定義テンプレートを同梱。
- **README.md**:
  - クイックスタート（Docker / EC2）、環境変数一覧、Webダッシュボード・API・MCP利用例。
  - **デバッグ手順**: `docker exec` によるコンテナ侵入、`scripts/attach.py <provider>` および `tmux attach -t llm-router` によるセッション直接操作・デタッチ手順。
  - ベースイメージ拡張例（GitHub Runner / Slack / Notion連携向けのカスタムDockerfile例）。

## 受け入れ基準 (Acceptance Criteria)
- [ ] Amazon Linux 2023 ベースコンテナがコンパイラ・Node.jsなしでビルド・起動できる。
- [ ] コンテナ内へ `docker exec` し、セッションアタッチとデタッチが手順通りに動作する。
- [ ] READMEにデュアルライセンス表記（MIT OR Apache-2.0, Copyright 2026 aofusa）とデバッグ手順が網羅されている。
