//! 1 つの実行ファイルで、画面・フック・外部の端末からの接続を兼ねる。
mod attach;
mod cli;
mod gui;
mod host;
mod secret;

use std::path::PathBuf;

pub fn data_dir() -> PathBuf {
    match std::env::var_os("APP_CONNECTOR_DATA_DIR").filter(|v| !v.is_empty()) {
        Some(d) => d.into(),
        None => dirs::data_local_dir().unwrap_or_else(|| ".".into()).join("app-connector"),
    }
}

const HELP: &str = "\
app-connector                 画面を開く
app-connector list            管理中の端末を一覧する
app-connector attach <名前>   端末につなぐ(Ctrl+] で離れる。CLI は動き続ける)
app-connector serve           窓を開かずに動かす(--stop で終える)
app-connector --version       版を表示する

動いている app-connector を操作する(どれも --json で機械向けの出力):
  status [--refresh] [--reset <サービス>]
  ask [依頼文] [--chat <会話ID|last>] [--service <名前>] [--model <名前>] [--effort <深さ>]
      [--cwd <フォルダ>] [--file <ファイル>]… [--timeout <秒>] [--no-wait]
      依頼文がなければ標準入力(UTF-8)から読む
  wait <会話> [--timeout <秒>]      応答を待つ
  stop <会話>                       応答を止める
  retry <会話> [--any] [--no-wait]  もう一度送る(--any は指定以外のサービスも使う)
  chats [--search <語>]             会話の一覧
  show <会話>                       会話の内容
  approvals                         承認待ちの一覧
  approve <承認ID> <番号>           承認に答える
  config [キー]                     設定を表示する
  config set <キー>=<値>…           設定を変える(例: providers.claude.model=opus priority=grok,claude)
  config password                   プロキシのパスワードを標準入力から設定する(空なら消す)
  mcp add <サービス> <名前> <URL|コマンド> / mcp remove <サービス> <名前>
  login <サービス>                  ログイン用の端末を開く。続きは attach で操作する
  screen <端末>                     端末の今の画面を表示する(端末の名前は list で分かる)
  close <端末>                      端末を閉じる

終了コード: 0 完了 / 1 失敗・停止 / 2 使い方の誤り / 3 動いていない / 4 承認か端末での操作が必要 / 5 待ち時間切れ";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    // 管理下の LLM が、自分の操作を自分で承認しないようにする
    let inside = std::env::var_os("APP_CONNECTOR_PANE").is_some_and(|v| !v.is_empty());
    if inside && args.first().is_some_and(|a| a == "attach" || a == "serve" || cli::COMMANDS.contains(&a.as_str())) {
        eprintln!("app-connector が動かしている CLI の中からは使えません");
        std::process::exit(1);
    }
    let result = match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["hook"] => {
            ac_session::ipc::run_hook();
            Ok(())
        }
        ["list"] => attach::list(),
        ["attach", name] => attach::attach(name),
        ["serve"] => host::serve(),
        ["serve", "--stop"] => host::stop(),
        [c, ..] if cli::COMMANDS.contains(&c) => std::process::exit(cli::run(&args)),
        ["--version" | "-V"] => {
            println!("app-connector {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        ["--help" | "-h" | "help"] => {
            println!("{HELP}");
            Ok(())
        }
        // 埋め込んだモデルの展開と推論を確かめる
        ["--self-test"] => self_test(),
        // 画面を実際に開いて操作し、結果を書き出して終わる
        ["--smoke-test", out] => gui::run(Some(out.into())),
        // macOS は起動時に -psn_… を渡すことがある
        [] => gui::run(None),
        [a] if a.starts_with("-psn_") => gui::run(None),
        _ => {
            eprintln!("{HELP}");
            std::process::exit(2);
        }
    };
    if let Err(e) = result {
        eprintln!("{e:#}");
        std::process::exit(1);
    }
}

fn self_test() -> anyhow::Result<()> {
    let t = std::time::Instant::now();
    let path = ac_local_llm::ensure_model(&data_dir())?;
    println!("model {} bundled={} {:?}", path.display(), ac_local_llm::is_bundled(), t.elapsed());
    let t = std::time::Instant::now();
    let c = ac_local_llm::Classifier::load(&path)?;
    println!("load {:?}", t.elapsed());
    let t = std::time::Instant::now();
    println!("classify {:?} {:?}", c.classify("You've hit your usage limit · resets 3pm")?, t.elapsed());
    Ok(())
}
