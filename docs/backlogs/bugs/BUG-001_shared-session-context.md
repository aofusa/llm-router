# BUG-001 全会話が 1 つの CLI セッションを共有している

- ステータス: DONE
- 重大度: 高

## 内容
`SessionBackend` がサービス名だけをキーにし、ロックは会話単位のため、別の会話の文脈が混ざり、同時実行では入出力も混ざり得る。

## 該当箇所
`router/orchestrator.py` の `_execute_on_provider` と `_get_session_lock`

## 確認状況
`tests/integration/test_session_bugs.py` で、修正前に失敗することを確かめてから直した(2026-12-22)。

## 修正
会話ごとにペインを分けた(`router/panes.py`)。

## 受け入れ基準
- [x] 再現テストが修正前に失敗し、修正後に成功する
