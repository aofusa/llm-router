# BUG-004 SSE が途中経過を流さない

- ステータス: DONE
- 重大度: 中

## 内容
`/tasks/{id}/stream` は現在の状態を 1 回送って終わる。

## 該当箇所
`api/routes.py` の `stream_task`

## 確認状況
`tests/integration/test_session_bugs.py` で、修正前に失敗することを確かめてから直した(2026-12-22)。

## 修正
実行中の画面を読み、途中経過を SSE で流す(`router/panes.py`、`api/routes.py`)。

## 受け入れ基準
- [x] 再現テストが修正前に失敗し、修正後に成功する
