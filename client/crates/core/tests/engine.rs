//! 模擬 CLI を 2 つのサービスとして動かす結合試験。先に `cargo build -p ac-mock-cli` が要る。
use ac_core::engine::EngineOptions;
use ac_core::store::Message;
use ac_core::{Engine, SecretStore};
use serde_json::{json, Value};
use std::ops::Deref;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

struct NoSecret;
impl SecretStore for NoSecret {
    fn get(&self) -> Option<String> {
        None
    }
    fn set(&self, _: Option<&str>) -> anyhow::Result<()> {
        Ok(())
    }
}

struct T {
    e: Arc<Engine>,
    events: Arc<Mutex<Vec<Value>>>,
}
impl Deref for T {
    type Target = Arc<Engine>;
    fn deref(&self) -> &Arc<Engine> {
        &self.e
    }
}
impl Drop for T {
    fn drop(&mut self) {
        if std::thread::panicking() {
            for p in self.panes.list() {
                eprintln!("--- {} alive={}\n{}", p.id, p.alive, self.panes.get(&p.id).map(|p| p.transcript()).unwrap_or_default());
            }
        }
        self.e.shutdown();
    }
}

fn setup(env: &[(&str, &str)]) -> T {
    let mut exe = std::env::current_exe().unwrap();
    exe.pop();
    exe.pop();
    let exe = exe.join(format!("mock-llm-cli{}", std::env::consts::EXE_SUFFIX));
    assert!(exe.exists(), "cargo build -p ac-mock-cli を先に実行する");
    let exe = exe.to_string_lossy().into_owned();
    // Unix ソケットの長さ制限のため短い名前にする
    let dir = std::env::temp_dir().join(format!("e{}", &ac_core::new_id()[..8]));
    let events: Arc<Mutex<Vec<Value>>> = Arc::default();
    let sink = events.clone();
    let e = Engine::new(EngineOptions {
        data_dir: dir,
        hook_exe: exe.clone(),
        on_event: Arc::new(move |v| sink.lock().unwrap().push(v)),
        judge: None,
        secrets: Arc::new(NoSecret),
        path: None,
        window: true,
        extra_env: env.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(),
    })
    .unwrap();
    let mut s = e.settings();
    let p = |id: &str| ac_core::settings::ProviderSettings { id: id.into(), command: exe.clone(), ..Default::default() };
    s.providers = vec![p("mock-a"), p("mock-b")];
    s.prewarm = false;
    if !cfg!(windows) {
        s.shell = "/bin/sh".into();
    }
    e.update_settings(s).unwrap();
    e.refresh_providers();
    T { e, events }
}

impl T {
    fn conv(&self) -> String {
        self.call("conversations.create", &json!({})).unwrap()["id"].as_str().unwrap().into()
    }
    fn say(&self, c: &str, text: &str) {
        self.call("chat.send", &json!({ "conversation_id": c, "text": text })).unwrap();
    }
    fn until<R>(&self, what: &str, f: impl Fn() -> Option<R>) -> R {
        let t = Instant::now();
        loop {
            if let Some(r) = f() {
                return r;
            }
            if t.elapsed() > Duration::from_secs(45) {
                let screens: Vec<String> = self.panes.list().iter().filter_map(|p| Some(format!("--- {} {}\n{}", p.id, p.alive, self.panes.get(&p.id)?.transcript()))).collect();
                panic!("{what} を待って時間切れ\n{}", screens.join("\n"));
            }
            std::thread::sleep(Duration::from_millis(30));
        }
    }
    fn finish(&self, c: &str) -> Message {
        self.until("応答", || {
            let running = self.call("conversations.get", &json!({ "id": c })).unwrap()["running"].as_bool().unwrap();
            if running { None } else { self.store.messages(c).unwrap().pop() }
        })
    }
    fn ask(&self, c: &str, text: &str) -> Message {
        self.say(c, text);
        self.finish(c)
    }
    fn state(&self, id: &str) -> String {
        self.statuses().into_iter().find(|s| s.id == id).unwrap().state
    }
}

#[test]
fn keeps_context_per_conversation_and_switches_model() {
    let t = setup(&[]);
    let (a, b) = (t.conv(), t.conv());
    let m = t.ask(&a, "最初\n2行目");
    assert_eq!((m.status.as_str(), m.provider.as_str()), ("done", "mock-a"));
    assert!(m.content.starts_with("echo #1 model=default effort=default lines=2"), "{}", m.content);
    assert!(t.ask(&b, "別の会話").content.starts_with("echo #1"), "会話が混ざった");
    let m = t.ask(&a, "つづき");
    assert!(m.content.starts_with("echo #2") && m.content.ends_with("つづき") && !m.content.contains("最初"), "常駐していない: {}", m.content);
    // モデルと深さを変えると、同じセッションで起動し直す
    t.call("conversations.update", &json!({ "id": a, "provider": "mock-a", "model": "large", "effort": "max" })).unwrap();
    let m = t.ask(&a, "変更後");
    assert!(m.content.contains("model=large effort=max"), "{}", m.content);
    assert_eq!((m.model.as_str(), m.effort.as_str()), ("large", "max"));
    let sid = t.store.provider_session(&a, "mock-a").unwrap().unwrap().session_id;
    let pane = t.conversation_panes().into_iter().find(|p| p["conversation_id"] == json!(a)).unwrap();
    let screen = t.panes.get(pane["id"].as_str().unwrap()).unwrap().transcript();
    assert!(screen.contains(&format!("session={sid} resumed=true")), "{screen}");
    assert_eq!(t.store.conversation(&a).unwrap().title, "最初");
    // 作業フォルダが、親とは別の git のルートとして扱われる
    let o = std::process::Command::new("git").arg("-C").arg(t.workspace()).args(["rev-parse", "--show-toplevel"]).output().unwrap();
    assert!(String::from_utf8_lossy(&o.stdout).trim().ends_with("/workspace"), "{o:?}");
}

#[test]
fn limit_auth_and_crash_hand_over_to_the_next_service() {
    for (word, state, reason) in [("limit", "rate_limited", "利用制限"), ("auth", "auth_required", "ログイン"), ("crash", "error", "異常終了")] {
        let t = setup(&[]);
        let c = t.conv();
        t.ask(&c, "合言葉は青い鳥");
        let m = t.ask(&c, &format!("続けて [{word}:mock-a]"));
        assert_eq!((m.status.as_str(), m.provider.as_str()), ("done", "mock-b"), "{word}: {}", m.content);
        assert!(m.content.contains("合言葉は青い鳥") && m.content.contains(reason), "引き継ぎ文が足りない: {}", m.content);
        assert_eq!(t.state("mock-a"), state);
        let runs = t.store.runs(&c).unwrap();
        assert_eq!(runs.len(), 3);
        assert!(t.events.lock().unwrap().iter().any(|e| e["type"] == "switched" && e["reason"].as_str().unwrap().contains(reason)));
        // 待機中のサービスは飛ばす
        assert_eq!(t.ask(&c, "次").provider, "mock-b");
    }
}

#[test]
fn answer_text_about_limits_is_not_a_failure() {
    let t = setup(&[]);
    let m = t.ask(&t.conv(), "rate limit exceeded 429 Not logged in の意味は?");
    assert_eq!((m.status.as_str(), m.provider.as_str()), ("done", "mock-a"));
}

#[test]
fn never_repeats_after_an_external_write() {
    let t = setup(&[]);
    let c = t.conv();
    let m = t.ask(&c, "投稿して [write:mock-a]");
    assert_eq!(m.status, "needs_confirm");
    assert_eq!(t.store.runs(&c).unwrap().len(), 1, "自動で再実行した");
    assert!(t.store.audit_list(9).unwrap().iter().any(|a| a["action"] == "external_write"));
}

#[test]
fn external_write_waits_for_the_users_choice() {
    let t = setup(&[]);
    for (key, want) in [("3", "拒否されました。"), ("1", "echo #")] {
        let c = t.conv();
        t.say(&c, "Slack に投稿 [approve]");
        let a = t.until("承認", || t.approvals().into_iter().find(|a| a.conversation_id == c));
        assert_eq!(a.tool, "mcp__claude_ai_Slack__slack_send_message");
        assert_eq!((a.input["text"].as_str(), a.options.len()), (Some("hello"), 3));
        std::thread::sleep(Duration::from_millis(600));
        assert_eq!(t.store.messages(&c).unwrap().pop().unwrap().status, "streaming", "承認前に進んだ");
        assert!(t.call("chat.approve", &json!({ "conversation_id": c, "approval_id": a.id, "key": "9" })).is_err());
        t.call("chat.approve", &json!({ "conversation_id": c, "approval_id": a.id, "key": key })).unwrap();
        let m = t.finish(&c);
        assert!(m.content.starts_with(want), "{}", m.content);
    }
}

#[test]
fn works_by_reading_the_screen_when_hooks_are_missing() {
    let t = setup(&[("MOCK_NO_HOOKS", "1")]);
    let c = t.conv();
    let m = t.ask(&c, "画面だけ\n2行目");
    assert_eq!(m.status, "done");
    assert!(m.content.starts_with("echo #1") && m.content.ends_with("2行目"), "{}", m.content);
    let m = t.ask(&c, "次 [limit:mock-a]");
    assert_eq!(m.provider, "mock-b", "{}", m.content);
    assert_eq!(t.state("mock-a"), "rate_limited");
}

#[test]
fn stop_interrupts_and_the_cli_stays() {
    let t = setup(&[]);
    let c = t.conv();
    // 渡す前に止めた依頼は、次の依頼と一緒に伝わる
    t.say(&c, "伝わる前に停止");
    t.call("chat.stop", &json!({ "conversation_id": c })).unwrap();
    assert_eq!(t.finish(&c).status, "stopped");
    t.say(&c, "[hang]");
    t.until("送信", || t.panes.list().iter().any(|p| t.panes.get(&p.id).unwrap().transcript().contains("[hang]")).then_some(()));
    std::thread::sleep(Duration::from_millis(900));
    t.call("chat.stop", &json!({ "conversation_id": c })).unwrap();
    assert_eq!(t.finish(&c).status, "stopped");
    let m = t.ask(&c, "続き");
    assert!(m.content.starts_with("echo #2"), "{}", m.content);
    assert!(t.panes.get(&t.panes.list()[0].id).unwrap().transcript().contains("伝わる前に停止"));
}

#[test]
fn pinned_service_asks_before_switching() {
    let t = setup(&[]);
    let c = t.conv();
    t.call("conversations.update", &json!({ "id": c, "provider": "mock-a" })).unwrap();
    let m = t.ask(&c, "[limit:mock-a]");
    assert_eq!(m.status, "needs_switch");
    t.call("chat.retry", &json!({ "message_id": m.id, "any_provider": true })).unwrap();
    assert_eq!(t.finish(&c).provider, "mock-b");
}

#[test]
fn explains_why_no_service_is_available() {
    let t = setup(&[]);
    let c = t.conv();
    let m = t.ask(&c, "[limit]");
    assert_eq!(m.status, "failed");
    assert!(m.content.contains("mock-a: 利用制限") && m.content.contains("mock-b: 利用制限"), "{}", m.content);
    let m = t.ask(&c, "もう一度");
    assert!(m.content.contains("分後"), "{}", m.content);
}

#[test]
fn routes_only_to_services_with_the_connector() {
    let t = setup(&[]);
    t.store.set_connector("mock-b", "slack", "connected", "").unwrap();
    let c = t.conv();
    t.call("chat.send", &json!({ "conversation_id": c, "text": "要約して", "connectors": ["slack"] })).unwrap();
    assert_eq!(t.finish(&c).provider, "mock-b");
    t.call("chat.send", &json!({ "conversation_id": c, "text": "要約して", "connectors": ["notion"] })).unwrap();
    let m = t.finish(&c);
    assert!(m.status == "failed" && m.content.contains("Notion に接続していません"), "{}", m.content);
    // 話題にしただけなら、使えるサービスを優先するだけ
    assert_eq!(t.ask(&t.conv(), "Slack の要約").provider, "mock-b");
    assert_eq!(t.ask(&t.conv(), "Notion とは").provider, "mock-a");
}

#[test]
fn resident_limit_and_resume() {
    let t = setup(&[]);
    let mut s = t.settings();
    s.max_resident = 1;
    t.update_settings(s).unwrap();
    let (a, b) = (t.conv(), t.conv());
    t.ask(&a, "a1");
    t.ask(&b, "b1");
    assert_eq!(t.conversation_panes().len(), 1);
    let m = t.ask(&a, "a2");
    assert_eq!(m.status, "done");
    assert!(!m.content.contains("これまでの会話"), "再開できるのに履歴を送り直した");
    let id = t.conversation_panes()[0]["id"].as_str().unwrap().to_string();
    assert!(t.panes.get(&id).unwrap().transcript().contains("resumed=true"));
}

#[test]
fn prewarmed_pane_is_used_and_terminal_turns_are_recorded() {
    let t = setup(&[]);
    let mut s = t.settings();
    s.prewarm = true;
    t.update_settings(s).unwrap();
    let warm = t.until("待機ペイン", || t.conversation_panes().into_iter().find(|p| p["provider"] == "mock-a").map(|p| p["id"].as_str().unwrap().to_string()));
    let c = t.conv();
    t.ask(&c, "一つ目");
    assert!(t.conversation_panes().iter().any(|p| p["id"] == json!(warm) && p["conversation_id"] == json!(c)));
    t.panes.get(&warm).unwrap().user_input("端末から\r".as_bytes()).unwrap();
    let ms = t.until("端末の記録", || Some(t.store.messages(&c).unwrap()).filter(|m| m.len() == 4));
    assert_eq!((ms[2].source.as_str(), ms[2].content.as_str()), ("terminal", "端末から"));
    assert!(ms[3].content.starts_with("echo #2"));
    let m = t.ask(&c, "三つ目");
    assert!(!m.content.contains("端末から"), "すでに伝わっている内容を送り直した: {}", m.content);
}

#[test]
fn terminal_answer_is_not_taken_for_the_waiting_chat() {
    let t = setup(&[]);
    let c = t.conv();
    t.ask(&c, "一つ目");
    let id = t.until("会話のペイン", || t.conversation_panes().into_iter().find(|p| p["conversation_id"] == json!(c)).map(|p| p["id"].as_str().unwrap().to_string()));
    let pane = t.panes.get(&id).unwrap();
    pane.user_input("端末から".as_bytes()).unwrap();
    t.say(&c, "チャットから");
    std::thread::sleep(Duration::from_millis(800));
    pane.user_input(b"\r").unwrap();
    let ms = t.until("両方の応答", || Some(t.store.messages(&c).unwrap()).filter(|m| m.len() == 6 && m.iter().all(|x| x.status == "done")));
    let said = |source: &str, text: &str| ms.iter().any(|m| m.role == "assistant" && m.source == source && m.content.ends_with(text));
    assert!(said("terminal", "端末から") && said("chat", "チャットから"), "{ms:#?}");
    let m = t.ask(&c, "三つ目");
    assert!(!m.content.contains("端末から"), "すでに伝わっている内容を送り直した: {}", m.content);
}

#[test]
fn attachments_are_checked_and_paths_survive() {
    let t = setup(&[]);
    let c = t.conv();
    let src = std::env::temp_dir().join(format!("会議 メモ {}.txt", &ac_core::new_id()[..6]));
    std::fs::write(&src, "本文").unwrap();
    let a = t.call("attachments.add", &json!({ "conversation_id": c, "path": src })).unwrap();
    assert!(t.call("attachments.add", &json!({ "conversation_id": c, "name": "a.exe", "data": "TVoAAA==" })).is_err());
    t.call("chat.send", &json!({ "conversation_id": c, "text": "読んで", "attachments": [a["id"]] })).unwrap();
    let m = t.finish(&c);
    assert!(m.content.contains(&format!("\"{}\"", a["path"].as_str().unwrap())), "{}", m.content);
    t.call("conversations.delete", &json!({ "id": c })).unwrap();
    assert!(!std::path::Path::new(a["path"].as_str().unwrap()).exists());
}

#[test]
fn attachment_folder_is_passed_only_when_needed() {
    let t = setup(&[]);
    let dir = std::env::temp_dir().join(format!("w{}", &ac_core::new_id()[..6]));
    std::fs::create_dir_all(&dir).unwrap();
    let c = t.call("conversations.create", &json!({ "cwd": dir })).unwrap()["id"].as_str().unwrap().to_string();
    let passed = || {
        let id = t.conversation_panes().into_iter().find(|p| p["conversation_id"] == json!(c) && p["alive"] == true).unwrap()["id"].as_str().unwrap().to_string();
        t.panes.get(&id).unwrap().spec().program.contains(&"--add-dir".to_string())
    };
    t.ask(&c, "添付なし");
    assert!(!passed());
    let a = t.call("attachments.add", &json!({ "conversation_id": c, "name": "a.txt", "data": "YQ==" })).unwrap();
    t.call("chat.send", &json!({ "conversation_id": c, "text": "添付あり", "attachments": [a["id"]] })).unwrap();
    assert_eq!(t.finish(&c).status, "done");
    assert!(passed());
}

/// 1 分かかるので分けて実行する。
#[test]
#[ignore]
fn silence_times_out_and_hands_over() {
    let t = setup(&[]);
    let mut s = t.settings();
    s.idle_timeout_min = 1;
    t.update_settings(s).unwrap();
    let c = t.conv();
    t.say(&c, "[hang:mock-a]");
    std::thread::sleep(Duration::from_secs(50));
    let m = t.finish(&c);
    assert_eq!((m.status.as_str(), m.provider.as_str()), ("done", "mock-b"));
}

// ---- ファイル経由のコマンド実行(FEAT-040) ----

impl T {
    fn commands(&self, change: Value) {
        let mut s = self.call("settings.get", &json!({})).unwrap();
        for (k, v) in change.as_object().unwrap() {
            s["commands"][k] = v.clone();
        }
        self.call("settings.set", &json!({ "settings": s })).unwrap();
    }
    fn handoff(&self) -> std::path::PathBuf {
        self.workspace().join(".handoff")
    }
    fn commands_on(&self, change: Value) {
        self.commands(json!({ "enabled": true }));
        self.commands(change);
        self.until("受付の開始", || self.handoff().join("GUIDE.md").exists().then_some(()));
    }
    fn put(&self, id: &str, kind: &str, fields: Value) {
        let mut v = fields;
        (v["id"], v["kind"]) = (id.into(), kind.into());
        std::fs::write(self.handoff().join("queue").join(format!("{id}.json")), v.to_string()).unwrap();
    }
    fn result(&self, id: &str) -> Value {
        let f = self.handoff().join("done").join(format!("{id}.result.json"));
        self.until(id, || serde_json::from_slice(&std::fs::read(&f).ok()?).ok())
    }
    fn request(&self, id: &str, kind: &str, fields: Value) -> Value {
        self.put(id, kind, fields);
        self.result(id)
    }
    fn screen_of(&self, c: &str) -> String {
        let p = self.conversation_panes().into_iter().find(|p| p["conversation_id"] == json!(c)).unwrap();
        self.panes.get(p["id"].as_str().unwrap()).unwrap().transcript()
    }
}

#[test]
fn commands_are_off_by_default_and_change_nothing() {
    let t = setup(&[]);
    assert!(!t.settings().commands.enabled);
    let c = t.conv();
    t.ask(&c, "x");
    assert!(!t.screen_of(&c).contains(" note") && !t.handoff().exists());
    std::fs::create_dir_all(t.handoff().join("queue")).unwrap();
    t.put("0001-a", "run", json!({ "script": "touch ran" }));
    std::thread::sleep(Duration::from_secs(1));
    assert!(t.handoff().join("queue/0001-a.json").exists() && !t.workspace().join("ran").exists() && !t.handoff().join("done").exists());
    // 別の仕組みのフォルダは、オンにしても使わない
    t.commands(json!({ "enabled": true }));
    let e = t.until("知らせ", || t.events.lock().unwrap().iter().find(|e| e["type"] == "commands").cloned());
    assert!(e["status"]["error"].as_str().unwrap().contains("別の仕組み") && t.handoff().join("queue/0001-a.json").exists());
}

#[test]
fn commands_keep_state_and_report_results() {
    let t = setup(&[]);
    t.commands_on(json!({}));
    std::fs::create_dir(t.workspace().join("sub dir")).unwrap();
    let r = t.request("0001-a", "run", json!({ "script": "echo 日本語; echo err >&2; cd 'sub dir'; export A='x y'\nB=1; exit 3\n" }));
    assert_eq!((&r["status"], &r["exit_code"], &r["stdout_tail"], &r["stderr_tail"]), (&json!("failed"), &json!(3), &json!("日本語\n"), &json!("err\n")), "{r}");
    assert!(r["cwd_after"].as_str().unwrap().ends_with("/sub dir"), "{r}");
    let r = t.request("0002-b", "run", json!({ "script": "echo \"$A|$B|${PWD##*/}|$CCWORK_REQUEST_ID\"" }));
    assert_eq!(r["stdout_tail"], "x y||sub dir|0002-b\n", "{r}");
    assert_eq!(std::fs::read_dir(t.handoff().join("active")).unwrap().count(), 0);
    assert_eq!(t.request("0003-c", "run", json!({ "script": "pwd", "cwd": ".." }))["status"], "rejected");
    assert_eq!(t.request("0004-d", "reset-shell", json!({}))["status"], "done");
    let r = t.request("0005-e", "run", json!({ "script": "echo \"[$A]${PWD##*/}\"" }));
    assert_eq!(r["stdout_tail"], "[]workspace\n", "{r}");
    let r = t.request("0006-f", "run", json!({ "script": "echo 途中; sleep 60 & wait", "timeout_sec": 1 }));
    assert_eq!((&r["status"], &r["exit_code"], &r["stdout_tail"]), (&json!("timeout"), &json!(124), &json!("途中\n")), "{r}");
    std::fs::write(t.handoff().join("queue/0007-g.json"), "{").unwrap();
    assert!(t.result("0007-g")["summary"].as_str().unwrap().contains("invalid JSON"));
    if cfg!(windows) {
        let r = t.request("0008-h", "run", json!({ "shell": "powershell", "script": "Set-Location 'sub dir'\nWrite-Output 日本語\ncmd /c exit 5" }));
        assert_eq!((&r["exit_code"], r["stdout_tail"].as_str().unwrap().trim()), (&json!(5), "日本語"), "{r}");
        let r = t.request("0009-i", "run", json!({ "shell": "powershell", "script": "(Get-Location).Path" }));
        assert!(r["stdout_tail"].as_str().unwrap().trim().ends_with("\\sub dir"), "{r}");
    } else {
        assert_eq!(t.request("0008-h", "run", json!({ "shell": "powershell", "script": "ls" }))["status"], "rejected");
    }
}

#[test]
fn commands_keep_order_run_in_parallel_and_stop() {
    let t = setup(&[]);
    t.commands_on(json!({}));
    let order = t.workspace().join("order");
    t.put("0001-a", "run", json!({ "script": "sleep 1.5; echo a >> order" }));
    t.put("0002-b", "run", json!({ "script": "echo b >> order" }));
    t.put("0003-c", "jobs", json!({}));
    t.result("0003-c");
    assert!(!order.exists());
    t.result("0002-b");
    assert_eq!(std::fs::read_to_string(&order).unwrap(), "a\nb\n");
    for (a, b) in [("4", "5"), ("5", "4")] {
        t.put(&format!("000{a}-p"), "run", json!({ "script": format!("touch m{a}; until [ -e m{b} ]; do sleep 0.05; done"), "parallel": true, "timeout_sec": 15 }));
    }
    assert_eq!((&t.result("0004-p")["status"], &t.result("0005-p")["status"]), (&json!("done"), &json!("done")));
    // オフにすると、裏で動かしたものも含めて止める
    t.put("0006-s", "run", json!({ "script": "touch started; while true; do date > alive; sleep 0.1; done & wait" }));
    t.until("開始", || t.workspace().join("alive").exists().then_some(()));
    t.commands(json!({ "enabled": false }));
    assert_eq!(t.result("0006-s")["status"], "error");
    std::thread::sleep(Duration::from_millis(500));
    let at = || std::fs::metadata(t.workspace().join("alive")).unwrap().modified().unwrap();
    let before = at();
    std::thread::sleep(Duration::from_secs(1));
    assert_eq!(before, at(), "止まっていない");
}

#[test]
fn commands_run_jobs_in_panes() {
    let t = setup(&[]);
    t.commands_on(json!({}));
    let out = |v: &Value| v["stdout_tail"].as_str().unwrap().to_string();
    assert_eq!(out(&t.request("0001-a", "jobs", json!({}))), "no jobs");
    let r = t.request("0002-b", "job", json!({ "name": "cat", "script": "echo 起動; while read -r x; do echo \"got $x\"; [ \"$x\" = end ] && exit 4; done" }));
    assert!(r["status"] == "done" && out(&r).contains("起動"), "{r}");
    assert_eq!(t.request("0003-c", "job", json!({ "name": "cat", "script": "ls" }))["status"], "failed");
    let r = t.request("0004-d", "keys", json!({ "name": "cat", "text": "hello", "enter": true }));
    assert!(out(&r).contains("got hello"), "{r}");
    assert!(out(&t.request("0005-e", "jobs", json!({}))).contains("cat\trunning"));
    t.request("0006-f", "keys", json!({ "name": "cat", "text": "end", "enter": true }));
    let r = t.request("0007-g", "screen", json!({ "name": "cat", "lines": 6 }));
    assert!(out(&r).contains("[job cat exited with code 4]") && out(&r).contains("got hello"), "{r}");
    assert!(out(&t.request("0008-h", "jobs", json!({}))).contains("exited(4)"));
    assert!(out(&t.request("0009-i", "kill", json!({ "name": "cat" }))).contains("got end"));
    assert!(out(&t.request("0010-j", "kill", json!({ "name": "cat" }))).contains("was not running"));
    t.request("0011-k", "job", json!({ "name": "loop", "script": "echo ready; sleep 600" }));
    let r = t.request("0012-l", "keys", json!({ "name": "loop", "keys": ["C-c"], "wait_ms": 2000 }));
    assert!(out(&r).contains("[job loop exited with code"), "{r}");
    t.request("0013-m", "job", json!({ "name": "other", "script": "sleep 600" }));
    t.commands(json!({ "enabled": false }));
    t.until("ジョブの終了", || t.panes.list().iter().all(|p| !p.id.starts_with("job-")).then_some(()));
}

#[test]
fn commands_belong_to_conversations_and_long_ones_are_told() {
    let t = setup(&[]);
    t.commands_on(json!({ "notify_after_sec": 1 }));
    let (a, b) = (t.conv(), t.conv());
    let ask = |c: &str, tag: &str, id: &str, script: &str| t.ask(c, &format!("{tag}[request] {}", json!({ "id": id, "kind": "run", "script": script }))).content;
    let m = ask(&a, "", "0001-a", "export WHO=a; echo ok");
    assert!(m.contains("write=allow") && m.contains("\"status\":\"done\"") && t.screen_of(&a).contains(" note"), "{m}");
    assert!(ask(&b, "", "0002-b", "echo \"[$WHO]\"").contains("[]"));
    assert!(ask(&a, "", "0003-c", "echo \"[$WHO]\"").contains("[a]"));
    ask(&b, "", "0004-d", "sleep 1.5");
    ask(&a, "[nowait] ", "0005-e", "sleep 1.5; exit 7");
    let told = |c: &str| t.store.messages(c).unwrap().into_iter().find(|m| m.role == "user" && m.content.starts_with("[dispatch]"));
    let m = t.until("知らせ", || told(&a));
    assert_eq!(m.content, "[dispatch] 0005-e finished: status=failed exit=7. Read .handoff/done/0005-e.result.json and continue.");
    std::thread::sleep(Duration::from_secs(1));
    assert!(told(&b).is_none(), "読み終えた結果を知らせた");
}

#[test]
fn commands_can_wait_for_the_user_and_be_delegated() {
    let t = setup(&[]);
    t.commands_on(json!({ "approve": true }));
    let c = t.conv();
    t.ask(&c, "x");
    for (id, key, status, ran) in [("0001-a", "1", "done", true), ("0002-b", "2", "rejected", false)] {
        t.put(id, "run", json!({ "script": format!("touch {id}") }));
        let a = t.until("承認", || t.approvals().pop());
        assert_eq!((a.conversation_id.as_str(), &a.input["script"]), (c.as_str(), &json!(format!("touch {id}"))));
        assert!(!t.workspace().join(id).exists());
        assert!(t.call("chat.approve", &json!({ "conversation_id": c, "approval_id": a.id, "key": "3" })).is_err());
        t.call("chat.approve", &json!({ "conversation_id": c, "approval_id": a.id, "key": key })).unwrap();
        assert_eq!(t.result(id)["status"], status);
        assert_eq!(t.workspace().join(id).exists(), ran);
    }
    t.commands(json!({ "approve": false }));
    let r = t.request("0003-c", "task", json!({ "task": "調べて", "timeout_sec": 30 }));
    assert!(r["status"] == "done" && r["summary"].as_str().unwrap().contains("調べて"), "{r}");
    let task = t.store.conversations().unwrap().into_iter().find(|c| c.title == "任された作業").unwrap();
    assert_eq!(task.provider, "mock-b");
    let m = t.ask(&task.id, &format!("[request] {}", json!({ "id": "0004-d", "kind": "task", "task": "y" })));
    assert!(m.content.contains("cannot delegate further"), "{}", m.content);
    assert_eq!(t.request("0005-e", "task", json!({ "task": "[limit:mock-b] だめ", "timeout_sec": 30 }))["status"], "failed");
}

// ---- 外部サービスの操作(FEAT-041) ----

impl T {
    fn services(&self, change: Value) {
        let mut s = self.call("settings.get", &json!({})).unwrap();
        for (k, v) in change.as_object().unwrap() {
            s["services"][k] = v.clone();
        }
        self.call("settings.set", &json!({ "settings": s })).unwrap();
    }
    /// 模擬の PowerShell とトークンを用意して、連携をオンにする。
    fn services_on(&self) {
        let dir = self.workspace().parent().unwrap().to_path_buf();
        let to = dir.join(format!("pwsh-mock{}", std::env::consts::EXE_SUFFIX));
        std::fs::copy(&self.settings().providers[0].command, &to).unwrap();
        self.call("services.token", &json!({ "service": "slack", "token": "xoxp-test" })).unwrap();
        self.services(json!({ "enabled": true, "slack": true, "pwsh": to }));
        self.until("受付の開始", || self.handoff().join("GUIDE.md").exists().then_some(()));
    }
    fn sent(&self) -> String {
        std::fs::read_to_string(self.workspace().parent().unwrap().join("sent.log")).unwrap_or_default()
    }
    fn answer(&self, id: &str, key: &str) -> ac_core::engine::Approval {
        let a = self.until("承認", || self.approvals().pop());
        self.call("chat.approve", &json!({ "conversation_id": a.conversation_id, "approval_id": a.id, "key": key })).unwrap();
        self.until(id, || self.approvals().iter().all(|x| x.id != a.id).then_some(()));
        a
    }
}

#[test]
fn services_work_without_commands_and_tell_what_is_missing() {
    let t = setup(&[]);
    assert!(!t.settings().services.enabled);
    assert!(t.call("services.token", &json!({ "service": "slack", "token": "xoxb-bot" })).is_err(), "ボット用のトークンは受け取らない");
    t.services_on();
    let c = t.conv();
    t.ask(&c, "x");
    assert!(t.screen_of(&c).contains(" note"), "案内が渡っていない");
    let guide = std::fs::read_to_string(t.handoff().join("GUIDE.md")).unwrap();
    assert!(guide.contains("Send-SlackMessage") && !guide.contains("npm test"), "{guide}");
    let r = t.request("0001-a", "run", json!({ "script": "touch ran" }));
    assert!(r["status"] == "rejected" && r["summary"].as_str().unwrap().contains("turned off"), "{r}");
    for (id, name, args, why) in [
        ("0002-b", "Remove-Item", json!({}), "unknown command"),
        ("0003-c", "Get-NotionPage", json!({ "Id": "x" }), "Notion is turned off"),
        ("0004-d", "Get-SlackMessage", json!("x"), "args must be"),
    ] {
        let r = t.request(id, "service", json!({ "command": name, "args": args }));
        assert!(r["status"] == "rejected" && r["summary"].as_str().unwrap().contains(why), "{r}");
    }
    let r = t.request("0005-e", "service", json!({ "command": "Get-SlackMessage", "args": { "Channel": "C1" } }));
    assert!(r["status"] == "done" && r["stdout_tail"].as_str().unwrap().contains("外部の文章"), "{r}");
    // トークンは、エラーに混ざっても外へ出さない
    t.call("services.token", &json!({ "service": "slack", "token": "xoxp-secret" })).unwrap();
    let r = t.request("0006-f", "service", json!({ "command": "Get-SlackMessage", "args": { "Channel": "C1" } }));
    assert!(r["status"] == "failed" && r["summary"] == "invalid_auth ***", "{r}");
    t.call("services.token", &json!({ "service": "slack", "token": "" })).unwrap();
    let r = t.request("0007-g", "service", json!({ "command": "Get-SlackMessage", "args": { "Channel": "C1" } }));
    assert!(r["summary"].as_str().unwrap().contains("トークンが設定されていません"), "{r}");
    assert!(!t.store.audit_list(200).unwrap().iter().any(|a| a.to_string().contains("xoxp-")));
    // コマンド実行もオンにすると、案内が両方になる
    t.commands(json!({ "enabled": true }));
    t.until("案内", || std::fs::read_to_string(t.handoff().join("GUIDE.md")).ok().filter(|g| g.contains("npm test") && g.contains("Send-SlackMessage") && g.contains("pwsh")));
}

#[test]
fn connecting_keeps_only_tokens_that_work() {
    let t = setup(&[]);
    t.services_on();
    let connect = |token: &str| t.call("services.connect", &json!({ "service": "slack", "token": token }));
    let status = || t.call("services.status", &json!({})).unwrap();
    assert!(connect("xoxb-bot").is_err() && connect("xoxp-wrong").unwrap_err().to_string().contains("invalid_auth ***"));
    assert_eq!(status()["accounts"]["slack"], "");
    // 前のトークンは残っている
    assert_eq!(t.call("services.test", &json!({ "service": "slack" })).unwrap()["account"], "taro @ Example");
    connect("xoxp-test").unwrap();
    assert_eq!((&status()["accounts"]["slack"], &status()["tokens"]["slack"]), (&json!("taro @ Example"), &json!(true)));
    t.call("services.token", &json!({ "service": "slack", "token": "" })).unwrap();
    assert_eq!((&status()["accounts"]["slack"], &status()["tokens"]["slack"]), (&json!(""), &json!(false)));
    // 道具の導入は、オフの間とコマンドからは始められない
    t.services(json!({ "enabled": false }));
    assert!(t.call("services.setup", &json!({ "service": "slack" })).is_err());
    for op in ["services.setup", "services.connect", "services.tools.remove", "services.token"] {
        assert!(t.call_from_cli(op, &json!({ "service": "slack" })).unwrap_err().to_string().contains("使えません"), "{op}");
    }
}

/// 公式の配布元から実際に取り込む(約 350MB)。環境変数 AC_TEST_SETUP があるときだけ。
#[test]
fn installs_the_tools_and_uses_them() {
    if !cfg!(windows) || std::env::var("AC_TEST_SETUP").is_err() {
        return eprintln!("AC_TEST_SETUP がないので省略");
    }
    // PATH に PowerShell 7 がある端末でも、入れたものを使わせる
    let t = setup(&[]);
    t.services(json!({ "enabled": true, "notion": true }));
    let status = || t.call("services.status", &json!({})).unwrap();
    let wait = |what: &str, limit: u64, f: &dyn Fn(&Value) -> bool| {
        let end = Instant::now() + Duration::from_secs(limit);
        loop {
            let s = status();
            if f(&s) {
                return s;
            }
            assert!(Instant::now() < end, "{what}: {s}");
            std::thread::sleep(Duration::from_millis(100));
        }
    };
    let names: Vec<Value> = status()["missing"]["notion"].as_array().unwrap().iter().map(|x| x["name"].clone()).collect();
    assert_eq!(names, ["dotnet", "pwsh", "ntn"]);
    t.call("services.setup", &json!({ "service": "notion" })).unwrap();
    assert!(t.call("services.setup", &json!({ "service": "slack" })).is_err(), "同時に 2 つ始まった");
    // 途中で止め、もう一度始めると終わる
    wait("取得の開始", 60, &|s| s["setup"]["tools"][0]["done"].as_i64() > Some(0));
    t.call("services.setup.stop", &json!({})).unwrap();
    let s = wait("停止", 20, &|s| s["setup"]["running"] == false);
    assert_eq!((&s["setup"]["error"], s["missing"]["notion"].as_array().unwrap().len()), (&json!("止めました"), 3));
    t.call("services.setup", &json!({ "service": "notion" })).unwrap();
    let s = wait("導入", 400, &|s| s["setup"]["running"] == false);
    assert!(s["setup"]["error"] == "" && s["missing"]["notion"] == json!([]) && s["pwsh"].as_str().unwrap().contains(".store"), "{s}");
    // 入れた PowerShell と ntn で、本物の相手に断られるところまで進む
    let e = t.call("services.connect", &json!({ "service": "notion", "token": "ntn_invalid" })).unwrap_err().to_string();
    assert!(e.contains("API token is invalid"), "{e}");
    // run とジョブからも使える。起動の間だけ向け直した場所は、スクリプトには見えない
    t.commands_on(json!({}));
    let script = "\"$($PSVersionTable.PSVersion)|$env:ProgramData|日本語\"; try { Search-Notion x } catch { \"$_\" }";
    let want = format!("7.6.11|{}|日本語", std::env::var("ProgramData").unwrap());
    let r = t.request("0001-a", "run", json!({ "shell": "pwsh", "script": script, "timeout_sec": 60 }));
    let out = r["stdout_tail"].as_str().unwrap();
    assert!(r["status"] == "done" && out.contains(&want) && out.contains("トークンが設定されていません"), "{r}");
    t.request("0002-b", "job", json!({ "shell": "pwsh", "name": "ps", "script": "\"$env:ProgramData\"; Read-Host" }));
    std::thread::sleep(Duration::from_secs(5));
    let r = t.request("0003-c", "screen", json!({ "name": "ps" }));
    assert!(r["stdout_tail"].as_str().unwrap().contains(&std::env::var("ProgramData").unwrap()), "{r}");
    t.request("0004-d", "kill", json!({ "name": "ps" }));
    t.call("services.tools.remove", &json!({})).unwrap();
    assert_eq!(status()["missing"]["notion"].as_array().unwrap().len(), 3);
}

/// 状態を見せるだけでは PowerShell を起動しない。オフの間は探しもしない。
#[test]
fn looking_at_the_status_never_starts_powershell() {
    let t = setup(&[]);
    let dir = t.workspace().parent().unwrap().join("tools/pwsh-7.6.11");
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::copy(&t.settings().providers[0].command, dir.join(format!("pwsh{}", std::env::consts::EXE_SUFFIX))).unwrap();
    let see = || {
        let a = t.call("bootstrap", &json!({})).unwrap()["services"].take();
        assert_eq!(a, t.call("services.status", &json!({})).unwrap());
        assert!(!dir.join("started.log").exists(), "PowerShell を起動した");
        a
    };
    let off = see();
    assert!(off["pwsh"] == "" && off["error"] == "", "{off}");
    assert!(!t.workspace().parent().unwrap().join("services").exists(), "オフなのに用意した");
    t.services(json!({ "enabled": true, "slack": true }));
    assert!(see()["pwsh"].as_str().unwrap().starts_with("版は使うとき"));
    let deps = |v: &str| std::fs::write(dir.join("pwsh.deps.json"), json!({ "libraries": { "pwsh/1": {}, format!("Microsoft.PowerShell.SDK/{v}"): {} } }).to_string()).unwrap();
    deps("7.6.12");
    assert!(see()["pwsh"].as_str().unwrap().starts_with("PowerShell 7.6.12("));
    deps("7.4.1");
    // PATH に別の PowerShell 7 がある端末では、そちらが使われる
    let old = see();
    assert!(old["error"].as_str().unwrap().contains("7.4.1") || old["pwsh"] != "", "{old}");
}

#[test]
fn service_writes_send_only_what_the_user_approved() {
    let t = setup(&[]);
    t.services_on();
    let c = t.conv();
    t.ask(&c, "x");
    let args = json!({ "Channel": "#general", "Text": "本文\n\"全文\" 😀" });
    t.put("0001-a", "service", json!({ "command": "Send-SlackMessage", "args": args }));
    let a = t.until("承認", || t.approvals().pop());
    assert_eq!((a.conversation_id.as_str(), &a.input["アカウント"], &a.input["宛先"], &a.input["Text"]), (c.as_str(), &json!("taro @ Example"), &json!("#general"), &args["Text"]));
    // 承認の前には送らず、待っている間に依頼ファイルが変わっても影響しない
    assert_eq!(t.sent(), "");
    std::fs::write(t.handoff().join("active/0001-a.json"), "{}").unwrap();
    t.answer("0001-a", "1");
    assert_eq!(t.result("0001-a")["status"], "done");
    assert_eq!(t.sent().trim(), format!("Send-SlackMessage {}", json!({ "Channel": "C0000001", "Text": args["Text"] })));
    t.put("0002-b", "service", json!({ "command": "Send-SlackMessage", "args": args }));
    t.answer("0002-b", "2");
    assert_eq!(t.result("0002-b")["status"], "rejected");
    assert_eq!(t.sent().lines().count(), 1);
    t.put("0003-c", "service", json!({ "command": "Send-SlackMessage", "args": { "Channel": "C1", "Text": "lost" } }));
    t.answer("0003-c", "1");
    assert_eq!(t.result("0003-c")["status"], "unknown");
    // オフにすると、待っている承認も終わる
    t.put("0004-d", "service", json!({ "command": "Send-SlackMessage", "args": args }));
    t.until("承認", || t.approvals().pop());
    t.services(json!({ "enabled": false }));
    t.until("終了", || t.approvals().is_empty().then_some(()));
    assert_eq!(t.result("0004-d")["status"], "rejected");
    assert_eq!(t.sent().lines().count(), 2);
}

#[test]
fn commands_need_approval_after_reading_outside_text() {
    let t = setup(&[]);
    t.commands_on(json!({}));
    t.services_on();
    let c = t.conv();
    t.ask(&c, "x");
    assert_eq!(t.request("0001-a", "run", json!({ "script": "echo a" }))["status"], "done");
    // 読めなかったときは、何も変わらない
    let read = || json!({ "command": "Get-SlackMessage", "args": { "Channel": "C1" } });
    t.call("services.token", &json!({ "service": "slack", "token": "xoxp-bad" })).unwrap();
    assert_eq!(t.request("0011-x", "service", read())["status"], "failed");
    assert_eq!(t.request("0012-y", "run", json!({ "script": "echo a" }))["status"], "done");
    t.call("services.token", &json!({ "service": "slack", "token": "xoxp-test" })).unwrap();
    assert_eq!(t.request("0002-b", "service", read())["status"], "done");
    t.put("0003-c", "run", json!({ "script": "touch ran" }));
    let a = t.until("承認", || t.approvals().pop());
    assert!(a.input["script"] == "touch ran" && !t.workspace().join("ran").exists());
    t.answer("0003-c", "2");
    assert_eq!(t.result("0003-c")["status"], "rejected");
    // 読んでいない会話には影響しない
    let other = t.conv();
    t.ask(&other, "y");
    assert_eq!(t.request("0004-d", "run", json!({ "script": "echo b" }))["status"], "done");
}

/// 本物の PowerShell 7 が要る。環境変数 AC_TEST_PWSH で場所を渡す。
#[test]
fn pwsh_scripts_use_services_through_the_app() {
    let Ok(real) = std::env::var("AC_TEST_PWSH") else { return eprintln!("AC_TEST_PWSH がないので省略") };
    let t = setup(&[("AC_TEST_PWSH", &real)]);
    t.commands_on(json!({}));
    t.services_on();
    let c = t.conv();
    t.ask(&c, "x");
    let r = t.request("0001-a", "run", json!({ "shell": "pwsh", "script": "\"$($PSVersionTable.PSVersion.Major) 日本語 😀\"\n(Get-SlackMessage -Channel C9).Text\nmkdir sub | Out-Null; cd sub", "timeout_sec": 60 }));
    assert!(r["status"] == "done" && r["stdout_tail"].as_str().unwrap().contains("7 日本語 😀") && r["stdout_tail"].as_str().unwrap().contains("外部の文章") && r["cwd_after"].as_str().unwrap().ends_with("sub"), "{r}");
    // 読んだ後なので run も確認する。中の書き込みは別に確認し、その間は制限時間に数えない
    t.put("0002-b", "run", json!({ "shell": "pwsh", "script": "(Send-SlackMessage C9 '本文').Time\nSend-SlackMessage C9 '断る分'", "timeout_sec": 12 }));
    assert_eq!(t.answer("0002-b", "1").tool, "コマンドの実行");
    t.until("書き込みの承認", || t.approvals().pop());
    std::thread::sleep(Duration::from_secs(13));
    assert_eq!(t.answer("0002-b", "1").tool, "Slackへの書き込み");
    t.answer("0002-b", "2");
    let r = t.result("0002-b");
    assert!(r["status"] == "failed" && r["stdout_tail"].as_str().unwrap().contains("1.2") && r["stderr_tail"].as_str().unwrap().contains("not approved"), "{r}");
    assert_eq!(t.sent().lines().count(), 1);
}
