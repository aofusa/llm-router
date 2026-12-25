//! ファイル経由のコマンド実行(FEAT-040)。
//!
//! 作業フォルダの `.handoff/queue/<id>.json` に書かれた依頼を実行し、`.handoff/done/<id>.result.json` に結果を返す。
//! 依頼と結果の形式は ccwork と同じ。端末は tmux ではなくアプリ内のペインを使う。設定がオフの間は何も動かさない。
use crate::engine::{Approval, SendOptions};
use crate::services::{self, Answer};
use crate::settings::CommandSettings;
use crate::{new_id, now_ms, Engine};
use ac_providers::{Adapter, HookEvent};
use ac_session::{Pane, PaneKind, Tree};
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const TAIL: usize = 30_000;
/// 任せた作業が時間切れになってから、止めるまでの猶予。
const TASK_GRACE: u64 = 120;
/// 任せる会話を新しくするまでの件数。
const TASK_ROTATE: u32 = 100;
const GUIDE: &str = include_str!("../../../../src/llm_router/web/static/ui/command-guide.md");
const OWNER: &str = "app-connector";
/// CLI に渡す指示。Windows の PowerShell を通るので、引用符と改行を含めない。
const NOTE: &str = "To run shell commands, start servers or delegate work, use the request files described in .handoff/GUIDE.md in the working directory. Read that guide before the first command and follow it.";

/// 依頼 1 件。項目の型の揺れは ccwork と同じように受け入れる。
const SERVICE_NOTE: &str = "To read or write the Slack and Notion accounts of the user, use the request files described in .handoff/GUIDE.md in the working directory. Read that guide before the first request and follow it.";

#[derive(Clone, Debug, Default)]
struct Request {
    id: String,
    kind: String,
    script: String,
    task: String,
    shell: String,
    executor: String,
    cwd: String,
    name: String,
    text: String,
    keys: Vec<String>,
    enter: bool,
    parallel: bool,
    timeout: String,
    lines: String,
    wait: String,
    reason: String,
    /// kind=service の操作と引数。
    command: String,
    args: Value,
    /// run の中から出された依頼なら、その run の id。
    parent: String,
}

struct Running {
    id: String,
    conversation: String,
    task: bool,
    service: bool,
    parallel: bool,
    cancel: Arc<AtomicBool>,
}

struct Waiting {
    approval: Approval,
    parent: String,
    answer: Option<bool>,
}

#[derive(Default)]
struct State {
    /// 見張りのスレッドが動いているか。
    alive: bool,
    folder: PathBuf,
    /// 今の設定で書いた案内。
    guide: String,
    error: String,
    /// 依頼 → それを書いた会話。フックで分かる。
    claims: HashMap<String, String>,
    running: Vec<Running>,
    /// (会話, シェル) → 次に引き継ぐ状態。値に秘密が入りうるので、ファイルには残さない。
    shells: HashMap<(String, String), String>,
    /// (会話, 依頼, 文面)
    notices: Vec<(String, String, String)>,
    /// すでに読まれた結果。
    seen: HashSet<String>,
    waiting: HashMap<String, Waiting>,
    /// 作業を任せる会話と、任せた件数。
    task: Option<(String, u32)>,
}

#[derive(Default)]
pub(crate) struct Dispatcher {
    state: Mutex<State>,
}

struct Done {
    status: &'static str,
    code: Option<i64>,
    summary: String,
    extra: Value,
}

fn done(status: &'static str, code: Option<i64>, summary: impl Into<String>) -> Done {
    Done { status, code, summary: summary.into(), extra: json!({}) }
}

fn valid_name(s: &str, max: usize) -> bool {
    let ok = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit();
    s.len() <= max && s.starts_with(ok) && s.chars().all(|c| ok(c) || c == '-')
}

fn number(s: &str, default: u64, min: u64, max: u64) -> Option<u64> {
    if s.is_empty() {
        return Some(default);
    }
    if !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse().ok().filter(|n| (min..=max).contains(n))
}

fn utc(ms: i64) -> String {
    let (days, s) = (ms.div_euclid(86_400_000), ms.div_euclid(1000).rem_euclid(86_400));
    // 1970-01-01 からの日数を暦に直す
    let z = days + 719_468;
    let (era, doe) = (z.div_euclid(146_097), z.rem_euclid(146_097));
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let (d, m) = (doy - (153 * mp + 2) / 5 + 1, if mp < 10 { mp + 3 } else { mp - 9 });
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", s / 3600, s / 60 % 60, s % 60)
}

/// 途中まで書かれた内容を読まれないよう、別名で書いてから置き換える。
fn write_file(path: &Path, body: &[u8]) -> Result<()> {
    let tmp = path.with_extension(format!("tmp-{}", &new_id()[..8]));
    fs::write(&tmp, body)?;
    // Windows では、読んでいる相手がいると置き換えられないことがある
    for _ in 0..20 {
        if fs::rename(&tmp, path).is_ok() {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let r = fs::rename(&tmp, path);
    if r.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    r.with_context(|| format!("{} に書き込めません", path.display()))
}

fn tail(path: &Path) -> String {
    let Ok(mut f) = fs::File::open(path) else { return String::new() };
    let len = f.metadata().map_or(0, |m| m.len());
    let _ = f.seek(SeekFrom::Start(len.saturating_sub(TAIL as u64 * 4)));
    let mut b = vec![];
    let _ = f.read_to_end(&mut b);
    let s = String::from_utf8_lossy(&b);
    let skip = s.chars().count().saturating_sub(TAIL);
    s.chars().skip(skip).collect()
}

fn last_lines(s: &str, n: usize) -> String {
    let l: Vec<&str> = s.lines().collect();
    l[l.len().saturating_sub(n)..].join("\n")
}

fn load(body: &str) -> Result<Request, String> {
    let v: Value = serde_json::from_str(body.trim_start_matches('\u{feff}')).map_err(|e| format!("invalid JSON: {e}"))?;
    if !v.is_object() {
        return Err("not a JSON object".into());
    }
    let one = |v: &Value| match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        o => o.to_string(),
    };
    let s = |k: &str| one(&v[k]);
    let b = |k: &str| !matches!(s(k).as_str(), "" | "false" | "0");
    Ok(Request {
        id: s("id"),
        kind: if s("kind") == "script" { "run".into() } else { s("kind") },
        script: s("script").replace('\r', ""),
        task: s("task"),
        shell: s("shell"),
        executor: s("executor"),
        cwd: s("cwd"),
        name: s("name"),
        text: s("text"),
        keys: match &v["keys"] {
            Value::Array(a) => a.iter().map(one).filter(|k| !k.is_empty()).collect(),
            Value::Null => vec![],
            o => vec![one(o)],
        },
        enter: b("enter"),
        parallel: b("parallel"),
        timeout: s("timeout_sec"),
        lines: s("lines"),
        wait: s("wait_ms"),
        reason: s("reason"),
        command: s("command"),
        args: v["args"].clone(),
        parent: s("parent"),
    })
}

/// 依頼の不備。なければ None。
fn problem(q: &Request, file_id: &str, folder: &Path, root: &Path) -> Option<String> {
    if q.id != file_id {
        return Some(format!("id field ({}) must equal the file name ({file_id})", q.id));
    }
    let shell = || match q.shell.as_str() {
        "" | "bash" => None,
        "powershell" if cfg!(windows) => None,
        "powershell" => Some("shell=powershell is only available on Windows; use bash".to_string()),
        "pwsh" => None,
        _ => Some("shell must be bash, powershell or pwsh".into()),
    };
    let named = || (!valid_name(&q.name, 32)).then(|| "name must match ^[a-z0-9][a-z0-9-]{0,31}$".to_string());
    let missing = |v: &str, what: &str| v.trim().is_empty().then(|| format!("{what} is required for kind={}", q.kind));
    let found = match q.kind.as_str() {
        "run" => missing(&q.script, "script").or_else(shell).or_else(|| (!matches!(q.executor.as_str(), "" | "direct")).then(|| "executor must be direct; use kind=task to delegate".into())),
        "task" => missing(&q.task, "task"),
        "job" => named().or_else(|| missing(&q.script, "script")).or_else(shell),
        "screen" | "kill" => named(),
        "keys" => named()
            .or_else(|| (q.text.is_empty() && q.keys.is_empty() && !q.enter).then(|| "keys needs text, keys or enter".into()))
            .or_else(|| q.keys.iter().find(|k| key_bytes(k).is_none()).map(|k| format!("invalid key name: {k}"))),
        "jobs" | "reset-shell" | "service" => None,
        _ => Some("kind must be run, task, job, screen, keys, kill, jobs, reset-shell or service".into()),
    };
    if found.is_some() {
        return found;
    }
    if matches!(q.kind.as_str(), "run" | "task") && number(&q.timeout, 300, 1, 3600).is_none() {
        return Some("timeout_sec must be an integer 1..3600".into());
    }
    if !q.cwd.is_empty() && resolve_cwd(&q.cwd, folder, root).is_none() {
        return Some(format!("cwd must be an existing folder under {}", root.display()));
    }
    None
}

/// tmux と同じ名前のキーを、端末に送る文字に直す。
fn key_bytes(name: &str) -> Option<Vec<u8>> {
    let seq = |s: &str| Some(s.as_bytes().to_vec());
    match name {
        "Enter" => return seq("\r"),
        "Escape" => return seq("\x1b"),
        "Tab" => return seq("\t"),
        "BTab" => return seq("\x1b[Z"),
        "Space" => return seq(" "),
        "BSpace" => return seq("\x7f"),
        "Up" => return seq("\x1b[A"),
        "Down" => return seq("\x1b[B"),
        "Right" => return seq("\x1b[C"),
        "Left" => return seq("\x1b[D"),
        "Home" => return seq("\x1b[H"),
        "End" => return seq("\x1b[F"),
        "IC" | "Insert" => return seq("\x1b[2~"),
        "DC" | "Delete" => return seq("\x1b[3~"),
        "PPage" | "PageUp" | "PgUp" => return seq("\x1b[5~"),
        "NPage" | "PageDown" | "PgDn" => return seq("\x1b[6~"),
        "F1" => return seq("\x1bOP"),
        "F2" => return seq("\x1bOQ"),
        "F3" => return seq("\x1bOR"),
        "F4" => return seq("\x1bOS"),
        _ => {}
    }
    if let Some(n) = name.strip_prefix('F').and_then(|n| n.parse::<usize>().ok()) {
        let code = [15, 17, 18, 19, 20, 21, 23, 24].get(n.checked_sub(5)?)?;
        return Some(format!("\x1b[{code}~").into_bytes());
    }
    if let Some(k) = name.strip_prefix("M-") {
        return Some([b"\x1b".to_vec(), key_bytes(k)?].concat());
    }
    if let Some(k) = name.strip_prefix("C-") {
        let c = k.bytes().next().filter(|_| k.len() == 1)?.to_ascii_lowercase();
        return matches!(c, b'a'..=b'z' | b'[' | b'\\' | b']').then(|| vec![c & 0x1f]);
    }
    // 1 文字はそのまま送る
    (name.chars().count() == 1 && !name.contains(char::is_control)).then(|| name.as_bytes().to_vec())
}

fn plain(p: PathBuf) -> PathBuf {
    // Windows の canonicalize は \\?\ を付ける
    match p.to_str().and_then(|s| s.strip_prefix(r"\\?\")).filter(|s| !s.starts_with("UNC")) {
        Some(s) => s.into(),
        None => p,
    }
}

fn inside(path: &Path, root: &Path) -> bool {
    let parts = |p: &Path| -> Vec<String> {
        p.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).map(|s| if cfg!(windows) { s.to_lowercase() } else { s }).collect()
    };
    parts(path).starts_with(&parts(root))
}

/// 実行場所。リンクをたどった先が範囲の外なら断る。
fn resolve_cwd(cwd: &str, folder: &Path, root: &Path) -> Option<PathBuf> {
    let home = || std::env::var(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).ok().map(PathBuf::from);
    let b = cwd.as_bytes();
    let p = if cwd == "~" {
        home()?
    } else if let Some(r) = cwd.strip_prefix("~/") {
        home()?.join(r)
    } else if cfg!(windows) && b.len() >= 2 && b[0] == b'/' && b[1].is_ascii_alphabetic() && (b.len() == 2 || b[2] == b'/') {
        PathBuf::from(format!("{}:\\{}", b[1] as char, cwd.get(3..).unwrap_or_default().replace('/', "\\")))
    } else {
        folder.join(cwd)
    };
    let full = plain(fs::canonicalize(p).ok()?);
    (full.is_dir() && inside(&full, &plain(fs::canonicalize(root).ok()?))).then_some(full)
}

fn find_bash(path: Option<&str>) -> Option<PathBuf> {
    let env = std::env::var("PATH").unwrap_or_default();
    let mut dirs = std::env::split_paths(path.unwrap_or(&env));
    if !cfg!(windows) {
        let p = PathBuf::from("/bin/bash");
        return if p.is_file() { Some(p) } else { dirs.map(|d| d.join("bash")).find(|p| p.is_file()) };
    }
    // PATH の bash.exe は WSL のことがあるので、Git に付くものだけを使う
    ["ProgramFiles", "ProgramW6432", "LOCALAPPDATA"]
        .iter()
        .filter_map(|k| Some(PathBuf::from(std::env::var(k).ok()?)))
        .flat_map(|d| [d.join("Git"), d.join("Programs").join("Git")])
        .chain(dirs.by_ref().filter(|d| d.join("git.exe").is_file()).filter_map(|d| d.parent().map(Path::to_path_buf)))
        .map(|d| d.join("bin").join("bash.exe"))
        .find(|p| p.is_file())
}

pub(crate) fn powershell() -> PathBuf {
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    Path::new(&root).join(r"System32\WindowsPowerShell\v1.0\powershell.exe")
}

/// bash に渡すパス。Git Bash は C:/... の形も受け付ける。
fn sh(p: &Path) -> String {
    let s = p.to_string_lossy();
    let s = if cfg!(windows) { s.replace('\\', "/") } else { s.into_owned() };
    format!("'{}'", s.replace('\'', r"'\''"))
}
fn ps(p: &Path) -> String {
    format!("'{}'", p.to_string_lossy().replace('\'', "''"))
}

struct Files {
    dir: PathBuf,
}

impl Files {
    fn at(&self, sub: &str, name: &str) -> PathBuf {
        self.dir.join(sub).join(name)
    }
    fn result(&self, id: &str) -> PathBuf {
        self.at("done", &format!("{id}.result.json"))
    }
    fn event(&self, mut v: Value) {
        v["ts"] = utc(now_ms()).into();
        if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(self.dir.join("events.jsonl")) {
            let _ = f.write_all(format!("{v}\n").as_bytes());
        }
    }

    /// 結果を書き、依頼を done に移す。
    fn finish(&self, id: &str, kind: &str, started: i64, d: &Done) {
        let (out, err) = (self.at("done", &format!("{id}.stdout.txt")), self.at("done", &format!("{id}.stderr.txt")));
        for p in [&out, &err] {
            if !p.exists() {
                let _ = fs::write(p, "");
            }
        }
        let mut v = json!({
            "id": id, "kind": kind, "status": d.status, "exit_code": d.code, "summary": d.summary,
            "stdout_path": format!(".handoff/done/{id}.stdout.txt"), "stderr_path": format!(".handoff/done/{id}.stderr.txt"),
            "stdout_tail": tail(&out), "stderr_tail": tail(&err),
            "started_at": utc(started), "finished_at": utc(now_ms()),
        });
        for (k, x) in d.extra.as_object().into_iter().flatten() {
            v[k] = x.clone();
        }
        // 結果が見えた時点で片付いているよう、依頼を先に移す
        let _ = fs::rename(self.at("active", &format!("{id}.json")), self.at("done", &format!("{id}.request.json")));
        let _ = write_file(&self.result(id), &serde_json::to_vec_pretty(&v).unwrap_or_default());
        self.event(json!({ "event": "finish", "id": id, "kind": kind, "status": d.status, "exit_code": d.code, "seconds": (now_ms() - started) as f64 / 1000.0 }));
    }

    fn reject(&self, file: &Path, id: &str, kind: &str, reason: &str, answer: bool) {
        let base = file.file_stem().unwrap_or_default().to_string_lossy().into_owned();
        let to = self.at("rejected", &format!("{base}.{}.json", now_ms()));
        if fs::rename(file, &to).is_err() {
            let _ = fs::remove_file(file);
        }
        let _ = fs::write(to.with_extension("json.reason.txt"), reason);
        if answer {
            let _ = fs::write(self.at("done", &format!("{id}.stderr.txt")), reason);
            self.finish(id, kind, now_ms(), &done("rejected", None, reason));
        }
        self.event(json!({ "event": "rejected", "id": id, "file": to.file_name().unwrap_or_default().to_string_lossy(), "reason": reason }));
    }
}

impl Engine {
    fn commands(&self) -> CommandSettings {
        self.settings().commands
    }

    /// 依頼を受け付けるフォルダ(既定の作業フォルダ)。
    fn command_folder(&self) -> PathBuf {
        self.cwd_of(None)
    }

    fn files(&self) -> Files {
        Files { dir: self.dispatcher.state.lock().unwrap().folder.join(".handoff") }
    }

    /// 依頼ファイルを受け付けるか。
    fn accepts_requests(&self) -> bool {
        let s = self.settings();
        s.commands.enabled || s.services.enabled
    }

    /// この作業フォルダの CLI に渡す、依頼ファイルの案内。
    pub(crate) fn request_note(&self, cwd: &Path) -> String {
        let s = self.settings();
        if cwd != self.command_folder() {
            return String::new();
        }
        [(s.commands.enabled, NOTE), (s.services.enabled, SERVICE_NOTE)].into_iter().filter(|x| x.0).map(|x| x.1).collect::<Vec<_>>().join(" ")
    }

    fn guide(&self) -> String {
        let s = self.settings();
        let parts = [(s.commands.enabled, GUIDE), (s.services.enabled, services::GUIDE), (s.commands.enabled && s.services.enabled, services::PWSH_GUIDE)];
        parts.into_iter().filter(|x| x.0).map(|x| x.1).collect::<Vec<_>>().join("\n")
    }

    pub(crate) fn task_conversation(&self) -> Option<String> {
        self.dispatcher.state.lock().unwrap().task.as_ref().map(|t| t.0.clone())
    }

    pub(crate) fn is_task_conversation(&self, id: &str) -> bool {
        self.task_conversation().as_deref() == Some(id)
    }

    /// 画面に出す状態。
    pub(crate) fn command_status(&self) -> Value {
        let on = self.accepts_requests();
        json!({ "folder": self.command_folder(), "error": if on { self.dispatcher.state.lock().unwrap().error.clone() } else { String::new() } })
    }

    /// 設定がオンなら見張りを始める。オフになると、見張りは自分で終わる。
    pub(crate) fn start_dispatcher(self: &Arc<Self>) {
        if !self.accepts_requests() || self.is_closing() {
            return;
        }
        let mut st = self.dispatcher.state.lock().unwrap();
        if std::mem::replace(&mut st.alive, true) {
            return;
        }
        drop(st);
        let weak = Arc::downgrade(self);
        let started = std::thread::Builder::new().name("dispatch".into()).spawn(move || loop {
            let Some(e) = weak.upgrade() else { return };
            if !e.accepts_requests() || e.is_closing() {
                e.stop_dispatcher();
                // 止めている間にオンへ戻されていたら、そのまま続ける
                let mut st = e.dispatcher.state.lock().unwrap();
                st.alive = e.accepts_requests() && !e.is_closing();
                if !st.alive {
                    return;
                }
            }
            let wait = match e.dispatch_once() {
                Ok(w) => w,
                Err(x) => {
                    // 次の回に、フォルダの用意からやり直す
                    e.dispatcher.state.lock().unwrap().folder = PathBuf::new();
                    e.tell_command_error(format!("{x:#}"));
                    Duration::from_secs(2)
                }
            };
            drop(e);
            std::thread::sleep(wait);
        });
        if started.is_err() {
            self.dispatcher.state.lock().unwrap().alive = false;
        }
    }

    /// 実行中のものとジョブを終わらせ、覚えていることを消す。
    pub(crate) fn stop_dispatcher(&self) {
        let (task, waiting) = {
            let mut st = self.dispatcher.state.lock().unwrap();
            for r in &st.running {
                r.cancel.store(true, Ordering::SeqCst);
            }
            st.folder = PathBuf::new();
            st.claims.clear();
            st.shells.clear();
            st.notices.clear();
            st.seen.clear();
            (st.task.take(), std::mem::take(&mut st.waiting))
        };
        if let Some((c, _)) = task {
            self.stop_turn(&c);
            self.close_conversation_panes(&c);
        }
        for w in waiting.into_values() {
            self.approval_done(&w.approval);
        }
        for p in self.panes.list().into_iter().filter(|p| p.kind == PaneKind::Job) {
            self.close_pane(&p.id);
        }
        let t = Instant::now();
        while !self.dispatcher.state.lock().unwrap().running.is_empty() && t.elapsed() < Duration::from_secs(8) {
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// 連携だけを残してコマンド実行をオフにしたとき、実行中のものとジョブを止める。
    fn stop_commands(&self) {
        let task = {
            let mut st = self.dispatcher.state.lock().unwrap();
            for r in st.running.iter().filter(|r| !r.service) {
                r.cancel.store(true, Ordering::SeqCst);
            }
            st.shells.clear();
            st.task.take()
        };
        if let Some((c, _)) = task {
            self.stop_turn(&c);
            self.close_conversation_panes(&c);
        }
        for p in self.panes.list().into_iter().filter(|p| p.kind == PaneKind::Job) {
            self.close_pane(&p.id);
        }
    }

    pub(crate) fn forget_conversation(&self, id: &str) {
        let mut st = self.dispatcher.state.lock().unwrap();
        st.shells.retain(|(c, _), _| c != id);
        st.notices.retain(|(c, ..)| c != id);
        for r in st.running.iter().filter(|r| r.conversation == id) {
            r.cancel.store(true, Ordering::SeqCst);
        }
        for w in st.waiting.values_mut().filter(|w| w.approval.conversation_id == id) {
            w.answer = Some(false);
        }
        if st.task.as_ref().is_some_and(|(c, _)| c == id) {
            st.task = None;
        }
    }

    /// フックで分かる、依頼の書き込みと結果の読み取り。戻り値が true なら、依頼の書き込みを確認なしで許可する。
    pub(crate) fn watch_request_files(&self, conversation: &str, ev: &HookEvent) -> bool {
        let (HookEvent::ToolStarting { name, input } | HookEvent::ToolFinished { name, input }) = ev else { return false };
        let starting = matches!(ev, HookEvent::ToolStarting { .. });
        if !matches!(name.as_str(), "Write" | "Read") {
            return false;
        }
        let Some(path) = input["file_path"].as_str().map(Path::new) else { return false };
        let mut st = self.dispatcher.state.lock().unwrap();
        if !st.alive || st.folder.as_os_str().is_empty() || path.components().any(|c| c == Component::ParentDir) {
            return false;
        }
        let dir = st.folder.join(".handoff");
        let full = st.folder.join(path);
        let (Some(parent), Some(file)) = (full.parent(), full.file_name().and_then(|f| f.to_str())) else { return false };
        let same = |sub: &str| inside(parent, &dir.join(sub)) && inside(&dir.join(sub), parent);
        if name == "Write" && starting && same("queue") {
            let Some(id) = file.strip_suffix(".json").filter(|i| valid_name(i, 64)) else { return false };
            st.claims.insert(id.into(), conversation.into());
            return true;
        }
        if name == "Read" && !starting && same("done") {
            if let Some(id) = file.strip_suffix(".result.json").filter(|i| dir.join("done").join(format!("{i}.result.json")).exists()) {
                // もう読んだ結果は知らせない
                st.notices.retain(|(_, i, _)| i != id);
                st.seen.insert(id.into());
            }
        }
        false
    }

    // ---- 承認 ----

    pub(crate) fn command_approvals(&self) -> Vec<Approval> {
        self.dispatcher.state.lock().unwrap().waiting.values().filter(|w| w.answer.is_none()).map(|w| w.approval.clone()).collect()
    }

    pub(crate) fn answer_command(&self, approval: &str, key: &str) -> Result<()> {
        let a = {
            let mut st = self.dispatcher.state.lock().unwrap();
            let w = st.waiting.values_mut().find(|w| w.approval.id == approval && w.answer.is_none()).context("この承認はすでに終わっています")?;
            w.answer = Some(match key {
                "1" => true,
                "2" => false,
                _ => bail!("選択肢がありません"),
            });
            w.approval.clone()
        };
        self.store.audit(&a.conversation_id, &a.provider, "approval", &format!("{}: {}", a.tool, a.options.iter().find(|o| o.0 == key).map_or("", |o| &o.1)))?;
        self.approval_done(&a);
        Ok(())
    }

    fn approval_done(&self, a: &Approval) {
        self.emit(json!({ "type": "approval_done", "conversation_id": a.conversation_id, "approval_id": a.id }));
    }

    /// 利用者の答え。まだなら None。
    fn approved(&self, q: &Request, conversation: &str) -> Option<bool> {
        let mut st = self.dispatcher.state.lock().unwrap();
        if let Some(w) = st.waiting.get(&q.id) {
            let answer = w.answer;
            if answer.is_some() {
                st.waiting.remove(&q.id);
            }
            return answer;
        }
        let mut input = json!({ "kind": q.kind });
        for (k, v) in [("script", &q.script), ("task", &q.task), ("name", &q.name), ("text", &q.text), ("shell", &q.shell), ("cwd", &q.cwd), ("reason", &q.reason)] {
            if !v.is_empty() {
                input[k] = v.as_str().into();
            }
        }
        if !q.keys.is_empty() {
            input["keys"] = json!(q.keys);
        }
        drop(st);
        self.ask_user(q, conversation, "コマンドの実行".into(), input, "この内容を実行しますか?", "実行する");
        None
    }

    fn ask_user(&self, q: &Request, conversation: &str, tool: String, input: Value, question: &str, yes: &str) {
        let approval = Approval {
            id: format!("cmd-{}", new_id()),
            conversation_id: conversation.into(),
            pane_id: String::new(),
            provider: self.provider_of(conversation).unwrap_or_default(),
            tool,
            input,
            question: question.into(),
            options: vec![("1".into(), yes.into()), ("2".into(), "断る".into())],
        };
        self.dispatcher.state.lock().unwrap().waiting.insert(q.id.clone(), Waiting { approval: approval.clone(), parent: q.parent.clone(), answer: None });
        let _ = self.store.audit(conversation, &approval.provider, "approval_requested", &format!("{} {}", approval.tool, approval.input));
        self.emit(json!({ "type": "approval", "approval": approval }));
    }

    // ---- 見張り ----

    fn prepare(&self, folder: &Path) -> Result<()> {
        let dir = folder.join(".handoff");
        let mark = dir.join(".owner");
        // ほかの仕組みが使っているフォルダの依頼を横取りしない
        if dir.exists() && fs::read_to_string(&mark).ok().as_deref() != Some(OWNER) {
            bail!("{} は別の仕組みが使っています。既定の作業フォルダを変えてください", dir.display());
        }
        for d in ["queue", "active", "done", "rejected", "jobs"] {
            fs::create_dir_all(dir.join(d))?;
        }
        fs::write(&mark, OWNER)?;
        fs::write(dir.join(".gitignore"), "*\n")?;
        self.write_guide(&dir)?;
        let files = Files { dir: dir.clone() };
        for f in fs::read_dir(dir.join("active"))?.flatten() {
            let p = f.path();
            let id = p.file_stem().unwrap_or_default().to_string_lossy().into_owned();
            if p.extension().is_some_and(|x| x == "json") && !files.result(&id).exists() {
                files.finish(&id, "", now_ms(), &done("error", None, "the app was restarted while this request was running; it was not completed"));
                files.event(json!({ "event": "recovered", "id": id }));
            }
            let _ = fs::remove_file(p);
        }
        let days = self.settings().history_days as u64;
        if days > 0 {
            for d in ["done", "rejected"] {
                for f in fs::read_dir(dir.join(d))?.flatten() {
                    let age = f.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok());
                    if age.is_some_and(|a| a > Duration::from_secs(days * 86_400)) {
                        let _ = fs::remove_file(f.path());
                    }
                }
            }
        }
        self.dispatcher.state.lock().unwrap().folder = folder.into();
        self.tell_command_error(String::new());
        Ok(())
    }

    fn write_guide(&self, dir: &Path) -> Result<()> {
        let guide = self.guide();
        fs::write(dir.join("GUIDE.md"), &guide)?;
        self.dispatcher.state.lock().unwrap().guide = guide;
        Ok(())
    }

    fn tell_command_error(&self, error: String) {
        let old = std::mem::replace(&mut self.dispatcher.state.lock().unwrap().error, error.clone());
        if old != error {
            self.emit(json!({ "type": "commands", "status": self.command_status() }));
        }
    }

    fn dispatch_once(self: &Arc<Self>) -> Result<Duration> {
        let s = self.commands();
        let folder = self.command_folder();
        let now = self.dispatcher.state.lock().unwrap().folder.clone();
        if now != folder {
            if !now.as_os_str().is_empty() {
                self.stop_dispatcher();
            }
            self.prepare(&folder)?;
        } else if self.guide() != self.dispatcher.state.lock().unwrap().guide {
            if !s.enabled {
                self.stop_commands();
            }
            self.write_guide(&folder.join(".handoff"))?;
        }
        self.send_notices(&s);
        let files = self.files();
        if files.dir.join("STOP").exists() {
            return Ok(Duration::from_millis(500));
        }
        let root = if s.root.is_empty() { folder.clone() } else { PathBuf::from(&s.root) };
        let mut found: Vec<(String, PathBuf, i64)> = fs::read_dir(files.dir.join("queue"))?
            .flatten()
            .filter(|f| f.file_type().is_ok_and(|t| t.is_file()))
            .filter_map(|f| {
                let name = f.file_name().to_string_lossy().strip_suffix(".json")?.to_string();
                let age = f.metadata().ok()?.modified().ok()?.elapsed().unwrap_or_default();
                // 書きかけを読まないよう、少し置く
                (age > Duration::from_millis(300)).then(|| (name, f.path(), now_ms() - age.as_millis() as i64))
            })
            .collect();
        found.sort();
        let mut blocked: HashSet<String> = HashSet::new();
        for (id, file, queued) in found {
            if !valid_name(&id, 64) {
                files.reject(&file, "", "", &format!("file name '{id}' is not a valid id (^[a-z0-9][a-z0-9-]{{0,63}}$)"), false);
                continue;
            }
            let claimed = self.dispatcher.state.lock().unwrap().claims.get(&id).cloned();
            // フックのない CLI では依頼元が分からない。任された側からの依頼かもしれないので、応答中は委任を断る
            let unknown = claimed.is_none() && self.task_conversation().is_some_and(|c| self.turns.lock().unwrap().contains_key(&c));
            let owner = |id: &str| self.dispatcher.state.lock().unwrap().running.iter().find(|r| r.id == id && !r.service).map(|r| r.conversation.clone());
            if files.result(&id).exists() || files.at("active", &format!("{id}.json")).exists() {
                let why = format!("id {id} was already used; choose a new id");
                files.reject(&file, &id, "", &why, false);
                self.notice(&claimed.or_else(|| self.recent_conversation(&folder)).unwrap_or_default(), "", format!("[dispatch] request {id} rejected: {why}"));
                continue;
            }
            let Ok(body) = fs::read(&file) else { continue };
            let q = match load(&String::from_utf8_lossy(&body)) {
                Ok(q) => q,
                Err(e) if e.starts_with("invalid JSON") && now_ms() - queued < 5000 => continue,
                Err(e) => {
                    files.reject(&file, &id, "", &e, true);
                    continue;
                }
            };
            // run の中から出された依頼は、その run の会話のものとして扱う
            let conversation = claimed.or_else(|| owner(&q.parent)).or_else(|| self.recent_conversation(&folder)).unwrap_or_default();
            let mut why = problem(&q, &id, &folder, &root).or_else(|| match q.kind.as_str() {
                "service" if !q.parent.is_empty() && owner(&q.parent).is_none() => Some("the script that made this request has ended".into()),
                "service" if unknown || self.is_task_conversation(&conversation) => Some("a delegated task cannot use external services".into()),
                "service" => self.service_problem(&q.command, &q.args),
                _ => (!s.enabled).then(|| "running commands is turned off in the app settings".into()),
            });
            if why.is_none() && q.kind == "task" && (unknown || self.is_task_conversation(&conversation)) {
                why = Some("a delegated task cannot delegate further".into());
            }
            if let Some(why) = why {
                files.reject(&file, &id, &q.kind, &why, true);
                continue;
            }
            let queued_kind = matches!(q.kind.as_str(), "run" | "task" | "service");
            // 連携は run と別の列にする。run の中から出され、その run が結果を待っていることがある
            let line = if q.kind == "service" { format!("service {conversation}") } else { conversation.clone() };
            // run と task は会話ごとに順番を守る。ほかは待っている run を追い越せる
            if queued_kind && (blocked.contains(&line) || !self.can_start(&q, &conversation, s.max_parallel)) {
                blocked.insert(line);
                continue;
            }
            // 外部の文章を読んだ後は、そこに書かれた指示に従ったものかもしれないので、設定に関係なく確認する
            if matches!(q.kind.as_str(), "run" | "task" | "job" | "keys") && (s.approve || self.read_outside(&conversation)) {
                match self.approved(&q, &conversation) {
                    Some(true) => {}
                    Some(false) => {
                        files.reject(&file, &id, &q.kind, "not approved by the user", true);
                        continue;
                    }
                    None => {
                        blocked.insert(line);
                        continue;
                    }
                }
            }
            if fs::rename(&file, files.at("active", &format!("{id}.json"))).is_err() {
                continue;
            }
            self.dispatcher.state.lock().unwrap().claims.remove(&id);
            let what: String = [&q.script, &q.task, &q.text].into_iter().find(|s| !s.is_empty()).cloned().unwrap_or_default().chars().take(500).collect();
            if matches!(q.kind.as_str(), "run" | "task" | "job" | "keys") {
                let _ = self.store.audit(&conversation, &self.provider_of(&conversation).unwrap_or_default(), "command", format!("{id} {} {} {what}", q.kind, q.name).trim());
            }
            if queued_kind {
                if !q.parallel {
                    blocked.insert(line);
                }
                self.start_request(q, conversation, queued, &folder, &root);
            } else {
                let at = now_ms();
                let (d, text) = self.immediate(&q, &conversation, &folder, &root);
                let _ = fs::write(files.at("done", &format!("{id}.stdout.txt")), text);
                files.finish(&id, &q.kind, at, &d);
            }
        }
        Ok(Duration::from_millis(100))
    }

    fn can_start(&self, q: &Request, conversation: &str, max: usize) -> bool {
        let st = self.dispatcher.state.lock().unwrap();
        if q.kind == "task" && st.running.iter().any(|r| r.task) {
            return false;
        }
        let service = q.kind == "service";
        let mut mine = st.running.iter().filter(|r| r.conversation == conversation && r.service == service).peekable();
        mine.peek().is_none() || (q.parallel && mine.all(|r| r.parallel) && st.running.len() < max)
    }

    fn start_request(self: &Arc<Self>, q: Request, conversation: String, queued: i64, folder: &Path, root: &Path) {
        let cancel = Arc::new(AtomicBool::new(false));
        let files = self.files();
        files.event(json!({ "event": "start", "id": q.id, "kind": q.kind }));
        self.dispatcher.state.lock().unwrap().running.push(Running {
            id: q.id.clone(),
            conversation: conversation.clone(),
            task: q.kind == "task",
            service: q.kind == "service",
            parallel: q.parallel,
            cancel: cancel.clone(),
        });
        let (me, folder, root) = (self.clone(), folder.to_path_buf(), root.to_path_buf());
        std::thread::spawn(move || {
            let started = now_ms();
            let r = match q.kind.as_str() {
                "run" => me.run_script(&files, &q, &conversation, &cancel, &folder, &root),
                "service" => me.run_service(&files, &q, &conversation, &cancel),
                _ => me.run_task(&files, &q, &conversation, &cancel, &folder, &root),
            };
            let d = r.unwrap_or_else(|e| done("error", None, format!("{e:#}")));
            files.finish(&q.id, &q.kind, started, &d);
            me.dispatcher.state.lock().unwrap().running.retain(|r| r.id != q.id);
            let s = me.commands();
            if me.accepts_requests() && s.notify && q.parent.is_empty() && now_ms() - queued >= s.notify_after_sec as i64 * 1000 {
                let code = d.code.map_or(String::new(), |c| c.to_string());
                me.notice(&conversation, &q.id, format!("[dispatch] {} finished: status={} exit={code}. Read .handoff/done/{}.result.json and continue.", q.id, d.status, q.id));
            }
        });
    }

    // ---- 知らせ ----

    fn notice(&self, conversation: &str, id: &str, text: String) {
        let mut st = self.dispatcher.state.lock().unwrap();
        if !conversation.is_empty() && !st.seen.remove(id) && st.task.as_ref().is_none_or(|(c, _)| c != conversation) {
            st.notices.push((conversation.into(), id.into(), text));
        }
    }

    /// 応答中でない会話に、たまった知らせをまとめて送る。
    fn send_notices(self: &Arc<Self>, s: &CommandSettings) {
        if !s.notify {
            return;
        }
        let list: Vec<String> = {
            let st = self.dispatcher.state.lock().unwrap();
            let turns = self.turns.lock().unwrap();
            st.notices.iter().map(|n| n.0.clone()).filter(|c| !turns.contains_key(c)).collect::<HashSet<_>>().into_iter().collect()
        };
        for c in list {
            // 利用者が端末で入力している間は待つ
            if self.typing_in(&c) {
                continue;
            }
            let text = {
                let mut st = self.dispatcher.state.lock().unwrap();
                let (now, rest): (Vec<_>, Vec<_>) = std::mem::take(&mut st.notices).into_iter().partition(|n| n.0 == c);
                st.notices = rest;
                now.into_iter().map(|n| n.2).collect::<Vec<_>>().join(" / ")
            };
            if !text.is_empty() && self.send(&c, &text, &[], SendOptions::default()).is_err() && self.store.conversation(&c).is_ok() {
                self.notice(&c, "", text);
            }
        }
    }

    // ---- 実行 ----

    fn run_env(&self, id: &str) -> Vec<(String, String)> {
        let mut v = self.cli_env();
        if let Some(p) = &self.opts.path {
            v.push(("PATH".into(), p.clone()));
        }
        v.extend([("PYTHONUTF8", "1"), ("PYTHONIOENCODING", "utf-8"), ("CCWORK_REQUEST_ID", id)].map(|(k, x)| (k.to_string(), x.to_string())));
        if std::env::var_os("LANG").is_none() {
            v.push(("LANG".into(), "C.UTF-8".into()));
        }
        // コマンドの中から、アプリの操作(承認など)を呼ばせない
        v.push(("APP_CONNECTOR_PANE".into(), format!("run-{id}")));
        v.push(("APP_CONNECTOR_DATA_DIR".into(), self.opts.data_dir.to_string_lossy().into()));
        v
    }

    /// 外部サービスの操作。書くものは、宛先を調べて利用者に見せ、承認された内容だけを送る。
    fn run_service(&self, files: &Files, q: &Request, conversation: &str, cancel: &AtomicBool) -> Result<Done> {
        let (service, writes) = services::command(&q.command).context("知らない操作です")?;
        let title = services::title(service);
        let provider = self.provider_of(conversation).unwrap_or_default();
        let gone = || cancel.load(Ordering::SeqCst) || (!q.parent.is_empty() && !self.dispatcher.state.lock().unwrap().running.iter().any(|r| r.id == q.parent));
        let mut args = q.args.clone();
        if writes {
            let look = match self.call_service(&q.command, &args, true, cancel)? {
                Answer::Ok(v) => v,
                Answer::Refused(m) | Answer::Unknown(m) => return Ok(done("failed", Some(1), m)),
            };
            args = look["args"].clone();
            let mut input = json!({ "操作": look["what"], "アカウント": look["account"], "宛先": look["target"] });
            if let Some(u) = look["url"].as_str().filter(|u| !u.is_empty()) {
                input["場所"] = u.into();
            }
            for (k, v) in args.as_object().into_iter().flatten() {
                input[k] = v.clone();
            }
            self.ask_user(q, conversation, format!("{title}への書き込み"), input, "あなたのアカウントで、この内容を送りますか?", "送る");
            let ok = loop {
                let answer = self.dispatcher.state.lock().unwrap().waiting.get(&q.id).map(|w| w.answer);
                match answer {
                    Some(Some(a)) => break a,
                    Some(None) if !gone() => std::thread::sleep(Duration::from_millis(50)),
                    _ => break false,
                }
            };
            let w = self.dispatcher.state.lock().unwrap().waiting.remove(&q.id);
            if let Some(w) = w.filter(|w| w.answer.is_none()) {
                self.approval_done(&w.approval);
            }
            if !ok || gone() {
                return Ok(done("rejected", None, "not approved by the user"));
            }
            // 止められても、送り始めたことが残るようにする
            self.store.audit(conversation, &provider, "external_write", &services::describe(&q.command, &args))?;
        }
        // 送り始めた書き込みは途中で止めない
        let never = AtomicBool::new(false);
        let answer = self.call_service(&q.command, &args, false, if writes { &never } else { cancel })?;
        let (d, note) = match answer {
            Answer::Ok(v) => {
                // 内容を渡す前に、読んだことを残す(以後のコマンドは確認する)
                if !writes {
                    self.store.audit(conversation, &provider, "service_read", &services::describe(&q.command, &args))?;
                }
                fs::write(files.at("done", &format!("{}.stdout.txt", q.id)), serde_json::to_vec_pretty(&v)?)?;
                (done("done", Some(0), ""), "成功".to_string())
            }
            Answer::Refused(m) => (done("failed", Some(1), m.clone()), format!("失敗: {m}")),
            Answer::Unknown(m) => (done("unknown", None, format!("it is not known whether this was sent; check the service before doing anything else: {m}")), format!("結果が不明: {m}")),
        };
        if writes {
            self.store.audit(conversation, &provider, "external_write", &format!("{}: {note}", q.command))?;
        }
        Ok(d)
    }

    fn run_script(&self, files: &Files, q: &Request, conversation: &str, cancel: &AtomicBool, folder: &Path, root: &Path) -> Result<Done> {
        let limit = Duration::from_secs(number(&q.timeout, 300, 1, 3600).unwrap_or(300));
        let shell = if q.shell.is_empty() { "bash" } else { q.shell.as_str() };
        let (bash, seven) = (shell == "bash", shell == "pwsh");
        let key = (conversation.to_string(), shell.to_string());
        let ext = if bash { "sh" } else { "ps1" };
        let [user, wrap, state, place] =
            [format!("{}.user.{ext}", q.id), format!("{}.wrap.{ext}", q.id), format!("{}.state", q.id), format!("{}.cwd", q.id)].map(|n| files.at("active", &n));
        let clean = || {
            for p in [&user, &wrap, &state, &place] {
                let _ = fs::remove_file(p);
            }
        };
        let cwd = if q.cwd.is_empty() { None } else { Some(resolve_cwd(&q.cwd, folder, root).context("cwd is outside the allowed folder")?) };
        let old = self.dispatcher.state.lock().unwrap().shells.get(&key).cloned().unwrap_or_default();
        let mut cmd;
        if bash {
            let exe = find_bash(self.opts.path.as_deref()).context("bash was not found (on Windows, install Git for Windows or use shell=powershell)")?;
            fs::write(&user, &q.script)?;
            ac_session::ipc::write_private(&state, old.as_bytes())?;
            let go = cwd.as_ref().map(|c| format!("cd {} || exit 97\n", sh(c))).unwrap_or_default();
            fs::write(
                &wrap,
                format!(
                    r#"__ccw_state={}
. "$__ccw_state"
rm -f "$__ccw_state"
{go}__ccw_save() {{ __ccw_rc=$?; trap - EXIT; pwd > {}; ( umask 077; {{ printf 'cd %q\n' "$PWD"; export -p | grep -v -E '^declare -x (PWD|OLDPWD|SHLVL|_|BASHOPTS|SHELLOPTS|BASH_[A-Z_]*|(CCWORK|APP_CONNECTOR)_[A-Z_]*)(=|$)'; }} > "$__ccw_state" ); exit $__ccw_rc; }}
trap __ccw_save EXIT
trap 'exit 143' TERM
. {}
"#,
                    sh(&state),
                    sh(&place),
                    sh(&user)
                ),
            )?;
            cmd = Command::new(exe);
            cmd.args(["--noprofile", "--norc"]).arg(&wrap);
        } else {
            // PowerShell 5.1 は BOM がないと UTF-8 と見なさない
            fs::write(&user, format!("\u{feff}{}", q.script.replace('\n', "\r\n")))?;
            let start = cwd.or_else(|| Some(PathBuf::from(&old)).filter(|p| p.is_dir()));
            // 起動するときだけ向け直した場所を、利用者のスクリプトには見せない
            let back = std::env::var_os("ProgramData").filter(|_| seven).map(|p| format!("$env:ProgramData = {}\r\n", ps(Path::new(&p)))).unwrap_or_default();
            let mut go = back + &start.map(|c| format!("Set-Location -LiteralPath {}\r\n", ps(&c))).unwrap_or_default();
            if let Some(r) = if seven { self.relay_script()? } else { None } {
                go += &format!(". {}\r\n", ps(&r));
            }
            fs::write(
                &wrap,
                format!(
                    "\u{feff}[Console]::OutputEncoding = [Text.Encoding]::UTF8\r\n$OutputEncoding = [Text.Encoding]::UTF8\r\n{go}$__ccwCode = 0\r\n\
                     try {{ . {}; if ($LASTEXITCODE) {{ $__ccwCode = $LASTEXITCODE }} }}\r\n\
                     catch {{ [Console]::Error.WriteLine($_.ToString()); $__ccwCode = 1 }}\r\n\
                     finally {{ [IO.File]::WriteAllText({}, (Get-Location).ProviderPath) }}\r\nexit $__ccwCode\r\n",
                    ps(&user),
                    ps(&place)
                ),
            )?;
            let program = if seven { self.find_pwsh()? } else { vec![powershell().to_string_lossy().into_owned()] };
            cmd = Command::new(&program[0]);
            if seven {
                cmd.envs(self.pwsh_env()?);
            }
            cmd.args(&program[1..]).args(["-NoProfile", "-NonInteractive", "-File"]).arg(&wrap);
        }
        let out = |n: &str| fs::File::create(files.at("done", &format!("{}.{n}.txt", q.id)));
        cmd.current_dir(folder).envs(self.run_env(&q.id)).env("CCWORK_HANDOFF", &files.dir).stdin(Stdio::null()).stdout(out("stdout")?).stderr(out("stderr")?);
        let (mut child, tree) = Tree::spawn(&mut cmd).inspect_err(|_| clean())?;
        let mut clock = services::Clock::new();
        let mut asked: Option<Instant> = None;
        let code = loop {
            // 中から出した書き込みの承認を待つ間は、時間を数えない
            clock.tick(self.dispatcher.state.lock().unwrap().waiting.values().any(|w| w.parent == q.id && w.answer.is_none()));
            if let Some(s) = child.try_wait()? {
                break s.code();
            }
            match asked {
                None if cancel.load(Ordering::SeqCst) || clock.used > limit => {
                    tree.terminate();
                    asked = Some(Instant::now());
                }
                Some(t) if t.elapsed() > Duration::from_secs(5) => tree.kill(),
                _ => {}
            }
            std::thread::sleep(Duration::from_millis(15));
        };
        // 裏で動かしたままのプロセスを残さない
        tree.kill();
        let after = fs::read_to_string(&place).unwrap_or_default().trim().to_string();
        let next = if bash { fs::read_to_string(&state).unwrap_or_default() } else { after.clone() };
        // 始まる前に止めたときは、渡した状態がそのまま残っている
        if !next.is_empty() && !after.is_empty() {
            self.dispatcher.state.lock().unwrap().shells.insert(key, next);
        }
        clean();
        let mut d = if cancel.load(Ordering::SeqCst) {
            done("error", None, "stopped because the app or the conversation was closed")
        } else if asked.is_some() {
            done("timeout", Some(124), format!("no result within {} s", limit.as_secs()))
        } else {
            done(if code == Some(0) { "done" } else { "failed" }, code.map(i64::from), "")
        };
        d.extra = json!({ "shell": shell, "cwd_after": after });
        Ok(d)
    }

    /// 別のサービスの会話に任せる。様子は会話の一覧から見られ、承認もそこで行う。
    fn run_task(self: &Arc<Self>, files: &Files, q: &Request, conversation: &str, cancel: &AtomicBool, folder: &Path, root: &Path) -> Result<Done> {
        let s = self.commands();
        let from = self.provider_of(conversation).unwrap_or_default();
        let ready: Vec<String> = self.statuses().into_iter().filter(|p| p.state == "ready").map(|p| p.id).collect();
        let to = if s.task_provider.is_empty() {
            ready.iter().find(|p| **p != from).or(ready.first()).cloned()
        } else {
            ready.iter().find(|p| **p == s.task_provider).cloned()
        };
        let Some(to) = to else { return Ok(done("failed", Some(1), "作業を任せられるサービスがありません")) };
        let kept = self.dispatcher.state.lock().unwrap().task.clone().filter(|(c, n)| *n < TASK_ROTATE && self.store.conversation(c).is_ok_and(|c| c.provider == to));
        let (id, n) = match kept {
            Some(x) => x,
            None => {
                let mut c = self.store.create_conversation("任された作業", "")?;
                c.provider = to;
                self.store.save_conversation(&c)?;
                self.emit(json!({ "type": "conversations" }));
                (c.id, 0)
            }
        };
        self.dispatcher.state.lock().unwrap().task = Some((id.clone(), n + 1));
        let place = if q.cwd.is_empty() { String::new() } else { resolve_cwd(&q.cwd, folder, root).map(|c| format!("\n作業する場所: {}", c.display())).unwrap_or_default() };
        let text = format!(
            "[dispatch] 依頼 {}(ほかの LLM から任された作業)\n\n{}\n{place}\n\n質問はせずに最後まで進め、分からない点は自分で判断して、その判断も書いてください。\n最後に日本語で結果を要約し、最後の行に、できたら RESULT: done、できなければ RESULT: failed と書いてください。",
            q.id, q.task
        );
        // 前の作業の応答が終わるのを待つ
        let busy = |id: &str| self.turns.lock().unwrap().contains_key(id);
        let limit = Duration::from_secs(number(&q.timeout, 300, 1, 3600).unwrap_or(300) + TASK_GRACE);
        let start = Instant::now();
        while busy(&id) && start.elapsed() < limit && !cancel.load(Ordering::SeqCst) {
            std::thread::sleep(Duration::from_millis(50));
        }
        let user = self.send(&id, &text, &[], SendOptions::default())?;
        let mut stopped: Option<Instant> = None;
        while busy(&id) {
            match stopped {
                None if cancel.load(Ordering::SeqCst) || start.elapsed() > limit => {
                    self.stop_turn(&id);
                    stopped = Some(Instant::now());
                }
                Some(t) if t.elapsed() > Duration::from_secs(15) => {
                    self.close_conversation_panes(&id);
                    break;
                }
                _ => {}
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let reply = self.store.messages(&id).unwrap_or_default().into_iter().find(|m| m.role == "assistant" && m.seq > user.seq);
        let (text, status) = reply.map(|m| (m.content, m.status)).unwrap_or_default();
        fs::write(files.at("done", &format!("{}.stdout.txt", q.id)), &text)?;
        if stopped.is_some() {
            return Ok(done("timeout", None, format!("no result within {} s; the task was interrupted", limit.as_secs())));
        }
        fn mark(l: &str) -> &str {
            l.trim().trim_matches(['*', '`']).trim()
        }
        let failed = status != "done" || text.lines().rev().take(6).any(|l| mark(l) == "RESULT: failed");
        let summary: Vec<&str> = text.lines().filter(|l| !matches!(mark(l), "RESULT: done" | "RESULT: failed")).collect();
        Ok(done(if failed { "failed" } else { "done" }, Some(i64::from(failed)), summary.join("\n").trim()))
    }

    // ---- すぐに終わる操作 ----

    fn immediate(&self, q: &Request, conversation: &str, folder: &Path, root: &Path) -> (Done, String) {
        let id = format!("job-{}", q.name);
        let pane = self.panes.get(&id).filter(|_| !q.name.is_empty());
        let ok = |t: String| (done("done", Some(0), ""), t);
        let bad = |t: String| (done("failed", Some(1), t.clone()), t);
        let n = |s: &str, default, max| number(s, default, 0, u64::MAX).unwrap_or(default).min(max);
        let note = |p: &Pane| if p.is_alive() { String::new() } else { format!("\n[job {} exited with code {}]", q.name, p.exit_code().map_or("?".into(), |c| c.to_string())) };
        match (q.kind.as_str(), pane) {
            ("reset-shell", _) => {
                self.dispatcher.state.lock().unwrap().shells.retain(|(c, _), _| c != conversation);
                ok("shell state cleared (cwd and exported variables reset)".into())
            }
            ("jobs", _) => {
                let rows: Vec<String> = self
                    .panes
                    .list()
                    .into_iter()
                    .filter(|p| p.kind == PaneKind::Job)
                    .filter_map(|i| Some((i.id.strip_prefix("job-")?.to_string(), self.panes.get(&i.id)?)))
                    .map(|(n, p)| format!("{n}\t{}", if p.is_alive() { "running".into() } else { format!("exited({})", p.exit_code().map_or("?".into(), |c| c.to_string())) }))
                    .collect();
                ok(if rows.is_empty() { "no jobs".into() } else { format!("name\tstate\n{}", rows.join("\n")) })
            }
            ("job", Some(_)) => bad(format!("job {} already exists (kill it first or use another name)", q.name)),
            ("job", None) => match self.start_job(q, &id, folder, root) {
                Ok(p) => {
                    std::thread::sleep(Duration::from_millis(1500));
                    ok(format!("started job {}\n--- screen ---\n{}{}", q.name, p.screen(), note(&p)))
                }
                Err(e) => (done("error", None, format!("{e:#}")), String::new()),
            },
            ("kill", None) => ok(format!("job {} was not running", q.name)),
            ("kill", Some(p)) => {
                let last = last_lines(&p.transcript(), 100);
                self.close_pane(&id);
                ok(format!("killed job {}\n--- last screen ---\n{last}", q.name))
            }
            (_, None) => bad(format!("job {} is not running", q.name)),
            ("screen", Some(p)) => ok(format!("{}{}", last_lines(&p.transcript(), n(&q.lines, 200, 5000) as usize), note(&p))),
            (_, Some(p)) => {
                if !p.is_alive() {
                    return bad(format!("job {} has already exited", q.name));
                }
                let sent = (|| {
                    p.type_text(&q.text)?;
                    for k in &q.keys {
                        p.write_raw(&key_bytes(k).unwrap_or_default())?;
                    }
                    if q.enter {
                        p.write_raw(b"\r")?;
                    }
                    anyhow::Ok(())
                })();
                if let Err(e) = sent {
                    return bad(format!("{e:#}"));
                }
                std::thread::sleep(Duration::from_millis(n(&q.wait, 1000, 30_000)));
                ok(format!("sent to job {}\n--- screen ---\n{}{}", q.name, last_lines(&p.transcript(), 100), note(&p)))
            }
        }
    }

    fn start_job(&self, q: &Request, id: &str, folder: &Path, root: &Path) -> Result<Arc<Pane>> {
        let cwd = if q.cwd.is_empty() { folder.to_path_buf() } else { resolve_cwd(&q.cwd, folder, root).context("cwd is outside the allowed folder")? };
        let files = self.files();
        let text = |p: PathBuf| p.to_string_lossy().into_owned();
        let program = if matches!(q.shell.as_str(), "powershell" | "pwsh") {
            let f = files.at("jobs", &format!("{}.ps1", q.name));
            fs::write(&f, format!("\u{feff}{}", q.script.replace('\n', "\r\n")))?;
            let mut program = if q.shell == "pwsh" { self.find_pwsh()? } else { vec![text(powershell())] };
            program.push("-NoProfile".into());
            match std::env::var_os("ProgramData").filter(|_| q.shell == "pwsh") {
                Some(p) => program.extend(["-Command".into(), format!("$env:ProgramData = {}; . {}", ps(Path::new(&p)), ps(&f))]),
                None => program.extend(["-File".into(), text(f)]),
            }
            program
        } else {
            let exe = find_bash(self.opts.path.as_deref()).context("bash was not found (on Windows, install Git for Windows or use shell=powershell)")?;
            let f = files.at("jobs", &format!("{}.sh", q.name));
            fs::write(&f, &q.script)?;
            vec![text(exe), "--noprofile".into(), "--norc".into(), text(f)]
        };
        let mut spec = self.spec(id, &format!("ジョブ {}", q.name), "", PaneKind::Job, program, cwd);
        spec.env.extend(self.run_env(&q.id));
        if q.shell == "pwsh" {
            spec.env.extend(self.pwsh_env()?);
        }
        spec.env.push(("CCWORK_JOB".into(), q.name.clone()));
        let p = self.panes.start(spec)?;
        self.emit(json!({ "type": "panes" }));
        Ok(p)
    }

    /// 会話で最後に答えたサービス。まだなければ、会話で指定したもの。
    fn provider_of(&self, conversation: &str) -> Option<String> {
        self.store.messages(conversation).ok()?.into_iter().rfind(|m| m.role == "assistant" && !m.provider.is_empty()).map(|m| m.provider).or_else(|| {
            let p = self.store.conversation(conversation).ok()?.provider;
            Adapter::new(&p).map(|a| a.id)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_loose_types_and_rejects_bad_requests() {
        let dir = std::env::temp_dir().join(format!("d{}", &new_id()[..8]));
        fs::create_dir_all(dir.join("sub")).unwrap();
        let why = |s: &str| match load(s) {
            Ok(q) => problem(&q, "0001-a", &dir, &dir),
            Err(e) => Some(e),
        };
        for ok in [
            r#"{"id":"0001-a","kind":"run","script":"ls"}"#,
            r#"{"id":"0001-a","kind":"script","script":"ls","timeout_sec":"20","cwd":"sub"}"#,
            r#"{"id":"0001-a","kind":"keys","name":"web","keys":["C-c","Up","M-x"],"enter":1}"#,
            r#"{"id":"0001-a","kind":"jobs"}"#,
        ] {
            assert_eq!(why(ok), None, "{ok}");
        }
        for (bad, part) in [
            ("[1]", "not a JSON object"),
            ("{", "invalid JSON"),
            (r#"{"id":"x","kind":"run","script":"ls"}"#, "must equal the file name"),
            (r#"{"id":"0001-a","kind":"nope"}"#, "kind must be"),
            (r#"{"id":"0001-a","kind":"run"}"#, "script is required"),
            (r#"{"id":"0001-a","kind":"run","script":"ls","timeout_sec":"300秒"}"#, "timeout_sec"),
            (r#"{"id":"0001-a","kind":"run","script":"ls","timeout_sec":0}"#, "timeout_sec"),
            (r#"{"id":"0001-a","kind":"run","script":"ls","cwd":".."}"#, "cwd must be"),
            (r#"{"id":"0001-a","kind":"run","script":"ls","executor":"agent-tmux"}"#, "executor must be"),
            (r#"{"id":"0001-a","kind":"job","name":"A b","script":"ls"}"#, "name must match"),
            (r#"{"id":"0001-a","kind":"keys","name":"web"}"#, "keys needs"),
            (r#"{"id":"0001-a","kind":"keys","name":"web","keys":["Nope"]}"#, "invalid key"),
        ] {
            assert!(why(bad).is_some_and(|w| w.contains(part)), "{bad}: {:?}", why(bad));
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn formats_time_and_keys() {
        assert_eq!(utc(0), "1970-01-01T00:00:00Z");
        assert_eq!(utc(951_782_400_000), "2000-02-29T00:00:00Z");
        assert_eq!(utc(1_798_161_296_000), "2026-12-25T01:14:56Z");
        assert_eq!(key_bytes("C-c").unwrap(), [3]);
        assert_eq!(key_bytes("F5").unwrap(), b"\x1b[15~");
        assert!(!format!("{NOTE}{SERVICE_NOTE}").contains(['"', '\'', '\n']));
    }
}
