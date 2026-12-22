# FEAT-001 ワークスペースの骨組みとリモートビルド手順

- 状態: TODO
- 優先度: P0
- 依存: なし

## 概要と設計
Cargo workspace・Tauri・画面の最小構成と、.env の接続先へ同期してビルドするスクリプトを作る。書き込み先はすべて作業ディレクトリ内に向ける。

全体の設計は [architecture.md](../../design/architecture.md)、調査結果は [tech-selection.md](../../design/tech-selection.md)。

## 受け入れ基準
- [ ] 両 OS で空のウィンドウが起動する
- [ ] 接続先の作業ディレクトリの外に、本作業によるファイルが増えていない

## 記録
(作業時に追記)
