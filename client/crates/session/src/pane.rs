use crate::shell::{default_shell, Shell};
use crate::text;
use anyhow::{Context, Result};
use portable_pty::{native_pty_system, ChildKiller, MasterPty, PtySize};
use serde::Serialize;
use std::collections::{HashMap, VecDeque};
use std::io::{Read, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, sync_channel, Receiver, Sender, SyncSender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const RING_LIMIT: usize = 256 * 1024;
const SCROLLBACK: usize = 5000;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PaneKind {
    /// LLM の CLI が常駐するペイン。CLI が終わるとペインも閉じる。
    Cli,
    /// ログインや設定に使う通常のシェル。依頼文は送らない。
    Login,
    /// サーバーや REPL などの常駐ジョブ。シェルを挟まず、指定のプログラムを直接動かす。
    Job,
}

#[derive(Clone, Debug)]
pub struct PaneSpec {
    pub id: String,
    pub title: String,
    pub provider: String,
    pub kind: PaneKind,
    pub program: Vec<String>,
    pub cwd: PathBuf,
    pub env: Vec<(String, String)>,
    pub rows: u16,
    pub cols: u16,
    pub shell: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct PaneInfo {
    pub id: String,
    pub title: String,
    pub provider: String,
    pub kind: PaneKind,
    pub alive: bool,
    pub rows: u16,
    pub cols: u16,
}

#[derive(Debug, PartialEq, Eq)]
pub enum SubmitError {
    NotCli,
    Dead,
    /// 利用者が端末で入力している途中。
    UserTyping,
    /// 入力欄に文字が現れなかった。
    NotAccepted,
    Io(String),
}

impl std::fmt::Display for SubmitError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotCli => write!(f, "このペインには依頼文を送れません"),
            Self::Dead => write!(f, "CLI が終了しています"),
            Self::UserTyping => write!(f, "端末で入力中です"),
            Self::NotAccepted => write!(f, "CLI の入力欄に反映されませんでした"),
            Self::Io(e) => write!(f, "{e}"),
        }
    }
}
impl std::error::Error for SubmitError {}

struct State {
    parser: vt100::Parser,
    ring: VecDeque<u8>,
    subscribers: Vec<SyncSender<Vec<u8>>>,
}

pub struct Pane {
    spec: PaneSpec,
    state: Mutex<State>,
    /// 書き込みは専用スレッドで行う。CLI が入力を読まないときに、出力の読み取りまで止めないため。
    writer: Mutex<Sender<Vec<u8>>>,
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
    killer: Mutex<Box<dyn ChildKiller + Send + Sync>>,
    pid: Option<u32>,
    exited: AtomicBool,
    exit_code: Mutex<Option<u32>>,
    user_dirty: AtomicBool,
    submitting: AtomicBool,
    started: Instant,
    last_output: AtomicU64,
    output_seq: AtomicU64,
    #[cfg(windows)]
    job: Option<job::Job>,
}

impl Pane {
    pub fn start(spec: PaneSpec) -> Result<Arc<Pane>> {
        let size = PtySize { rows: spec.rows, cols: spec.cols, pixel_width: 0, pixel_height: 0 };
        let pair = native_pty_system().openpty(size).context("疑似端末を開けません")?;
        let shell = spec.shell.clone().filter(|s| !s.is_empty()).map(Shell).unwrap_or_else(default_shell);
        let mut cmd = match (spec.kind, spec.program.split_first()) {
            (PaneKind::Job, Some((exe, args))) => {
                let mut c = portable_pty::CommandBuilder::new(exe);
                c.args(args);
                c
            }
            _ => shell.command(&spec.program),
        };
        cmd.cwd(&spec.cwd);
        cmd.env("TERM", "xterm-256color");
        cmd.env("COLORTERM", "truecolor");
        for (k, v) in &spec.env {
            cmd.env(k, v);
        }
        let mut child = pair.slave.spawn_command(cmd).with_context(|| format!("{} を起動できません", shell.0))?;
        drop(pair.slave);
        let pid = child.process_id();
        let reader = pair.master.try_clone_reader()?;
        let mut writer = pair.master.take_writer()?;
        let (tx, rx) = channel::<Vec<u8>>();
        std::thread::Builder::new().name(format!("pane-write-{}", spec.id)).spawn(move || {
            for data in rx {
                if writer.write_all(&data).and_then(|()| writer.flush()).is_err() {
                    break;
                }
            }
        })?;
        let pane = Arc::new(Pane {
            state: Mutex::new(State {
                parser: vt100::Parser::new(spec.rows, spec.cols, SCROLLBACK),
                ring: VecDeque::new(),
                subscribers: Vec::new(),
            }),
            writer: Mutex::new(tx),
            master: Mutex::new(Some(pair.master)),
            killer: Mutex::new(child.clone_killer()),
            pid,
            exited: AtomicBool::new(false),
            exit_code: Mutex::new(None),
            user_dirty: AtomicBool::new(false),
            submitting: AtomicBool::new(false),
            started: Instant::now(),
            last_output: AtomicU64::new(0),
            output_seq: AtomicU64::new(0),
            #[cfg(windows)]
            job: pid.and_then(job::Job::for_process),
            spec,
        });
        let p = pane.clone();
        std::thread::Builder::new().name(format!("pane-read-{}", p.spec.id)).spawn(move || p.read_loop(reader))?;
        let p = pane.clone();
        std::thread::Builder::new().name(format!("pane-wait-{}", p.spec.id)).spawn(move || {
            *p.exit_code.lock().unwrap() = child.wait().ok().map(|s| s.exit_code());
            p.exited.store(true, Ordering::SeqCst);
            // 最後の出力を読み終える時間を置いてから閉じる(ConPTY は閉じるまで読み取りが終わらない)
            std::thread::sleep(Duration::from_millis(200));
            p.master.lock().unwrap().take();
            p.state.lock().unwrap().subscribers.clear();
        })?;
        Ok(pane)
    }

    fn read_loop(&self, mut reader: Box<dyn Read + Send>) {
        let mut buf = [0u8; 8192];
        let mut responder = text::QueryResponder::default();
        while let Ok(n) = reader.read(&mut buf) {
            if n == 0 {
                break;
            }
            let data = &buf[..n];
            let reply = {
                let mut st = self.state.lock().unwrap();
                st.parser.process(data);
                st.ring.extend(data);
                let over = st.ring.len().saturating_sub(RING_LIMIT);
                st.ring.drain(..over);
                // 受け取りが遅い相手は切り離す(再接続すれば画面全体を取り直せる)
                st.subscribers.retain(|s| s.try_send(data.to_vec()).is_ok());
                let (r, c) = st.parser.screen().cursor_position();
                responder.feed(data, (r + 1, c + 1))
            };
            self.last_output.store(self.started.elapsed().as_millis() as u64, Ordering::SeqCst);
            self.output_seq.fetch_add(1, Ordering::SeqCst);
            if !reply.is_empty() {
                let _ = self.write_raw(&reply);
            }
        }
    }

    pub fn spec(&self) -> &PaneSpec {
        &self.spec
    }
    pub fn id(&self) -> &str {
        &self.spec.id
    }
    pub fn pid(&self) -> Option<u32> {
        self.pid
    }
    pub fn is_alive(&self) -> bool {
        !self.exited.load(Ordering::SeqCst)
    }
    pub fn exit_code(&self) -> Option<u32> {
        *self.exit_code.lock().unwrap()
    }
    pub fn info(&self) -> PaneInfo {
        let (rows, cols) = self.state.lock().unwrap().parser.screen().size();
        PaneInfo {
            id: self.spec.id.clone(),
            title: self.spec.title.clone(),
            provider: self.spec.provider.clone(),
            kind: self.spec.kind,
            alive: self.is_alive(),
            rows,
            cols,
        }
    }
    /// 最後の出力からの経過時間。
    pub fn quiet_for(&self) -> Duration {
        let now = self.started.elapsed().as_millis() as u64;
        Duration::from_millis(now.saturating_sub(self.last_output.load(Ordering::SeqCst)))
    }
    pub fn output_seq(&self) -> u64 {
        self.output_seq.load(Ordering::SeqCst)
    }
    pub fn user_typing(&self) -> bool {
        self.user_dirty.load(Ordering::SeqCst)
    }
    pub fn clear_user_typing(&self) {
        self.user_dirty.store(false, Ordering::SeqCst);
    }

    /// 現在見えている画面。
    pub fn screen(&self) -> String {
        let st = self.state.lock().unwrap();
        let screen = st.parser.screen();
        let rows: Vec<String> = screen.rows(0, screen.size().1).collect();
        rows.join("\n").trim_end().to_string()
    }

    /// 流れて消えた行も含む全文。
    pub fn transcript(&self) -> String {
        let mut st = self.state.lock().unwrap();
        let (rows, cols) = st.parser.screen().size();
        st.parser.screen_mut().set_scrollback(usize::MAX);
        let mut offset = st.parser.screen().scrollback();
        let mut lines: Vec<String> = Vec::new();
        while offset > 0 {
            st.parser.screen_mut().set_scrollback(offset);
            let take = offset.min(rows as usize);
            lines.extend(st.parser.screen().rows(0, cols).take(take));
            offset -= take;
        }
        st.parser.screen_mut().set_scrollback(0);
        lines.extend(st.parser.screen().rows(0, cols));
        while lines.last().is_some_and(|l| l.trim().is_empty()) {
            lines.pop();
        }
        lines.join("\n")
    }

    pub fn write_raw(&self, data: &[u8]) -> Result<()> {
        self.writer.lock().unwrap().send(data.to_vec()).context("端末が閉じています")
    }

    /// 文字列をそのまま打ち込む(Enter は送らない)。
    pub fn type_text(&self, s: &str) -> Result<()> {
        if cfg!(windows) {
            return self.write_raw(text::conpty_text(&s.replace('\n', "\r")).as_bytes());
        }
        self.write_raw(s.as_bytes())
    }

    /// 端末タブや attach からの入力。
    pub fn user_input(&self, data: &[u8]) -> Result<()> {
        let data = text::strip_terminal_replies(data);
        if data.is_empty() {
            return Ok(());
        }
        // 依頼文の送信中に混ざらないよう待つ
        let start = Instant::now();
        while self.submitting.load(Ordering::SeqCst) && start.elapsed() < Duration::from_secs(10) {
            std::thread::sleep(Duration::from_millis(20));
        }
        match data.last() {
            Some(b'\r' | 0x03 | 0x15) => self.user_dirty.store(false, Ordering::SeqCst),
            _ if data[0] == 0x1b && !data.starts_with(b"\x1b[200~") => {}
            _ => self.user_dirty.store(true, Ordering::SeqCst),
        }
        self.write_raw(&data)
    }

    /// 依頼文を貼り付けとして送り、入力欄に現れたのを確かめてから Enter を送る。
    pub fn submit(&self, prompt: &str) -> Result<(), SubmitError> {
        self.paste_then(prompt, true)
    }

    /// Enter を送らずに入力欄へ入れる。
    pub fn paste_only(&self, prompt: &str) -> Result<(), SubmitError> {
        self.paste_then(prompt, false)
    }

    fn paste_then(&self, prompt: &str, enter: bool) -> Result<(), SubmitError> {
        if self.spec.kind != PaneKind::Cli {
            return Err(SubmitError::NotCli);
        }
        if !self.is_alive() {
            return Err(SubmitError::Dead);
        }
        if self.user_typing() {
            return Err(SubmitError::UserTyping);
        }
        self.submitting.store(true, Ordering::SeqCst);
        let r = self.paste(prompt).and_then(|()| {
            if enter {
                self.write_raw(b"\r").map_err(|e| SubmitError::Io(e.to_string()))?;
            }
            Ok(())
        });
        self.submitting.store(false, Ordering::SeqCst);
        r
    }

    fn paste(&self, prompt: &str) -> Result<(), SubmitError> {
        let clean = text::guard_leading(&text::sanitize(prompt));
        let clean = clean.trim_end();
        let before = self.screen();
        // Windows では ConPTY が貼り付けモードの通知を隠すことがあるため、常に貼り付けとして送る
        let bracketed = cfg!(windows) || self.state.lock().unwrap().parser.screen().bracketed_paste();
        let body = if bracketed {
            let body = clean.replace('\n', "\r");
            format!("\x1b[200~{}\x1b[201~", if cfg!(windows) { text::conpty_text(&body) } else { body })
        } else {
            clean.to_string() // 改行は LF(Ctrl+J)のまま送る
        };
        for chunk in body.as_bytes().chunks(1024) {
            self.write_raw(chunk).map_err(|e| SubmitError::Io(e.to_string()))?;
            if body.len() > 1024 {
                std::thread::sleep(Duration::from_millis(4));
            }
        }
        let start = Instant::now();
        while start.elapsed() < Duration::from_secs(8) {
            std::thread::sleep(Duration::from_millis(40));
            if !self.is_alive() {
                return Err(SubmitError::Dead);
            }
            if text::paste_visible(&before, &self.screen(), clean) {
                // 描画が落ち着く前の Enter は取りこぼされることがある
                std::thread::sleep(Duration::from_millis(if self.quiet_for().as_millis() < 100 { 150 } else { 40 }));
                return Ok(());
            }
        }
        Err(SubmitError::NotAccepted)
    }

    /// 今の画面を描き直すデータと、以後の出力。
    pub fn attach(&self) -> (Vec<u8>, Receiver<Vec<u8>>) {
        let (tx, rx) = sync_channel(1024);
        let mut st = self.state.lock().unwrap();
        let ring: Vec<u8> = st.ring.iter().copied().collect();
        // 途中から始まる制御列を避けるため、最初の改行以降から流す
        let from = if ring.len() >= RING_LIMIT { ring.iter().position(|b| *b == b'\n').map_or(0, |p| p + 1) } else { 0 };
        let mut replay = b"\x1bc".to_vec();
        replay.extend_from_slice(&ring[from..]);
        if self.is_alive() {
            st.subscribers.push(tx);
        }
        (replay, rx)
    }

    pub fn resize(&self, rows: u16, cols: u16) -> Result<()> {
        let (rows, cols) = (rows.clamp(5, 300), cols.clamp(20, 500));
        if let Some(m) = self.master.lock().unwrap().as_ref() {
            m.resize(PtySize { rows, cols, pixel_width: 0, pixel_height: 0 })?;
        }
        self.state.lock().unwrap().parser.screen_mut().set_size(rows, cols);
        Ok(())
    }

    /// 子孫も含めて終了させる。
    pub fn kill(&self) {
        #[cfg(unix)]
        if let (Some(pid), true) = (self.pid, self.is_alive()) {
            unsafe { libc::killpg(pid as i32, libc::SIGHUP) };
            let start = Instant::now();
            while self.is_alive() && start.elapsed() < Duration::from_millis(1500) {
                std::thread::sleep(Duration::from_millis(30));
            }
            if self.is_alive() {
                unsafe { libc::killpg(pid as i32, libc::SIGKILL) };
            }
        }
        #[cfg(windows)]
        if let Some(j) = &self.job {
            j.terminate();
        }
        if self.is_alive() {
            let _ = self.killer.lock().unwrap().kill();
        }
        let start = Instant::now();
        while self.is_alive() && start.elapsed() < Duration::from_millis(1500) {
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

#[derive(Default)]
pub struct Manager {
    panes: Mutex<HashMap<String, Arc<Pane>>>,
}

impl Manager {
    pub fn start(&self, spec: PaneSpec) -> Result<Arc<Pane>> {
        let id = spec.id.clone();
        self.stop(&id);
        let pane = Pane::start(spec)?;
        self.panes.lock().unwrap().insert(id, pane.clone());
        Ok(pane)
    }
    pub fn get(&self, id: &str) -> Option<Arc<Pane>> {
        self.panes.lock().unwrap().get(id).cloned()
    }
    pub fn list(&self) -> Vec<PaneInfo> {
        let mut v: Vec<_> = self.panes.lock().unwrap().values().map(|p| p.info()).collect();
        v.sort_by(|a, b| a.id.cmp(&b.id));
        v
    }
    pub fn stop(&self, id: &str) {
        let p = self.panes.lock().unwrap().remove(id);
        if let Some(p) = p {
            p.kill();
        }
    }
    pub fn stop_all(&self) {
        let all: Vec<_> = self.panes.lock().unwrap().drain().map(|(_, p)| p).collect();
        let threads: Vec<_> = all.into_iter().map(|p| std::thread::spawn(move || p.kill())).collect();
        for t in threads {
            let _ = t.join();
        }
    }
}

impl Drop for Manager {
    fn drop(&mut self) {
        self.stop_all();
    }
}

#[cfg(windows)]
pub(crate) mod job {
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::*;
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    /// 本体が落ちても子孫を残さないためのジョブ。
    pub struct Job(HANDLE);
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    impl Job {
        pub fn for_process(pid: u32) -> Option<Job> {
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return None;
                }
                let me = Job(handle);
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const _,
                    std::mem::size_of_val(&info) as u32,
                );
                let p = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
                if p.is_null() {
                    return None;
                }
                let ok = AssignProcessToJobObject(handle, p);
                CloseHandle(p);
                (ok != 0).then_some(me)
            }
        }
        pub fn terminate(&self) {
            unsafe { TerminateJobObject(self.0, 1) };
        }
    }
    impl Drop for Job {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }
}
