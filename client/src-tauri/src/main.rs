//! 1 つの実行ファイルで、画面・フック・外部の端末からの接続を兼ねる。
mod attach;
mod gui;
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
app-connector --version       版を表示する";

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["hook"] => {
            ac_session::ipc::run_hook();
            Ok(())
        }
        ["list"] => attach::list(),
        ["attach", name] => attach::attach(name),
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
