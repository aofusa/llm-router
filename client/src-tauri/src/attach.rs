//! 普段の端末から、アプリが管理するペインにつなぐ。
use ac_session::ipc::{call, load_endpoint, open_attach, Request};
use anyhow::{bail, Context, Result};
use crossterm::terminal;
use serde_json::Value;
use std::io::{Read, Write};
use std::sync::Arc;

const DETACH: u8 = 0x1d; // Ctrl+]

pub fn list() -> Result<()> {
    let ep = load_endpoint(&crate::data_dir())?;
    let r = call(&ep, Request::List)?;
    let panes = r.data.as_array().cloned().unwrap_or_default();
    if panes.is_empty() {
        println!("管理中の端末はありません");
    }
    for p in panes {
        let s = |k: &str| p[k].as_str().unwrap_or_default().to_string();
        println!("{}\t{}\t{}", s("id"), if p["alive"] == Value::Bool(true) { "動作中" } else { "終了" }, s("title"));
    }
    Ok(())
}

pub fn attach(name: &str) -> Result<()> {
    let ep = load_endpoint(&crate::data_dir())?;
    let panes = call(&ep, Request::List)?.data;
    let ids: Vec<&str> = panes.as_array().into_iter().flatten().filter_map(|p| p["id"].as_str()).collect();
    // 前方一致でも選べる
    let hits: Vec<&&str> = ids.iter().filter(|i| i.starts_with(name)).collect();
    let id = match (ids.contains(&name), hits.as_slice()) {
        (true, _) => name.to_string(),
        (_, [one]) => one.to_string(),
        (_, []) => bail!("「{name}」という端末はありません。app-connector list で確かめてください"),
        _ => bail!("「{name}」に当てはまる端末が複数あります"),
    };
    let (cols, rows) = terminal::size().context("端末の中で実行してください")?;
    let conn = Arc::new(open_attach(&ep, &id, rows, cols)?.into_inner());
    // 直後に相手の画面で塗り替えるので、離れ方は窓の題名にも出す
    eprintln!("[{id} に接続しました。Ctrl+] で離れます]");
    print!("\x1b]0;{id} - Ctrl+] で離れる\x07");
    terminal::enable_raw_mode()?;
    #[cfg(windows)]
    vt_mode();
    let reader = conn.clone();
    let out = std::thread::spawn(move || {
        let mut b = [0u8; 8192];
        let mut o = std::io::stdout();
        while let Ok(n) = (&*reader).read(&mut b) {
            if n == 0 || o.write_all(&b[..n]).and_then(|()| o.flush()).is_err() {
                break;
            }
        }
        finish("端末が閉じました");
    });
    let resize = ep.clone();
    let target = id.clone();
    std::thread::spawn(move || {
        let mut last = (cols, rows);
        loop {
            std::thread::sleep(std::time::Duration::from_millis(500));
            let Ok(now) = terminal::size() else { continue };
            if now != last {
                last = now;
                let _ = call(&resize, Request::Resize { pane: target.clone(), rows: now.1, cols: now.0 });
            }
        }
    });
    let mut stdin = std::io::stdin();
    let mut b = [0u8; 4096];
    while let Ok(n) = stdin.read(&mut b) {
        if n == 0 {
            break;
        }
        if let Some(i) = b[..n].iter().position(|c| *c == DETACH) {
            let _ = (&*conn).write_all(&b[..i]);
            finish("離れました。CLI は動き続けています");
        }
        if (&*conn).write_all(&b[..n]).is_err() {
            break;
        }
    }
    drop(out);
    finish("離れました")
}

fn finish(message: &str) -> ! {
    // 相手の CLI が変えた端末の状態(代替画面・貼り付け・マウス・カーソル)を戻す
    print!("\x1b[?1049l\x1b[?2004l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?25h\x1b[0m\r\n");
    let _ = std::io::stdout().flush();
    let _ = terminal::disable_raw_mode();
    eprintln!("[{message}]");
    std::process::exit(0)
}

#[cfg(windows)]
fn vt_mode() {
    use windows_sys::Win32::System::Console::*;
    unsafe {
        for (h, flag) in [(STD_INPUT_HANDLE, ENABLE_VIRTUAL_TERMINAL_INPUT), (STD_OUTPUT_HANDLE, ENABLE_VIRTUAL_TERMINAL_PROCESSING)] {
            let h = GetStdHandle(h);
            let mut mode = 0;
            if GetConsoleMode(h, &mut mode) != 0 {
                SetConsoleMode(h, mode | flag);
            }
        }
        SetConsoleOutputCP(65001);
    }
}
