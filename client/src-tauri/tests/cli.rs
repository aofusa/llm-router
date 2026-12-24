//! 本物の実行ファイルを窓なしで動かし、別の実行として各コマンドを使う。先に `cargo build -p ac-mock-cli` が要る。
use serde_json::{json, Value};
use std::io::Write;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

const EXE: &str = env!("CARGO_BIN_EXE_app-connector");

struct App {
    dir: PathBuf,
    serve: Child,
}

impl Drop for App {
    fn drop(&mut self) {
        let _ = self.serve.kill();
        let _ = self.serve.wait();
    }
}

fn command(dir: &PathBuf) -> Command {
    let mut c = Command::new(EXE);
    c.env("APP_CONNECTOR_DATA_DIR", dir).env("APP_CONNECTOR_SECRET_STORE", "file").env_remove("APP_CONNECTOR_PANE");
    c
}

fn start(name: &str) -> App {
    let mock = PathBuf::from(EXE).with_file_name(format!("mock-llm-cli{}", std::env::consts::EXE_SUFFIX));
    assert!(mock.exists(), "cargo build -p ac-mock-cli を先に実行する");
    // Unix ソケットの長さ制限のため短い名前にする
    let dir = std::env::temp_dir().join(format!("c{name}{}", std::process::id()));
    let mut a = App { serve: command(&dir).arg("serve").stdout(Stdio::null()).spawn().unwrap(), dir };
    let t = Instant::now();
    while a.run(&["status"], "").0 != 0 {
        assert!(a.serve.try_wait().unwrap().is_none(), "serve が終わった");
        assert!(t.elapsed() < Duration::from_secs(30), "serve が起動しない");
        std::thread::sleep(Duration::from_millis(100));
    }
    let p = |id: &str| json!({ "id": id, "enabled": true, "command": mock });
    let providers = format!("providers={}", json!([p("mock-a"), p("mock-b")]));
    let mut set = vec!["config", "set", "prewarm=false", &providers];
    if !cfg!(windows) {
        set.push("shell=/bin/sh");
    }
    let (code, out) = a.run(&set, "");
    assert_eq!(code, 0, "{out}");
    assert_eq!(a.json(&["status", "--refresh"], "").1["providers"][1]["state"], "ready");
    a
}

impl App {
    fn run(&self, args: &[&str], stdin: &str) -> (i32, String) {
        let mut ch = command(&self.dir).args(args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().unwrap();
        // 標準入力を読まないコマンドは、先に終わっていることがある
        let _ = ch.stdin.take().unwrap().write_all(stdin.as_bytes());
        let o = ch.wait_with_output().unwrap();
        (o.status.code().unwrap(), String::from_utf8(o.stdout).unwrap())
    }
    fn json(&self, args: &[&str], stdin: &str) -> (i32, Value) {
        let (code, out) = self.run(&[args, &["--json"]].concat(), stdin);
        (code, serde_json::from_str(&out).unwrap_or_else(|e| panic!("{args:?} {code} {e}: {out}")))
    }
}

fn s(v: &Value) -> String {
    v.as_str().unwrap_or_default().into()
}

#[test]
fn asks_continues_and_switches() {
    let a = start("a");
    let (code, v) = a.json(&["ask"], "最初の依頼\n2行目 \"引用\" & 記号 %PATH%\n");
    assert_eq!((code, &v["status"], &v["provider"]), (0, &json!("done"), &json!("mock-a")), "{v}");
    assert!(s(&v["text"]).starts_with("echo #1") && s(&v["text"]).ends_with("2行目 \"引用\" & 記号 %PATH%"), "{v}");
    let id = s(&v["conversation_id"]);
    let (code, out) = a.run(&["ask", "--chat", "last", "つづき"], "");
    assert!(code == 0 && out.starts_with("echo #2") && out.trim_end().ends_with("つづき"), "{code} {out}");
    let (_, v) = a.json(&["ask", "--chat", &id[..8], "--service", "mock-b", "--model", "large", "変更後"], "");
    assert_eq!((&v["provider"], &v["model"]), (&json!("mock-b"), &json!("large")), "{v}");
    let (code, v) = a.json(&["ask", "切り替え [limit:mock-a]"], "");
    assert_eq!((code, &v["provider"], &v["runs"][0]["outcome"]), (0, &json!("mock-b"), &json!("rate_limited")), "{v}");
    assert_eq!(a.json(&["status"], "").1["providers"][0]["state"], "rate_limited");
    assert_eq!(a.json(&["status", "--reset", "mock-a"], "").1["providers"][0]["state"], "ready");
    // 使えるものがなければ失敗を返す
    let (code, v) = a.json(&["ask", "[limit]"], "");
    assert_eq!((code, &v["status"]), (1, &json!("failed")), "{v}");
    a.json(&["status", "--reset", "mock-b"], "");
    assert_eq!(a.json(&["chats"], "").1.as_array().unwrap().len(), 3);
    assert_eq!(s(&a.json(&["chats", "--search", "2行目"], "").1[0]["conversation_id"]), id);
    assert!(a.run(&["show", &id], "").1.contains("つづき"));
    // 添付は、コマンドを打った場所からの相対パスでもよい
    std::fs::write(a.dir.join("memo.txt"), "メモ").unwrap();
    let mut c = command(&a.dir);
    let o = c.current_dir(&a.dir).args(["ask", "--file", "memo.txt", "--service", "mock-b", "添付", "--json"]).output().unwrap();
    let out = String::from_utf8(o.stdout).unwrap();
    assert!(out.contains("memo.txt"), "{out}");
}

#[test]
fn approval_is_returned_and_answered_by_id() {
    let a = start("b");
    let (code, v) = a.json(&["ask", "[approve] 投稿"], "");
    assert_eq!((code, &v["status"]), (4, &json!("approval_required")), "{v}");
    let (id, conv) = (s(&v["approval"]["id"]), s(&v["conversation_id"]));
    assert_eq!(v["approval"]["input"]["text"], "hello", "{v}");
    assert_eq!(a.json(&["wait", &conv], "").0, 4);
    assert!(a.run(&["screen", "mock-a"], "").1.contains("Do you want to proceed?"));
    assert_eq!(a.run(&["approve", "ffffffff-", "1"], "").0, 1);
    assert_eq!(a.run(&["approve", &id, "9"], "").0, 1);
    assert!(a.run(&["approvals"], "").1.contains(&id[..8]));
    // 管理下の CLI の中からは答えられない
    let o = command(&a.dir).args(["approve", &id, "1"]).env("APP_CONNECTOR_PANE", "x").output().unwrap();
    assert_eq!(o.status.code(), Some(1));
    assert_eq!(a.json(&["approvals"], "").1.as_array().unwrap().len(), 1);
    assert_eq!(a.run(&["approve", &id[..8], "1"], "").0, 0);
    let (code, v) = a.json(&["wait", &conv], "");
    assert_eq!((code, &v["status"]), (0, &json!("done")), "{v}");
    // 拒否
    let (_, v) = a.json(&["ask", "[approve] もう一度"], "");
    assert_eq!(a.run(&["approve", &s(&v["approval"]["id"]), "3"], "").0, 0);
    assert!(s(&a.json(&["wait", "last"], "").1["text"]).contains("拒否"));
}

#[test]
fn runs_side_by_side_times_out_and_stops() {
    let a = start("c");
    std::thread::scope(|t| {
        let hs: Vec<_> = (0..3).map(|i| { let a = &a; t.spawn(move || (i, a.json(&["ask", &format!("並行 {i}")], ""))) }).collect();
        for h in hs {
            let (i, (code, v)) = h.join().unwrap();
            assert!(code == 0 && s(&v["text"]).starts_with("echo #1") && s(&v["text"]).ends_with(&format!("並行 {i}")), "{v}");
        }
    });
    let (code, v) = a.json(&["ask", "[hang]", "--timeout", "2"], "");
    assert_eq!((code, &v["status"]), (5, &json!("running")), "{v}");
    let id = s(&v["conversation_id"]);
    assert_eq!(a.json(&["status"], "").1["running"], json!([id]));
    // 応答中の会話には重ねて送れない
    assert_eq!(a.run(&["ask", "--chat", &id, "割り込み"], "").0, 1);
    let (code, v) = a.json(&["stop", &id], "");
    assert_eq!((code, &v["status"]), (0, &json!("stopped")), "{v}");
}

#[test]
fn changes_settings_and_refuses_a_second_host() {
    let mut a = start("d");
    let (code, v) = a.json(&["config", "set", "priority=mock-b", "proxy.mode=http", "proxy.host=proxy.example", "proxy.port=8080", "idle_timeout_min=7"], "");
    assert_eq!((code, &v["providers"][0]["id"], &v["proxy"]["port"]), (0, &json!("mock-b"), &json!(8080)), "{v}");
    assert_eq!(a.run(&["config", "idle_timeout_min"], "").1.trim(), "7");
    // 本体の検査に通らない値は保存しない
    assert_eq!(a.run(&["config", "set", "permission_mode=bypassPermissions"], "").0, 1);
    assert_eq!(a.run(&["config", "set", "none=1"], "").0, 2);
    assert_eq!(a.run(&["config", "permission_mode"], "").1.trim(), "\"default\"");
    assert_eq!(a.run(&["config", "password"], "秘密\n").0, 0);
    assert_eq!(std::fs::read_to_string(a.dir.join("proxy-password")).unwrap(), "秘密");
    assert_eq!(a.run(&["config", "password"], "").0, 0);
    assert!(!a.dir.join("proxy-password").exists());
    assert_eq!(a.run(&["ask", "--typo", "x"], "").0, 2);
    assert_ne!(command(&a.dir).arg("serve").output().unwrap().status.code(), Some(0));
    assert_eq!(a.run(&["serve", "--stop"], "").0, 0);
    let t = Instant::now();
    while a.serve.try_wait().unwrap().is_none() {
        assert!(t.elapsed() < Duration::from_secs(20), "serve が終わらない");
        std::thread::sleep(Duration::from_millis(50));
    }
    let (code, v) = a.json(&["ask", "x"], "");
    assert_eq!((code, &v["exit_code"]), (3, &json!(3)));
}
