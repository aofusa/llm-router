# FEAT-009 優先度ルーティングと引き継ぎ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-003, FEAT-004, FEAT-008

## 概要と設計
状態管理・待機・切り替え・引き継ぎ文の生成。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 制限・認証切れ・異常終了・時間切れで切り替わる
- [ ] 書き込み後の失敗では自動で再実行しない
- [ ] 全サービス不可のとき理由を示す

## 記録
(作業時に追記)
