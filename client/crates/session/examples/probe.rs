//! 実物の CLI を管理下のペインで起動し、表示と貼り付けを確かめる道具。依頼は送信しない。
//!   cargo run -p ac-session --example probe -- [--trust] <作業フォルダ> <CLI> [引数...]
use ac_session::{Manager, PaneKind, PaneSpec};
use std::time::Duration;

fn main() -> anyhow::Result<()> {
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    let trust = args.first().is_some_and(|a| a == "--trust");
    if trust {
        args.remove(0);
    }
    let cwd = args.remove(0).into();
    let m = Manager::default();
    let p = m.start(PaneSpec {
        id: "probe".into(),
        title: "probe".into(),
        provider: "probe".into(),
        kind: PaneKind::Cli,
        program: args,
        cwd,
        env: vec![],
        rows: 40,
        cols: 110,
        shell: None,
    })?;
    let settle = || {
        for _ in 0..100 {
            std::thread::sleep(Duration::from_millis(100));
            if p.output_seq() > 0 && p.quiet_for() > Duration::from_millis(2500) {
                break;
            }
        }
    };
    settle();
    println!("===== 起動後 alive={}\n{}", p.is_alive(), p.screen());
    if trust {
        p.write_raw(b"\r")?;
        settle();
        println!("===== 信頼確認の後\n{}", p.screen());
    }
    let r = p.paste_only("一行目 こんにちは\n二行目 fn main() {}\n三行目 <これは送信しない>");
    println!("===== 貼り付け {r:?}\n{}", p.screen());
    m.stop_all();
    println!("===== 終了 alive={}", p.is_alive());
    Ok(())
}
