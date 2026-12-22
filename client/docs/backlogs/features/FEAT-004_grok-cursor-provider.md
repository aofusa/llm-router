# FEAT-004 Grok Build(旧 Cursor)プロバイダ

- 状態: TODO
- 優先度: P0
- 依存: FEAT-018

## 概要と設計
実行役から grok agent stdio(ACP)で接続する。agent / grok / cursor-agent を版の出力で見分ける。ログインは grok login。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] Windows と macOS で応答を得る
- [ ] 旧 cursor-agent と Grok を取り違えない
- [ ] Cursor アカウントの利用可否を記録する

## 記録
(作業時に追記)
