//! 外部サービスを利用者本人のアカウントで操作する(FEAT-041)。
//!
//! 依頼は `.handoff` の `kind: service` で受け取り、同梱の PowerShell(worker.ps1)に 1 件ずつ渡す。
//! トークンは暗号化して保管し、worker の標準入力でだけ渡す。書く操作は、宛先と全文を利用者が承認してから送る。
use crate::{now_ms, Engine};
use ac_session::Tree;
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const WORKER: &str = include_str!("../../../../src/llm_router/services/worker.ps1");
const RELAY: &str = include_str!("../../../../src/llm_router/services/relay.ps1");
const SETUP: &str = include_str!("../../../../src/llm_router/services/setup.ps1");
pub(crate) const GUIDE: &str = include_str!("../../../../src/llm_router/web/static/ui/service-guide.md");
/// コマンド実行も使えるときに、案内に足す文。
pub(crate) const PWSH_GUIDE: &str = "
## PowerShell 7 で組み合わせる
`kind: run` の `shell` に `\"pwsh\"` を指定すると、上の操作を同じ名前のコマンドとして使える(例: `Search-Slack '障害' -Limit 50 | Group-Object User`)。
`-Channel` などの引数名は表と同じ。書く操作は、スクリプトの中でも 1 件ずつ承認を待つ。
PowerShell は全角の “ ” ‘ ’ も引用符として扱うので、本文は `@'` と `'@` で囲んだヒアストリングで書く。
";
const LIMIT: Duration = Duration::from_secs(120);
const PWSH_MIN: (u32, u32) = (7, 6);
/// setup.ps1 が置くフォルダ。版を変えるときは両方を直す。
const PWSH_DIR: &str = "pwsh-7.6.11";
const NTN_DIR: &str = "ntn-0.23.38";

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

impl Engine {
    fn service_dir(&self) -> PathBuf {
        self.opts.data_dir.join("services")
    }
    fn tools_dir(&self) -> PathBuf {
        self.opts.data_dir.join("tools")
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
        let kinds: &[&str] = match service {
            "slack" => &["xoxp-", "xoxe.xoxp-"],
            "notion" => &["ntn_", "secret_"],
            _ => bail!("知らないサービスです"),
        };
        let token = token.trim();
        let f = self.token_file(service);
        if token.is_empty() {
            if f.exists() {
                std::fs::remove_file(&f)?;
            }
        } else {
            if !kinds.iter().any(|k| token.starts_with(k)) || !token.bytes().all(|b| b.is_ascii_graphic()) {
                bail!("{} のトークンは {} で始まります。ボット用(xoxb-)などは使えません", title(service), kinds[0]);
            }
            std::fs::create_dir_all(self.service_dir())?;
            ac_session::ipc::write_private(&f, &seal(token.as_bytes(), false)?)?;
        }
        self.store.audit("", "", "service_token", &format!("{}: {}", title(service), if token.is_empty() { "削除" } else { "保存" }))
    }

    fn on_path(&self, name: &str) -> Option<PathBuf> {
        let env = std::env::var("PATH").unwrap_or_default();
        std::env::split_paths(self.opts.path.as_deref().unwrap_or(&env)).map(|d| d.join(exe(name))).find(|p| p.is_file())
    }

    /// 見つけた PowerShell 7 の場所と版。起動はしない(起動すると、それだけで利用者のフォルダに書く)。版が読めなければ空。
    fn look_for_pwsh(&self) -> Result<(PathBuf, String)> {
        let set = self.settings().services.pwsh;
        let list = if set.is_empty() { vec![self.tools_dir().join(PWSH_DIR).join(exe("pwsh"))].into_iter().chain(self.on_path("pwsh")).collect() } else { vec![PathBuf::from(set)] };
        let mut old = String::new();
        for p in list.into_iter().filter(|p| p.is_file()) {
            let known = self.services.versions.lock().unwrap().get(&p).cloned();
            let v = known.or_else(|| version_beside(&p)).unwrap_or_default();
            if v.is_empty() || version_ok(&v) {
                return Ok((p, v));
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
    pub(crate) fn find_pwsh(&self) -> Result<PathBuf> {
        loop {
            let (p, v) = self.look_for_pwsh()?;
            if !v.is_empty() {
                return Ok(p);
            }
            let mut c = Command::new(&p);
            c.arg("--version").envs(self.service_env()?);
            let (_, v, _) = run(c, "", Duration::from_secs(30), &AtomicBool::new(false))?;
            let v = if v.trim().is_empty() { "不明" } else { v.trim() };
            self.services.versions.lock().unwrap().insert(p, v.into());
        }
    }

    fn find_ntn(&self) -> Result<PathBuf> {
        let own = self.tools_dir().join(NTN_DIR).join(exe("ntn"));
        Some(own).filter(|p| p.is_file()).or_else(|| self.on_path("ntn")).context("Notion の CLI(ntn)が見つかりません。設定の「外部サービス」で準備してください")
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
        let service = command(name).map(|c| c.0).or(match name {
            "Test-Slack" => Some("slack"),
            "Test-Notion" => Some("notion"),
            _ => None,
        });
        let service = service.context("知らない操作です")?;
        let writes = command(name).is_some_and(|c| c.1) && !preview;
        let token = self.service_token(service).with_context(|| format!("{} のトークンが設定されていません", title(service)))?;
        let pwsh = self.find_pwsh()?;
        let ntn = if service == "notion" { self.find_ntn()?.to_string_lossy().into_owned() } else { String::new() };
        let input = json!({ "command": name, "args": args, "token": token, "ntn": ntn, "preview": preview }).to_string();
        let mut c = Command::new(pwsh);
        c.args(["-NoLogo", "-NoProfile", "-NonInteractive", "-File"]).arg(self.script("worker.ps1", WORKER)?).current_dir(self.service_dir()).envs(self.service_env()?);
        let (finished, out, err) = run(c, &input, LIMIT, cancel)?;
        let v: Option<Value> = out.lines().rev().find_map(|l| serde_json::from_str(l).ok()).filter(|v: &Value| v["ok"].is_boolean());
        let hide = |s: &str| s.replace(&token, "***");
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

    pub(crate) fn service_status(&self) -> Value {
        // オフの間は探さない
        let on = self.settings().services.enabled;
        let (pwsh, error) = match on.then(|| self.look_for_pwsh()) {
            None => Default::default(),
            Some(Ok((p, v))) => (format!("{}({})", if v.is_empty() { "版は使うときに確かめます" } else { &v }, p.display()), String::new()),
            Some(Err(e)) => (String::new(), format!("{e:#}")),
        };
        let ntn = if on { self.find_ntn().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default() } else { String::new() };
        json!({
            "pwsh": pwsh, "error": error, "ntn": ntn,
            "tokens": { "slack": self.token_file("slack").exists(), "notion": self.token_file("notion").exists() },
            "can_setup": cfg!(all(windows, target_arch = "x86_64")),
        })
    }

    pub(crate) fn test_service(&self, service: &str) -> Result<Value> {
        let name = if service == "slack" { "Test-Slack" } else { "Test-Notion" };
        match self.call_service(name, &json!({}), false, &AtomicBool::new(false))? {
            Answer::Ok(v) => Ok(json!({ "account": v })),
            Answer::Refused(m) | Answer::Unknown(m) => bail!("{m}"),
        }
    }

    /// 道具を取り込むスクリプトを端末で動かす。何を取るかは端末に出る。
    pub(crate) fn setup_services(self: &Arc<Self>) -> Result<String> {
        if !cfg!(all(windows, target_arch = "x86_64")) {
            bail!("この OS では自動で準備できません。PowerShell 7.6 と ntn を入れてください");
        }
        let q = |p: &Path| format!("'{}'", p.to_string_lossy().replace('\'', "''"));
        let run = format!("& {} -Tools {}", q(&self.script("setup.ps1", SETUP)?), q(&self.tools_dir()));
        self.services.versions.lock().unwrap().clear();
        self.open_shell("", Some(&run))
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
