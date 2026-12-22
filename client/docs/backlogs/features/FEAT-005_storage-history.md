# FEAT-005 保存・履歴・検索

- 状態: TODO
- 優先度: P0
- 依存: FEAT-001

## 概要と設計
SQLite の表と移行、FTS5 検索、書き出しと削除。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 日本語 2 文字の語でも検索できる
- [ ] 異常終了後も DB が壊れない
- [ ] 版を上げてもデータが残る

## 記録
(作業時に追記)
