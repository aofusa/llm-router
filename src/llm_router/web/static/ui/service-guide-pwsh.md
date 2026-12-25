## PowerShell 7 で組み合わせる
`kind: run` の `shell` に `"pwsh"` を指定すると、上の操作を同じ名前のコマンドとして使える(例: `Search-Slack '障害' -Limit 50 | Group-Object User`)。
`-Channel` などの引数名は表と同じ。書く操作は、スクリプトの中でも 1 件ずつ承認を待つ。
PowerShell は全角の “ ” ‘ ’ も引用符として扱うので、本文は `@'` と `'@` で囲んだヒアストリングで書く。
