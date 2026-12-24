//! フックが使えないときのための、画面の読み取り。
use crate::Kind;
use regex::Regex;
use serde::Serialize;
use std::sync::LazyLock;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ScreenState {
    /// 入力欄が空いている。
    Ready,
    Busy,
    /// フォルダを信頼するかの確認や、初回の設定。
    Trust,
    Login,
    /// 選択肢の表示中(承認など)。
    Menu,
    Unknown,
}

fn is_rule(l: &str) -> bool {
    let t = l.trim();
    t.chars().count() >= 10 && t.chars().filter(|c| matches!(c, '─' | '━' | '╌')).count() * 10 >= t.chars().count() * 7
}

pub(crate) fn state(kind: Kind, text: &str) -> ScreenState {
    static TRUST: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)(trust this (folder|workspace|directory|repository)|trust the (files|contents)|do you trust|directory you created or one you trust|choose the text style that looks best)").unwrap());
    static LOGIN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)(select login method|paste code here|sign in to (grok|continue)|log in to (grok|continue)|choose how to (log|sign) in|choose a sign-in method|approve in your browser to finish signing in)").unwrap());
    static BUSY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)((esc|ctrl\+c) to (interrupt|cancel|stop)|Starting session)").unwrap());
    let lines: Vec<&str> = text.lines().collect();
    if TRUST.is_match(text) {
        return ScreenState::Trust;
    }
    if LOGIN.is_match(text) {
        return ScreenState::Login;
    }
    if parse_approval(text).is_some() {
        return ScreenState::Menu;
    }
    if lines.iter().rev().take(12).any(|l| BUSY.is_match(l)) {
        return ScreenState::Busy;
    }
    let ready = match kind {
        Kind::Claude => lines.windows(2).any(|w| is_rule(w[0]) && w[1].trim_start().starts_with('❯')),
        Kind::Grok => lines.windows(2).any(|w| {
            let top = w[0].trim();
            let body = w[1].trim();
            (top.starts_with('┌') || top.starts_with('╭') || is_rule(top)) && body.trim_start_matches(['│', '┃', ' ']).starts_with(['>', '❯'])
        }),
        Kind::Mock => lines.iter().rev().find(|l| !l.trim().is_empty()).is_some_and(|l| l.starts_with('❯')),
    };
    if ready {
        ScreenState::Ready
    } else {
        ScreenState::Unknown
    }
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ApprovalPrompt {
    pub question: String,
    /// (送るキー, 表示文)
    pub options: Vec<(String, String)>,
}

/// 番号付きの選択肢が出ているか。読み取れなければ None とし、端末での操作に任せる。
pub fn parse_approval(text: &str) -> Option<ApprovalPrompt> {
    static OPT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[\s│┃]*(❯|>)?\s*(\d)[.)]\s+(.+?)[\s│┃]*$").unwrap());
    let lines: Vec<&str> = text.lines().collect();
    // 画面の一番下にある、カーソル付きの並びだけを対象にする
    let last = lines.iter().rposition(|l| OPT.is_match(l))?;
    let mut first = last;
    while first > 0 && OPT.is_match(lines[first - 1]) {
        first -= 1;
    }
    let caps: Vec<_> = lines[first..=last].iter().filter_map(|l| OPT.captures(l)).collect();
    let sequential = caps.iter().enumerate().all(|(i, c)| c[2] == (i + 1).to_string());
    if caps.len() < 2 || !sequential || !caps.iter().any(|c| c.get(1).is_some()) {
        return None;
    }
    // 選択肢の下に入力欄があれば、それは回答の中の箇条書き
    if lines[last + 1..].iter().any(|l| l.trim_start().starts_with('❯')) {
        return None;
    }
    let question = lines[..first].iter().rev().map(|l| l.trim_matches([' ', '│', '┃'])).find(|l| !l.is_empty()).unwrap_or_default();
    Some(ApprovalPrompt { question: question.into(), options: caps.iter().map(|c| (c[2].to_string(), c[3].to_string())).collect() })
}

/// 全文から、直前に送った依頼への応答だけを取り出す。
pub fn extract_answer(kind: Kind, transcript: &str, prompt: &str) -> String {
    let squash = |s: &str| s.chars().filter(|c| !c.is_whitespace()).collect::<String>();
    let lines: Vec<&str> = transcript.lines().collect();
    let first = prompt.lines().find(|l| !l.trim().is_empty()).unwrap_or_default();
    let head: String = squash(first).chars().take(20).collect();
    let marker = |l: &str| {
        let t = l.trim_start_matches([' ', '│', '┃']);
        t.starts_with(['❯', '>'])
    };
    // 末尾の入力欄より前を対象にする
    let mut end = lines.len();
    if let Some(i) = lines.iter().rposition(|l| marker(l)) {
        // 送った依頼の行しかないなら、まだ応答中で入力欄は戻っていない
        if head.is_empty() || !squash(lines[i]).contains(&head) {
            end = i;
            while end > 0 && (is_rule(lines[end - 1]) || lines[end - 1].trim_start().starts_with(['┌', '╭']) || lines[end - 1].trim().is_empty()) {
                end -= 1;
            }
        }
    }
    let Some(start) = lines[..end].iter().rposition(|l| marker(l) && (squash(l).contains(&head) || l.contains("[Pasted"))).map(|i| i + 1) else {
        return String::new();
    };
    if kind == Kind::Grok {
        return grok_answer(&lines[start.min(end)..end]);
    }
    let bullets: &[char] = match kind {
        _ => &['⏺', '●'],
    };
    let body = &lines[start.min(end)..end];
    // 依頼の続き(複数行)を飛ばし、最初の印から始める
    let from = body.iter().position(|l| l.trim_start().starts_with(bullets)).unwrap_or(0);
    let out: Vec<String> = body[from..]
        .iter()
        .map(|l| l.trim_end())
        .map(|l| match l.trim_start().strip_prefix(bullets) {
            Some(r) => r.trim_start().to_string(),
            None => l.strip_prefix("  ").unwrap_or(l).to_string(),
        })
        .collect();
    out.join("\n").trim().to_string()
}

/// Grok は回答に印を付けない。考えた時間の行から、所要時間の行までを回答とみなす。
fn grok_answer(body: &[&str]) -> String {
    static THOUGHT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*[♦◆]\s*(Thought for|Thinking)").unwrap());
    static WORKED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\s*Worked for [\dhms. ]+$").unwrap());
    let end = body.iter().rposition(|l| WORKED.is_match(l)).unwrap_or(body.len());
    let body = &body[..end];
    // 依頼の折り返しや続きの行を飛ばす。印がなければ最初の空行までを依頼とみなす
    let from = body.iter().position(|l| THOUGHT.is_match(l)).or_else(|| body.iter().position(|l| l.trim().is_empty())).unwrap_or(body.len());
    let kept: Vec<&str> = body[from..].iter().filter(|l| !THOUGHT.is_match(l)).map(|l| l.trim_end()).collect();
    let indent = kept.iter().filter(|l| !l.is_empty()).map(|l| l.len() - l.trim_start_matches(' ').len()).min().unwrap_or(0);
    kept.iter().map(|l| l.get(indent..).unwrap_or_default()).collect::<Vec<_>>().join("\n").trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    const RULE: &str = "────────────────────────────────";

    #[test]
    fn claude_states() {
        assert_eq!(state(Kind::Claude, " Trust this folder?\n ❯ No, exit\n   Yes, I trust this folder"), ScreenState::Trust);
        let ready = format!("{RULE}\n❯ Try \"fix lint errors\"\n{RULE}\n  ⏵⏵ auto mode on");
        assert_eq!(state(Kind::Claude, &ready), ScreenState::Ready);
        assert_eq!(state(Kind::Claude, &format!("✽ Working… (esc to interrupt)\n{ready}")), ScreenState::Busy);
        assert_eq!(state(Kind::Claude, "PS C:\\> "), ScreenState::Unknown);
    }

    #[test]
    fn first_run_screens_need_the_user() {
        let theme = " Let's get started.\n Choose the text style that looks best with your terminal\n ❯ ✔ Auto (match terminal)\n     Dark mode";
        assert_eq!(state(Kind::Claude, theme), ScreenState::Trust);
        let trust = " Trust this repository?\n C:/work\n Files here can run code without asking.\n ❯ No, exit\n   Yes, I trust this repository\n enter to confirm · esc to cancel";
        assert_eq!(state(Kind::Claude, trust), ScreenState::Trust);
        let add = " Adding a new directory:\n C:/work/attachments\n This session hasn't worked here before. Is this a directory you created or one you trust?\n ❯ No, start without it\n   Yes, add it";
        assert_eq!(state(Kind::Claude, add), ScreenState::Trust);
        let method = "  Choose a sign-in method\n  ► Sign in with Grok Build\n    Use a Cursor or xAI API key\n  Select ↑/↓ | Continue Enter | Quit Ctrl+q";
        assert_eq!(state(Kind::Grok, method), ScreenState::Login);
        let approve = "  Approve in your browser to finish signing in.\n  AAAA-BBBB\n  Waiting for approval…";
        assert_eq!(state(Kind::Grok, approve), ScreenState::Login);
    }

    #[test]
    fn grok_ready_box() {
        let s = "    ┌──────────────────────────────┐\n    │ >                            │\n    └── Grok 4.7 (high) · always-approve ─┘";
        assert_eq!(state(Kind::Grok, s), ScreenState::Ready);
        assert_eq!(state(Kind::Grok, &format!(" \\ Starting session… 6.0s\n{s}")), ScreenState::Busy);
    }

    #[test]
    fn grok_answer_without_decorations() {
        let s = "     > 日本語で答えてください。最後に 17×23 の答え\n       を書いてください。\n\n     ♦ Thought for 2.6s\n\n     はい\n       - 391\n\n     Worked for 6.6s\n     Agent messages are off.\n  ┌──────────────┐\n  │ >            │\n  └── Grok 4.7 (high) ─┘";
        assert_eq!(extract_answer(Kind::Grok, s, "日本語で答えてください。最後に 17×23 の答えを書いてください。"), "はい\n  - 391");
        // まだ考えている間は、依頼の続きを回答にしない
        let s = "     > 日本語で答えてください。最後に\n       を書いてください。";
        assert_eq!(extract_answer(Kind::Grok, s, "日本語で答えてください。最後にを書いてください。"), "");
    }

    #[test]
    fn approval_menu() {
        let s = "Slack - send message\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and don't ask again\n   3. No\n\n Esc to cancel";
        let p = parse_approval(s).unwrap();
        assert_eq!(p.question, "Do you want to proceed?");
        assert_eq!(p.options.len(), 3);
        assert_eq!(p.options[2], ("3".into(), "No".into()));
        // 回答の中の番号付き一覧は対象にしない
        assert!(parse_approval(&format!("⏺ 手順:\n  1. a\n  2. b\n{RULE}\n❯ \n{RULE}")).is_none());
    }

    #[test]
    fn answer_is_extracted_between_prompt_and_input() {
        let t = format!("✻ Welcome\n❯ 古い依頼\n⏺ 古い応答\n\n❯ 新しい依頼\n  2行目\n\n⏺ 応答1\n  続き\n\n{RULE}\n❯ \n{RULE}\n  auto mode");
        assert_eq!(extract_answer(Kind::Claude, &t, "新しい依頼\n2行目"), "応答1\n続き");
        assert_eq!(extract_answer(Kind::Mock, "✻ Welcome\n❯ 依頼\n", "依頼"), "", "依頼文を応答とみなした");
        assert_eq!(extract_answer(Kind::Claude, "✻ Welcome\n❯ ", "見つからない"), "");
    }
}
