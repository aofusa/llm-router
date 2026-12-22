use crate::FailKind;
use regex::Regex;
use serde_json::{json, Value};
use std::sync::LazyLock;

#[derive(Clone, Debug, PartialEq)]
pub enum HookEvent {
    Started,
    Prompt(String),
    /// これから実行するツール。
    ToolStarting { name: String, input: Value },
    ToolFinished { name: String, input: Value },
    Completed(String),
    Failed { kind: FailKind, detail: String },
    Permission { tool: String, input: Value },
    Interrupted,
    Ended,
    Other,
}

/// 知らない名前があると、CLI が起動時に警告の選択画面で止まる。どの版にもあるものだけを使う。
/// `Interrupt` は 2.1.322 になかったので入れず、中断は画面で判定する。
const EVENTS: [&str; 8] = [
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Stop",
    "StopFailure",
    "SessionEnd",
];

/// CLI に渡すフック設定。シェルを挟まない `args` 形式で、引用符の崩れを避ける。
pub fn hook_settings(exe: &str) -> Value {
    let entry = json!([{ "hooks": [{ "type": "command", "command": exe, "args": ["hook"], "timeout": 20 }] }]);
    json!({ "hooks": EVENTS.iter().map(|e| (e.to_string(), entry.clone())).collect::<serde_json::Map<_, _>>() })
}

fn field<'a>(v: &'a Value, snake: &str, camel: &str) -> &'a Value {
    if v[snake].is_null() {
        &v[camel]
    } else {
        &v[snake]
    }
}

/// Claude は snake_case、Grok は camelCase で送ってくる。
pub fn parse_hook(v: &Value) -> HookEvent {
    let text = |s: &str, c: &str| field(v, s, c).as_str().unwrap_or_default().to_string();
    let name = text("hook_event_name", "hookEventName");
    let normalized: String = name.chars().filter(|c| *c != '_').collect::<String>().to_lowercase();
    let tool = || (text("tool_name", "toolName"), field(v, "tool_input", "toolInput").clone());
    match normalized.as_str() {
        "sessionstart" => HookEvent::Started,
        "userpromptsubmit" => HookEvent::Prompt(text("prompt", "prompt")),
        "pretooluse" => {
            let (name, input) = tool();
            HookEvent::ToolStarting { name, input }
        }
        "posttooluse" => {
            let (name, input) = tool();
            HookEvent::ToolFinished { name, input }
        }
        "permissionrequest" => {
            let (tool, input) = tool();
            HookEvent::Permission { tool, input }
        }
        "stop" => HookEvent::Completed(text("last_assistant_message", "lastAssistantMessage")),
        "stopfailure" => {
            let err = match &v["error"] {
                Value::String(s) => s.clone(),
                Value::Null => text("error_type", "errorType"),
                o => o.to_string(),
            };
            let mut detail = text("last_assistant_message", "lastAssistantMessage");
            if detail.is_empty() {
                detail = text("error_details", "errorDetails");
            }
            HookEvent::Failed { kind: failure_kind(&err, &detail), detail: if detail.is_empty() { err } else { detail } }
        }
        "interrupt" => HookEvent::Interrupted,
        "sessionend" => HookEvent::Ended,
        _ => HookEvent::Other,
    }
}

fn failure_kind(code: &str, detail: &str) -> FailKind {
    let c = code.to_lowercase();
    if ["rate_limit", "billing", "quota", "usage_limit", "429"].iter().any(|k| c.contains(k)) {
        FailKind::RateLimited
    } else if ["auth", "oauth", "401", "login"].iter().any(|k| c.contains(k)) {
        FailKind::AuthRequired
    } else {
        crate::classify_known_error(detail).unwrap_or(if matches!(c.as_str(), "server_error" | "overloaded") { FailKind::Error } else { FailKind::Unknown })
    }
}

/// 外部サービスに書き込むツールか。分からないものは書き込みとみなす。
pub fn is_external_write(tool: &str, input: &Value) -> bool {
    static READ: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)(^|[_\-.])(get|list|search|read|fetch|query|view|find|describe|lookup|show|retrieve|count|download)([_\-.]|$)").unwrap()
    });
    static WRITE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)(send|post|reply|create|update|delete|remove|write|edit|move|upload|invite|archive|publish|schedule|add|set|insert|append|duplicate|merge)").unwrap()
    });
    static SHELL: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)\b(gh|aws|gcloud|az|kubectl|git\s+push|curl|wget|ssh|scp|npm\s+publish|cargo\s+publish|Invoke-WebRequest|Invoke-RestMethod)\b").unwrap()
    });
    if let Some(rest) = tool.strip_prefix("mcp__") {
        let op = rest.rsplit("__").next().unwrap_or(rest);
        return WRITE.is_match(op) || !READ.is_match(op);
    }
    matches!(tool, "Bash" | "PowerShell" | "Shell" | "run_terminal_command" | "bash")
        && SHELL.is_match(input["command"].as_str().unwrap_or_default())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_both_naming_styles() {
        assert_eq!(parse_hook(&json!({"hook_event_name":"Stop","last_assistant_message":"ok"})), HookEvent::Completed("ok".into()));
        assert_eq!(parse_hook(&json!({"hookEventName":"stop","lastAssistantMessage":"ok"})), HookEvent::Completed("ok".into()));
        assert_eq!(parse_hook(&json!({"hookEventName":"session_start"})), HookEvent::Started);
        let f = parse_hook(&json!({"hook_event_name":"StopFailure","error":"rate_limit"}));
        assert_eq!(f, HookEvent::Failed { kind: FailKind::RateLimited, detail: "rate_limit".into() });
        let f = parse_hook(&json!({"hook_event_name":"StopFailure","error":"authentication_failed"}));
        assert!(matches!(f, HookEvent::Failed { kind: FailKind::AuthRequired, .. }));
    }

    #[test]
    fn external_writes() {
        let n = Value::Null;
        assert!(is_external_write("mcp__claude_ai_Slack__slack_send_message", &n));
        assert!(!is_external_write("mcp__claude_ai_Slack__slack_search_public", &n));
        assert!(!is_external_write("mcp__claude_ai_Notion__notion-fetch", &n));
        assert!(is_external_write("mcp__notion__notion-update-page", &n));
        assert!(is_external_write("mcp__x__frobnicate", &n));
        assert!(is_external_write("Bash", &json!({"command":"gh issue create"})));
        assert!(!is_external_write("Bash", &json!({"command":"ls -la"})));
        assert!(!is_external_write("Read", &n));
    }
}
