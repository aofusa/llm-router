# BUG-002 回答文の語句を制限と誤判定する

- ステータス: DONE
- 重大度: 高

## 内容
`429`・`rate limit`・`device code` などを回答本文からも探すため、それらを説明する正常な回答で切り替えが起きる。

## 該当箇所
`providers/base.py` の判定パターンと `router/rule_detector.py`

## 確認状況
`tests/integration/test_session_bugs.py` で、修正前に失敗することを確かめてから直した(2026-12-22)。

## 修正
応答の本文は判定に使わず、フックと CLI 自身の通知行だけで判定する(`router/rule_detector.py`、`providers/screen.py`)。

## 受け入れ基準
- [x] 再現テストが修正前に失敗し、修正後に成功する
