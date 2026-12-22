# FEAT-003 Claude プロバイダ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-001

## 概要と設計
claude を stream-json で起動し、共通イベントに変換する。ログインは公式 CLI に任せる。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 逐次表示・中断・再開・モデル・深さが動く
- [ ] 認証切れと制限を構造化イベントから判定する
- [ ] 別の会話と文脈が混ざらない

## 記録
(作業時に追記)
