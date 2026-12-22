# FEAT-025 画像とファイルの添付

- ステータス: DONE
- 優先度: P0
- 依存: FEAT-021, FEAT-024

## 概要と設計
選択・ドラッグ・貼り付けに対応する。会話ごとのフォルダに複製し、依頼文に場所を書いて CLI に読ませる。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 空白や日本語を含むファイル名でも正しく伝わる
- [x] 大きすぎるファイルや対応しない種類は、送信前に知らせる

## 記録
2026-12-22

自動試験(両 OS)と、Mac の実際の窓で合格。
