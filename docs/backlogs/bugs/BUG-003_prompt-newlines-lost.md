# BUG-003 プロンプトの改行が失われる

- ステータス: DONE
- 重大度: 中

## 内容
PTY へ送る前に全行を空白でつないでおり、コードや箇条書きが崩れる。

## 該当箇所
`router/orchestrator.py` の `single_line_prompt`

## 確認状況
`tests/integration/test_session_bugs.py` で、修正前に失敗することを確かめてから直した(2026-12-22)。

## 修正
貼り付け(bracketed paste)で送り、Enter を別に送る(`sessions/text.py`)。tmux は `load-buffer` と `paste-buffer -p` を使う。

## 受け入れ基準
- [x] 再現テストが修正前に失敗し、修正後に成功する
