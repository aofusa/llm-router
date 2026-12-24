# コマンドの実行方法

この作業フォルダでは、依頼ファイルを書くとアプリがコマンドを実行し、結果をファイルで返します。ビルド、テスト、git、サーバーの起動など、シェルを使いたいときはこの方法を使ってください。

## 基本の流れ(1 ターンの中で完結させる)
1. **id を決める**: `<4桁の連番>-<短い英小文字の説明>`(例 `0007-run-tests`)。使えるのは英小文字・数字・ハイフンで 64 文字まで。最初に一度だけ `.handoff/done/*.result.json` と `.handoff/rejected/*` を見て最大の番号を確かめ、以後は連番を進める。一度使った id は使わない
2. **`.handoff/queue/<id>.json` を書く**(1 回の書き込みで完成した JSON にする。UTF-8)
3. **すぐに `.handoff/done/<id>.result.json` を読む**。ふつうのコマンドは約 1 秒で終わる
4. まだなければ、もう 2〜3 回読む。それでもなければ「実行中です」と短く伝えてターンを終える。時間のかかった依頼が終わると `[dispatch] <id> finished ...` という知らせが届くので、そのときに読む。途中の出力は `.handoff/done/<id>.stdout.txt` で読める

複数のコマンドは、1 つの `script` にまとめると速い。

## `run`: コマンドを実行する
```json
{ "id": "0007-run-tests", "kind": "run", "script": "npm test 2>&1 | tail -20\n" }
```
| 項目 | 内容 |
|---|---|
| `script`(必須) | 実行する本文 |
| `shell` | `"bash"`(既定。Windows では Git Bash)または `"powershell"`(Windows のみ) |
| `cwd` | 実行場所。省略すると前回の続き。許可された範囲の中だけ。相対パスは作業フォルダから |
| `timeout_sec` | 既定 300、最大 3600。それより長いものは `job` を使う |
| `parallel` | `true` なら、ほかの `parallel` の依頼と同時に実行する。既定は 1 件ずつ順番 |
| `reason` | 任意。何のために実行するか |

- `cd` と `export` は次の `run` に引き継がれる(PowerShell は場所だけ)。戻すときは `{ "id": "...", "kind": "reset-shell" }`
- 標準入力はない。対話しないオプションを使うか、`job` を使う
- 終わると、裏で動かしたままのプロセスも止まる。動かし続けるものは `job` を使う

## `job`: サーバー、watch、REPL、対話が必要なもの
```json
{ "id": "0010-start-web", "kind": "job", "name": "web", "script": "npm run dev\n" }
```
- 画面を見る: `{ "id": "0011-web-log", "kind": "screen", "name": "web", "lines": 200 }`
- キーを送る: `{ "id": "0012-answer", "kind": "keys", "name": "web", "text": "y", "enter": true }`
  - `text` はそのまま入力する文字、`keys` は特殊キーの並び(例 `["C-c"]`、`["Up", "Enter"]`)、`wait_ms` は送ったあとに待つ時間(既定 1000)
- 止める: `{ "id": "0013-stop-web", "kind": "kill", "name": "web" }`
- 一覧: `{ "id": "0014-jobs", "kind": "jobs" }`
- 名前は英小文字・数字・ハイフンで 32 文字まで。終わったジョブと同じ名前で始めるときは、先に `kill` する。不要になったら `kill` する

## `task`: 調査などを別の LLM に任せる
```json
{ "id": "0020-investigate", "kind": "task", "task": "テストを実行し、失敗の原因を調べて要約する。ファイルは変えない。", "timeout_sec": 600 }
```
数十秒以上かかることが多い。自分でできるコマンドの実行は `run` のほうが速い。

## 結果
| 項目 | 内容 |
|---|---|
| `status` | `done`(終了コード 0)/ `failed` / `timeout` / `rejected`(依頼の不備、または利用者が断った)/ `error` |
| `exit_code` | 終了コード |
| `stdout_tail` / `stderr_tail` | 出力の末尾(最大 30,000 文字)。全文は `stdout_path` / `stderr_path` |
| `cwd_after` | 実行後の場所(`run` のみ) |
| `summary` | 却下の理由や、任せた作業の要約 |

`rejected` のときは `summary` の理由を見て、新しい id で出し直す。利用者が断ったものは出し直さない。

削除など取り消せない操作は、実行する前に利用者に確かめる。
