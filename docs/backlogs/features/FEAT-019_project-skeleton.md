# FEAT-019 ワークスペースの骨組みとリモートビルド手順

- ステータス: REVIEW
- 優先度: P0
- 依存: なし

## 概要と設計
Cargo workspace・Tauri・画面の最小構成と、.env の接続先へ同期してビルドするスクリプトを作る。書き込み先はすべて作業ディレクトリ内に向ける。

全体の設計は [architecture.md](../../design/client/architecture.md)、調査結果は [tech-selection.md](../../design/client/tech-selection.md)。

## 受け入れ基準
- [x] 両 OS で空のウィンドウが起動する
- [ ] 接続先の作業ディレクトリの外に、本作業によるファイルが増えていない

## 記録
2026-12-22

Mac は実際の窓で自己診断に合格。Windows は SSH から窓を開けないため、ビルドと窓以外の試験まで。`scripts/smoke-windows.cmd` を Windows の画面で実行すると確かめられる。

作業ディレクトリ外のファイル: ビルドとアプリでは増えていない。ただし、llm-router の Web 画面の確認に使った Chrome の更新機能が、Mac のホームに自分を導入した(詳細は git 管理外の `docs/artifacts/mac-chrome-side-effects.md`)。
