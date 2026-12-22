//! 会話以外の短いコマンド(版の確認、MCP の一覧など)。LLM への依頼には使わない。
use ac_providers::{identify, Adapter, CliKind};
use anyhow::{bail, Result};
use std::io::Read;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

pub struct Output {
    pub ok: bool,
    pub text: String,
}

pub fn run(program: &str, args: &[&str], path: Option<&str>, env: &[(String, String)], timeout: Duration) -> Result<Output> {
    let mut c = if cfg!(windows) {
        // npm の .cmd も .exe も同じように呼べるようにする。cmd が解釈する記号は受け付けない
        if std::iter::once(&program).chain(args).any(|a| a.contains(['&', '|', '<', '>', '^', '%', '"', '\n', '\r'])) {
            bail!("使えない文字が含まれています");
        }
        let mut c = Command::new("cmd");
        c.arg("/d").arg("/c").arg(program);
        c
    } else {
        Command::new(program)
    };
    c.args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    if let Some(p) = path {
        c.env("PATH", p);
    }
    c.envs(env.iter().map(|(k, v)| (k, v)));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = c.spawn()?;
    let read = |r: Option<Box<dyn Read + Send>>| {
        std::thread::spawn(move || {
            let mut b = Vec::new();
            if let Some(mut r) = r {
                let _ = r.read_to_end(&mut b);
            }
            String::from_utf8_lossy(&b).into_owned()
        })
    };
    let out = read(child.stdout.take().map(|s| Box::new(s) as _));
    let err = read(child.stderr.take().map(|s| Box::new(s) as _));
    let start = Instant::now();
    let status = loop {
        if let Some(s) = child.try_wait()? {
            break s;
        }
        if start.elapsed() > timeout {
            let _ = child.kill();
            let _ = child.wait();
            bail!("{program} が時間内に終わりませんでした");
        }
        std::thread::sleep(Duration::from_millis(20));
    };
    let mut text = out.join().unwrap_or_default();
    if text.trim().is_empty() {
        text = err.join().unwrap_or_default();
    }
    Ok(Output { ok: status.success(), text })
}

pub struct Found {
    pub command: String,
    pub version: String,
}

/// CLI を探し、版の出力で本物か確かめる。Err は利用者に見せる理由。
pub fn find(adapter: &Adapter, configured: &str, path: Option<&str>) -> Result<Found, String> {
    let candidates: Vec<&str> = if configured.is_empty() { adapter.default_commands().to_vec() } else { vec![configured] };
    let mut reason = "CLI が見つかりません".to_string();
    for c in candidates {
        let Ok(o) = run(c, &["--version"], path, &[], Duration::from_secs(15)) else { continue };
        let kind = identify(&o.text);
        if adapter.accepts(kind) {
            return Ok(Found { command: c.into(), version: o.text.lines().next().unwrap_or_default().trim().into() });
        }
        if kind == CliKind::CursorLegacy {
            reason = format!("{c} は旧 Cursor CLI です。Grok Build に更新してください");
        } else if o.ok {
            reason = format!("{c} は {} の CLI ではありません", adapter.title);
        }
    }
    Err(reason)
}
