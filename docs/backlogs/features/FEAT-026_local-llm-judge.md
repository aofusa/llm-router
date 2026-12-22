# FEAT-026 判定器(ルール + FunctionGemma)

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-020

## 概要と設計
フックの通知 → 画面のエラー表示へのルール → FunctionGemma の 3 段。評価用の事例集を作る。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 回答文に 429 や rate limit とあっても誤判定しない
- [x] ルールのみの場合と精度を比べて記録する
- [x] モデルがなくても動く

## 記録
2026-12-22

開発用 24 件の正解数: ルールのみ 23、モデルのみ 15、併用 23。未見の 15 件: 0、8、8。制限の話題を含む回答文 8 件は誤判定なし。モデルはルールで分からないエラーにだけ使う。
