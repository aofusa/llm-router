//! 実物の CLI を管理下のペインで起動し、表示と貼り付けを確かめる道具。依頼は送信しない。
//!   cargo run -p ac-session --example probe -- [--keys 列] <作業フォルダ> <CLI> [引数...]
use ac_session::{Manager, PaneKind, PaneSpec};
use std::time::Duration;

fn main() -> anyhow::Result<()> {
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    // CLI のフックとして呼ばれたときは、届いた内容を書き出すだけ
    if args.first().is_some_and(|a| a == "--hook") {
        std::fs::write(&args[1], std::io::read_to_string(std::io::stdin())?)?;
        return Ok(());
    }
    // 起動直後の確認画面で送るキー。d=↓ e=Enter
    let mut keys = String::new();
    if args.first().is_some_and(|a| a == "--keys") {
        keys = args.drain(..2).nth(1).unwrap_or_default();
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
        for _ in 0..200 {
            std::thread::sleep(Duration::from_millis(100));
            // シェルの起動メッセージだけの段階を飛ばす
            let drawn = p.screen().lines().filter(|l| !l.trim().is_empty()).count() >= 5;
            if drawn && p.quiet_for() > Duration::from_millis(1500) {
                break;
            }
        }
    };
    settle();
    println!("===== 起動後 alive={}\n{}", p.is_alive(), p.screen());
    for k in keys.chars() {
        p.write_raw(if k == 'd' { b"\x1b[B" } else { b"\r" })?;
        std::thread::sleep(Duration::from_millis(500));
    }
    if !keys.is_empty() {
        settle();
        println!("===== キー {keys} の後\n{}", p.screen());
    }
    let r = p.paste_only("一行目 こんにちは\n二行目 fn main() {}\n三行目 <これは送信しない>");
    println!("===== 貼り付け {r:?}\n{}", p.screen());
    m.stop_all();
    println!("===== 終了 alive={}", p.is_alive());
    Ok(())
}
