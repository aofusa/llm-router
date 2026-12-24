# FEAT-044 AWS の操作(llm-router、既定オフ)

- ステータス: IN_PROGRESS(実装済み。実物の AWS での確認は、利用者の指示で後回し)
- 優先度: P2
- 依存: FEAT-041(承認と記録の仕組み), FEAT-042(画面の流れ)
- 関連: FEAT-034(app-connector の AWS 連携)

## 概要・背景
利用者の IAM の権限で、LLM に AWS を操作させる。公式の AWS CLI v2 を使い、承認・記録・確認の仕組みは外部サービスと同じものを通す。PowerShell と .NET は要らない。

## IAM の登録
llm-router は EC2 または ECS で動かし、利用者は IAM ユーザーでログインする。そこで、**会話からの操作と無人の実行で、使う資格を分ける。**

| 使い方 | 資格 | サーバに残るもの |
|---|---|---|
| 会話から操作する | 利用者の IAM ユーザーで `aws login --remote` | 一時的な資格情報。自動更新は最長 12 時間で、その後は入り直す |
| GitHub などからの無人の実行 | EC2 / ECS に付けたロールから、テスト用ロールを引き受ける([FEAT-043](FEAT-043_github-runner.md)) | なし |

- 分ける理由: 無人の実行は、入り直しができず、利用者本人の広い権限も要らないため。
- サーバに付けるロールは、テスト用ロールを引き受ける権限だけにする。隔離の中のプログラムからも使えてしまうため。
- `aws login` が使えない場合は IAM Identity Center(`aws configure sso`)、それも使えなければアクセスキー(期限がないので最後の手段。0600 のファイル)を選べる。
- `aws login` と Identity Center は画面の端末で行い、表示された URL を手元のブラウザで開く。`aws login` は AWS CLI 2.32 以上と、IAM 側の `SignInLocalDevelopmentAccess` 権限が要る。
- どの方法でも、続けて引き受けるロール(`role_arn`)を指定できる。
- ルートユーザーは断る(`sts get-caller-identity` で確かめる)。
- 資格情報は、サーバを動かすユーザーの `~/.aws` ではなく専用のフォルダに置き、AWS CLI を呼ぶときだけ渡す。

**操作できる範囲は IAM 側で決める。** アプリの承認は間違いを防ぐためのもので、権限の代わりにはならない。最初は AWS 管理の `ReadOnlyAccess` か、それより狭い権限のロールを勧め、画面にも書く。`ReadOnlyAccess` でも S3 の中身などは読める。

## 呼び方
```json
{ "id": "0041-ec2", "kind": "service", "command": "Invoke-Aws",
  "args": { "Service": "ec2", "Operation": "describe-instances", "Region": "ap-northeast-1", "Params": { "MaxResults": 20 } } }
```

- サーバが `aws <service> <operation> --cli-input-json …` を引数の並びとして組み立てる。シェルは通さない。
- 受け付けるのは上の項目だけ。`--endpoint-url`、`--profile`、`--debug`、`--no-verify-ssl` などは指定できない。`file://` や `fileb://` でサーバのファイルを読む値も断る。
- S3 のファイルの受け渡しは `Copy-AwsS3` を別に用意し、サーバ側は作業フォルダの中だけに限る。
- 出力は JSON。大きすぎる結果は切り、全文を作業フォルダのファイルに置く。

## 承認
| 種類 | 例 | 扱い |
|---|---|---|
| 読む | `describe-*`、`list-*` と、表に載せた `get-*` | 確認なし |
| 秘密を返す | `secretsmanager get-secret-value`、`ssm get-parameter*`、`ecr get-login-password`、`sts` の資格情報の発行 | **断る** |
| それ以外 | 作成・変更・起動・停止・削除、分類できないもの | 毎回確認 |

- 名前だけでは安全と言えないので、確認なしにするのは表で認めたものだけ。知らない操作は書き込みとして扱う。
- 承認の画面には、アカウント番号、ロール、リージョン、操作、すべての引数を出す。削除や停止、IAM の変更には、元に戻しにくいことを示す印を付ける。
- 対応している操作(EC2 など)では、承認の前に `--dry-run` で権限を確かめる。
- 自動で再送しない。結果が分からないものは `unknown` とする。
- 読んだ結果(タグやログなど)も外から来た文章として扱い、その後のコマンド実行は必ず確認する。
- 任された作業(`task`)では使えない。
- GitHub などからの無人の実行では、承認の代わりに「実行の設定」とテスト用ロールで範囲を決める(FEAT-043)。コマンドの中で AWS CLI を直接使えるので、秘密を返す操作はロールの側でも拒否する。

## 導入
- AWS CLI v2 の Linux 版(約 80MB)を、版を固定した URL から取り、公開鍵の署名で確かめた SHA-256 と照合して `tools/` に置く。流れは FEAT-042 と同じ。
- 版は、実装時に署名を確かめた最新のものに決める。

## 境界の限界
- 「コマンド実行」を確認なしにしている間は、LLM のコマンドが資格情報のファイルを読める。サーバに付けたロールは、メタデータから直接得られる。AWS を使うときは「実行の前に確認する」をオンにするよう、画面で勧める。
- アカウント機能が有効なサーバでは使えない。

## 作業予定
1. 導入、登録(`aws login`、Identity Center、アクセスキー)、接続確認
2. 読む操作
3. 書く操作と承認、S3 の受け渡し
4. 試験用のアカウントでの確認

## 受け入れ基準(模擬の CLI で確認)
- [x] オフのとき、今までと同じに動く
- [x] 承認していない変更が送られず、承認した内容と送った内容が一致する
- [x] 資格情報が、引数・結果・ログ・監査記録・依頼フォルダに現れない
- [x] 秘密を返す操作と、表にない指定を断る
- [x] ルートユーザーを断る
- [x] 期限が切れたら、入り直す方法を示す

## 試験の結果
- 模擬の AWS CLI で 23 件合格(承認・拒否・期限切れ・ルートユーザー・ファイルの範囲・資格情報の扱い)。
- 本物の AWS CLI 2.44.8 を画面と同じ操作で導入した。署名は公式の鍵(`FB5D B77F D5C1 18B8 0511 ADA8 A631 0ACC 4672 475C`)で確かめた。架空のキーで本物の AWS に断られるところと、`aws login --remote` が URL を出してコードを待つところまで動作。
- 途中で、承認を求めた時点の監査記録に、伏せるべき値が残る誤りを見つけて直した。

設計から変えたこと:
- `describe-*` でも、起動時のデータや事前共有鍵を含みうるもの(`ec2 describe-instance-attribute` など)は確認する。
- 承認の後で AWS のアカウントが変わっていたら送らない。
- `s3api get-object` や `lambda invoke` など、中身をファイルで返す操作は使えない。S3 は `Copy-AwsS3` を使う。

## 未確認の点
- 実物の IAM での、読む操作・変更・S3 の受け渡し
- `aws login --remote` を、画面の端末でコードを貼って完了できるか
- `--cli-input-json` で足りない操作(ストリームを返すものなど)の範囲

## 参考
- [`aws login`](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) / [Identity Center](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html) / [IAM の推奨事項](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html) / [AWS CLI の導入](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
