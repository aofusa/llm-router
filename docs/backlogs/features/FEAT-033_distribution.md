# FEAT-033 配布物とクロスビルド

- ステータス: REVIEW
- 優先度: P0
- 依存: FEAT-020

## 概要と設計
Windows の exe、macOS の dmg、Docker 3 種、ライセンス表示、署名の手順。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [ ] 開発環境のない Windows / macOS で起動する
- [x] Gemma の規約と Notice が付く
- [x] Dockerfile の検証状況を明記する

## 記録
2026-12-22

Windows の exe、macOS の dmg(機種別)を作り、自己診断に合格。exe は VC++ 再頒布パッケージを必要とせず、Mac の本体は OS 以外のライブラリを参照しない。

未確認: 開発環境のない端末、実際の Intel Mac、Docker のクロスビルド(Dockerfile の作成のみ)。署名は仮のもので、初回に OS の警告が出る。
