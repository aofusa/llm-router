//! LLM サービスの CLI ごとの違い(起動方法・フック・画面の読み方)をまとめる。
mod detect;
mod hooks;
mod screen;

pub use detect::{identify, CliKind};
pub use hooks::{hook_settings, is_external_write, parse_hook, HookEvent};
pub use screen::{extract_answer, parse_approval, ApprovalPrompt, ScreenState};

use regex::Regex;
use serde::{Deserialize, Serialize};
use std::sync::LazyLock;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FailKind {
    RateLimited,
    AuthRequired,
    Crashed,
    Timeout,
    Unavailable,
    Error,
    /// 失敗したが理由を特定できない。FunctionGemma に聞く対象。
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Claude,
    Grok,
    /// 試験用の模擬 CLI。
    Mock,
}

#[derive(Clone, Debug)]
pub struct Adapter {
    pub id: String,
    pub title: String,
    pub kind: Kind,
}

#[derive(Clone, Debug, Default)]
pub struct Launch {
    pub command: String,
    pub model: String,
    pub effort: String,
    pub session_id: String,
    pub resume: bool,
    pub permission_mode: String,
    pub settings_file: Option<String>,
    pub add_dirs: Vec<String>,
    /// アプリ専用フォルダに置いたフックを使う(Grok)。
    pub trust_project: bool,
    /// CLI への追加の指示(Claude)。引用符と改行を含めない。
    pub note: String,
    /// ツールの使用を確認なしで進める(Grok。ファイル経由で委任した作業だけに使う)。
    pub auto_approve: bool,
}

impl Adapter {
    pub fn new(id: &str) -> Option<Adapter> {
        let (title, kind) = match id {
            "claude" => ("Claude", Kind::Claude),
            "grok" => ("Grok Build(旧 Cursor)", Kind::Grok),
            s if s.starts_with("mock") => (s, Kind::Mock),
            _ => return None,
        };
        Some(Adapter { id: id.into(), title: title.into(), kind })
    }

    pub fn default_commands(&self) -> &'static [&'static str] {
        match self.kind {
            Kind::Claude => &["claude"],
            // `agent` は Cursor と Grok の両方が使う名前なので、版の出力で確かめてから使う
            Kind::Grok => &["grok", "agent"],
            Kind::Mock => &["mock-llm-cli"],
        }
    }

    pub fn accepts(&self, kind: CliKind) -> bool {
        matches!((self.kind, kind), (Kind::Claude, CliKind::Claude) | (Kind::Grok, CliKind::Grok) | (Kind::Mock, CliKind::Mock))
    }

    pub fn models(&self) -> &'static [&'static str] {
        match self.kind {
            Kind::Claude => &["opus", "sonnet", "haiku", "fable"],
            Kind::Grok => &[],
            Kind::Mock => &["small", "large"],
        }
    }

    pub fn efforts(&self) -> &'static [&'static str] {
        match self.kind {
            Kind::Claude => &["low", "medium", "high", "xhigh", "max"],
            Kind::Grok => &["low", "medium", "high"],
            Kind::Mock => &["low", "medium", "high", "max"],
        }
    }

    /// 引き継ぎ先で使えない深さを、近い段階に読み替える。
    pub fn map_effort(&self, effort: &str) -> String {
        const ORDER: [&str; 5] = ["low", "medium", "high", "xhigh", "max"];
        if effort.is_empty() || self.efforts().contains(&effort) {
            return effort.into();
        }
        let Some(want) = ORDER.iter().position(|e| *e == effort) else { return String::new() };
        ORDER[..=want].iter().rev().find(|e| self.efforts().contains(e)).map(|e| e.to_string()).unwrap_or_default()
    }

    pub fn args(&self, l: &Launch) -> Vec<String> {
        let mut a = vec![l.command.clone()];
        let mut push = |k: &str, v: &str| a.extend([k.to_string(), v.to_string()]);
        push(if l.resume { "--resume" } else { "--session-id" }, &l.session_id);
        if !l.model.is_empty() {
            push("--model", &l.model);
        }
        if !l.effort.is_empty() {
            push("--effort", &l.effort);
        }
        let auto = l.auto_approve && self.kind == Kind::Grok;
        if !l.permission_mode.is_empty() && !auto {
            push("--permission-mode", &l.permission_mode);
        }
        for d in &l.add_dirs {
            push("--add-dir", d);
        }
        if self.kind != Kind::Grok {
            if let Some(s) = &l.settings_file {
                push("--settings", s);
            }
            if !l.note.is_empty() {
                push("--append-system-prompt", &l.note);
            }
        }
        if auto {
            a.push("--always-approve".into());
        }
        if self.kind == Kind::Grok {
            // 流れた応答も読み取れるよう、代替画面を使わない
            a.push("--no-alt-screen".into());
            if l.trust_project {
                a.push("--trust".into());
            }
        }
        a
    }

    /// 画面から回答を読み取りやすくするための環境変数。
    pub fn env(&self) -> &'static [(&'static str, &'static str)] {
        match self.kind {
            Kind::Grok => &[("GROK_TIMESTAMPS", "off")],
            _ => &[],
        }
    }

    pub fn interrupt_key(&self) -> &'static [u8] {
        match self.kind {
            Kind::Grok => b"\x03",
            _ => b"\x1b",
        }
    }

    pub fn login_command(&self, command: &str) -> String {
        match self.kind {
            Kind::Claude | Kind::Mock => format!("{command} auth login"),
            Kind::Grok => format!("{command} login"),
        }
    }

    pub fn install_url(&self) -> &'static str {
        match self.kind {
            Kind::Claude => "https://code.claude.com/docs/en/setup",
            Kind::Grok => "https://docs.x.ai/build/overview",
            Kind::Mock => "",
        }
    }

    pub fn screen_state(&self, text: &str) -> ScreenState {
        screen::state(self.kind, text)
    }
}

/// CLI 自身が出すエラー文だけに一致させる。回答の中の「429」や "rate limit" には反応しない。
pub fn classify_error_text(answer: &str) -> Option<FailKind> {
    static RATE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^(you'?ve (hit|reached) your .{0,40}limit|(claude (ai )?|your )?(usage|session|weekly|5-hour|rate) limit (reached|exceeded)|api error:? \(?429|out of (usage|credits)|you'?re out of .{0,20}(usage|credits))").unwrap()
    });
    static AUTH: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^(not logged in|please run /login|invalid api key|api error:? \(?401|.{0,30}oauth token (has )?expired|authentication (failed|required|error)|you are not (logged|signed) in|please (log|sign) in)").unwrap()
    });
    static OTHER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^(api error|error:|connection error|request timed out|network error)").unwrap());
    let lines: Vec<&str> = answer
        .lines()
        .map(|l| l.trim().trim_start_matches(['⏺', '●', '⎿', '✗', '×', '⚠', '•', ' ']).trim().trim_matches('’'))
        .filter(|l| !l.is_empty())
        .collect();
    // エラーは単独の短い表示として出る。長い文章は回答とみなす
    if lines.is_empty() || lines.len() > 4 {
        return None;
    }
    let first = lines[0].replace('’', "'");
    if RATE.is_match(&first) {
        Some(FailKind::RateLimited)
    } else if AUTH.is_match(&first) {
        Some(FailKind::AuthRequired)
    } else if OTHER.is_match(&first) {
        Some(FailKind::Error)
    } else {
        None
    }
}

/// エラーだと分かっている文の種類を、広めの語で決める。回答かもしれない文には使わない。
pub fn classify_known_error(text: &str) -> Option<FailKind> {
    static RATE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)(\b429\b|too many requests|rate.?limit|quota|(usage|weekly|session|spending|plan) limit|credit balance|out of (credits|usage|included)|billing|利用上限|使用量の上限|制限に達)").unwrap()
    });
    static AUTH: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)(\b401\b|\b(log|sign)[ -]?in\b|\blogin\b|logged (in|out)|signed out|re-?authenticat|not authenticated|authentication|unauthorized|api key|(session|token) (has |is )?(expired|revoked|invalid)|ログイン|サインイン|認証)").unwrap()
    });
    static TEMP: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)(\b5\d\d\b|overloaded|timed? ?out|econn|enotfound|unable to connect|connection|network|disconnected|internal server|unavailable|接続でき|タイムアウト)").unwrap()
    });
    if RATE.is_match(text) {
        Some(FailKind::RateLimited)
    } else if AUTH.is_match(text) {
        Some(FailKind::AuthRequired)
    } else if TEMP.is_match(text) {
        Some(FailKind::Error)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answers_about_limits_are_not_errors() {
        for ok in [
            "HTTP 429 は Too Many Requests を表します。\nrate limit に達したときに返ります。",
            "rate limit とは、一定時間あたりの回数制限です。",
            "To handle \"usage limit reached\", retry with backoff.",
            "echo 429 rate limit exceeded",
            "`Not logged in` と表示されたら再ログインします。",
        ] {
            assert_eq!(classify_error_text(ok), None, "{ok}");
        }
    }

    #[test]
    fn cli_errors_are_classified() {
        assert_eq!(classify_error_text("⏺ You've hit your usage limit · resets 3pm"), Some(FailKind::RateLimited));
        assert_eq!(classify_error_text("You’ve hit your weekly limit"), Some(FailKind::RateLimited));
        assert_eq!(classify_error_text("⏺ Not logged in · Please run /login"), Some(FailKind::AuthRequired));
        assert_eq!(classify_error_text("API Error: 500 overloaded"), Some(FailKind::Error));
    }

    #[test]
    fn effort_maps_down_to_a_supported_level() {
        let g = Adapter::new("grok").unwrap();
        assert_eq!(g.map_effort("max"), "high");
        assert_eq!(g.map_effort("low"), "low");
        assert_eq!(g.map_effort(""), "");
    }

    #[test]
    fn extra_options_appear_only_when_asked_for() {
        let args = |id: &str, note: &str, auto_approve| {
            let l = Launch { command: id.into(), permission_mode: "plan".into(), note: note.into(), auto_approve, ..Default::default() };
            Adapter::new(id).unwrap().args(&l).join(" ")
        };
        for id in ["claude", "grok"] {
            let a = args(id, "", false);
            assert!(!a.contains("--append-system-prompt") && !a.contains("--always-approve") && a.contains("--permission-mode plan"), "{a}");
        }
        assert!(args("claude", "note", true).contains("--append-system-prompt note") && !args("claude", "note", true).contains("--always-approve"));
        assert!(args("grok", "note", true).contains("--always-approve") && !args("grok", "note", true).contains("--permission-mode"));
    }

    #[test]
    fn never_uses_one_shot_mode() {
        for id in ["claude", "grok"] {
            let l = Launch { command: id.into(), session_id: "s".into(), model: "m".into(), effort: "high".into(), ..Default::default() };
            let a = Adapter::new(id).unwrap().args(&l);
            assert!(!a.iter().any(|x| x == "-p" || x == "--print" || x == "--single"), "{a:?}");
        }
    }
}
