# FEAT-008 判定器(ルール + FunctionGemma)

- 状態: TODO
- 優先度: P0
- 依存: FEAT-002

## 概要と設計
フックの通知 → 画面のエラー表示へのルール → FunctionGemma の 3 段。評価用の事例集を作る。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 回答文に 429 や rate limit とあっても誤判定しない
- [ ] ルールのみの場合と精度を比べて記録する
- [ ] モデルがなくても動く

## 記録
(作業時に追記)
