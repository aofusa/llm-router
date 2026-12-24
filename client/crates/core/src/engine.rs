//! 会話の進行役。サービスの選択、常駐ペインの割り当て、送信、結果の判定、切り替えを行う。
use crate::handoff::{self, Partial};
use crate::proxy::{self, Relay};
use crate::settings::{ProviderSettings, Settings};
use crate::store::{Conversation, Message, ProviderSession, Run, Store};
use crate::{cli, new_id, now_ms};
use ac_providers::{
    classify_error_text, classify_known_error, extract_answer, hook_settings, is_external_write, parse_approval, parse_hook, Adapter, FailKind, HookEvent, Kind, Launch,
    ScreenState,
};
use ac_session::{ipc, Manager, Pane, PaneKind, PaneSpec, SubmitError};
use anyhow::{bail, Context, Result};
use base64::Engine as _;
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};

pub type Judge = Arc<dyn Fn(&str) -> Option<FailKind> + Send + Sync>;
pub type EventSink = Arc<dyn Fn(Value) + Send + Sync>;

pub trait SecretStore: Send + Sync {
    fn get(&self) -> Option<String>;
    fn set(&self, value: Option<&str>) -> Result<()>;
}

pub struct EngineOptions {
    pub data_dir: PathBuf,
    /// フックとして呼ぶ実行ファイル(通常は自分自身)。
    pub hook_exe: String,
    pub on_event: EventSink,
    pub judge: Option<Judge>,
    pub secrets: Arc<dyn SecretStore>,
    /// CLI を探す PATH。
    pub path: Option<String>,
    /// 窓があるか。なければ `Show` を断り、`Quit` を受け付ける。
    pub window: bool,
    /// 試験用に、すべてのペインへ渡す環境変数。
    pub extra_env: Vec<(String, String)>,
}

#[derive(Clone, Debug, Serialize)]
pub struct ProviderStatus {
    pub id: String,
    /// ready / rate_limited / auth_required / error / missing / disabled
    pub state: String,
    pub reason: String,
    /// この時刻まで自動では使わない(0 は期限なし)。
    pub until: i64,
    pub command: String,
    pub version: String,
}

#[derive(Clone)]
struct Resident {
    pane: Arc<Pane>,
    provider: String,
    conversation: Option<String>,
    key: String,
    session_id: String,
    hooks_seen: Arc<AtomicBool>,
    /// 利用者が端末から直接送った依頼への応答待ち。
    terminal_turn: Arc<AtomicBool>,
    last_used: i64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Approval {
    pub id: String,
    pub conversation_id: String,
    pub pane_id: String,
    pub provider: String,
    pub tool: String,
    pub input: Value,
    pub question: String,
    /// 空なら画面から読み取れなかったので、端末で操作してもらう。
    pub options: Vec<(String, String)>,
}

pub(crate) struct Turn {
    stop: AtomicBool,
    hooks: Sender<HookEvent>,
    approval: Mutex<Option<Approval>>,
    /// 直前に答えた承認。CLI が画面を消すまで、同じ表示を新しい承認と取り違えないために使う。
    answered: Mutex<Option<(Approval, Instant)>>,
    /// 端末で利用者の操作を待っている理由とペイン。
    pub(crate) attention: Mutex<Option<Value>>,
    /// 依頼を CLI に送ったか。それより前に届いた知らせは、利用者が端末から行ったやり取りのもの。
    sent: AtomicBool,
    pub(crate) message_id: String,
}

#[derive(Clone, Default)]
pub struct SendOptions {
    /// 必ず使える必要がある連携。
    pub connectors: Vec<String>,
    /// 会話の指定に関係なく、使えるサービスに切り替える。
    pub any_provider: bool,
}

enum Outcome {
    Completed(String),
    Failed(FailKind, String),
    Stopped,
}

struct Attempt {
    outcome: Outcome,
    text: String,
    tools: Vec<String>,
    wrote: bool,
    /// 依頼文を CLI に渡したか。
    sent: bool,
}

pub struct Engine {
    pub store: Store,
    pub panes: Manager,
    pub(crate) opts: EngineOptions,
    pub(crate) relay: Relay,
    settings: RwLock<Settings>,
    status: Mutex<HashMap<String, ProviderStatus>>,
    residents: Mutex<HashMap<String, Resident>>,
    /// ペインの割り当てを 1 つずつ行うための鍵。
    assign: Mutex<()>,
    pub(crate) turns: Mutex<HashMap<String, Arc<Turn>>>,
    pub(crate) viewers: Mutex<HashMap<String, Arc<AtomicBool>>>,
    closing: AtomicBool,
    pub(crate) dispatcher: crate::dispatch::Dispatcher,
    pub(crate) services: crate::services::Services,
}

impl Engine {
    pub fn new(opts: EngineOptions) -> Result<Arc<Engine>> {
        std::fs::create_dir_all(&opts.data_dir)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&opts.data_dir, std::fs::Permissions::from_mode(0o700))?;
        }
        let store = Store::open(&opts.data_dir.join("app-connector.db"))?;
        let settings = store.settings()?;
        let relay = Relay::start()?;
        relay.set(proxy::resolve(&settings.proxy, &opts.secrets.get().unwrap_or_default()));
        let e = Arc::new(Engine {
            store,
            panes: Manager::default(),
            relay,
            settings: RwLock::new(settings),
            status: Mutex::default(),
            residents: Mutex::default(),
            assign: Mutex::default(),
            turns: Mutex::default(),
            viewers: Mutex::default(),
            closing: AtomicBool::new(false),
            dispatcher: Default::default(),
            services: Default::default(),
            opts,
        });
        std::fs::create_dir_all(e.attachments_dir())?;
        ac_session::ipc::write_private(&e.hook_file(), &serde_json::to_vec_pretty(&hook_settings(&e.opts.hook_exe))?)?;
        e.make_workspace_root()?;
        e.install_workspace_hooks()?;
        ipc::serve(&e.opts.data_dir, Arc::new(Gate(Arc::downgrade(&e))))?;
        e.prune_history();
        e.start_dispatcher();
        Ok(e)
    }

    pub fn workspace(&self) -> PathBuf {
        self.opts.data_dir.join("workspace")
    }
    pub fn attachments_dir(&self) -> PathBuf {
        self.workspace().join("attachments")
    }
    fn hook_file(&self) -> PathBuf {
        self.opts.data_dir.join("cli-hooks.json")
    }

    /// アプリ専用フォルダを、それだけで独立した git のルートにする(中身は空)。
    /// 親が別の持ち主のリポジトリだと Grok がフックを読み込まず、Claude の信頼の確認も親全体が対象になるため。
    fn make_workspace_root(&self) -> Result<()> {
        let git = self.workspace().join(".git");
        if git.exists() {
            return Ok(());
        }
        for d in ["objects", "refs/heads"] {
            std::fs::create_dir_all(git.join(d))?;
        }
        std::fs::write(git.join("config"), "[core]\n\trepositoryformatversion = 0\n\tbare = false\n")?;
        std::fs::write(git.join("HEAD"), "ref: refs/heads/main\n")?;
        Ok(())
    }

    /// Grok は起動引数でフックを渡せないので、アプリ専用フォルダのプロジェクト設定として置く。
    /// 利用者の `~/.grok` には触れない。利用者が選んだ作業フォルダでは画面の読み取りだけで動く。
    fn install_workspace_hooks(&self) -> Result<()> {
        let dir = self.workspace().join(".grok").join("hooks");
        std::fs::create_dir_all(&dir)?;
        std::fs::write(dir.join("app-connector.json"), serde_json::to_vec_pretty(&hook_settings(&self.opts.hook_exe))?)?;
        Ok(())
    }

    pub fn emit(&self, v: Value) {
        (self.opts.on_event)(v);
    }

    pub fn settings(&self) -> Settings {
        self.settings.read().unwrap().clone()
    }

    pub fn update_settings(self: &Arc<Self>, s: Settings) -> Result<Settings> {
        let s = s.validate().map_err(anyhow::Error::msg)?;
        self.store.save_settings(&s)?;
        *self.settings.write().unwrap() = s.clone();
        self.reload_proxy();
        // 待機中のペインは古い設定で起動しているので入れ替える
        self.drop_idle();
        self.prune_history();
        self.start_dispatcher();
        let me = self.clone();
        std::thread::spawn(move || {
            me.refresh_providers();
            me.prewarm();
        });
        self.emit(json!({ "type": "settings", "settings": s }));
        Ok(s)
    }

    pub fn reload_proxy(&self) {
        let s = self.settings();
        self.relay.set(proxy::resolve(&s.proxy, &self.opts.secrets.get().unwrap_or_default()));
    }

    fn prune_history(&self) {
        let days = self.settings().history_days as i64;
        if days == 0 {
            return;
        }
        if let Ok(ids) = self.store.conversations_older_than(now_ms() - days * 86_400_000) {
            for id in ids {
                let _ = self.delete_conversation(&id);
            }
        }
    }

    pub fn delete_conversation(&self, id: &str) -> Result<()> {
        self.store.conversation(id)?;
        self.stop_turn(id);
        self.close_conversation_panes(id);
        self.forget_conversation(id);
        self.store.delete_conversation(id)?;
        let dir = self.attachments_dir().join(id);
        if uuid::Uuid::parse_str(id).is_ok() && dir.is_dir() {
            std::fs::remove_dir_all(dir)?;
        }
        Ok(())
    }

    pub(crate) fn close_conversation_panes(&self, id: &str) {
        let panes: Vec<String> = self.residents.lock().unwrap().iter().filter(|(_, r)| r.conversation.as_deref() == Some(id)).map(|(k, _)| k.clone()).collect();
        for p in panes {
            self.close_pane(&p);
        }
    }

    pub(crate) fn is_closing(&self) -> bool {
        self.closing.load(Ordering::SeqCst)
    }

    /// 利用者がこの会話の端末に入力している途中か。
    pub(crate) fn typing_in(&self, conversation: &str) -> bool {
        self.residents.lock().unwrap().values().any(|r| r.conversation.as_deref() == Some(conversation) && r.pane.user_typing())
    }

    /// このフォルダで最後に使った会話(作業を任せるための会話は除く)。
    pub(crate) fn recent_conversation(&self, cwd: &Path) -> Option<String> {
        let task = self.task_conversation();
        self.residents.lock().unwrap().values().filter(|r| r.pane.spec().cwd == cwd && r.conversation.is_some() && r.conversation != task).max_by_key(|r| r.last_used)?.conversation.clone()
    }

    // ---- サービスの状態 ----

    pub fn statuses(&self) -> Vec<ProviderStatus> {
        let st = self.status.lock().unwrap();
        let now = now_ms();
        self.settings()
            .providers
            .iter()
            .map(|p| {
                let mut s = st.get(&p.id).cloned().unwrap_or_else(|| ProviderStatus {
                    id: p.id.clone(),
                    state: "unknown".into(),
                    reason: "確認中".into(),
                    until: 0,
                    command: String::new(),
                    version: String::new(),
                });
                if !p.enabled {
                    s.state = "disabled".into();
                    s.reason = "設定で無効".into();
                } else if s.until > 0 && s.until <= now {
                    s.state = "ready".into();
                    s.reason.clear();
                    s.until = 0;
                }
                s
            })
            .collect()
    }

    fn set_status(&self, id: &str, state: &str, reason: &str, until: i64) {
        {
            let mut m = self.status.lock().unwrap();
            if let Some(s) = m.get_mut(id) {
                (s.state, s.reason, s.until) = (state.into(), reason.into(), until);
            }
        }
        self.emit(json!({ "type": "providers", "providers": self.statuses() }));
    }

    pub fn reset_status(&self, id: &str) {
        self.set_status(id, "ready", "", 0);
    }

    pub fn refresh_providers(&self) {
        let threads: Vec<_> = self
            .settings()
            .providers
            .into_iter()
            .filter_map(|p| Some((Adapter::new(&p.id)?, p)))
            .map(|(a, p)| {
                let path = self.opts.path.clone();
                std::thread::spawn(move || (p.id.clone(), cli::find(&a, &p.command, path.as_deref())))
            })
            .collect();
        for t in threads {
            let Ok((id, found)) = t.join() else { continue };
            let mut m = self.status.lock().unwrap();
            let old = m.get(&id).cloned();
            let s = match found {
                Ok(f) => {
                    let keep = old.filter(|o| matches!(o.state.as_str(), "rate_limited" | "auth_required" | "error"));
                    let (state, reason, until) = keep.map_or(("ready".into(), String::new(), 0), |o| (o.state, o.reason, o.until));
                    ProviderStatus { id: id.clone(), state, reason, until, command: f.command, version: f.version }
                }
                Err(reason) => ProviderStatus { id: id.clone(), state: "missing".into(), reason, until: 0, command: String::new(), version: String::new() },
            };
            m.insert(id, s);
        }
        self.emit(json!({ "type": "providers", "providers": self.statuses() }));
    }

    /// 対話せずにログイン状態だけを聞く。資格情報は読まない。
    pub fn check_login(&self, id: &str) -> Option<bool> {
        let command = self.status.lock().unwrap().get(id)?.command.clone();
        if command.is_empty() {
            return None;
        }
        let path = self.opts.path.as_deref();
        let run = |args: &[&str]| cli::run(&command, args, path, &self.cli_env(), Duration::from_secs(20)).ok();
        match Adapter::new(id)?.kind {
            Kind::Claude | Kind::Mock => {
                let o = run(&["auth", "status"])?;
                let v: Value = serde_json::from_str(o.text.get(o.text.find('{')?..)?.trim()).ok()?;
                v["loggedIn"].as_bool()
            }
            Kind::Grok => Some(!run(&["models"])?.text.to_lowercase().contains("not authenticated")),
        }
    }

    pub(crate) fn cli_env(&self) -> Vec<(String, String)> {
        let mut v = self.relay.env(&self.settings().proxy);
        v.extend(self.opts.extra_env.iter().cloned());
        v
    }

    pub(crate) fn command_of(&self, id: &str) -> Result<String> {
        let c = self.status.lock().unwrap().get(id).map(|s| s.command.clone()).unwrap_or_default();
        if c.is_empty() {
            let title = Adapter::new(id).map_or(id.to_string(), |a| a.title);
            bail!("{title} の CLI が見つかりません");
        }
        Ok(c)
    }

    // ---- 常駐ペイン ----

    pub(crate) fn spec(&self, id: &str, title: &str, provider: &str, kind: PaneKind, program: Vec<String>, cwd: PathBuf) -> PaneSpec {
        let mut env = self.cli_env();
        env.push(("APP_CONNECTOR_DATA_DIR".into(), self.opts.data_dir.to_string_lossy().into()));
        if kind == PaneKind::Cli {
            env.push(("APP_CONNECTOR_PANE".into(), id.into()));
            env.push(("APP_CONNECTOR_PROVIDER".into(), provider.into()));
            env.extend(Adapter::new(provider).iter().flat_map(|a| a.env()).map(|(k, v)| (k.to_string(), v.to_string())));
        }
        PaneSpec { id: id.into(), title: title.into(), provider: provider.into(), kind, program, cwd, env, rows: 40, cols: 120, shell: Some(self.settings().shell) }
    }

    pub(crate) fn cwd_of(&self, c: Option<&Conversation>) -> PathBuf {
        let own = c.map(|c| c.cwd.clone()).filter(|d| !d.is_empty()).unwrap_or_else(|| self.settings().default_cwd);
        if own.is_empty() {
            self.workspace()
        } else {
            own.into()
        }
    }

    /// 作業フォルダの外から読ませるフォルダ。Claude が追加のたびに確認を求めるので、添付のある会話だけに渡す。
    fn add_dirs(&self, conv: Option<&Conversation>, cwd: &Path) -> Vec<String> {
        let attached = conv.is_some_and(|c| self.store.attachments(&c.id).is_ok_and(|a| !a.is_empty()));
        if attached && cwd != self.workspace() {
            vec![self.attachments_dir().to_string_lossy().into()]
        } else {
            vec![]
        }
    }

    /// ファイル経由で任された作業を、確認なしで進めるか。「実行の前に確認する」がオンなら進めない。
    fn runs_unattended(&self, conv: Option<&Conversation>) -> bool {
        let s = self.settings().commands;
        s.enabled && !s.approve && conv.is_some_and(|c| self.is_task_conversation(&c.id))
    }

    /// 起動条件。これが変わったら CLI を起動し直す。
    fn launch_key(&self, command: &str, model: &str, effort: &str, cwd: &Path, add_dirs: &[String], auto: bool) -> String {
        let s = self.settings();
        let proxy_on = self.relay.upstream().is_some();
        format!("{command}|{model}|{effort}|{}|{add_dirs:?}|{}|{}|{proxy_on}|{}|{}|{auto}", cwd.display(), s.permission_mode, s.shell, s.proxy.no_proxy, self.request_note(cwd))
    }

    #[allow(clippy::too_many_arguments)]
    fn launch(&self, a: &Adapter, command: &str, conv: Option<&Conversation>, model: &str, effort: &str, cwd: PathBuf, session: String, resume: bool) -> Result<Resident> {
        if !cwd.is_dir() {
            bail!("作業フォルダが見つかりません: {}", cwd.display());
        }
        let own = cwd == self.workspace();
        let l = Launch {
            command: command.into(),
            model: model.into(),
            effort: effort.into(),
            session_id: session.clone(),
            resume,
            permission_mode: self.settings().permission_mode,
            settings_file: Some(self.hook_file().to_string_lossy().into()),
            add_dirs: self.add_dirs(conv, &cwd),
            trust_project: own,
            note: self.request_note(&cwd),
            auto_approve: self.runs_unattended(conv),
        };
        let key = self.launch_key(command, model, effort, &cwd, &l.add_dirs, l.auto_approve);
        let id = format!("{}-{}", a.id, &new_id()[..8]);
        let title = conv.map_or("待機中".to_string(), |c| c.title.clone());
        let pane = self.panes.start(self.spec(&id, &title, &a.id, PaneKind::Cli, a.args(&l), cwd))?;
        let r = Resident {
            pane,
            provider: a.id.clone(),
            conversation: conv.map(|c| c.id.clone()),
            key,
            session_id: session,
            hooks_seen: Arc::default(),
            terminal_turn: Arc::default(),
            last_used: now_ms(),
        };
        self.residents.lock().unwrap().insert(id, r.clone());
        self.emit(json!({ "type": "panes" }));
        Ok(r)
    }

    pub fn close_pane(&self, id: &str) {
        self.residents.lock().unwrap().remove(id);
        self.panes.stop(id);
        self.emit(json!({ "type": "panes" }));
    }

    fn drop_idle(&self) {
        let idle: Vec<String> = self.residents.lock().unwrap().iter().filter(|(_, r)| r.conversation.is_none()).map(|(k, _)| k.clone()).collect();
        for id in idle {
            self.close_pane(&id);
        }
    }

    /// 常駐の上限を超えた分を、使っていない順に終える。続きは `--resume` で再開できる。
    fn evict(&self, keep: &str) {
        let max = self.settings().max_resident;
        loop {
            let victim = {
                let rs = self.residents.lock().unwrap();
                let turns = self.turns.lock().unwrap();
                let mut last: HashMap<&str, i64> = HashMap::new();
                for r in rs.values() {
                    if let Some(c) = r.conversation.as_deref() {
                        let e = last.entry(c).or_default();
                        *e = (*e).max(r.last_used);
                    }
                }
                if last.len() <= max {
                    return;
                }
                let busy = |c: &str| c == keep || turns.contains_key(c) || rs.values().any(|r| r.conversation.as_deref() == Some(c) && r.pane.user_typing());
                last.iter().filter(|(c, _)| !busy(c)).min_by_key(|(_, t)| **t).map(|(c, _)| c.to_string())
            };
            let Some(c) = victim else { return };
            let ids: Vec<String> = self.residents.lock().unwrap().iter().filter(|(_, r)| r.conversation.as_deref() == Some(&c)).map(|(k, _)| k.clone()).collect();
            for id in ids {
                self.close_pane(&id);
            }
        }
    }

    /// 有効なサービスを 1 つずつ、入力待ちの状態で用意しておく。
    pub fn prewarm(self: &Arc<Self>) {
        let s = self.settings();
        if !s.prewarm || self.closing.load(Ordering::SeqCst) {
            return;
        }
        let _g = self.assign.lock().unwrap();
        for p in s.providers.iter().filter(|p| p.enabled) {
            let Some(a) = Adapter::new(&p.id) else { continue };
            let ready = self.statuses().iter().any(|x| x.id == p.id && x.state == "ready");
            let exists = self.residents.lock().unwrap().values().any(|r| r.provider == p.id && r.conversation.is_none() && r.pane.is_alive());
            if let (true, false, Ok(cmd)) = (ready, exists, self.command_of(&p.id)) {
                let _ = self.launch(&a, &cmd, None, &p.model, &p.effort, self.cwd_of(None), new_id(), false);
            }
        }
    }

    fn acquire(&self, a: &Adapter, conv: &Conversation, model: &str, effort: &str) -> Result<Resident> {
        let _g = self.assign.lock().unwrap();
        let command = self.command_of(&a.id)?;
        let cwd = self.cwd_of(Some(conv));
        let key = self.launch_key(&command, model, effort, &cwd, &self.add_dirs(Some(conv), &cwd), self.runs_unattended(Some(conv)));
        let find = |f: &dyn Fn(&Resident) -> bool| self.residents.lock().unwrap().iter().find(|(_, r)| r.provider == a.id && f(r)).map(|(k, r)| (k.clone(), r.clone()));
        if let Some((id, r)) = find(&|r| r.conversation.as_deref() == Some(&conv.id)) {
            if r.pane.is_alive() && r.key == key {
                if let Some(x) = self.residents.lock().unwrap().get_mut(&id) {
                    x.last_used = now_ms();
                }
                return Ok(r);
            }
            self.close_pane(&id);
        }
        let saved = self.store.provider_session(&conv.id, &a.id)?.filter(|s| s.turns > 0);
        let r = match saved {
            Some(s) => self.launch(a, &command, Some(conv), model, effort, cwd, s.session_id, true)?,
            None => match find(&|r| r.conversation.is_none() && r.key == key && r.pane.is_alive() && !r.pane.user_typing()) {
                Some((id, mut r)) => {
                    r.conversation = Some(conv.id.clone());
                    r.last_used = now_ms();
                    self.residents.lock().unwrap().insert(id, r.clone());
                    r
                }
                None => self.launch(a, &command, Some(conv), model, effort, cwd, new_id(), false)?,
            },
        };
        self.evict(&conv.id);
        Ok(r)
    }

    /// 会話につながっているペイン(端末タブ用)。
    pub fn conversation_panes(&self) -> Vec<Value> {
        let rs = self.residents.lock().unwrap();
        self.panes
            .list()
            .into_iter()
            .map(|i| {
                let conv = rs.get(&i.id).and_then(|r| r.conversation.clone());
                let mut v = serde_json::to_value(&i).unwrap_or_default();
                if let Some(c) = conv.as_deref().and_then(|c| self.store.conversation(c).ok()) {
                    v["title"] = c.title.into();
                }
                v["conversation_id"] = json!(conv);
                v
            })
            .collect()
    }

    /// ログインや設定のためのシェルを開き、コマンドを入力する。
    pub fn open_shell(self: &Arc<Self>, provider: &str, command: Option<&str>) -> Result<String> {
        let id = format!("shell-{}", &new_id()[..8]);
        let title = Adapter::new(provider).map_or("シェル".into(), |a| format!("{} の操作", a.title));
        let pane = self.panes.start(self.spec(&id, &title, provider, PaneKind::Login, vec![], self.workspace()))?;
        self.emit(json!({ "type": "panes" }));
        if let Some(c) = command {
            if c.chars().any(char::is_control) {
                bail!("コマンドが正しくありません");
            }
            let line = format!("{c}\r");
            let p = pane.clone();
            std::thread::spawn(move || {
                // シェルの準備ができてから入力する
                let t = Instant::now();
                while t.elapsed() < Duration::from_secs(12) && !(p.output_seq() > 0 && p.quiet_for() > Duration::from_millis(700)) {
                    std::thread::sleep(Duration::from_millis(50));
                }
                let _ = p.write_raw(line.as_bytes());
            });
        }
        // 利用者が操作を終えたら使える状態に戻す
        if self.statuses().iter().any(|s| s.id == provider && s.state != "missing") {
            let (me, provider) = (self.clone(), provider.to_string());
            std::thread::spawn(move || {
                let t = Instant::now();
                while t.elapsed() < Duration::from_secs(900) && !me.closing.load(Ordering::SeqCst) {
                    std::thread::sleep(Duration::from_secs(5));
                    let alive = pane.is_alive();
                    let waiting = me.statuses().iter().any(|s| s.id == provider && s.state == "auth_required");
                    if waiting && me.check_login(&provider) == Some(true) {
                        me.reset_status(&provider);
                        me.drop_idle();
                        me.prewarm();
                    }
                    if !alive {
                        break;
                    }
                }
            });
        }
        Ok(id)
    }

    // ---- 会話 ----

    pub fn stop_turn(&self, conversation: &str) {
        if let Some(t) = self.turns.lock().unwrap().get(conversation) {
            t.stop.store(true, Ordering::SeqCst);
        }
    }

    pub fn approvals(&self) -> Vec<Approval> {
        let mut v: Vec<_> = self.turns.lock().unwrap().values().filter_map(|t| t.approval.lock().unwrap().clone()).collect();
        v.extend(self.command_approvals());
        v
    }

    /// 利用者が選んだ選択肢だけを送る。画面に今その選択肢が出ていることを確かめる。
    pub fn answer_approval(&self, conversation: &str, approval_id: &str, key: &str) -> Result<()> {
        if approval_id.starts_with("cmd-") {
            return self.answer_command(approval_id, key);
        }
        let turn = self.turns.lock().unwrap().get(conversation).cloned().context("承認待ちはありません")?;
        let mut slot = turn.approval.lock().unwrap();
        let a = slot.clone().filter(|a| a.id == approval_id).context("この承認はすでに終わっています")?;
        let pane = self.panes.get(&a.pane_id).context("端末が閉じています")?;
        let shown = parse_approval(&pane.screen()).context("画面で承認を確認できません。端末タブで操作してください")?;
        let label = a.options.iter().find(|(k, _)| k == key).map(|(_, l)| l.clone()).context("選択肢がありません")?;
        if shown.options != a.options {
            bail!("画面の内容が変わりました。もう一度確認してください");
        }
        pane.write_raw(key.as_bytes())?;
        self.store.audit(conversation, &a.provider, "approval", &format!("{}: {label}", a.tool))?;
        *turn.answered.lock().unwrap() = Some((a, Instant::now()));
        *slot = None;
        self.emit(json!({ "type": "approval_done", "conversation_id": conversation, "approval_id": approval_id }));
        Ok(())
    }

    pub fn send(self: &Arc<Self>, conversation: &str, text: &str, attachments: &[String], options: SendOptions) -> Result<Message> {
        if text.trim().is_empty() && attachments.is_empty() {
            bail!("依頼を入力してください");
        }
        let c = self.store.conversation(conversation)?;
        if self.turns.lock().unwrap().contains_key(conversation) {
            bail!("前の依頼に応答中です");
        }
        let user = self.store.add_message(conversation, "user", text, "done", "", "", "", "chat")?;
        for a in attachments {
            self.store.bind_attachment(a, conversation, &user.id)?;
        }
        if c.title == "新しい会話" {
            let title: String = text.trim().lines().next().unwrap_or("添付ファイル").chars().take(40).collect();
            self.store.save_conversation(&Conversation { title: if title.is_empty() { "添付ファイル".into() } else { title }, ..c })?;
        }
        self.emit(json!({ "type": "message", "message": user }));
        self.start(conversation, user.clone(), options)?;
        Ok(user)
    }

    /// 同じ依頼をもう一度送る。書き込み後に失敗したものも、利用者が選んだときだけここを通る。
    pub fn retry(self: &Arc<Self>, message_id: &str, options: SendOptions) -> Result<()> {
        let reply = self.store.message(message_id)?;
        let user = self.store.messages(&reply.conversation_id)?.into_iter().rfind(|m| m.role == "user" && m.seq <= reply.seq).context("元の依頼がありません")?;
        self.start(&reply.conversation_id, user, options)
    }

    fn start(self: &Arc<Self>, conversation: &str, user: Message, options: SendOptions) -> Result<()> {
        let (tx, rx) = channel();
        let turn = {
            let mut turns = self.turns.lock().unwrap();
            if turns.contains_key(conversation) {
                bail!("前の依頼に応答中です");
            }
            let reply = self.store.add_message(conversation, "assistant", "", "streaming", "", "", "", "chat")?;
            let t = Arc::new(Turn { stop: AtomicBool::new(false), hooks: tx, approval: Mutex::default(), answered: Mutex::default(), attention: Mutex::default(), sent: AtomicBool::new(false), message_id: reply.id.clone() });
            turns.insert(conversation.into(), t.clone());
            self.emit(json!({ "type": "message", "message": reply }));
            t
        };
        let (me, conv) = (self.clone(), conversation.to_string());
        std::thread::Builder::new().name("turn".into()).spawn(move || {
            if let Err(e) = me.run_turn(&conv, &user, &turn, &rx, &options) {
                let _ = me.store.finish_message(&turn.message_id, &format!("{e:#}"), "failed", "", "", "");
            }
            me.turns.lock().unwrap().remove(&conv);
            if let Ok(m) = me.store.message(&turn.message_id) {
                me.emit(json!({ "type": "message", "message": m }));
            }
            me.emit(json!({ "type": "turn_done", "conversation_id": conv, "runs": me.store.runs(&conv).unwrap_or_default() }));
            me.prewarm();
        })?;
        Ok(())
    }

    /// 使う順番と、使えないものの理由。
    fn candidates(&self, c: &Conversation, o: &SendOptions, text: &str) -> Result<(Vec<ProviderSettings>, Vec<String>)> {
        let s = self.settings();
        let statuses = self.statuses();
        let connected = self.store.connectors()?;
        let has = |p: &str, k: &str| connected.iter().any(|(cp, cc, st, _, _)| cp == p && cc == k && st == "connected");
        let pinned = !c.provider.is_empty() && !o.any_provider;
        let mut list: Vec<ProviderSettings> = s.providers.clone();
        // 本文で触れた連携は、使えるサービスを優先するだけにとどめる(話題にしただけかもしれないため)
        let hints = crate::connectors::mentioned(text);
        list.sort_by_key(|p| !hints.iter().all(|k| has(&p.id, k)));
        if pinned {
            list.sort_by_key(|p| p.id != c.provider);
            if !s.switch_when_pinned {
                list.truncate(1);
            }
        }
        let (mut ok, mut why) = (vec![], vec![]);
        for p in list {
            let title = Adapter::new(&p.id).map_or(p.id.clone(), |a| a.title);
            let Some(st) = statuses.iter().find(|x| x.id == p.id) else { continue };
            if let Some(k) = o.connectors.iter().find(|k| !has(&p.id, k)) {
                why.push(format!("{title}: {} に接続していません", crate::connectors::title(k)));
            } else if st.state != "ready" {
                let until = if st.until > 0 { format!("(約 {} 分後に再び試します)", ((st.until - now_ms()) / 60_000).max(0) + 1) } else { String::new() };
                why.push(format!("{title}: {}{until}", st.reason));
            } else {
                ok.push(p);
            }
        }
        Ok((ok, why))
    }

    fn run_turn(self: &Arc<Self>, conv_id: &str, user: &Message, turn: &Turn, rx: &Receiver<HookEvent>, o: &SendOptions) -> Result<()> {
        if self.statuses().iter().any(|s| s.state == "unknown") {
            self.refresh_providers();
        }
        let conv = self.store.conversation(conv_id)?;
        let files: Vec<_> = self.store.attachments(conv_id)?.into_iter().filter(|a| a.message_id == user.id).collect();
        let (list, mut why) = self.candidates(&conv, o, &user.content)?;
        let mut previous: Option<(String, String, Attempt)> = None;
        for p in &list {
            let a = Adapter::new(&p.id).context("知らないサービスです")?;
            let own = conv.provider == p.id;
            let model = if own && !conv.model.is_empty() { conv.model.clone() } else { p.model.clone() };
            let effort = a.map_effort(if conv.effort.is_empty() { &p.effort } else { &conv.effort });
            if let Some((from, reason, _)) = &previous {
                self.emit(json!({ "type": "switched", "conversation_id": conv_id, "message_id": turn.message_id, "from": from, "to": a.title, "reason": reason }));
            }
            self.emit(json!({ "type": "progress", "conversation_id": conv_id, "message_id": turn.message_id, "provider": p.id, "model": model, "effort": effort, "text": "" }));
            let started = now_ms();
            let session = self.store.provider_session(conv_id, &p.id)?;
            let last_seq = session.as_ref().map_or(0, |s| s.last_seq);
            let unseen: Vec<Message> =
                self.store.messages(conv_id)?.into_iter().filter(|m| m.seq > last_seq && m.seq < user.seq && matches!(m.status.as_str(), "done" | "stopped")).collect();
            let partial = previous.as_ref().map(|(from, reason, at)| Partial { provider: from, reason, output: &at.text, tools: &at.tools });
            let prompt = handoff::build(&user.content, &unseen, &files, partial);
            while rx.try_recv().is_ok() {}
            let mut at = match self.acquire(&a, &conv, &model, &effort) {
                Ok(r) => self.attempt(&a, &conv, &r, &prompt, turn, rx)?,
                Err(e) => Attempt { outcome: Outcome::Failed(FailKind::Unavailable, format!("{e:#}")), text: String::new(), tools: vec![], wrote: false, sent: false },
            };
            if let Outcome::Failed(k @ FailKind::Unknown, d) = &mut at.outcome {
                *k = classify_known_error(d).or_else(|| self.opts.judge.as_ref().filter(|_| self.settings().local_llm).and_then(|j| j(d))).unwrap_or(FailKind::Error);
            }
            let (outcome, reason) = match &at.outcome {
                Outcome::Completed(_) => ("completed".to_string(), String::new()),
                Outcome::Stopped => ("stopped".into(), String::new()),
                Outcome::Failed(k, d) => (serde_json::to_value(k)?.as_str().unwrap_or("error").into(), describe(*k, d)),
            };
            let run = Run { id: new_id(), message_id: turn.message_id.clone(), provider: p.id.clone(), outcome, reason: reason.clone(), wrote: at.wrote, started_at: started, ended_at: now_ms() };
            self.store.add_run(conv_id, &run)?;
            let done = |text: &str, status: &str| self.store.finish_message(&turn.message_id, text, status, &p.id, &model, &effort);
            match &at.outcome {
                Outcome::Completed(text) => {
                    done(text, "done")?;
                    self.remember_session(conv_id, &p.id, &turn.message_id)?;
                    return Ok(());
                }
                Outcome::Stopped => {
                    done(&at.text, "stopped")?;
                    // 渡す前に止めた依頼は、次のときに履歴として伝える
                    if at.sent {
                        self.remember_session(conv_id, &p.id, &turn.message_id)?;
                    }
                    return Ok(());
                }
                Outcome::Failed(k, _) => {
                    let s = self.settings();
                    match k {
                        FailKind::RateLimited => self.set_status(&p.id, "rate_limited", &reason, now_ms() + s.cooldown_min as i64 * 60_000),
                        FailKind::AuthRequired => self.set_status(&p.id, "auth_required", &reason, 0),
                        FailKind::Timeout | FailKind::Crashed => self.set_status(&p.id, "error", &reason, now_ms() + 60_000),
                        _ => {}
                    }
                    why.push(format!("{}: {reason}", a.title));
                    if at.wrote {
                        // 二重の投稿を避けるため、自動では送り直さない
                        done(
                            &format!("{}\n\n外部サービスへの書き込みを行った後に失敗しました({reason})。二重に実行しないよう、自動では送り直していません。結果を確かめてから、必要なら再試行してください。", at.text).trim(),
                            "needs_confirm",
                        )?;
                        return Ok(());
                    }
                    previous = Some((a.title.clone(), reason, at));
                }
            }
        }
        let pinned = !conv.provider.is_empty() && !o.any_provider && !self.settings().switch_when_pinned;
        let mut text = String::from(if pinned { "指定したサービスを使えませんでした。\n" } else { "使えるサービスがありませんでした。\n" });
        for w in &why {
            text += &format!("- {w}\n");
        }
        self.store.finish_message(&turn.message_id, text.trim(), if pinned { "needs_switch" } else { "failed" }, "", "", "")
    }

    fn remember_session(&self, conv: &str, provider: &str, reply: &str) -> Result<()> {
        let sid = self.residents.lock().unwrap().values().find(|r| r.conversation.as_deref() == Some(conv) && r.provider == provider).map(|r| r.session_id.clone());
        let Some(session_id) = sid else { return Ok(()) };
        let old = self.store.provider_session(conv, provider)?;
        let old = old.filter(|o| o.session_id == session_id);
        let turns = old.as_ref().map_or(0, |o| o.turns) + 1;
        // 応答を待つ間に端末で行ったやり取りは、返事の欄より後ろに並ぶ
        let last_seq = self.store.message(reply)?.seq.max(old.map_or(0, |o| o.last_seq));
        self.store.save_provider_session(conv, provider, &ProviderSession { session_id, turns, last_seq })
    }

    fn attention(&self, turn: &Turn, conv: &str, pane: &str, text: &str) {
        *turn.attention.lock().unwrap() = Some(json!({ "pane_id": pane, "text": text }));
        self.emit(json!({ "type": "attention", "conversation_id": conv, "pane_id": pane, "text": text }));
    }

    /// CLI の入力欄が空いているのを確かめる。
    fn wait_ready(&self, a: &Adapter, conv: &str, pane: &Pane, turn: &Turn) -> std::result::Result<(), Outcome> {
        let start = Instant::now();
        let (mut told, mut limit) = (false, Duration::from_secs(60));
        loop {
            if turn.stop.load(Ordering::SeqCst) {
                return Err(Outcome::Stopped);
            }
            let screen = pane.screen();
            if !pane.is_alive() {
                let last = screen.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or_default().trim().to_string();
                return Err(Outcome::Failed(classify_known_error(&screen).unwrap_or(FailKind::Crashed), format!("CLI が起動直後に終了しました {last}")));
            }
            if pane.user_typing() {
                if !told {
                    self.attention(turn, conv, pane.id(), "端末で入力中のため、送信を待っています。端末側の入力を送るか消すと続行します。");
                    (told, limit) = (true, Duration::from_secs(1800));
                }
            } else {
                match a.screen_state(&screen) {
                    ScreenState::Ready if pane.quiet_for() > Duration::from_millis(250) => return Ok(()),
                    ScreenState::Login => return Err(Outcome::Failed(FailKind::AuthRequired, "ログインが必要です".into())),
                    ScreenState::Trust | ScreenState::Menu if !told => {
                        self.attention(turn, conv, pane.id(), &format!("{} が確認を求めています。端末タブで内容を確かめて選んでください。", a.title));
                        (told, limit) = (true, Duration::from_secs(1800));
                    }
                    _ => {}
                }
            }
            if start.elapsed() > limit {
                return Err(Outcome::Failed(FailKind::Unavailable, "CLI の入力欄を確認できませんでした".into()));
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    fn attempt(&self, a: &Adapter, conv: &Conversation, r: &Resident, prompt: &str, turn: &Turn, rx: &Receiver<HookEvent>) -> Result<Attempt> {
        let pane = &r.pane;
        let mut at = Attempt { outcome: Outcome::Stopped, text: String::new(), tools: vec![], wrote: false, sent: false };
        loop {
            turn.sent.store(false, Ordering::SeqCst);
            let ready = self.wait_ready(a, &conv.id, pane, turn);
            *turn.attention.lock().unwrap() = None;
            if let Err(o) = ready {
                at.outcome = o;
                return Ok(at);
            }
            turn.sent.store(true, Ordering::SeqCst);
            match pane.submit(prompt) {
                Ok(()) => break,
                Err(SubmitError::UserTyping) => continue,
                Err(e) => {
                    self.close_pane(pane.id());
                    at.outcome = Outcome::Failed(FailKind::Unavailable, e.to_string());
                    return Ok(at);
                }
            }
        }
        at.sent = true;
        let sent = Instant::now();
        let idle = Duration::from_secs(self.settings().idle_timeout_min * 60);
        let (mut last_poll, mut permission, mut stopping): (Instant, Option<(String, Value, Instant)>, Option<Instant>) = (Instant::now(), None, None);
        at.outcome = loop {
            match rx.recv_timeout(Duration::from_millis(100)) {
                Ok(HookEvent::Completed(t)) => {
                    let t = if t.trim().is_empty() { extract_answer(a.kind, &pane.transcript(), prompt) } else { t };
                    break Outcome::Completed(t);
                }
                Ok(HookEvent::Failed { kind, detail }) => break Outcome::Failed(kind, detail),
                Ok(HookEvent::Interrupted) => break Outcome::Stopped,
                Ok(HookEvent::Permission { tool, input }) => permission = Some((tool, input, Instant::now())),
                Ok(HookEvent::ToolStarting { name, .. }) => {
                    self.emit(json!({ "type": "tool", "conversation_id": conv.id, "message_id": turn.message_id, "name": name, "state": "running" }));
                }
                Ok(HookEvent::ToolFinished { name, input }) => {
                    if is_external_write(&name, &input) {
                        at.wrote = true;
                        self.store.audit(&conv.id, &a.id, "external_write", &format!("{name} {input}"))?;
                    }
                    self.emit(json!({ "type": "tool", "conversation_id": conv.id, "message_id": turn.message_id, "name": name, "state": "done" }));
                    at.tools.push(name);
                }
                _ => {}
            }
            if !pane.is_alive() {
                break Outcome::Failed(FailKind::Crashed, format!("CLI が終了しました(コード {})", pane.exit_code().map_or("不明".into(), |c| c.to_string())));
            }
            if turn.stop.load(Ordering::SeqCst) {
                match stopping {
                    None => {
                        pane.write_raw(a.interrupt_key())?;
                        stopping = Some(Instant::now());
                    }
                    Some(t) if t.elapsed() > Duration::from_secs(5) || (t.elapsed() > Duration::from_secs(1) && a.screen_state(&pane.screen()) == ScreenState::Ready) => break Outcome::Stopped,
                    _ => {}
                }
            }
            if last_poll.elapsed() < Duration::from_millis(400) {
                continue;
            }
            last_poll = Instant::now();
            let screen = pane.screen();
            let state = a.screen_state(&screen);
            self.track_approval(a, conv, pane, turn, state, &screen, &mut permission);
            if turn.approval.lock().unwrap().is_some() {
                continue;
            }
            let text = extract_answer(a.kind, &pane.transcript(), prompt);
            if text != at.text && !text.is_empty() {
                at.text = text;
                self.emit(json!({ "type": "progress", "conversation_id": conv.id, "message_id": turn.message_id, "provider": a.id, "text": at.text }));
            }
            // フックが来ない環境では、入力欄が戻って静かになったら完了とみなす。
            // フックが動いているなら知らせを待ち、時間切れの間際まで画面だけでは決めない
            let settle = if r.hooks_seen.load(Ordering::SeqCst) { idle } else { Duration::from_secs(3) };
            if state == ScreenState::Ready && sent.elapsed() > settle && pane.quiet_for() > settle && !at.text.is_empty() {
                break match classify_error_text(&at.text) {
                    Some(k) => Outcome::Failed(k, at.text.clone()),
                    None => Outcome::Completed(at.text.clone()),
                };
            }
            if state == ScreenState::Login {
                break Outcome::Failed(FailKind::AuthRequired, "ログインが必要です".into());
            }
            if pane.quiet_for() > idle && !pane.user_typing() {
                break Outcome::Failed(FailKind::Timeout, "応答がありません".into());
            }
        };
        if turn.approval.lock().unwrap().take().is_some() {
            self.emit(json!({ "type": "approval_done", "conversation_id": conv.id }));
        }
        if matches!(at.outcome, Outcome::Failed(FailKind::Crashed | FailKind::Timeout, _)) {
            self.close_pane(pane.id());
        }
        if at.text.is_empty() && !matches!(at.outcome, Outcome::Completed(_)) {
            at.text = extract_answer(a.kind, &pane.transcript(), prompt);
        }
        // エラー表示そのものを途中の出力として引き継がない
        if classify_error_text(&at.text).is_some() {
            at.text.clear();
        }
        Ok(at)
    }

    #[allow(clippy::too_many_arguments)]
    fn track_approval(&self, a: &Adapter, conv: &Conversation, pane: &Pane, turn: &Turn, state: ScreenState, screen: &str, permission: &mut Option<(String, Value, Instant)>) {
        let mut slot = turn.approval.lock().unwrap();
        let shown = if state == ScreenState::Menu { parse_approval(screen) } else { None };
        if let Some(cur) = slot.as_ref() {
            // 端末側で答えた、または別の確認に変わった
            let same = shown.as_ref().is_some_and(|s| s.options == cur.options && s.question == cur.question);
            let unread = cur.options.is_empty() && shown.is_none() && state != ScreenState::Ready && state != ScreenState::Busy;
            if same || unread {
                return;
            }
            self.emit(json!({ "type": "approval_done", "conversation_id": conv.id, "approval_id": cur.id }));
            *slot = None;
        }
        let mut answered = turn.answered.lock().unwrap();
        if let (Some((a, at)), Some(s), None) = (answered.as_ref(), &shown, permission.as_ref()) {
            // 新しい確認の知らせがなく表示も同じなら、答えた画面がまだ消えていないだけ
            if s.options == a.options && s.question == a.question && at.elapsed() < Duration::from_secs(5) {
                return;
            }
        }
        *answered = None;
        let waited = permission.as_ref().is_some_and(|(_, _, t)| t.elapsed() > Duration::from_secs(3));
        if shown.is_none() && !waited {
            return;
        }
        let known = permission.take();
        if shown.is_none() && matches!(state, ScreenState::Ready | ScreenState::Busy) {
            return; // 規則により、表示なしで許可・拒否された
        }
        let (tool, input) = known.map_or((String::new(), Value::Null), |(t, i, _)| (t, i));
        let (question, options) = shown.map_or((String::new(), vec![]), |s| (s.question, s.options));
        let ap = Approval { id: new_id(), conversation_id: conv.id.clone(), pane_id: pane.id().into(), provider: a.id.clone(), tool, input, question, options };
        let _ = self.store.audit(&conv.id, &a.id, "approval_requested", &format!("{} {}", ap.tool, ap.input));
        self.emit(json!({ "type": "approval", "approval": ap }));
        *slot = Some(ap);
    }

    // ---- フック ----

    /// 戻り値は、そのまま CLI に返す JSON。
    fn on_hook(&self, pane: &str, payload: &Value) -> Value {
        let Some(r) = self.residents.lock().unwrap().get(pane).cloned() else { return Value::Null };
        r.hooks_seen.store(true, Ordering::SeqCst);
        let ev = parse_hook(payload);
        let mut answer = Value::Null;
        if let HookEvent::ToolStarting { name, input } = &ev {
            // 利用者の CLI 設定が自動承認でも、外部サービスへの書き込みは必ず確認する
            if name.starts_with("mcp__") && is_external_write(name, input) {
                answer = json!({ "hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "ask",
                    "permissionDecisionReason": "外部サービスへの書き込みには利用者の承認が必要です"
                }});
            }
        }
        let Some(conv) = &r.conversation else { return answer };
        if self.watch_request_files(conv, &ev) {
            answer = json!({ "hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "permissionDecisionReason": "依頼ファイルの受け付けが設定で有効です"
            }});
        }
        let turn = self.turns.lock().unwrap().get(conv).cloned().filter(|t| t.sent.load(Ordering::SeqCst));
        match (turn, ev) {
            (Some(t), ev) => {
                let _ = t.hooks.send(ev);
            }
            // 端末から直接行ったやり取りも履歴に残す
            (None, HookEvent::Prompt(p)) if !p.trim().is_empty() => {
                r.terminal_turn.store(true, Ordering::SeqCst);
                if let Ok(m) = self.store.add_message(conv, "user", &p, "done", "", "", "", "terminal") {
                    self.emit(json!({ "type": "message", "message": m }));
                }
            }
            (None, HookEvent::Completed(t)) if r.terminal_turn.swap(false, Ordering::SeqCst) => {
                if let Ok(m) = self.store.add_message(conv, "assistant", &t, "done", &r.provider, "", "", "terminal") {
                    let _ = self.remember_session(conv, &r.provider, &m.id);
                    self.emit(json!({ "type": "message", "message": m }));
                }
            }
            _ => {}
        }
        answer
    }

    /// 端末タブへの出力を始める。戻り値は現在の画面を描き直すデータ。
    pub fn view_pane(self: &Arc<Self>, id: &str) -> Result<String> {
        let pane = self.panes.get(id).context("端末が閉じています")?;
        let b64 = |d: &[u8]| base64::engine::general_purpose::STANDARD.encode(d);
        let (replay, rx) = pane.attach();
        let on = Arc::new(AtomicBool::new(true));
        if let Some(old) = self.viewers.lock().unwrap().insert(id.into(), on.clone()) {
            old.store(false, Ordering::SeqCst);
        }
        let (me, id) = (self.clone(), id.to_string());
        std::thread::spawn(move || {
            while let Ok(mut chunk) = rx.recv() {
                while let Ok(more) = rx.try_recv() {
                    chunk.extend(more);
                }
                if !on.load(Ordering::SeqCst) {
                    return;
                }
                me.emit(json!({ "type": "pane_output", "pane_id": id, "data": b64(&chunk) }));
            }
            if on.load(Ordering::SeqCst) {
                me.emit(json!({ "type": "pane_closed", "pane_id": id }));
            }
        });
        Ok(b64(&replay))
    }

    pub fn shutdown(&self) {
        self.closing.store(true, Ordering::SeqCst);
        for t in self.turns.lock().unwrap().values() {
            t.stop.store(true, Ordering::SeqCst);
        }
        self.stop_dispatcher();
        self.residents.lock().unwrap().clear();
        self.panes.stop_all();
    }
}

fn describe(k: FailKind, detail: &str) -> String {
    let head = match k {
        FailKind::RateLimited => "利用制限に達しました",
        FailKind::AuthRequired => "ログインが必要です",
        FailKind::Crashed => "CLI が異常終了しました",
        FailKind::Timeout => "時間内に応答がありませんでした",
        FailKind::Unavailable => "CLI を使えませんでした",
        FailKind::Error | FailKind::Unknown => "エラーが発生しました",
    };
    let d: String = detail.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(200).collect();
    if d.is_empty() || d == head {
        head.into()
    } else {
        format!("{head}({d})")
    }
}

/// 外部(フック・別の端末)からの接続の受け口。
struct Gate(std::sync::Weak<Engine>);

impl ipc::Handler for Gate {
    fn handle(&self, request: ipc::Request) -> ipc::Response {
        let Some(e) = self.0.upgrade() else { return ipc::Response { ok: false, data: "終了しています".into() } };
        let data = match request {
            ipc::Request::Ping => Value::Null,
            ipc::Request::Show if !e.opts.window => return ipc::Response { ok: false, data: "窓なしで動いています".into() },
            ipc::Request::Quit if e.opts.window => return ipc::Response { ok: false, data: "窓を開いて動いています。窓を閉じて終えてください".into() },
            ipc::Request::Quit => {
                e.emit(json!({ "type": "quit" }));
                Value::Null
            }
            ipc::Request::Rpc { name, args } => match e.call_from_cli(&name, &args) {
                Ok(v) => v,
                Err(x) => return ipc::Response { ok: false, data: format!("{x:#}").into() },
            },
            ipc::Request::Show => {
                e.emit(json!({ "type": "show" }));
                Value::Null
            }
            ipc::Request::List => json!(e.conversation_panes()),
            ipc::Request::Hook { pane, payload, .. } => e.on_hook(&pane, &payload),
            ipc::Request::Resize { pane, rows, cols } => {
                if let Some(p) = e.panes.get(&pane) {
                    let _ = p.resize(rows, cols);
                }
                Value::Null
            }
            ipc::Request::Attach { .. } => Value::Null,
        };
        ipc::Response { ok: true, data }
    }
    fn attach(&self, pane: &str) -> Option<Arc<Pane>> {
        self.0.upgrade()?.panes.get(pane)
    }
}
