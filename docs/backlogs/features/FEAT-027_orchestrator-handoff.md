# FEAT-027 優先度ルーティングと引き継ぎ

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-021, FEAT-022, FEAT-026

## 概要と設計
状態管理・待機・切り替え・引き継ぎ文の生成。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 制限・認証切れ・異常終了・時間切れで切り替わる
- [x] 書き込み後の失敗では自動で再実行しない
- [x] 全サービス不可のとき理由を示す

## 記録
2026-12-22

`crates/core/tests/engine.rs`。模擬 CLI で、両 OS で合格(1 分かかる時間切れの試験は Mac)。
