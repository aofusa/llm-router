# FEAT-034 GitHub・Google・AWS 連携

- ステータス: TODO
- 優先度: P2
- 依存: FEAT-029

## 概要と設計
gh・gcloud・aws の各 CLI に管理シェルでログインし、LLM がそれらを実行する。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] それぞれログイン・閲覧・ログアウトができる
- [ ] 書き込みを伴うコマンドは承認を求める

## 記録
(作業時に追記)
