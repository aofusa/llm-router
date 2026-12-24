//! 外部サービスを利用者本人のアカウントで操作する(FEAT-041)。
//!
//! 依頼は `.handoff` の `kind: service` で受け取り、同梱の PowerShell(worker.ps1)に 1 件ずつ渡す。
//! トークンは暗号化して保管し、worker の標準入力でだけ渡す。書く操作は、宛先と全文を利用者が承認してから送る。
use crate::{now_ms, Engine};
use ac_session::Tree;
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

const WORKER: &str = include_str!("../../../../src/llm_router/services/worker.ps1");
const RELAY: &str = include_str!("../../../../src/llm_router/services/relay.ps1");
const SETUP: &str = include_str!("../../../../src/llm_router/services/setup.ps1");
pub(crate) const GUIDE: &str = include_str!("../../../../src/llm_router/web/static/ui/service-guide.md");
/// コマンド実行も使えるときに、案内に足す文。
pub(crate) const PWSH_GUIDE: &str = include_str!("../../../../src/llm_router/web/static/ui/service-guide-pwsh.md");
const LIMIT: Duration = Duration::from_secs(120);
const PWSH_MIN: (u32, u32) = (7, 6);
/// 導入する道具の版・配布元・ハッシュ。
const TABLE: &str = include_str!("../../../../src/llm_router/services/tools.json");
static TOOLS: LazyLock<Value> = LazyLock::new(|| serde_json::from_str(TABLE).expect("tools.json"));

fn tool(name: &str) -> &'static Value {
    &TOOLS["tools"][name]
}

fn describe_tool(name: &str) -> Value {
    let t = tool(name);
    json!({ "name": name, "title": t["title"], "version": t["version"], "from": t["from"], "total": t["files"]["win-x64"]["bytes"], "state": "", "done": 0 })
}

/// 使える操作。右は、書く操作か。
const COMMANDS: &[(&str, &str, bool)] = &[
    ("Search-Slack", "slack", false),
    ("Get-SlackChannel", "slack", false),
    ("Get-SlackMessage", "slack", false),
    ("Get-SlackUser", "slack", false),
    ("Send-SlackMessage", "slack", true),
    ("Update-SlackMessage", "slack", true),
    ("Add-SlackReaction", "slack", true),
    ("Search-Notion", "notion", false),
    ("Get-NotionPage", "notion", false),
    ("Get-NotionData", "notion", false),
    ("New-NotionPage", "notion", true),
    ("Add-NotionText", "notion", true),
    ("Edit-NotionPage", "notion", true),
    ("Add-NotionComment", "notion", true),
];

/// (サービス, 書く操作か)
pub(crate) fn command(name: &str) -> Option<(&'static str, bool)> {
    COMMANDS.iter().find(|c| c.0 == name).map(|c| (c.1, c.2))
}

pub(crate) fn title(service: &str) -> &'static str {
    if service == "slack" { "Slack" } else { "Notion" }
}

#[derive(Default)]
pub(crate) struct Services {
    /// 起動して確かめた pwsh の場所 → 版。
    versions: Mutex<HashMap<PathBuf, String>>,
    setup: Mutex<Setup>,
}

/// 道具の導入の様子。
#[derive(Default)]
struct Setup {
    view: Value,
    cancel: Arc<AtomicBool>,
}

pub(crate) enum Answer {
    Ok(Value),
    /// 送る前の不備か、相手が断ったもの。
    Refused(String),
    /// 相手に届いたか分からない書き込み。
    Unknown(String),
}

fn exe(name: &str) -> String {
    format!("{name}{}", std::env::consts::EXE_SUFFIX)
}

fn version_ok(text: &str) -> bool {
    let mut n = text.trim().trim_start_matches("PowerShell ").split('.').map(|x| x.parse::<u32>().ok());
    matches!((n.next().flatten(), n.next().flatten()), (Some(a), Some(b)) if (a, b) >= PWSH_MIN)
}

/// 配布物に同梱の一覧から版を読む。
fn version_beside(pwsh: &Path) -> Option<String> {
    let real = pwsh.canonicalize().ok()?;
    let v: Value = serde_json::from_slice(&std::fs::read(real.with_file_name("pwsh.deps.json")).ok()?).ok()?;
    v["libraries"].as_object()?.keys().find_map(|k| k.strip_prefix("Microsoft.PowerShell.SDK/")).map(|v| format!("PowerShell {v}"))
}

/// Windows では本人のアカウントでだけ復号できる形にする。ほかの OS では、本人だけが読めるファイルに置く。
#[cfg(windows)]
fn seal(data: &[u8], open: bool) -> Result<Vec<u8>> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{CryptProtectData, CryptUnprotectData, CRYPT_INTEGER_BLOB};
    let input = CRYPT_INTEGER_BLOB { cbData: data.len() as u32, pbData: data.as_ptr() as *mut u8 };
    let mut out = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
    const NO_UI: u32 = 1;
    let (n, z) = (std::ptr::null(), std::ptr::null_mut());
    let ok = unsafe { if open { CryptUnprotectData(&input, z as _, n, n as _, n as _, NO_UI, &mut out) } else { CryptProtectData(&input, n as _, n, n as _, n as _, NO_UI, &mut out) } };
    if ok == 0 {
        bail!("トークンを{}できません: {}", if open { "復号" } else { "暗号化" }, std::io::Error::last_os_error());
    }
    let v = unsafe { std::slice::from_raw_parts(out.pbData, out.cbData as usize) }.to_vec();
    unsafe { LocalFree(out.pbData as _) };
    Ok(v)
}
#[cfg(not(windows))]
fn seal(data: &[u8], _: bool) -> Result<Vec<u8>> {
    Ok(data.to_vec())
}

fn check_token<'a>(service: &str, token: &'a str) -> Result<&'a str> {
    let kinds: &[&str] = match service {
        "slack" => &["xoxp-", "xoxe.xoxp-"],
        "notion" => &["ntn_", "secret_"],
        _ => bail!("知らないサービスです"),
    };
    let token = token.trim();
    if !kinds.iter().any(|k| token.starts_with(k)) || !token.bytes().all(|b| b.is_ascii_graphic()) {
        bail!("{} のトークンは {} で始まります。ボット用(xoxb-)などは使えません", title(service), kinds[0]);
    }
    Ok(token)
}

impl Engine {
    fn service_dir(&self) -> PathBuf {
        self.opts.data_dir.join("services")
    }
    fn tools_dir(&self) -> PathBuf {
        self.opts.data_dir.join("tools")
    }
    fn tool_dir(&self, name: &str) -> PathBuf {
        self.tools_dir().join(format!("{name}-{}", tool(name)["version"].as_str().unwrap_or_default()))
    }
    fn account_file(&self, service: &str) -> PathBuf {
        self.service_dir().join(format!("{service}.account"))
    }
    fn token_file(&self, service: &str) -> PathBuf {
        self.service_dir().join(format!("{service}.token"))
    }
    fn service_token(&self, service: &str) -> Option<String> {
        let b = seal(&std::fs::read(self.token_file(service)).ok()?, true).ok()?;
        String::from_utf8(b).ok().filter(|s| !s.is_empty())
    }

    /// 空なら消す。
    pub(crate) fn set_service_token(&self, service: &str, token: &str) -> Result<()> {
        let f = self.token_file(service);
        let token = if token.trim().is_empty() { "" } else { check_token(service, token)? };
        // アカウント名は、接続を確かめたときに書き直す
        for f in [&f, &self.account_file(service)] {
            if f.exists() && matches!(service, "slack" | "notion") {
                std::fs::remove_file(f)?;
            }
        }
        if !token.is_empty() {
            std::fs::create_dir_all(self.service_dir())?;
            ac_session::ipc::write_private(&f, &seal(token.as_bytes(), false)?)?;
        }
        self.store.audit("", "", "service_token", &format!("{}: {}", title(service), if token.is_empty() { "削除" } else { "保存" }))
    }

    fn on_path(&self, name: &str) -> Option<PathBuf> {
        let env = std::env::var("PATH").unwrap_or_default();
        std::env::split_paths(self.opts.path.as_deref().unwrap_or(&env)).map(|d| d.join(exe(name))).find(|p| p.is_file())
    }

    /// 見つけた PowerShell 7 の起動のしかたと版。起動はしない(起動すると、それだけで利用者のフォルダに書く)。版が読めなければ空。
    fn look_for_pwsh(&self) -> Result<(Vec<String>, String)> {
        let text = |p: &Path| p.to_string_lossy().into_owned();
        let set = self.settings().services.pwsh;
        let list = if set.is_empty() {
            // dotnet tool で入れたもの。付属の起動役は PATH にある別の dotnet を使ってしまうので、直接動かす
            let v = tool("pwsh")["version"].as_str().unwrap_or_default().to_string();
            let dotnet = self.tool_dir("dotnet").join(exe("dotnet"));
            let dll = self.tool_dir("pwsh").join(format!(".store/powershell/{v}/powershell/{v}/tools/net10.0/any")).join(if cfg!(windows) { "win" } else { "unix" }).join("pwsh.dll");
            if dotnet.is_file() && dll.is_file() {
                return Ok((vec![text(&dotnet), text(&dll)], format!("PowerShell {v}")));
            }
            vec![self.tool_dir("pwsh").join(exe("pwsh"))].into_iter().filter(|_| !dll.is_file()).chain(self.on_path("pwsh")).collect()
        } else {
            vec![PathBuf::from(set)]
        };
        let mut old = String::new();
        for p in list.into_iter().filter(|p| p.is_file()) {
            let known = self.services.versions.lock().unwrap().get(&p).cloned();
            let v = known.or_else(|| version_beside(&p)).unwrap_or_default();
            if v.is_empty() || version_ok(&v) {
                return Ok((vec![text(&p)], v));
            }
            old = v;
        }
        let need = format!("PowerShell {}.{} 以上", PWSH_MIN.0, PWSH_MIN.1);
        if old.is_empty() {
            bail!("{need}が見つかりません。設定の「外部サービス」で準備してください")
        }
        bail!("{need}が要ります(見つかったもの: {old})")
    }

    /// 使う直前に呼ぶ。版が読めなかったものは、ここで初めて起動して確かめる。
    pub(crate) fn find_pwsh(&self) -> Result<Vec<String>> {
        loop {
            let (p, v) = self.look_for_pwsh()?;
            if !v.is_empty() {
                return Ok(p);
            }
            let mut c = Command::new(&p[0]);
            c.arg("--version").envs(self.service_env()?);
            let (_, v, _) = run(c, "", Duration::from_secs(30), &AtomicBool::new(false))?;
            let v = if v.trim().is_empty() { "不明" } else { v.trim() };
            self.services.versions.lock().unwrap().insert(PathBuf::from(&p[0]), v.into());
        }
    }

    fn find_ntn(&self) -> Result<PathBuf> {
        let own = self.tool_dir("ntn").join(exe("ntn"));
        Some(own).filter(|p| p.is_file()).or_else(|| self.on_path("ntn")).context("Notion の CLI(ntn)が見つかりません。設定の「外部サービス」で準備してください")
    }

    /// .NET は、読み込んだ部品の目印を ProgramData の下(全員で共有する場所)に置く。起動の間だけ、データフォルダの中へ向ける。
    pub(crate) fn pwsh_env(&self) -> Result<Vec<(String, String)>> {
        let p = self.service_dir().join("home").join("programdata");
        std::fs::create_dir_all(&p)?;
        Ok(if cfg!(windows) { vec![("ProgramData".into(), p.to_string_lossy().into_owned())] } else { vec![] })
    }

    /// 道具が設定やキャッシュを利用者のフォルダに作らないよう、置き場所をデータフォルダの中に向ける。
    fn service_env(&self) -> Result<Vec<(String, String)>> {
        let home = self.service_dir().join("home");
        let mut v = self.cli_env();
        let mut put = |k: &str, p: PathBuf| -> Result<()> {
            std::fs::create_dir_all(&p)?;
            v.push((k.into(), p.to_string_lossy().into_owned()));
            Ok(())
        };
        put("NOTION_HOME", home.join("notion"))?;
        put("LOCALAPPDATA", home.join("local"))?;
        put("APPDATA", home.join("roaming"))?;
        for k in ["XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"] {
            put(k, home.join(k))?;
        }
        v.extend(self.pwsh_env()?);
        v.push(("PSModuleAnalysisCachePath".into(), home.join("ModuleAnalysisCache").to_string_lossy().into_owned()));
        v.extend([("POWERSHELL_TELEMETRY_OPTOUT", "1"), ("POWERSHELL_UPDATECHECK", "Off"), ("NO_COLOR", "1")].map(|(k, x)| (k.to_string(), x.to_string())));
        Ok(v)
    }

    fn script(&self, name: &str, body: &str) -> Result<PathBuf> {
        let p = self.service_dir().join(name);
        // 5.1 は BOM がないと UTF-8 と見なさない
        let body = format!("\u{feff}{body}");
        if std::fs::read_to_string(&p).ok().as_deref() != Some(&body) {
            std::fs::create_dir_all(self.service_dir())?;
            ac_session::ipc::write_private(&p, body.as_bytes())?;
        }
        Ok(p)
    }

    /// run の shell=pwsh で、連携のコマンドを使えるようにするスクリプト。連携がオフなら None。
    pub(crate) fn relay_script(&self) -> Result<Option<PathBuf>> {
        if self.settings().services.enabled { self.script("relay.ps1", RELAY).map(Some) } else { Ok(None) }
    }

    pub(crate) fn call_service(&self, name: &str, args: &Value, preview: bool, cancel: &AtomicBool) -> Result<Answer> {
        let (service, writes) = command(name).context("知らない操作です")?;
        let token = self.service_token(service).with_context(|| format!("{} のトークンが設定されていません", title(service)))?;
        self.call_with(name, service, &token, args, preview, writes && !preview, cancel)
    }

    #[allow(clippy::too_many_arguments)]
    fn call_with(&self, name: &str, service: &str, token: &str, args: &Value, preview: bool, writes: bool, cancel: &AtomicBool) -> Result<Answer> {
        let pwsh = self.find_pwsh()?;
        let ntn = if service == "notion" { self.find_ntn()?.to_string_lossy().into_owned() } else { String::new() };
        let input = json!({ "command": name, "args": args, "token": token, "ntn": ntn, "preview": preview }).to_string();
        let mut c = Command::new(&pwsh[0]);
        c.args(&pwsh[1..]).args(["-NoLogo", "-NoProfile", "-NonInteractive", "-File"]).arg(self.script("worker.ps1", WORKER)?).current_dir(self.service_dir()).envs(self.service_env()?);
        let (finished, out, err) = run(c, &input, LIMIT, cancel)?;
        let v: Option<Value> = out.lines().rev().find_map(|l| serde_json::from_str(l).ok()).filter(|v: &Value| v["ok"].is_boolean());
        let hide = |s: &str| s.replace(token, "***");
        Ok(match v {
            Some(v) if v["ok"] == true => Answer::Ok(v["data"].clone()),
            Some(v) => {
                let m = hide(v["error"].as_str().unwrap_or("失敗しました"));
                if v["unknown"] == true { Answer::Unknown(m) } else { Answer::Refused(m) }
            }
            None => {
                let m = if finished { format!("PowerShell が結果を返しませんでした: {}", hide(err.trim()).chars().take(500).collect::<String>()) } else { "時間内に終わりませんでした".into() };
                if writes { Answer::Unknown(m) } else { Answer::Refused(m) }
            }
        })
    }

    /// 依頼の不備。なければ None。
    pub(crate) fn service_problem(&self, name: &str, args: &Value) -> Option<String> {
        let s = self.settings().services;
        if !s.enabled {
            return Some("external services are turned off in the app settings".into());
        }
        let Some((service, _)) = command(name) else { return Some(format!("unknown command: {name}; see .handoff/GUIDE.md")) };
        if !(if service == "slack" { s.slack } else { s.notion }) {
            return Some(format!("{} is turned off in the app settings", title(service)));
        }
        (!args.is_object()).then(|| "args must be a JSON object".into())
    }

    /// 外部の内容を読んだ会話か。読んだ後のコマンドは、設定に関係なく確認する。
    pub(crate) fn read_outside(&self, conversation: &str) -> bool {
        // 確かめられないときは、読んだものとして扱う
        self.store.has_audit(conversation, "service_read").unwrap_or(true)
    }

    /// このサービスを使うのに足りない道具。
    fn missing_tools(&self, service: &str) -> Vec<String> {
        let names = TOOLS["services"][service].as_array().into_iter().flatten().filter_map(Value::as_str);
        let pwsh = self.look_for_pwsh().is_ok();
        names
            .filter(|n| match *n {
                "dotnet" => !pwsh && !self.tool_dir("dotnet").join(exe("dotnet")).is_file(),
                "pwsh" => !pwsh,
                _ => self.find_ntn().is_err(),
            })
            .map(String::from)
            .collect()
    }

    pub(crate) fn service_status(&self) -> Value {
        // オフの間は探さない
        let on = self.settings().services.enabled;
        let (pwsh, error) = match on.then(|| self.look_for_pwsh()) {
            None => Default::default(),
            Some(Ok((p, v))) => (format!("{}({})", if v.is_empty() { "版は使うときに確かめます" } else { &v }, p[p.len() - 1]), String::new()),
            Some(Err(e)) => (String::new(), format!("{e:#}")),
        };
        let each = |f: &dyn Fn(&str) -> Value| json!({ "slack": f("slack"), "notion": f("notion") });
        json!({
            "pwsh": pwsh, "error": error, "folder": self.tools_dir(),
            "tokens": each(&|s| self.token_file(s).exists().into()),
            "accounts": each(&|s| std::fs::read_to_string(self.account_file(s)).unwrap_or_default().into()),
            "missing": each(&|s| if on { self.missing_tools(s).iter().map(|n| describe_tool(n)).collect() } else { json!([]) }),
            "can_setup": cfg!(all(windows, target_arch = "x86_64")), "setup": self.services.setup.lock().unwrap().view,
        })
    }

    pub(crate) fn test_service(&self, service: &str) -> Result<Value> {
        let token = self.service_token(service).with_context(|| format!("{} のトークンが設定されていません", title(service)))?;
        self.test_token(service, &token)
    }

    fn test_token(&self, service: &str, token: &str) -> Result<Value> {
        let name = if service == "slack" { "Test-Slack" } else { "Test-Notion" };
        match self.call_with(name, service, token, &json!({}), false, false, &AtomicBool::new(false))? {
            Answer::Ok(v) => Ok(json!({ "account": v })),
            Answer::Refused(m) | Answer::Unknown(m) => bail!("{m}"),
        }
    }

    /// 接続できたトークンだけを保管する。失敗しても、前のトークンはそのまま残る。
    pub(crate) fn connect_service(&self, service: &str, token: &str) -> Result<Value> {
        let token = check_token(service, token)?;
        let v = self.test_token(service, token)?;
        self.set_service_token(service, token)?;
        let name = v["account"].as_str().map_or_else(|| v["account"].to_string(), String::from);
        ac_session::ipc::write_private(&self.account_file(service), name.as_bytes())?;
        Ok(v)
    }

    // ---- 道具の導入 ----

    /// 足りない道具を入れる。進み具合は知らせで送る。
    pub(crate) fn setup_services(self: &Arc<Self>, service: &str) -> Result<()> {
        if !self.settings().services.enabled {
            bail!("外部サービスがオフになっています");
        }
        if !cfg!(all(windows, target_arch = "x86_64")) {
            bail!("この OS では自動で準備できません。PowerShell 7.6 と ntn を入れてください");
        }
        if !self.settings().services.pwsh.is_empty() && self.look_for_pwsh().is_err() {
            bail!("設定の「PowerShell 7 の場所」にあるものは使えません。空にしてから、もう一度お試しください");
        }
        let names = self.missing_tools(service);
        if names.is_empty() {
            return Ok(());
        }
        let home = self.service_dir().join("home");
        let mut c = Command::new(crate::dispatch::powershell());
        c.args(["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]).arg(self.script("setup.ps1", SETUP)?);
        c.arg("-Table").arg(self.script("tools.json", TABLE)?).arg("-Tools").arg(self.tools_dir()).arg("-HomeDir").arg(&home).args(["-Names", &names.join(",")]);
        c.envs(self.cli_env()).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
        self.run_setup(service, &names, c)
    }

    pub(crate) fn run_setup(self: &Arc<Self>, service: &str, names: &[String], mut c: Command) -> Result<()> {
        let mut st = self.services.setup.lock().unwrap();
        if st.view["running"] == true {
            bail!("ほかの準備が動いています。終わってから始めてください");
        }
        self.store.audit("", "", "service_setup", &names.iter().map(|n| format!("{n} {}", tool(n)["version"].as_str().unwrap_or_default())).collect::<Vec<_>>().join(", "))?;
        let (mut child, tree) = Tree::spawn(&mut c)?;
        let lines = std::io::BufReader::new(child.stdout.take().context("出力がありません")?);
        let cancel = Arc::new(AtomicBool::new(false));
        *st = Setup { view: json!({ "service": service, "running": true, "error": "", "tools": names.iter().map(|n| describe_tool(n)).collect::<Vec<_>>() }), cancel: cancel.clone() };
        drop(st);
        self.tell_setup();
        let me = self.clone();
        let reader = std::thread::spawn(move || {
            let mut finished = false;
            for l in lines.lines().map_while(std::result::Result::ok) {
                let Ok(v) = serde_json::from_str::<Value>(&l) else { continue };
                finished |= v["finished"] == true;
                {
                    let mut st = me.services.setup.lock().unwrap();
                    if let Some(e) = v["error"].as_str() {
                        st.view["error"] = e.into();
                    }
                    if let Some(t) = st.view["tools"].as_array_mut().into_iter().flatten().find(|t| t["name"] == v["tool"]) {
                        for k in ["state", "done"] {
                            t[k] = v[k].clone();
                        }
                    }
                }
                me.tell_setup();
            }
            finished
        });
        let me = self.clone();
        std::thread::spawn(move || {
            while matches!(child.try_wait(), Ok(None)) {
                if cancel.load(Ordering::SeqCst) || me.is_closing() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            tree.kill();
            let _ = child.wait();
            let finished = reader.join().unwrap_or(false);
            {
                let mut st = me.services.setup.lock().unwrap();
                st.view["running"] = false.into();
                if !finished && st.view["error"] == "" {
                    st.view["error"] = if cancel.load(Ordering::SeqCst) { "止めました" } else { "準備が途中で終わりました" }.into();
                }
            }
            me.tell_setup();
        });
        Ok(())
    }

    fn tell_setup(&self) {
        self.emit(json!({ "type": "service_setup", "status": self.service_status() }));
    }

    pub(crate) fn stop_setup(&self) {
        self.services.setup.lock().unwrap().cancel.store(true, Ordering::SeqCst);
    }

    /// このアプリが置いた道具だけを消す。
    pub(crate) fn remove_tools(&self) -> Result<()> {
        if self.services.setup.lock().unwrap().view["running"] == true {
            bail!("準備が終わってから消してください");
        }
        for n in ["pwsh", "ntn", "dotnet"] {
            let d = self.tool_dir(n);
            for p in ["", ".part", ".inner", ".download"].map(|x| PathBuf::from(format!("{}{x}", d.display()))) {
                if p.exists() {
                    std::fs::remove_dir_all(&p).with_context(|| format!("{} を消せません。使っているものを終わらせてください", p.display()))?;
                }
            }
        }
        self.services.setup.lock().unwrap().view = Value::Null;
        Ok(())
    }
}

/// 標準入力を渡して最後まで動かす。戻り値の先頭は、自分で終わったか。
fn run(mut c: Command, input: &str, limit: Duration, cancel: &AtomicBool) -> Result<(bool, String, String)> {
    c.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    let (mut child, tree) = Tree::spawn(&mut c)?;
    let (mut stdin, body) = (child.stdin.take().context("標準入力がありません")?, input.as_bytes().to_vec());
    std::thread::spawn(move || {
        let _ = stdin.write_all(&body);
    });
    fn read(r: impl Read + Send + 'static) -> std::thread::JoinHandle<String> {
        std::thread::spawn(move || {
            let (mut r, mut b) = (r, vec![]);
            let _ = r.read_to_end(&mut b);
            String::from_utf8_lossy(&b).into_owned()
        })
    }
    let (out, err) = (read(child.stdout.take().context("出力がありません")?), read(child.stderr.take().context("出力がありません")?));
    let start = Instant::now();
    let finished = loop {
        if child.try_wait()?.is_some() {
            break true;
        }
        if start.elapsed() > limit || cancel.load(Ordering::SeqCst) {
            tree.kill();
            let _ = child.wait();
            break false;
        }
        std::thread::sleep(Duration::from_millis(15));
    };
    // 出力を握ったままの子を残さない
    tree.kill();
    Ok((finished, out.join().unwrap_or_default(), err.join().unwrap_or_default()))
}

/// 記録に残す短い説明。
pub(crate) fn describe(name: &str, args: &Value) -> String {
    format!("{name} {args}").chars().take(1000).collect()
}

/// 承認を待った時間を、実行の制限時間から除くための時計。
pub(crate) struct Clock {
    last: i64,
    pub used: Duration,
}
impl Clock {
    pub fn new() -> Clock {
        Clock { last: now_ms(), used: Duration::ZERO }
    }
    pub fn tick(&mut self, waiting: bool) {
        let now = now_ms();
        if !waiting {
            self.used += Duration::from_millis((now - self.last).max(0) as u64);
        }
        self.last = now;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checks_versions_and_seals_tokens() {
        assert!(version_ok("PowerShell 7.6.11\n") && version_ok("PowerShell 8.0.0") && !version_ok("PowerShell 7.5.9") && !version_ok("1.0.0 (Mock)"));
        let s = seal("xoxp-テスト".as_bytes(), false).unwrap();
        assert_eq!(cfg!(windows), !s.windows(5).any(|w| w == b"xoxp-"));
        assert_eq!(seal(&s, true).unwrap(), "xoxp-テスト".as_bytes());
    }

    /// 案内・中継・worker の操作の一覧が食い違わないこと。
    #[test]
    fn command_lists_agree() {
        for (name, _, write) in COMMANDS {
            assert!(RELAY.contains(&format!("function {name}(")) && GUIDE.contains(&format!("| `{name}` |")), "{name}");
            let block = if *write { WORKER.split("$write = @{").nth(1) } else { WORKER.split("$read = @{").nth(1).and_then(|s| s.split("$write = @{").next()) };
            assert!(block.unwrap().contains(&format!("  '{name}' = ")), "{name}");
        }
        assert_eq!(RELAY.matches("\nfunction ").count(), COMMANDS.len() + 1);
    }
}
