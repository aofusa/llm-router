# FEAT-004: ローカルLLM判定器 (ルールフィルタ + FunctionGemma / Gemma4 E2B テキストオンリー)

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-001
- 関連設計: [システム設計書 §2.3](../../design/architecture.md), [技術選定 §1-2](../../design/tech-selection.md)

## 概要
CPU専用・低メモリ・テキストオンリーモードで動作するルーティング判定器を実装する。第1段のルールベース高速フィルタと、第2段のローカルLLM判定器（`LocalRouterLLM` 抽象層）の2段ハイブリッド構成とする。

## 詳細設計
- **第1段: ルールベース高速フィルタ (`RuleDetector`)**:
  - 明確なHTTP 429、OAuth URL、Device Code、プロセス終了、明確なエラーコード等を正規表現で0ms判定。
- **第2段: ローカルLLM判定器 (`LocalRouterLLM`)**:
  - `LlamaCppBackend` (デフォルト): `llama-cpp-python` プリビルドCPU wheelを使用。`n_gpu_layers=0`、`n_threads=ROUTER_LLM_THREADS`、`n_ctx=2048` でテキストオンリーGGUFのみロード。
  - デフォルトモデル: `functiongemma-270m-it` (GGUF `Q4_K_M`, 約250MB, ピークRAM 1GB未満)。GBNFグラマー制約により必ず定義済みJSONスキーマのみ出力させる。
  - オプションモデル: `gemma4:e2b` テキストオンリーモード（GGUF `Q3_K_S` / `Q4_0` または `LiteRTLMBackend` のテキストAPI）。ハンドオフ用の進捗要約生成にも対応。デフォルト非同梱とし、ユーザー配置済の場合のみ利用可能とする。
  - **モデル重み解決（Hugging Face CLIキャッシュ共有）**:
    - 解決優先順: (1) 起動時CLI引数 (`--model-path`, `--hf-cache-dir`) -> (2) `.env` / 環境変数 (`ROUTER_LLM_MODEL_PATH`, `HF_HUB_CACHE`, `HF_HOME`) -> (3) Hugging Face CLI 標準キャッシュ (`~/.cache/huggingface/hub`) -> (4) コンテナ同梱キャッシュ (`/var/cache/huggingface/hub`)。
    - モデル取得補助スクリプト (`scripts/download-model.py`) は `huggingface_hub` 標準キャッシュ構造と同一パスへ保存する。

## 受け入れ基準 (Acceptance Criteria)
- [ ] CPU専用環境で `functiongemma-270m-it` がテキストオンリーモード・RAM 1GB未満でロード・推論できる。
- [ ] 判定結果が厳格なJSONスキーマ（`action`, `confidence`, `reason`, `handoff_needed`）に準拠する。
- [ ] 既知のレート制限・認証切れ・正常完了・曖昧エラーの各テストケースで期待通りの判定を返す。
- [ ] `ROUTER_LLM_MODEL_PATH` 切替により `gemma4:e2b` テキストオンリーGGUFへ差し替え可能である。
