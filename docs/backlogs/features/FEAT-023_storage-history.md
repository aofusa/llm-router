# FEAT-023 保存・履歴・検索

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-019

## 概要と設計
SQLite の表と移行、FTS5 検索、書き出しと削除。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 日本語 2 文字の語でも検索できる
- [x] 異常終了後も DB が壊れない
- [x] 版を上げてもデータが残る

## 記録
2026-12-22

`crates/core/tests/store.rs`。書き込み中の強制終了、開き直し、2 文字の検索を含む。両 OS で合格。
