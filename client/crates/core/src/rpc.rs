//! 画面から呼ぶ操作。名前と形は llm-router の Web 版と共通にする。
use crate::engine::SendOptions;
use crate::settings::Settings;
use crate::{attachments, proxy, Engine};
use ac_providers::Adapter;
use anyhow::{bail, Context, Result};
use base64::Engine as _;
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::Arc;

/// 別の端末のコマンドから呼べる操作。右は、変更として記録するか。
const CLI_OPS: &[(&str, bool)] = &[
    ("bootstrap", false),
    ("conversations.list", false),
    ("conversations.search", false),
    ("conversations.get", false),
    ("conversations.create", false),
    ("conversations.update", false),
    ("attachments.add", false),
    ("chat.state", false),
    ("chat.send", false),
    ("chat.retry", true),
    ("chat.stop", false),
    ("chat.approve", true),
    ("settings.get", false),
    ("settings.set", true),
    ("proxy.password", true),
    ("mcp.add", true),
    ("mcp.remove", true),
    // トークンは引数に残るので、コマンドからは受け取らない
    ("services.status", false),
    ("services.test", false),
    ("providers.refresh", false),
    ("providers.reset", false),
    ("providers.login", true),
    ("panes.list", false),
    ("panes.screen", false),
    ("panes.close", false),
];

impl Engine {
    pub fn call_from_cli(self: &Arc<Self>, name: &str, a: &Value) -> Result<Value> {
        let (_, record) = CLI_OPS.iter().find(|(n, _)| *n == name).with_context(|| format!("この操作はコマンドからは使えません: {name}"))?;
        let v = self.call(name, a)?;
        if *record {
            // 引数にはパスワードが入りうるので、名前だけを残す
            self.store.audit(a["conversation_id"].as_str().unwrap_or_default(), "", "cli", name)?;
        }
        Ok(v)
    }

    pub fn call(self: &Arc<Self>, name: &str, a: &Value) -> Result<Value> {
        let s = |k: &str| a[k].as_str().unwrap_or_default();
        let need = |k: &str| a[k].as_str().filter(|v| !v.is_empty()).with_context(|| format!("{k} がありません"));
        let b64 = base64::engine::general_purpose::STANDARD;
        let strings = |k: &str| -> Vec<String> { a[k].as_array().into_iter().flatten().filter_map(|v| v.as_str().map(str::to_string)).collect() };
        let options = || SendOptions { connectors: strings("connectors"), any_provider: a["any_provider"].as_bool().unwrap_or(false) };
        Ok(match name {
            "bootstrap" => json!({
                "version": env!("CARGO_PKG_VERSION"),
                "settings": self.settings(),
                "providers": self.statuses(),
                "catalog": self.catalog(),
                "conversations": self.store.conversations()?,
                "connectors": self.connector_view()?,
                "running": self.turns.lock().unwrap().keys().collect::<Vec<_>>(),
                "approvals": self.approvals(),
                "workspace": self.workspace(),
                "commands": self.command_status(),
                "services": self.service_status(),
                "proxy_password_set": self.opts.secrets.get().is_some(),
            }),
            "conversations.list" => json!(self.store.conversations()?),
            "conversations.search" => json!(self.store.search(s("query"), 100)?),
            "conversations.create" => {
                let cwd = s("cwd");
                if !cwd.is_empty() && !std::path::Path::new(cwd).is_dir() {
                    bail!("作業フォルダが見つかりません");
                }
                json!(self.store.create_conversation("新しい会話", cwd)?)
            }
            "conversations.get" => {
                let id = need("id")?;
                json!({
                    "conversation": self.store.conversation(id)?,
                    "messages": self.store.messages(id)?,
                    "attachments": self.store.attachments(id)?,
                    "runs": self.store.runs(id)?,
                    "running": self.turns.lock().unwrap().contains_key(id),
                })
            }
            "conversations.update" => {
                let mut c = self.store.conversation(need("id")?)?;
                if let Some(t) = a["title"].as_str().map(str::trim).filter(|t| !t.is_empty()) {
                    c.title = t.chars().take(200).collect();
                }
                if let Some(p) = a["provider"].as_str() {
                    if !p.is_empty() && Adapter::new(p).is_none() {
                        bail!("知らないサービスです");
                    }
                    c.provider = p.into();
                }
                for (k, slot) in [("model", &mut c.model), ("effort", &mut c.effort)] {
                    if let Some(v) = a[k].as_str() {
                        if v.starts_with('-') || v.chars().any(|c| c.is_control() || c.is_whitespace()) {
                            bail!("モデル名に使えない文字があります");
                        }
                        *slot = v.into();
                    }
                }
                if let Some(d) = a["cwd"].as_str() {
                    if !d.is_empty() && !std::path::Path::new(d).is_dir() {
                        bail!("作業フォルダが見つかりません");
                    }
                    c.cwd = d.into();
                }
                if let Some(p) = a["pinned"].as_bool() {
                    c.pinned = p;
                }
                self.store.save_conversation(&c)?;
                json!(c)
            }
            "conversations.delete" => {
                self.delete_conversation(need("id")?)?;
                Value::Null
            }
            "conversations.export" => {
                let id = need("id")?;
                let mut out = format!("# {}\n", self.store.conversation(id)?.title);
                for m in self.store.messages(id)? {
                    let who = if m.role == "user" { "利用者".to_string() } else { format!("アシスタント {}", m.provider) };
                    out += &format!("\n## {who}\n\n{}\n", m.content);
                }
                json!(out)
            }
            "chat.send" => {
                let id = need("conversation_id")?;
                json!(self.send(id, s("text"), &strings("attachments"), options())?)
            }
            "chat.retry" => {
                self.retry(need("message_id")?, options())?;
                Value::Null
            }
            // 待つ側が何度も聞くので、会話全体は返さない
            "chat.state" => {
                let id = need("conversation_id")?;
                let turn = self.turns.lock().unwrap().get(id).cloned();
                let last = self.store.messages(id)?.into_iter().rfind(|m| m.role == "assistant" && m.source == "chat");
                json!({
                    "running": turn.is_some(),
                    "message": last,
                    "runs": self.store.runs(id)?.into_iter().filter(|r| last.as_ref().is_some_and(|m| m.id == r.message_id)).collect::<Vec<_>>(),
                    "approval": self.approvals().into_iter().find(|x| x.conversation_id == id),
                    "attention": turn.and_then(|t| t.attention.lock().unwrap().clone()),
                })
            }
            "chat.stop" => {
                self.stop_turn(need("conversation_id")?);
                Value::Null
            }
            "chat.approve" => {
                self.answer_approval(need("conversation_id")?, need("approval_id")?, need("key")?)?;
                Value::Null
            }
            "attachments.add" => {
                let id = need("conversation_id")?;
                self.store.conversation(id)?;
                let (name, data) = if let Some(p) = a["path"].as_str() {
                    let p = std::path::Path::new(p);
                    (p.file_name().context("ファイル名がありません")?.to_string_lossy().into_owned(), attachments::read_source(p)?)
                } else {
                    (need("name")?.to_string(), b64.decode(need("data")?).context("添付の形式が正しくありません")?)
                };
                let at = attachments::save(&self.attachments_dir(), id, &name, &data)?;
                self.store.add_attachment(&at)?;
                json!(at)
            }
            "attachments.remove" => {
                if let Some(p) = self.store.remove_unsent_attachment(need("id")?)? {
                    let _ = std::fs::remove_file(p);
                }
                Value::Null
            }
            "settings.get" => json!(self.settings()),
            "settings.set" => {
                let v: Settings = serde_json::from_value(a["settings"].clone()).context("設定の形式が正しくありません")?;
                json!(self.update_settings(v)?)
            }
            "providers.refresh" => {
                self.refresh_providers();
                for p in self.statuses() {
                    if p.state == "auth_required" && self.check_login(&p.id) == Some(true) {
                        self.reset_status(&p.id);
                    }
                }
                self.prewarm();
                json!(self.statuses())
            }
            "providers.reset" => {
                self.reset_status(need("id")?);
                json!(self.statuses())
            }
            "providers.login" => {
                let id = need("id")?;
                let ad = Adapter::new(id).context("知らないサービスです")?;
                let command = ad.login_command(&self.command_of(id)?);
                json!({ "pane_id": self.open_shell(id, Some(&command))?, "command": command })
            }
            "panes.list" => json!(self.conversation_panes()),
            "panes.screen" => json!({ "screen": self.panes.get(need("id")?).context("端末が閉じています")?.screen() }),
            "panes.shell" => json!({ "pane_id": self.open_shell(s("provider"), a["command"].as_str())? }),
            "panes.view" => json!({ "replay": self.view_pane(need("id")?)? }),
            "panes.unview" => {
                if let Some(v) = self.viewers.lock().unwrap().remove(need("id")?) {
                    v.store(false, Ordering::SeqCst);
                }
                Value::Null
            }
            "panes.write" => {
                let p = self.panes.get(need("id")?).context("端末が閉じています")?;
                p.user_input(&b64.decode(need("data")?)?)?;
                Value::Null
            }
            "panes.resize" => {
                let p = self.panes.get(need("id")?).context("端末が閉じています")?;
                let n = |k: &str| a[k].as_u64().unwrap_or(0).min(1000) as u16;
                p.resize(n("rows"), n("cols"))?;
                Value::Null
            }
            "panes.close" => {
                self.close_pane(need("id")?);
                Value::Null
            }
            "connectors.list" => self.connector_view()?,
            "connectors.refresh" => self.refresh_connectors()?,
            "mcp.add" => self.mcp_command(need("provider")?, "add", need("name")?, need("target")?)?,
            "mcp.remove" => self.mcp_command(need("provider")?, "remove", need("name")?, "")?,
            "proxy.password" => {
                self.opts.secrets.set(a["password"].as_str().filter(|p| !p.is_empty()))?;
                self.reload_proxy();
                Value::Null
            }
            "proxy.test" => {
                let v: crate::settings::ProxySettings = serde_json::from_value(a["proxy"].clone()).context("設定の形式が正しくありません")?;
                let up = proxy::resolve(&v, &self.opts.secrets.get().unwrap_or_default());
                let t = std::time::Instant::now();
                proxy::dial(up.as_ref(), "api.anthropic.com", 443)?;
                json!({ "ms": t.elapsed().as_millis() as u64, "via": up.map_or("直接".into(), |u| format!("{}:{}", u.host, u.port)) })
            }
            "services.status" => self.service_status(),
            "services.setup" => {
                self.setup_services(need("service")?)?;
                self.service_status()
            }
            "services.setup.stop" => {
                self.stop_setup();
                Value::Null
            }
            "services.tools.remove" => {
                self.remove_tools()?;
                self.service_status()
            }
            "services.connect" => self.connect_service(need("service")?, s("token"))?,
            "services.test" => self.test_service(need("service")?)?,
            "services.token" => {
                self.set_service_token(need("service")?, s("token"))?;
                self.service_status()
            }
            "audit.list" => json!(self.store.audit_list(200)?),
            _ => bail!("知らない操作です: {name}"),
        })
    }

    fn catalog(&self) -> Value {
        let list: Vec<Value> = self
            .settings()
            .providers
            .iter()
            .filter_map(|p| {
                let a = Adapter::new(&p.id)?;
                let mut models: Vec<String> = a.models().iter().map(|m| m.to_string()).collect();
                models.extend(p.extra_models.iter().filter(|m| !models.contains(m)).cloned().collect::<Vec<_>>());
                Some(json!({ "id": a.id, "title": a.title, "models": models, "efforts": a.efforts(), "install_url": a.install_url() }))
            })
            .collect();
        json!(list)
    }
}
