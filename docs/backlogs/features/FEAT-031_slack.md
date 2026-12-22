# FEAT-031 Slack 連携

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-029

## 概要と設計
Claude の公式 Slack コネクタを使う。Grok からの利用は調査にとどめる。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] 検索・チャンネル / スレッドの閲覧・返信ができる
- [x] 管理者の承認が必要な場合に案内できる

## 記録
2026-12-22

公式コネクタへの案内と承認は実装済み。**Slack の実際の操作は未確認。**
