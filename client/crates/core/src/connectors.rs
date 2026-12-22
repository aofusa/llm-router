//! 外部アプリとの連携。接続とトークンの管理は CLI に任せ、ここでは状態の確認と案内だけを行う。
use crate::{cli, Engine};
use ac_providers::{Adapter, Kind};
use anyhow::{bail, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::sync::{Arc, LazyLock};
use std::time::Duration;

struct Def {
    id: &'static str,
    title: &'static str,
    words: &'static [&'static str],
    note: &'static str,
}

const DEFS: [Def; 3] = [
    Def { id: "notion", title: "Notion", words: &["notion", "ノーション"], note: "" },
    Def {
        id: "slack",
        title: "Slack",
        words: &["slack", "スラック"],
        note: "Claude の公式コネクタを使います。Claude のサブスクリプションでのログインが必要です。ワークスペースによっては、管理者によるアプリの承認が必要です。",
    },
    Def {
        id: "microsoft365",
        title: "SharePoint / Teams(Microsoft 365)",
        words: &["sharepoint", "シェアポイント", "teams", "microsoft 365", "microsoft365"],
        note: "動作は未確認です。組織の全体管理者による承認が必要で、個人用アカウントでは使えません。",
    },
];

const CONNECTORS_PAGE: &str = "https://claude.ai/settings/connectors";

pub fn title(id: &str) -> &str {
    DEFS.iter().find(|d| d.id == id).map_or(id, |d| d.title)
}

pub fn mentioned(text: &str) -> Vec<&'static str> {
    let t = text.to_lowercase();
    DEFS.iter().filter(|d| d.words.iter().any(|w| t.contains(w))).map(|d| d.id).collect()
}

/// `claude mcp list` などの 1 行から (名前, 状態, 説明) を読む。
fn parse_line(line: &str) -> Option<(String, &'static str, String)> {
    static RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*(.+?):\s+(\S.*?)\s+-\s+(.+)$").unwrap());
    let c = RE.captures(line)?;
    let state = c[3].to_lowercase();
    let s = if state.contains("connected") && !state.contains("not connected") && !state.contains("failed") {
        "connected"
    } else if state.contains("auth") || state.contains("login") {
        "needs_login"
    } else {
        "failed"
    };
    Some((c[1].to_string(), s, c[3].trim().to_string()))
}

fn connector_of(name: &str) -> Option<&'static str> {
    let n = name.to_lowercase();
    DEFS.iter().find(|d| d.words.iter().any(|w| n.contains(w))).map(|d| d.id)
}

impl Engine {
    /// 各 CLI に MCP の一覧を聞き、連携ごとの状態を更新する。
    pub fn refresh_connectors(&self) -> Result<Value> {
        let mut servers = vec![];
        for p in self.settings().providers.iter().filter(|p| p.enabled) {
            let (Some(a), Ok(cmd)) = (Adapter::new(&p.id), self.command_of(&p.id)) else { continue };
            let out = cli::run(&cmd, &["mcp", "list"], self.opts.path.as_deref(), &self.cli_env(), Duration::from_secs(60));
            let text = match out {
                Ok(o) if o.ok => o.text,
                Ok(o) => {
                    servers.push(json!({ "provider": p.id, "error": o.text.lines().next().unwrap_or("一覧を取得できません") }));
                    continue;
                }
                Err(e) => {
                    servers.push(json!({ "provider": p.id, "error": e.to_string() }));
                    continue;
                }
            };
            let mut seen: Vec<(&str, &str, String)> = vec![];
            for line in text.lines() {
                let parsed = parse_line(line);
                let (name, state, detail) = match (&parsed, a.kind) {
                    (Some((n, s, d)), _) => (n.clone(), *s, d.clone()),
                    // Grok の一覧は接続状態を含まないので、登録済みとだけ分かる
                    (None, Kind::Grok) if connector_of(line).is_some() => (line.trim().to_string(), "configured", "登録済み(接続は未確認)".into()),
                    _ => continue,
                };
                servers.push(json!({ "provider": p.id, "name": name, "status": state, "detail": detail }));
                if let Some(id) = connector_of(&name) {
                    // 同じ連携が複数あれば、使えるものを優先する
                    match seen.iter_mut().find(|x| x.0 == id) {
                        Some(x) if state == "connected" => *x = (id, state, detail),
                        Some(_) => {}
                        None => seen.push((id, state, detail)),
                    }
                }
            }
            for d in &DEFS {
                let (s, t) = seen.iter().find(|x| x.0 == d.id).map_or(("none", ""), |x| (x.1, x.2.as_str()));
                self.store.set_connector(&p.id, d.id, s, t)?;
            }
        }
        self.store.set_value("mcp_servers", &json!(servers).to_string())?;
        let v = self.connector_view()?;
        self.emit(json!({ "type": "connectors", "connectors": v }));
        Ok(v)
    }

    pub fn connector_view(&self) -> Result<Value> {
        let st = self.store.connectors()?;
        let providers = self.settings().providers;
        let items: Vec<Value> = DEFS
            .iter()
            .map(|d| {
                let per: Vec<Value> = providers
                    .iter()
                    .filter(|p| p.enabled)
                    .map(|p| {
                        let s = st.iter().find(|(a, b, ..)| *a == p.id && b == d.id);
                        json!({
                            "provider": p.id,
                            "status": s.map_or("unknown", |x| x.2.as_str()),
                            "detail": s.map_or("", |x| x.3.as_str()),
                            "checked_at": s.map_or(0, |x| x.4),
                            "actions": self.connector_actions(d.id, &p.id),
                        })
                    })
                    .collect();
                json!({ "id": d.id, "title": d.title, "note": d.note, "providers": per })
            })
            .collect();
        let servers: Value = self.store.value("mcp_servers")?.and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(json!([]));
        Ok(json!({ "items": items, "servers": servers }))
    }

    /// 画面に出す操作。コマンドはそのまま表示し、管理シェルで実行する。
    fn connector_actions(&self, id: &str, provider: &str) -> Vec<Value> {
        let Some(a) = Adapter::new(provider) else { return vec![] };
        let c = self.command_of(provider).unwrap_or_else(|_| provider.into());
        let run = |label: &str, command: String| json!({ "label": label, "command": command });
        match (a.kind, id) {
            (Kind::Claude | Kind::Mock, "notion") => vec![
                json!({ "label": "公式コネクタを開く", "url": CONNECTORS_PAGE }),
                run("MCP として追加", format!("{c} mcp add --transport http --scope user notion https://mcp.notion.com/mcp")),
                run("ログイン", format!("{c} mcp login notion")),
                run("切断", format!("{c} mcp logout notion")),
            ],
            (Kind::Claude | Kind::Mock, _) => vec![json!({ "label": "公式コネクタを開く", "url": CONNECTORS_PAGE })],
            (Kind::Grok, "notion") => vec![
                run("追加", format!("{c} mcp add --scope user --transport http notion https://mcp.notion.com/mcp")),
                run("ログイン", format!("{c} mcp login notion")),
                run("削除", format!("{c} mcp remove notion")),
            ],
            _ => vec![],
        }
    }

    /// 画面で組み立てた MCP の追加・削除を、管理シェルで実行する。
    pub fn mcp_command(self: &Arc<Self>, provider: &str, action: &str, name: &str, target: &str) -> Result<Value> {
        static NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$").unwrap());
        static URL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^https?://[A-Za-z0-9._~:/?#\[\]@!*+,;=%-]+$").unwrap());
        static CMD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[A-Za-z0-9@._/\\:=+-]+( [A-Za-z0-9@._/\\:=+-]+)*$").unwrap());
        if !NAME.is_match(name) {
            bail!("名前には英数字・ハイフン・下線だけを使えます");
        }
        let c = self.command_of(provider)?;
        let command = match action {
            "remove" => format!("{c} mcp remove {name}"),
            // シェルで意味を持つ記号は受け付けないので、引用符で囲めば安全に渡せる
            "add" if URL.is_match(target) => format!("{c} mcp add --transport http --scope user {name} '{target}'"),
            "add" if !target.contains("://") && CMD.is_match(target) => format!("{c} mcp add --scope user {name} -- {target}"),
            _ => bail!("URL(https://…)か、記号を含まない起動コマンドを入力してください"),
        };
        let pane = self.open_shell(provider, Some(&command))?;
        self.store.audit("", provider, "mcp", &command)?;
        Ok(json!({ "pane_id": pane, "command": command }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reads_mcp_list() {
        let (n, s, _) = parse_line("claude.ai Slack: https://mcp.slack.com/mcp - ✔ Connected").unwrap();
        assert_eq!((connector_of(&n), s), (Some("slack"), "connected"));
        assert_eq!(parse_line("claude.ai Notion: https://mcp.notion.com/mcp - ! Needs authentication").unwrap().1, "needs_login");
        assert_eq!(parse_line("x: npx foo - ✗ Failed to connect").unwrap().1, "failed");
        assert!(parse_line("Checking MCP server health…").is_none());
        assert_eq!(mentioned("スラックの #general を要約して"), vec!["slack"]);
    }
}
