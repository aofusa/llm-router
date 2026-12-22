# FEAT-020 単一バイナリと FunctionGemma 埋め込みの試作

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-019

## 概要と設計
重みを埋め込み、初回に展開・検証して CPU で推論する。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 両 OS で単一の実行ファイルから推論できる
- [x] ファイルの大きさ・起動時間・推論時間を記録する
- [x] 展開の中断や破損から回復する

## 記録
2026-12-22

配布物での実測(`--self-test`)。

| | 大きさ | 展開 | モデルの読み込み | 判定 |
|---|---|---|---|---|
| Windows x86_64 | exe 310 MB | 1.0 秒 | 1.4 秒 | 0.49 秒 |
| macOS arm64 | dmg 285 MB / 本体 315 MB | 記録なし | 12 秒(初回) | 0.15 秒 |
| macOS x86_64(Rosetta) | dmg 286 MB / 本体 316 MB | 記録なし | 12 秒(初回) | 0.42 秒 |

展開の中断と破損からの回復は自動試験で合格。
