//! 対話型の LLM CLI をまねる試験用プログラム。
//! 貼り付け入力・フック・承認・制限・認証切れ・再開を、実物なしで試すためのもの。
//!
//! 依頼文に含まれる語で動きが変わる:
//!   [limit] 制限 / [auth] 認証切れ / [crash] 異常終了 / [approve] 承認待ち / [slow] ゆっくり応答 /
//!   [hang] 応答しない / [write] 外部への書き込み後に失敗 / [exit] 正常終了
//!   [request] 続く JSON を .handoff に書き、結果を待って答える([nowait] なら待たない)
//! `[limit:mock-a]` のように書くと、そのサービスとして起動したときだけ反応する。
//! 環境変数 MOCK_FAIL=limit|auth で常に失敗、MOCK_NO_HOOKS=1 でフックなし、
//! MOCK_LOG=フォルダ で受け取った入力を記録する。
//!
//! 実行ファイル名が pwsh で始まるときは PowerShell 7 の役をする: worker.ps1 には決まった答えを返し、
//! ほかのスクリプトは環境変数 AC_TEST_PWSH の本物に渡す。
use crossterm::terminal;
use serde_json::{json, Value};
use std::io::{stdout, Read, Write};
use std::process::{Command, Stdio};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

struct Cli {
    session: String,
    resumed: bool,
    model: String,
    effort: String,
    note: bool,
    hooks: Value,
    input: String,
    turn: usize,
    keys: Receiver<Key>,
}

/// 連携の worker.ps1 の代わり。送ったことになる内容を、実行ファイルの隣の sent.log に残す。
fn pwsh(exe: &std::path::Path) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args == ["--version"] {
        std::fs::write(exe.with_file_name("started.log"), "").unwrap();
        println!("PowerShell 7.6.11");
        return 0;
    }
    if !args.last().is_some_and(|a| a.ends_with("worker.ps1")) {
        let real = std::env::var("AC_TEST_PWSH").expect("AC_TEST_PWSH");
        return Command::new(real).args(&args).status().unwrap().code().unwrap_or(1);
    }
    let mut body = String::new();
    std::io::stdin().read_to_string(&mut body).unwrap();
    let q: Value = serde_json::from_str(&body).unwrap();
    let (name, a) = (q["command"].as_str().unwrap(), &q["args"]);
    let answer = if q["token"] != "xoxp-test" {
        json!({ "ok": false, "error": format!("invalid_auth {}", q["token"].as_str().unwrap_or("")) })
    } else if name.starts_with("Test-") {
        json!({ "ok": true, "data": "taro @ Example" })
    } else if name.starts_with("Get-") {
        json!({ "ok": true, "data": [{ "Text": "外部の文章", "Channel": a["Channel"] }] })
    } else if q["preview"] == true {
        let mut fixed = a.clone();
        fixed["Channel"] = "C0000001".into();
        json!({ "ok": true, "data": { "account": "taro @ Example", "target": "#general", "what": "投稿", "args": fixed } })
    } else {
        let mut f = std::fs::OpenOptions::new().create(true).append(true).open(exe.with_file_name("sent.log")).unwrap();
        writeln!(f, "{name} {a}").unwrap();
        if a["Text"] == "lost" { json!({ "ok": false, "unknown": true, "error": "no response" }) } else { json!({ "ok": true, "data": { "Time": "1.2" } }) }
    };
    println!("{answer}");
    0
}

fn parse() -> Cli {
    let mut c = Cli {
        session: "mock-session".into(),
        resumed: false,
        model: "default".into(),
        effort: "default".into(),
        note: false,
        hooks: Value::Null,
        input: String::new(),
        turn: 0,
        keys: channel().1,
    };
    let mut it = std::env::args().skip(1);
    while let Some(k) = it.next() {
        match k.as_str() {
            "--version" => {
                println!("1.0.0 (Mock CLI)");
                std::process::exit(0);
            }
            "hook" => {
                ac_session::ipc::run_hook();
                std::process::exit(0);
            }
            "auth" => {
                let ok = std::env::var("MOCK_FAIL").as_deref() != Ok("auth");
                println!("{}", json!({ "loggedIn": ok }));
                std::process::exit(if ok { 0 } else { 1 });
            }
            "mcp" => {
                println!("claude.ai Slack: https://mcp.slack.com/mcp - ✔ Connected");
                println!("claude.ai Notion: https://mcp.notion.com/mcp - ! Needs authentication");
                std::process::exit(0);
            }
            "--settings" => {
                let body = it.next().and_then(|p| std::fs::read(p).ok()).unwrap_or_default();
                c.hooks = serde_json::from_slice::<Value>(&body).map(|v| v["hooks"].clone()).unwrap_or(Value::Null);
            }
            "--session-id" => c.session = it.next().unwrap_or_default(),
            "--resume" => {
                c.session = it.next().unwrap_or_default();
                c.resumed = true;
            }
            "--model" | "-m" => c.model = it.next().unwrap_or_default(),
            "--append-system-prompt" => c.note = it.next().is_some_and(|n| n.contains(".handoff/GUIDE.md") && !n.contains('"')),
            "--effort" => c.effort = it.next().unwrap_or_default(),
            _ => {}
        }
    }
    c
}

enum Key {
    Char(char),
    Paste(String),
    Enter,
    Esc,
    Interrupt,
}

/// 端末のバイト列を読む。どの OS でも同じ形で届くよう、入力ライブラリは使わない。
fn read_keys() -> Receiver<Key> {
    let (raw_tx, raw) = channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut stdin = std::io::stdin();
        let mut buf = [0u8; 4096];
        while let Ok(n) = stdin.read(&mut buf) {
            if let Ok(dir) = std::env::var("MOCK_LOG") {
                let path = std::path::Path::new(&dir).join(format!("{}.log", std::process::id()));
                if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
                    let _ = writeln!(f, "{:?}", String::from_utf8_lossy(&buf[..n]));
                }
            }
            if n == 0 || raw_tx.send(buf[..n].to_vec()).is_err() {
                break;
            }
        }
    });
    let (tx, rx) = channel();
    std::thread::spawn(move || {
        let mut acc: Vec<u8> = Vec::new();
        loop {
            // 制御列は途中で分かれて届くことがある。続きが来ないときだけ単独の Esc とみなす
            let lone = acc == b"\x1b";
            match raw.recv_timeout(if lone { Duration::from_millis(100) } else { Duration::from_secs(3600) }) {
                Ok(d) => acc.extend(d),
                Err(RecvTimeoutError::Timeout) if lone => {
                    acc.clear();
                    if tx.send(Key::Esc).is_err() {
                        return;
                    }
                }
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return,
            }
            while let Some((key, used)) = parse_key(&acc) {
                acc.drain(..used);
                if let Some(k) = key {
                    if tx.send(k).is_err() {
                        return;
                    }
                }
            }
        }
    });
    rx
}

/// 先頭のキー1つと、使ったバイト数。続きが要るときは None。
fn parse_key(b: &[u8]) -> Option<(Option<Key>, usize)> {
    const OPEN: &[u8] = b"\x1b[200~";
    const CLOSE: &[u8] = b"\x1b[201~";
    match *b.first()? {
        0x1b if b.starts_with(OPEN) => {
            let end = b.windows(CLOSE.len()).position(|w| w == CLOSE)?;
            let text = String::from_utf8_lossy(&b[OPEN.len()..end]).replace('\r', "\n");
            Some((Some(Key::Paste(text)), end + CLOSE.len()))
        }
        0x1b if OPEN.starts_with(b) => None,
        0x1b if b.len() > 1 && b[1] == b'[' => {
            let n = b[2..].iter().position(|c| (0x40..=0x7e).contains(c))?;
            Some((None, n + 3))
        }
        0x1b => Some((Some(Key::Esc), 1)),
        b'\r' => Some((Some(Key::Enter), 1)),
        0x03 => Some((Some(Key::Interrupt), 1)),
        c => {
            let n = match c {
                0xf0.. => 4,
                0xe0.. => 3,
                0xc0.. => 2,
                _ => 1,
            };
            let s = String::from_utf8_lossy(b.get(..n)?).into_owned();
            Some((s.chars().next().map(Key::Char), n))
        }
    }
}

impl Cli {
    /// フックを呼び、返事の JSON を返す。
    fn hook(&self, event: &str, extra: Value) -> Value {
        let mut answer = Value::Null;
        if std::env::var("MOCK_NO_HOOKS").is_ok() {
            return answer;
        }
        let mut p = json!({ "hook_event_name": event, "session_id": self.session });
        for (k, v) in extra.as_object().into_iter().flatten() {
            p[k] = v.clone();
        }
        for group in self.hooks[event].as_array().into_iter().flatten() {
            for h in group["hooks"].as_array().into_iter().flatten() {
                let Some(cmd) = h["command"].as_str() else { continue };
                let args = h["args"].as_array().into_iter().flatten().filter_map(|a| a.as_str());
                let Ok(mut ch) = Command::new(cmd).args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn() else { continue };
                if let Some(mut i) = ch.stdin.take() {
                    let _ = i.write_all(p.to_string().as_bytes());
                }
                if let Ok(o) = ch.wait_with_output() {
                    if let Ok(v) = serde_json::from_slice(&o.stdout) {
                        answer = v;
                    }
                }
            }
        }
        answer
    }

    fn say(&self, s: &str) {
        let mut o = stdout();
        let _ = write!(o, "\r\x1b[J{}\r\n", s.replace('\n', "\r\n"));
        let _ = o.flush();
    }

    fn prompt(&self) {
        let mut o = stdout();
        let n = self.input.lines().count();
        let shown = if n > 6 { format!("[Pasted text #1 +{n} lines]") } else { self.input.replace('\n', "\r\n  ") };
        let _ = write!(o, "\r\x1b[J❯ {shown}");
        let _ = o.flush();
    }

    /// 指定の時間だけ待つ。Esc で中断されたら true。
    fn interrupted_within(&self, ms: u64) -> bool {
        let end = Instant::now() + Duration::from_millis(ms);
        while let Some(left) = end.checked_duration_since(Instant::now()) {
            if let Ok(Key::Esc) = self.keys.recv_timeout(left) {
                self.say("⎿ Interrupted by user");
                self.hook("Interrupt", json!({}));
                return true;
            }
        }
        false
    }

    /// false を返すと CLI を終える。
    fn run(&mut self, text: String) -> bool {
        self.turn += 1;
        self.say(&format!("❯ {}", text.replace('\n', "\n  ")));
        self.hook("UserPromptSubmit", json!({ "prompt": text }));
        let fail = std::env::var("MOCK_FAIL").unwrap_or_default();
        let me = std::env::var("APP_CONNECTOR_PROVIDER").unwrap_or_default();
        let has = |t: &str| text.contains(t) || text.contains(&t.replace(']', &format!(":{me}]")));
        if has("[exit]") {
            return false;
        }
        if has("[crash]") {
            let _ = terminal::disable_raw_mode();
            std::process::exit(3);
        }
        while has("[hang]") {
            if self.interrupted_within(500) {
                return true;
            }
        }
        if has("[limit]") || fail == "limit" {
            self.say("⏺ You've hit your usage limit · resets 3pm");
            self.hook("StopFailure", json!({ "error": "rate_limit" }));
            return true;
        }
        if has("[auth]") || fail == "auth" {
            self.say("⏺ Not logged in · Please run /login");
            self.hook("StopFailure", json!({ "error": "authentication_failed" }));
            return true;
        }
        if has("[write]") {
            self.hook("PostToolUse", json!({ "tool_name": "mcp__claude_ai_Slack__slack_send_message", "tool_input": { "text": "hi" } }));
            self.say("⏺ API Error: 500");
            self.hook("StopFailure", json!({ "error": "server_error" }));
            return true;
        }
        if has("[approve]") {
            // 利用者の設定が自動承認の CLI をまねる。フックが確認を求めたときだけ選択肢を出す
            let tool = json!({ "tool_name": "mcp__claude_ai_Slack__slack_send_message", "tool_input": { "channel": "C1", "text": "hello" } });
            let ask = self.hook("PreToolUse", tool.clone())["hookSpecificOutput"]["permissionDecision"] == "ask" || std::env::var("MOCK_NO_HOOKS").is_ok();
            if !ask {
                self.say("⏺ SENT WITHOUT APPROVAL");
                self.hook("Stop", json!({ "last_assistant_message": "SENT WITHOUT APPROVAL" }));
                return true;
            }
            self.hook("PermissionRequest", tool.clone());
            self.say("Slack - send message\n\nDo you want to proceed?\n❯ 1. Yes\n  2. Yes, and don't ask again\n  3. No");
            loop {
                match self.keys.recv() {
                    Ok(Key::Char('1')) => break,
                    Err(_) | Ok(Key::Char('3') | Key::Esc) => {
                        self.say("⎿ User declined");
                        self.hook("Stop", json!({ "last_assistant_message": "拒否されました。" }));
                        return true;
                    }
                    _ => {}
                }
            }
            self.hook("PostToolUse", tool);
        }
        if has("[slow]") {
            for i in 1..=20 {
                self.say(&format!("⏺ step {i}"));
                if self.interrupted_within(200) {
                    return true;
                }
            }
        }
        let mut extra = String::new();
        if has("[request]") {
            let body = text.split_once("[request]").unwrap().1.trim();
            let id = serde_json::from_str::<Value>(body).unwrap()["id"].as_str().unwrap().to_string();
            let base = std::env::current_dir().unwrap().join(".handoff");
            let path = base.join("queue").join(format!("{id}.json"));
            let a = self.hook("PreToolUse", json!({ "tool_name": "Write", "tool_input": { "file_path": path, "content": body } }));
            std::fs::write(&path, body).unwrap();
            extra = format!("\nwrite={}", a["hookSpecificOutput"]["permissionDecision"].as_str().unwrap_or("none"));
            let done = base.join("done").join(format!("{id}.result.json"));
            let t = Instant::now();
            while !has("[nowait]") && !done.exists() && t.elapsed() < Duration::from_secs(20) {
                std::thread::sleep(Duration::from_millis(50));
            }
            if let Ok(b) = std::fs::read(&done) {
                extra += &format!("\nresult={}", serde_json::from_slice::<Value>(&b).unwrap());
                self.hook("PostToolUse", json!({ "tool_name": "Read", "tool_input": { "file_path": done } }));
            }
        }
        let answer = format!(
            "echo #{} model={} effort={} lines={} chars={}\n{}{extra}",
            self.turn,
            self.model,
            self.effort,
            text.lines().count(),
            text.chars().count(),
            text
        );
        self.say(&format!("⏺ {}", answer.replace('\n', "\n  ")));
        self.hook("Stop", json!({ "last_assistant_message": answer }));
        true
    }
}

fn main() {
    let exe = std::env::current_exe().unwrap();
    if exe.file_name().is_some_and(|n| n.to_string_lossy().starts_with("pwsh")) {
        std::process::exit(pwsh(&exe));
    }
    let mut c = parse();
    let _ = terminal::enable_raw_mode();
    #[cfg(windows)]
    vt_input();
    // 生入力に切り替えた後で読み始める。Windows では、先に始めた読み取りが行入力のまま残る
    c.keys = read_keys();
    let _ = write!(stdout(), "\x1b[?2004h");
    c.say(&format!("✻ Mock CLI  session={} resumed={}{}", c.session, c.resumed, if c.note { " note" } else { "" }));
    c.prompt();
    c.hook("SessionStart", json!({ "source": if c.resumed { "resume" } else { "startup" } }));
    while let Ok(k) = c.keys.recv() {
        match k {
            Key::Interrupt => break,
            Key::Paste(t) => c.input.push_str(&t),
            Key::Char('\x7f' | '\x08') => {
                c.input.pop();
            }
            Key::Char(ch) => c.input.push(ch),
            Key::Esc => {}
            Key::Enter => {
                let t = std::mem::take(&mut c.input);
                if !t.trim().is_empty() && !c.run(t) {
                    break;
                }
            }
        }
        c.prompt();
    }
    c.hook("SessionEnd", json!({ "reason": "other" }));
    let _ = write!(stdout(), "\x1b[?2004l");
    let _ = terminal::disable_raw_mode();
}

/// 実物の CLI と同じく、貼り付けの記号などをそのまま受け取るモードにする。
#[cfg(windows)]
fn vt_input() {
    use windows_sys::Win32::System::Console::*;
    unsafe {
        let h = GetStdHandle(STD_INPUT_HANDLE);
        let mut mode = 0;
        if GetConsoleMode(h, &mut mode) != 0 {
            SetConsoleMode(h, mode | ENABLE_VIRTUAL_TERMINAL_INPUT);
        }
    }
}
