# FEAT-024 チャット画面

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-021, FEAT-023

## 概要と設計
会話一覧・検索・本文・入力欄・サービス / モデル / 深さの選択・経路の表示。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] Markdown を安全に表示する(スクリプトを実行しない)
- [x] ツールの実行状況と切り替え理由が見える
- [ ] キーボードだけで操作できる

## 記録
2026-12-22

Mac の実際の窓で、送信・変換中の Enter・Markdown・切り替え理由・承認・検索を自動で確かめた。同じ画面を Web 版で撮影し、見た目も確かめた。キーボードだけでの操作は、通しでは確かめていない。
