use ac_core::store::Store;

fn dir(name: &str) -> std::path::PathBuf {
    let d = std::env::temp_dir().join(format!("ac-store-{}-{name}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d
}

#[test]
fn searches_short_and_long_japanese() {
    let s = Store::open(&dir("search").join("a.db")).unwrap();
    let c = s.create_conversation("題名だけの会話", "").unwrap();
    let m = s.add_message(&c.id, "user", "週次の会議メモを Notion に書いて 100%", "done", "", "", "", "chat").unwrap();
    s.add_message(&c.id, "assistant", "別の内容", "done", "claude", "", "", "chat").unwrap();
    for q in ["会議", "会", "会議メモ", "notion", "Notion 会議", "100%", "\"メモを"] {
        let hits = s.search(q, 10).unwrap();
        let want = !q.starts_with('"');
        assert_eq!(hits.iter().any(|h| h.message_id == m.id), want, "{q}: {hits:?}");
    }
    assert!(s.search("存在しない語", 10).unwrap().is_empty());
    assert_eq!(s.search("題名", 10).unwrap()[0].conversation_id, c.id);
    // 更新と削除が索引にも反映される
    s.finish_message(&m.id, "書き換え後", "done", "", "", "").unwrap();
    assert!(s.search("会議メモ", 10).unwrap().is_empty());
    assert_eq!(s.search("書き換え", 10).unwrap().len(), 1);
    s.delete_conversation(&c.id).unwrap();
    assert!(s.search("書き換え", 10).unwrap().is_empty());
}

#[test]
fn survives_reopen_and_refuses_newer_data() {
    let p = dir("ver").join("a.db");
    let c = {
        let s = Store::open(&p).unwrap();
        let c = s.create_conversation("t", "").unwrap();
        s.add_message(&c.id, "assistant", "途中", "streaming", "", "", "", "chat").unwrap();
        c
    };
    let s = Store::open(&p).unwrap();
    assert_eq!(s.messages(&c.id).unwrap()[0].status, "stopped");
    drop(s);
    rusqlite::Connection::open(&p).unwrap().pragma_update(None, "user_version", 99).unwrap();
    assert!(Store::open(&p).is_err());
}

/// 書き込み中にプロセスごと落とし、DB が壊れないことを確かめる。
#[test]
fn survives_a_killed_writer() {
    let p = dir("kill").join("a.db");
    if let Ok(path) = std::env::var("AC_KILL_DB") {
        let s = Store::open(path.as_ref()).unwrap();
        let c = s.create_conversation("k", "").unwrap();
        loop {
            s.add_message(&c.id, "user", &"本文".repeat(500), "done", "", "", "", "chat").unwrap();
        }
    }
    Store::open(&p).unwrap();
    let mut child = std::process::Command::new(std::env::current_exe().unwrap()).arg("survives_a_killed_writer").env("AC_KILL_DB", &p).spawn().unwrap();
    std::thread::sleep(std::time::Duration::from_millis(1200));
    child.kill().unwrap();
    child.wait().unwrap();
    let db = rusqlite::Connection::open(&p).unwrap();
    let ok: String = db.query_row("PRAGMA integrity_check", [], |r| r.get(0)).unwrap();
    let n: i64 = db.query_row("SELECT count(*) FROM messages", [], |r| r.get(0)).unwrap();
    assert_eq!(ok, "ok");
    assert!(n > 0);
    drop(db);
    assert!(!Store::open(&p).unwrap().search("本文本", 5).unwrap().is_empty());
}
