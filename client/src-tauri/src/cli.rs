//! 動いている本体(窓版か serve)を操作するコマンド。人と、ほかの AI エージェントの両方が使う。
use ac_session::ipc::{call, load_endpoint, Endpoint, Request};
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::time::{Duration, Instant};

pub const COMMANDS: &[&str] = &["status", "ask", "wait", "stop", "retry", "chats", "show", "approvals", "approve", "config", "mcp", "login", "screen", "close"];

const FAILED: i32 = 1;
const USAGE: i32 = 2;
const NOT_RUNNING: i32 = 3;
const NEEDS_USER: i32 = 4;
const TIMED_OUT: i32 = 5;

struct Fail(i32, String);
type R<T> = Result<T, Fail>;

fn usage<T>(m: impl Into<String>) -> R<T> {
    Err(Fail(USAGE, m.into()))
}
fn failed<T>(m: impl Into<String>) -> R<T> {
    Err(Fail(FAILED, m.into()))
}

/// 引数を、値を取る指定・取らない指定・残りに分ける。
#[derive(Default)]
struct Args {
    rest: Vec<String>,
    values: Vec<(String, String)>,
    flags: Vec<String>,
}

impl Args {
    fn parse(args: &[String], with_value: &[&str], flags: &[&str]) -> R<Args> {
        let mut a = Args::default();
        let mut it = args.iter();
        while let Some(x) = it.next() {
            if x == "--" {
                a.rest.extend(it.by_ref().cloned());
            } else if x == "--json" || flags.contains(&x.as_str()) {
                a.flags.push(x.clone());
            } else if with_value.contains(&x.as_str()) {
                let Some(v) = it.next() else { return usage(format!("{x} の値がありません")) };
                a.values.push((x.clone(), v.clone()));
            } else if x.starts_with("--") {
                return usage(format!("知らない指定です: {x}"));
            } else {
                a.rest.push(x.clone());
            }
        }
        Ok(a)
    }
    fn has(&self, k: &str) -> bool {
        self.flags.iter().any(|f| f == k)
    }
    fn get(&self, k: &str) -> Option<&str> {
        self.values.iter().rfind(|(n, _)| n == k).map(|(_, v)| v.as_str())
    }
    fn exactly<const N: usize>(&self, what: &str) -> R<[&str; N]> {
        let v: Vec<&str> = self.rest.iter().map(String::as_str).collect();
        v.try_into().or_else(|_| usage(format!("使い方: app-connector {what}")))
    }
    fn timeout(&self) -> R<Option<Duration>> {
        match self.get("--timeout").map(str::parse::<u64>) {
            None => Ok(None),
            Some(Ok(s)) => Ok(Some(Duration::from_secs(s))),
            Some(Err(_)) => usage("--timeout は秒数で指定してください"),
        }
    }
}

struct App(Endpoint);

impl App {
    fn connect() -> R<App> {
        let down = |_| Fail(NOT_RUNNING, "app-connector が動いていません。アプリを開くか、app-connector serve で起動してください".into());
        let ep = load_endpoint(&crate::data_dir()).map_err(down)?;
        call(&ep, Request::Ping).map_err(down)?;
        Ok(App(ep))
    }
    fn rpc(&self, name: &str, args: Value) -> R<Value> {
        match call(&self.0, Request::Rpc { name: name.into(), args }) {
            Ok(r) if r.ok => Ok(r.data),
            Ok(r) => failed(r.data.as_str().unwrap_or("失敗しました")),
            Err(e) => Err(Fail(NOT_RUNNING, format!("{e:#}"))),
        }
    }
    fn pane(&self, key: &str) -> R<String> {
        let list = self.rpc("panes.list", json!({}))?;
        pick("端末", key, list.as_array().into_iter().flatten().map(|p| text(p, "id")))
    }
    /// 会話を ID の先頭か last で選ぶ。
    fn chat(&self, key: &str) -> R<String> {
        let list = self.rpc("conversations.list", json!({}))?;
        let list = list.as_array().cloned().unwrap_or_default();
        if key == "last" {
            let c = list.iter().max_by_key(|c| c["updated_at"].as_i64());
            return c.map(|c| text(c, "id")).ok_or(Fail(FAILED, "会話がありません".into()));
        }
        pick("会話", key, list.iter().map(|c| text(c, "id")))
    }
}

fn text(v: &Value, k: &str) -> String {
    v[k].as_str().unwrap_or_default().into()
}

fn short(id: &str) -> &str {
    id.get(..8).unwrap_or(id)
}

fn pick(what: &str, key: &str, ids: impl Iterator<Item = String>) -> R<String> {
    let mut hits: Vec<String> = ids.filter(|i| !key.is_empty() && i.starts_with(key)).collect();
    match hits.len() {
        1 => Ok(hits.remove(0)),
        0 => failed(format!("「{key}」という{what}はありません")),
        _ => failed(format!("「{key}」に当てはまる{what}が複数あります")),
    }
}

fn stdin_text() -> R<String> {
    let mut b = Vec::new();
    std::io::stdin().read_to_end(&mut b).or_else(|e| failed(e.to_string()))?;
    let Ok(s) = String::from_utf8(b) else { return usage("標準入力は UTF-8 で渡してください") };
    Ok(s.trim_start_matches('\u{feff}').trim_end().into())
}

/// 相手が読むのをやめても、パニックにしない。
fn out(s: &str) {
    let mut o = std::io::stdout();
    let _ = writeln!(o, "{s}");
    let _ = o.flush();
}
fn out_json(v: &Value) {
    out(&serde_json::to_string_pretty(v).unwrap_or_default());
}

/// 相対パスは、本体ではなくコマンドを打った場所から読む。
fn absolute(p: &str) -> R<String> {
    std::path::absolute(p).map(|p| p.to_string_lossy().into_owned()).or_else(|e| failed(format!("{p}: {e}")))
}

pub fn run(args: &[String]) -> i32 {
    match dispatch(&args[0], &args[1..]) {
        Ok(code) => code,
        Err(Fail(code, m)) => {
            if args.iter().any(|a| a == "--json") {
                out_json(&json!({ "status": "error", "exit_code": code, "error": m }));
            } else {
                eprintln!("{m}");
            }
            code
        }
    }
}

fn dispatch(name: &str, args: &[String]) -> R<i32> {
    match name {
        "status" => status(args),
        "ask" => ask(args),
        "wait" => {
            let a = Args::parse(args, &["--timeout"], &[])?;
            let [c] = a.exactly("wait <会話>")?;
            let timeout = a.timeout()?;
            let app = App::connect()?;
            let id = app.chat(c)?;
            wait(&app, &id, timeout, a.has("--json"))
        }
        "stop" => {
            let a = Args::parse(args, &[], &[])?;
            let [c] = a.exactly("stop <会話>")?;
            let app = App::connect()?;
            let id = app.chat(c)?;
            app.rpc("chat.stop", json!({ "conversation_id": id }))?;
            // 止まるのを見届ける。止めた結果は失敗ではない
            match wait(&app, &id, Some(Duration::from_secs(30)), a.has("--json"))? {
                FAILED => Ok(0),
                c => Ok(c),
            }
        }
        "retry" => {
            let a = Args::parse(args, &["--timeout"], &["--any", "--no-wait"])?;
            let [c] = a.exactly("retry <会話>")?;
            let timeout = a.timeout()?;
            let app = App::connect()?;
            let id = app.chat(c)?;
            let m = app.rpc("chat.state", json!({ "conversation_id": id }))?["message"]["id"].clone();
            if m.is_null() {
                return failed("もう一度送る依頼がありません");
            }
            app.rpc("chat.retry", json!({ "message_id": m, "conversation_id": id, "any_provider": a.has("--any") }))?;
            sent(&app, &id, &a, timeout)
        }
        "chats" => chats(args),
        "show" => {
            let a = Args::parse(args, &[], &[])?;
            let [c] = a.exactly("show <会話>")?;
            let app = App::connect()?;
            let v = app.rpc("conversations.get", json!({ "id": app.chat(c)? }))?;
            if a.has("--json") {
                out_json(&v);
                return Ok(0);
            }
            out(&format!("# {}", text(&v["conversation"], "title")));
            for m in v["messages"].as_array().into_iter().flatten() {
                let who = if m["role"] == "user" { "利用者".into() } else { format!("{} [{}]", text(m, "provider"), text(m, "status")) };
                out(&format!("\n## {who}\n\n{}", text(m, "content")));
            }
            Ok(0)
        }
        "approvals" => {
            let a = Args::parse(args, &[], &[])?;
            let [] = a.exactly("approvals")?;
            let v = App::connect()?.rpc("bootstrap", json!({}))?["approvals"].take();
            if a.has("--json") {
                out_json(&v);
                return Ok(0);
            }
            for p in v.as_array().into_iter().flatten() {
                out(&approval_text(p));
            }
            if v.as_array().is_none_or(Vec::is_empty) {
                out("承認待ちはありません");
            }
            Ok(0)
        }
        "approve" => {
            let a = Args::parse(args, &[], &[])?;
            let [id, key] = a.exactly("approve <承認ID> <番号>")?;
            let app = App::connect()?;
            let list = app.rpc("bootstrap", json!({}))?["approvals"].take();
            let list = list.as_array().cloned().unwrap_or_default();
            let id = pick("承認待ち", id, list.iter().map(|p| text(p, "id")))?;
            let conv = list.iter().find(|p| p["id"] == json!(id)).map(|p| text(p, "conversation_id")).unwrap_or_default();
            app.rpc("chat.approve", json!({ "conversation_id": conv, "approval_id": id, "key": key }))?;
            if a.has("--json") {
                out_json(&json!({ "status": "answered", "conversation_id": conv }));
            } else {
                out(&format!("答えました。結果は app-connector wait {} で待てます", short(&conv)));
            }
            Ok(0)
        }
        "config" => config(args),
        "mcp" => {
            let a = Args::parse(args, &[], &[])?;
            let v: Vec<&str> = a.rest.iter().map(String::as_str).collect();
            let (op, p, n, t) = match v[..] {
                ["add", p, n, ref t @ ..] if !t.is_empty() => ("mcp.add", p, n, t.join(" ")),
                ["remove", p, n] => ("mcp.remove", p, n, String::new()),
                _ => return usage("使い方: app-connector mcp add <サービス> <名前> <URL|コマンド> / mcp remove <サービス> <名前>"),
            };
            opened(&App::connect()?.rpc(op, json!({ "provider": p, "name": n, "target": t }))?, a.has("--json"))
        }
        "login" => {
            let a = Args::parse(args, &[], &[])?;
            let [p] = a.exactly("login <サービス>")?;
            opened(&App::connect()?.rpc("providers.login", json!({ "id": p }))?, a.has("--json"))
        }
        "screen" => {
            let a = Args::parse(args, &[], &[])?;
            let [p] = a.exactly("screen <端末>")?;
            let app = App::connect()?;
            let v = app.rpc("panes.screen", json!({ "id": app.pane(p)? }))?;
            if a.has("--json") {
                out_json(&v);
            } else {
                out(text(&v, "screen").trim_end());
            }
            Ok(0)
        }
        "close" => {
            let a = Args::parse(args, &[], &[])?;
            let [p] = a.exactly("close <端末>")?;
            let app = App::connect()?;
            app.rpc("panes.close", json!({ "id": app.pane(p)? }))?;
            if a.has("--json") {
                out_json(&json!({ "status": "closed" }));
            }
            Ok(0)
        }
        _ => usage(format!("知らないコマンドです: {name}")),
    }
}

/// 利用者が続きを操作する端末を案内する。
fn opened(v: &Value, json: bool) -> R<i32> {
    if json {
        out_json(v);
    } else {
        out(&format!("端末を開き、「{}」を入力しました。続きは次のコマンドで操作してください:\n  app-connector attach {}", text(v, "command"), text(v, "pane_id")));
    }
    Ok(0)
}

fn approval_text(p: &Value) -> String {
    let id = text(p, "id");
    let mut s = format!("承認待ち {}  会話 {}  {} {}\n", short(&id), short(&text(p, "conversation_id")), text(p, "provider"), text(p, "tool"));
    if !p["input"].is_null() {
        s += &format!("{}\n", serde_json::to_string_pretty(&p["input"]).unwrap_or_default());
    }
    s += &format!("{}\n", text(p, "question"));
    let options = p["options"].as_array().cloned().unwrap_or_default();
    for o in &options {
        s += &format!("  {}. {}\n", o[0].as_str().unwrap_or_default(), o[1].as_str().unwrap_or_default());
    }
    s += &if options.is_empty() {
        format!("選択肢を読み取れません。app-connector attach {} で操作してください", text(p, "pane_id"))
    } else {
        format!("答えるには: app-connector approve {} <番号>", short(&id))
    };
    s
}

fn status(args: &[String]) -> R<i32> {
    let a = Args::parse(args, &["--reset"], &["--refresh"])?;
    let [] = a.exactly("status")?;
    let app = App::connect()?;
    if let Some(p) = a.get("--reset") {
        app.rpc("providers.reset", json!({ "id": p }))?;
    }
    if a.has("--refresh") {
        app.rpc("providers.refresh", json!({}))?;
    }
    let b = app.rpc("bootstrap", json!({}))?;
    if a.has("--json") {
        out_json(&json!({ "version": b["version"], "providers": b["providers"], "running": b["running"], "approvals": b["approvals"], "catalog": b["catalog"], "workspace": b["workspace"] }));
        return Ok(0);
    }
    for p in b["providers"].as_array().into_iter().flatten() {
        let line = [text(p, "id"), text(p, "state"), text(p, "version"), text(p, "reason")].into_iter().filter(|s| !s.is_empty()).collect::<Vec<_>>();
        out(&line.join("\t"));
    }
    for c in b["running"].as_array().into_iter().flatten() {
        out(&format!("応答中の会話 {}", short(c.as_str().unwrap_or_default())));
    }
    for p in b["approvals"].as_array().into_iter().flatten() {
        out(&approval_text(p));
    }
    Ok(0)
}

fn chats(args: &[String]) -> R<i32> {
    let a = Args::parse(args, &["--search"], &[])?;
    let [] = a.exactly("chats [--search <語>]")?;
    let app = App::connect()?;
    let (v, id) = match a.get("--search") {
        Some(q) => (app.rpc("conversations.search", json!({ "query": q }))?, "conversation_id"),
        None => (app.rpc("conversations.list", json!({}))?, "id"),
    };
    if a.has("--json") {
        out_json(&v);
        return Ok(0);
    }
    for c in v.as_array().into_iter().flatten() {
        out(format!("{}\t{}\t{}", short(&text(c, id)), text(c, "title"), text(c, "snippet").replace('\n', " ")).trim_end());
    }
    Ok(0)
}

fn ask(args: &[String]) -> R<i32> {
    let a = Args::parse(args, &["--chat", "--service", "--model", "--effort", "--cwd", "--file", "--timeout"], &["--no-wait"])?;
    let timeout = a.timeout()?;
    // 本体がないと分かるまで標準入力を待たせない
    let app = App::connect()?;
    let prompt = if a.rest.is_empty() || a.rest == ["-"] { stdin_text()? } else { a.rest.join(" ") };
    let files: Vec<String> = a.values.iter().filter(|(k, _)| k == "--file").map(|(_, v)| absolute(v)).collect::<R<_>>()?;
    if prompt.trim().is_empty() && files.is_empty() {
        return usage("依頼文がありません");
    }
    let id = match a.get("--chat") {
        Some(k) => app.chat(k)?,
        None => text(&app.rpc("conversations.create", json!({}))?, "id"),
    };
    let mut set = json!({ "id": id });
    for (k, n) in [("--service", "provider"), ("--model", "model"), ("--effort", "effort")] {
        if let Some(v) = a.get(k) {
            set[n] = v.into();
        }
    }
    if let Some(d) = a.get("--cwd") {
        set["cwd"] = absolute(d)?.into();
    }
    if set.as_object().is_some_and(|o| o.len() > 1) {
        app.rpc("conversations.update", set)?;
    }
    let mut attached = vec![];
    for f in files {
        attached.push(app.rpc("attachments.add", json!({ "conversation_id": id, "path": f }))?["id"].clone());
    }
    app.rpc("chat.send", json!({ "conversation_id": id, "text": prompt, "attachments": attached }))?;
    sent(&app, &id, &a, timeout)
}

fn sent(app: &App, id: &str, a: &Args, timeout: Option<Duration>) -> R<i32> {
    if !a.has("--no-wait") {
        return wait(app, id, timeout, a.has("--json"));
    }
    if a.has("--json") {
        out_json(&json!({ "status": "running", "conversation_id": id }));
    } else {
        out(&format!("送りました。会話 {}", short(id)));
    }
    Ok(0)
}

/// 応答が終わるか、利用者の操作が必要になるまで待つ。
fn wait(app: &App, id: &str, timeout: Option<Duration>, json: bool) -> R<i32> {
    let start = Instant::now();
    let (s, status, code) = loop {
        let s = app.rpc("chat.state", json!({ "conversation_id": id }))?;
        if !s["running"].as_bool().unwrap_or(false) {
            if s["message"].is_null() {
                return failed("この会話にはまだ依頼がありません");
            }
            let st = text(&s["message"], "status");
            let code = if st == "done" { 0 } else { FAILED };
            break (s, st, code);
        }
        if !s["approval"].is_null() {
            break (s, "approval_required".into(), NEEDS_USER);
        }
        if !s["attention"].is_null() {
            break (s, "attention_required".into(), NEEDS_USER);
        }
        if timeout.is_some_and(|t| start.elapsed() >= t) {
            break (s, "running".into(), TIMED_OUT);
        }
        std::thread::sleep(Duration::from_millis(300));
    };
    let m = &s["message"];
    if json {
        out_json(&json!({
            "status": status, "exit_code": code, "conversation_id": id, "text": m["content"], "provider": m["provider"],
            "model": m["model"], "effort": m["effort"], "runs": s["runs"], "approval": s["approval"], "attention": s["attention"],
        }));
        return Ok(code);
    }
    for r in s["runs"].as_array().into_iter().flatten().filter(|r| r["outcome"] != "completed") {
        eprintln!("[{}: {} {}]", text(r, "provider"), text(r, "outcome"), text(r, "reason"));
    }
    match code {
        NEEDS_USER if status == "approval_required" => out(&approval_text(&s["approval"])),
        NEEDS_USER => out(&format!("{}\n  app-connector attach {}", text(&s["attention"], "text"), text(&s["attention"], "pane_id"))),
        TIMED_OUT => eprintln!("まだ応答中です。続きは app-connector wait {}", short(id)),
        _ => out(&text(m, "content")),
    }
    eprintln!("[会話 {} / {} {status}]", short(id), text(m, "provider"));
    Ok(code)
}

fn config(args: &[String]) -> R<i32> {
    let a = Args::parse(args, &[], &[])?;
    let words: Vec<&str> = a.rest.iter().map(String::as_str).collect();
    match words[..] {
        ["password"] => {
            let app = App::connect()?;
            app.rpc("proxy.password", json!({ "password": stdin_text()? }))?;
            out(if a.has("--json") { "{ \"status\": \"saved\" }" } else { "保存しました" });
        }
        ["set", ref pairs @ ..] if !pairs.is_empty() => {
            let app = App::connect()?;
            let mut s = app.rpc("settings.get", json!({}))?;
            for p in pairs {
                let Some((k, v)) = p.split_once('=') else { return usage(format!("キー=値 の形で指定してください: {p}")) };
                change(&mut s, k, v).or_else(usage)?;
            }
            out_json(&app.rpc("settings.set", json!({ "settings": s }))?);
        }
        [] | [_] => {
            let mut s = App::connect()?.rpc("settings.get", json!({}))?;
            match words.first() {
                None => out_json(&s),
                Some(k) => out_json(slot(&mut s, k).or_else(usage)?),
            }
        }
        _ => return usage("使い方: app-connector config [キー] / config set <キー>=<値>… / config password"),
    }
    Ok(0)
}

/// `proxy.mode` や `providers.claude.model` の場所を返す。
fn slot<'a>(s: &'a mut Value, key: &str) -> Result<&'a mut Value, String> {
    let unknown = || format!("知らない設定です: {key}");
    key.split('.').try_fold(s, |v, k| match v {
        Value::Object(o) => o.get_mut(k),
        Value::Array(l) => l.iter_mut().find(|p| p["id"] == *k),
        _ => None,
    }.ok_or_else(unknown))
}

/// 今の値と同じ型に読み替えて入れる。範囲や組み合わせは本体が検査する。
fn change(s: &mut Value, key: &str, value: &str) -> Result<(), String> {
    if key == "priority" {
        let Some(list) = s["providers"].as_array_mut() else { return Err("サービスの設定がありません".into()) };
        let order: Vec<&str> = value.split(',').map(str::trim).collect();
        if let Some(x) = order.iter().find(|x| !list.iter().any(|p| p["id"] == **x)) {
            return Err(format!("知らないサービスです: {x}"));
        }
        // 書かなかったものは、今の順のまま後ろに置く
        list.sort_by_key(|p| order.iter().position(|x| p["id"] == *x).unwrap_or(usize::MAX));
        return Ok(());
    }
    let at = slot(s, key)?;
    let new = match at {
        Value::String(_) => value.into(),
        Value::Array(l) if !value.starts_with('[') && !l.iter().any(Value::is_object) => value.split(',').map(str::trim).filter(|x| !x.is_empty()).collect(),
        _ => serde_json::from_str::<Value>(value).map_err(|_| format!("{key} の値が正しくありません: {value}"))?,
    };
    if std::mem::discriminant(&new) != std::mem::discriminant(at) {
        return Err(format!("{key} の値の種類が違います: {value}"));
    }
    *at = new;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn changes_settings_by_key() {
        let mut s = serde_json::to_value(ac_core::settings::Settings::default()).unwrap();
        for (k, v) in [("priority", "grok"), ("providers.claude.model", "opus"), ("providers.grok.extra_models", "a, b"), ("proxy.port", "8080"), ("prewarm", "false"), ("theme", "dark")] {
            change(&mut s, k, v).unwrap();
        }
        assert_eq!((&s["providers"][0]["id"], &s["providers"][1]["model"]), (&json!("grok"), &json!("opus")));
        assert_eq!(s["providers"][0]["extra_models"], json!(["a", "b"]));
        assert_eq!((&s["proxy"]["port"], &s["prewarm"], &s["theme"]), (&json!(8080), &json!(false), &json!("dark")));
        for (k, v) in [("nothing", "1"), ("providers.none.model", "x"), ("prewarm", "いいえ"), ("prewarm", "1"), ("priority", "none"), ("proxy", "1")] {
            assert!(change(&mut s, k, v).is_err(), "{k}={v}");
        }
    }

    #[test]
    fn separates_options_from_the_prompt() {
        let v = |s: &[&str]| s.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        let a = Args::parse(&v(&["--chat", "last", "--json", "--", "--help", "とは"]), &["--chat"], &[]).ok().unwrap();
        assert_eq!((a.get("--chat"), a.has("--json"), &a.rest), (Some("last"), true, &v(&["--help", "とは"])));
        assert!(Args::parse(&v(&["--chat"]), &["--chat"], &[]).is_err());
        assert!(Args::parse(&v(&["--typo", "x"]), &["--chat"], &[]).is_err());
    }
}
