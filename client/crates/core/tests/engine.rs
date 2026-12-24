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
