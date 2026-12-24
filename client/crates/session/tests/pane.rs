//! 模擬 CLI を実際の疑似端末で動かす試験。先に `cargo build -p ac-mock-cli` が要る。
use ac_session::{ipc, Manager, Pane, PaneKind, PaneSpec, SubmitError};
use std::sync::Arc;
use std::time::{Duration, Instant};

fn mock() -> String {
    let mut p = std::env::current_exe().unwrap();
    p.pop();
    if p.ends_with("deps") {
        p.pop();
    }
    let p = p.join(format!("mock-llm-cli{}", std::env::consts::EXE_SUFFIX));
    assert!(p.exists(), "{} がない。cargo build -p ac-mock-cli を先に実行する", p.display());
    p.to_string_lossy().into_owned()
}

fn spec(id: &str, program: Vec<String>, kind: PaneKind) -> PaneSpec {
    PaneSpec {
        id: id.into(),
        title: id.into(),
        provider: "mock".into(),
        kind,
        program,
        cwd: std::env::temp_dir(),
        env: vec![("MOCK_NO_HOOKS".into(), "1".into())],
        rows: 40,
        cols: 120,
        shell: if cfg!(windows) { None } else { Some("/bin/sh".into()) },
    }
}

fn wait(p: &Pane, what: &str, f: impl Fn(&str) -> bool) -> String {
    let t = Instant::now();
    loop {
        let s = p.transcript();
        if f(&s) {
            return s;
        }
        assert!(t.elapsed() < Duration::from_secs(25), "{what} を待って時間切れ。alive={} 画面:\n{s}", p.is_alive());
        std::thread::sleep(Duration::from_millis(50));
    }
}

fn start(m: &Manager, id: &str) -> Arc<Pane> {
    let p = m.start(spec(id, vec![mock()], PaneKind::Cli)).unwrap();
    wait(&p, "起動", |s| s.contains("Mock CLI") && s.contains('❯'));
    p
}

#[test]
fn multiline_japanese_and_long_prompts_arrive_intact() {
    let m = Manager::default();
    let p = start(&m, "multi");
    let text = "一行目 こんにちは\n二行目: fn main() {}\n\n  四行目(字下げ)";
    p.submit(text).unwrap();
    let want = format!("lines=4 chars={}", text.chars().count());
    wait(&p, "応答", |s| s.contains("echo #1") && s.contains(&want));
    let marks = "3×4÷2 “引用” ± ° § é … — → ① 😀 終わり";
    p.submit(marks).unwrap();
    wait(&p, "記号", |s| s.contains("echo #2") && s.contains(&format!("chars={}", marks.chars().count())) && s.contains("3×4÷2 “引用” ± ° § é"));
    let long = (0..300).map(|i| format!("行{i} 0123456789 日本語")).collect::<Vec<_>>().join("\n");
    p.submit(&long).unwrap();
    let want = format!("echo #3 model=default effort=default lines=300 chars={}", long.chars().count());
    wait(&p, "長文の応答", |s| s.contains(&want));
}

#[test]
fn command_characters_are_sent_as_text() {
    let m = Manager::default();
    let p = start(&m, "guard");
    p.submit("!echo pwned").unwrap();
    wait(&p, "応答", |s| s.contains("依頼: !echo pwned") && s.contains("echo #1"));
}

#[test]
fn prompt_never_reaches_a_shell_after_the_cli_exits() {
    let m = Manager::default();
    let p = start(&m, "exit");
    p.submit("[exit]").unwrap();
    let t = Instant::now();
    while p.is_alive() {
        assert!(t.elapsed() < Duration::from_secs(15), "CLI の終了後もペインが残っている:\n{}", p.screen());
        std::thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(p.submit("echo SHOULD_NOT_RUN"), Err(SubmitError::Dead));
    assert!(!p.transcript().contains("SHOULD_NOT_RUN"));
}

#[test]
fn login_shell_refuses_prompts_and_user_typing_blocks_chat() {
    let m = Manager::default();
    let sh = m.start(spec("login", vec![], PaneKind::Login)).unwrap();
    assert_eq!(sh.submit("x"), Err(SubmitError::NotCli));
    let p = start(&m, "typing");
    p.user_input(b"\x1b[?62;22c").unwrap();
    assert!(!p.user_typing(), "端末の自動応答を入力とみなした");
    p.user_input(b"abc").unwrap();
    assert_eq!(p.submit("x"), Err(SubmitError::UserTyping));
    p.user_input(b"\r").unwrap();
    wait(&p, "手入力の応答", |s| s.contains("echo #1"));
    p.submit("next").unwrap();
    wait(&p, "応答", |s| s.contains("echo #2"));
}

#[cfg(windows)]
#[test]
fn login_shell_does_not_save_powershell_history() {
    let m = Manager::default();
    let sh = m.start(spec("history", vec![], PaneKind::Login)).unwrap();
    wait(&sh, "プロンプト", |s| s.contains('>'));
    sh.write_raw(b"'style=' + (Get-PSReadLineOption).HistorySaveStyle\r").unwrap();
    wait(&sh, "設定", |s| s.contains("style=SaveNothing"));
}

struct H(Manager);
impl ipc::Handler for H {
    fn handle(&self, r: ipc::Request) -> ipc::Response {
        let data = match r {
            ipc::Request::List => serde_json::to_value(self.0.list()).unwrap(),
            _ => serde_json::Value::Null,
        };
        ipc::Response { ok: true, data }
    }
    fn attach(&self, pane: &str) -> Option<Arc<Pane>> {
        self.0.get(pane)
    }
}

#[test]
fn external_terminal_can_attach_and_detach() {
    use std::io::{Read, Write};
    let dir = std::env::temp_dir().join(format!("ac{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let h = Arc::new(H(Manager::default()));
    let p = start(&h.0, "att");
    ipc::serve(&dir, h.clone()).unwrap();
    let ep = ipc::load_endpoint(&dir).unwrap();
    assert_eq!(ipc::call(&ep, ipc::Request::List).unwrap().data[0]["id"], "att");
    let bad = ipc::Endpoint { token: "x".repeat(32), ..ep.clone() };
    assert!(ipc::call(&bad, ipc::Request::List).is_err(), "合言葉なしで使えた");
    let mut c = ipc::open_attach(&ep, "att", 40, 120).unwrap();
    c.get_mut().write_all(b"from-outside\r").unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let (mut got, mut b) = (Vec::new(), [0u8; 4096]);
        while !String::from_utf8_lossy(&got).contains("echo #1") {
            let n = c.read(&mut b).unwrap();
            assert!(n > 0, "接続が切れた");
            got.extend_from_slice(&b[..n]);
        }
        tx.send(()).unwrap();
    });
    rx.recv_timeout(Duration::from_secs(20)).expect("外部の端末に応答が届かない");
    std::thread::sleep(Duration::from_millis(200));
    assert!(p.is_alive(), "離れたら CLI も終わった");
    p.submit("again").unwrap();
    wait(&p, "再送", |s| s.contains("echo #2"));
}

#[cfg(unix)]
#[test]
fn stopping_leaves_no_process() {
    let m = Manager::default();
    let p = start(&m, "kill");
    let pid = p.pid().unwrap() as i32;
    m.stop_all();
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(unsafe { libc::kill(pid, 0) }, -1);
}
