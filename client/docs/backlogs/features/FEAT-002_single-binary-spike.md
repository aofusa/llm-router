# FEAT-002 単一バイナリと FunctionGemma 埋め込みの試作

- 状態: TODO
- 優先度: P0
- 依存: FEAT-001

## 概要と設計
重みを埋め込み、初回に展開・検証して CPU で推論する。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 両 OS で単一の実行ファイルから推論できる
- [ ] ファイルの大きさ・起動時間・推論時間を記録する
- [ ] 展開の中断や破損から回復する

## 記録
(作業時に追記)
