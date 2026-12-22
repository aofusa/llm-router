//! 本物の実行ファイルを疑似端末の中で動かし、hook / list / attach / 切り離しを確かめる。
use ac_session::{ipc, Manager, Pane, PaneKind, PaneSpec};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const EXE: &str = env!("CARGO_BIN_EXE_app-connector");

struct H(Manager, Mutex<Vec<serde_json::Value>>);
impl ipc::Handler for H {
    fn handle(&self, r: ipc::Request) -> ipc::Response {
        let data = match r {
            ipc::Request::List => serde_json::to_value(self.0.list()).unwrap(),
            ipc::Request::Hook { pane, payload, .. } => {
                assert_eq!(pane, "target");
                self.1.lock().unwrap().push(payload);
                serde_json::json!({ "ok": "返事" })
            }
            _ => serde_json::Value::Null,
        };
        ipc::Response { ok: true, data }
    }
    fn attach(&self, pane: &str) -> Option<Arc<Pane>> {
        self.0.get(pane)
    }
}

fn wait(p: &Pane, what: &str, f: impl Fn(&str) -> bool) {
    let t = Instant::now();
    while !f(&p.transcript()) {
        assert!(t.elapsed() < Duration::from_secs(20), "{what} を待って時間切れ:\n{}", p.transcript());
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn attach_types_into_the_pane_and_detaches() {
    let dir = std::env::temp_dir().join(format!("at{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let h = Arc::new(H(Manager::default(), Mutex::default()));
    ipc::serve(&dir, h.clone()).unwrap();
    let env = vec![("APP_CONNECTOR_DATA_DIR".to_string(), dir.to_string_lossy().into_owned())];
    let spec = |id: &str, program: Vec<String>, kind| PaneSpec {
        id: id.into(),
        title: id.into(),
        provider: String::new(),
        kind,
        program,
        cwd: dir.clone(),
        env: env.clone(),
        rows: 30,
        cols: 100,
        shell: if cfg!(windows) { None } else { Some("/bin/sh".into()) },
    };
    let target = h.0.start(spec("target", vec![], PaneKind::Login)).unwrap();
    std::thread::sleep(Duration::from_secs(2));
    target.user_input(b"echo before-$((3+4))\r").unwrap();
    wait(&target, "シェル", |s| s.contains("before-7"));
    // 前方一致で選ぶ
    let client = h.0.start(spec("client", vec![EXE.into(), "attach".into(), "tar".into()], PaneKind::Cli)).unwrap();
    // つないだ時点で、それまでの画面が見える
    wait(&client, "接続", |s| s.contains("before-7"));
    std::thread::sleep(Duration::from_millis(500));
    client.user_input(b"echo via-$((1+1))-attach\r").unwrap();
    wait(&target, "入力", |s| s.contains("via-2-attach"));
    wait(&client, "反映", |s| s.contains("via-2-attach"));
    client.user_input(b"\x1d").unwrap();
    let t = Instant::now();
    while client.is_alive() {
        assert!(t.elapsed() < Duration::from_secs(10), "離れられない:\n{}", client.transcript());
        std::thread::sleep(Duration::from_millis(50));
    }
    assert!(target.is_alive(), "離れたら相手も終わった");

    // フック: 管理下でなければ何もしない。管理下なら伝え、返事を標準出力に書く
    let hook = |pane: Option<&str>| {
        use std::io::Write;
        let mut c = std::process::Command::new(EXE);
        c.arg("hook").env("APP_CONNECTOR_DATA_DIR", &dir).env_remove("APP_CONNECTOR_PANE");
        if let Some(p) = pane {
            c.env("APP_CONNECTOR_PANE", p);
        }
        let t = Instant::now();
        let mut ch = c.stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped()).spawn().unwrap();
        ch.stdin.take().unwrap().write_all("{\"hook_event_name\":\"Stop\",\"m\":\"日本語\"}".as_bytes()).unwrap();
        let o = ch.wait_with_output().unwrap();
        assert!(o.status.success());
        println!("hook {:?}", t.elapsed());
        String::from_utf8(o.stdout).unwrap()
    };
    assert_eq!(hook(None), "");
    assert!(h.1.lock().unwrap().is_empty());
    assert!(hook(Some("target")).contains("返事"));
    assert_eq!(h.1.lock().unwrap()[0]["m"], "日本語");
    let list = std::process::Command::new(EXE).arg("list").env("APP_CONNECTOR_DATA_DIR", &dir).output().unwrap();
    assert!(String::from_utf8_lossy(&list.stdout).contains("target"));
}
