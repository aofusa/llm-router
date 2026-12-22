# FEAT-028 設定画面とプロキシ

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-023

## 概要と設計
優先度・CLI 検出・作業フォルダ・承認方法・プロキシ・履歴・外観。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 変更が再起動なしで反映される
- [ ] HTTP と SOCKS5 がアプリと子プロセスの両方に効く

## 記録
2026-12-22

HTTP / SOCKS5 の中継(認証あり)は自動試験で合格。実際の社内プロキシと、実物の CLI を通した通信は未確認。
