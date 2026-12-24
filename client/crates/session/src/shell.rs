//! 利用者のシェルを通して CLI を起動する。
use portable_pty::CommandBuilder;
use std::io::Read;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[derive(Clone, Debug)]
pub struct Shell(pub String);

pub fn default_shell() -> Shell {
    if cfg!(windows) {
        return Shell("powershell.exe".into());
    }
    Shell(std::env::var("SHELL").ok().filter(|s| s.starts_with('/')).unwrap_or_else(|| "/bin/sh".into()))
}

impl Shell {
    /// `program` が空なら通常のシェル。指定があれば、CLI の終了と同時にペインも閉じる形で起動する。
    pub fn command(&self, program: &[String]) -> CommandBuilder {
        let mut c = CommandBuilder::new(&self.0);
        if cfg!(windows) {
            c.arg("-NoLogo");
            if !program.is_empty() {
                let line: Vec<String> = program.iter().map(|a| format!("'{}'", a.replace('\'', "''"))).collect();
                c.arg("-Command");
                c.arg(format!("& {}; exit $LASTEXITCODE", line.join(" ")));
            } else {
                // 入力を PowerShell の履歴ファイル(利用者のホーム配下)に残さない
                c.args(["-NoExit", "-Command", "Set-PSReadLineOption -HistorySaveStyle SaveNothing -ErrorAction SilentlyContinue"]);
            }
        } else {
            c.arg("-l");
            c.arg("-i");
            if !program.is_empty() {
                let line: Vec<String> = program.iter().map(|a| format!("'{}'", a.replace('\'', r"'\''"))).collect();
                c.arg("-c");
                c.arg(format!("exec {}", line.join(" ")));
            }
        }
        c
    }
}

/// 画面から起動したアプリは PATH が最小限なので、ログインシェルの PATH を聞く。
pub fn login_path(shell: &Shell) -> Option<String> {
    if cfg!(windows) {
        return std::env::var("PATH").ok();
    }
    const MARK: &str = "__AC_PATH__";
    let mut child = Command::new(&shell.0)
        .args(["-l", "-i", "-c", &format!("printf '{MARK}%s{MARK}' \"$PATH\"")])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut out = child.stdout.take()?;
    let reader = std::thread::spawn(move || {
        let mut s = String::new();
        let _ = out.read_to_string(&mut s);
        s
    });
    let start = Instant::now();
    while child.try_wait().ok()?.is_none() {
        if start.elapsed() > Duration::from_secs(8) {
            let _ = child.kill();
            let _ = child.wait();
            return None;
        }
        std::thread::sleep(Duration::from_millis(30));
    }
    let s = reader.join().ok()?;
    s.split(MARK).nth(1).map(str::to_string).filter(|p| !p.is_empty())
}
