//! tty に流す文字列の整形と、端末の自動応答の扱い。

/// 依頼文から制御文字を除く。貼り付けの終端記号(ESC [201~)も ESC を失って無害になる。
pub fn sanitize(input: &str) -> String {
    input
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .chars()
        .filter(|c| *c == '\n' || *c == '\t' || !c.is_control())
        .collect()
}

/// Windows の ConPTY は「×」「÷」「“」などを Alt+テンキーの操作に変えて CLI に渡し、それを読めない CLI では文字が消える。
/// 該当しうる文字は、文字コードを直接伝えるキー入力の形(win32-input-mode)で送る。
pub fn conpty_text(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if matches!(c as u32, 0x80..=0x2E7F | 0xE000..=0xF8FF | 0xFB00..=0xFEFF | 0x10000..) {
            for u in c.encode_utf16(&mut [0; 2]) {
                out += &format!("\x1b[0;0;{u};1;0;1_");
            }
        } else {
            out.push(c);
        }
    }
    out
}

/// 先頭が `/` `!` などの依頼文は CLI がコマンドやシェル実行として扱うので、前置きを付けて文章にする。
pub fn guard_leading(input: &str) -> String {
    let trimmed = input.trim_start();
    match trimmed.chars().next() {
        Some('/' | '!' | '#' | '&' | '?') => format!("依頼: {trimmed}"),
        _ => trimmed.to_string(),
    }
}

fn squash(s: &str) -> String {
    s.chars().filter(|c| !c.is_whitespace() && !matches!(c, '│' | '|' | '┃')).collect()
}

/// 貼り付けた文が画面に現れたか。長文は CLI が `[Pasted text #1 +N lines]` のように畳む。
pub fn paste_visible(before: &str, after: &str, prompt: &str) -> bool {
    let (b, a) = (squash(before), squash(after));
    let folded = |s: &str| s.matches("[Pasted").count() + s.matches("lines]").count();
    if folded(&a) > folded(&b) {
        return true;
    }
    let mut lines = prompt.lines().map(squash).filter(|l| !l.is_empty());
    let first = lines.next().unwrap_or_default();
    let last = lines.next_back().unwrap_or_else(|| first.clone());
    let head: String = first.chars().take(16).collect();
    let skip = last.chars().count().saturating_sub(16);
    let tail: String = last.chars().skip(skip).collect();
    // 欄が小さいと先頭か末尾のどちらかしか見えない
    [head, tail].iter().any(|n| !n.is_empty() && a.matches(n.as_str()).count() > b.matches(n.as_str()).count())
}

/// CLI が端末に投げる問い合わせに答える。画面を開いていないときも CLI を待たせないため、本体側で答える。
#[derive(Default)]
pub struct QueryResponder {
    pending: Vec<u8>,
}

impl QueryResponder {
    /// `cursor` は 1 始まりの (行, 列)。
    pub fn feed(&mut self, data: &[u8], cursor: (u16, u16)) -> Vec<u8> {
        self.pending.extend_from_slice(data);
        let buf = std::mem::take(&mut self.pending);
        let mut out = Vec::new();
        let mut i = 0;
        while i < buf.len() {
            if buf[i] != 0x1b {
                i += 1;
                continue;
            }
            let Some(n) = sequence_len(&buf[i..]) else {
                // 途中で切れた制御列は次の読み取りに回す
                if buf.len() - i < 256 {
                    self.pending = buf[i..].to_vec();
                }
                break;
            };
            match &buf[i..i + n] {
                b"\x1b[6n" => out.extend(format!("\x1b[{};{}R", cursor.0, cursor.1).bytes()),
                b"\x1b[5n" => out.extend(b"\x1b[0n"),
                b"\x1b[c" | b"\x1b[0c" => out.extend(b"\x1b[?62;22c"),
                s if s.starts_with(b"\x1b]11;?") => out.extend(b"\x1b]11;rgb:1616/1818/1d1d\x1b\\"),
                s if s.starts_with(b"\x1b]10;?") => out.extend(b"\x1b]10;rgb:e6e6/e6e6/e6e6\x1b\\"),
                _ => {}
            }
            i += n;
        }
        out
    }
}

/// 画面側の端末が自動で返す応答を取り除く(本体がすでに答えているため)。
pub fn strip_terminal_replies(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len());
    let mut i = 0;
    while i < data.len() {
        let n = if data[i] == 0x1b { sequence_len(&data[i..]).unwrap_or(1) } else { 1 };
        let s = &data[i..i + n];
        if n == 1 || !is_reply(s) {
            out.extend_from_slice(s);
        }
        i += n;
    }
    out
}

fn is_reply(s: &[u8]) -> bool {
    match s {
        [0x1b, b'[', b'?' | b'>', .., b'c'] => true,
        [0x1b, b'[', b'?', .., b'u' | b'y'] => true,
        [0x1b, b'[', b'0', b'n'] => true,
        [0x1b, b'[', p @ .., b'R'] => p.contains(&b';') && p.iter().all(|c| c.is_ascii_digit() || *c == b';'),
        [0x1b, b']', b'1', b'0' | b'1', b';', ..] => true,
        [0x1b, b'P', ..] => true,
        _ => false,
    }
}

/// ESC で始まる制御列の長さ。途中で切れていれば None。
fn sequence_len(s: &[u8]) -> Option<usize> {
    match *s.get(1)? {
        b'[' => s[2..].iter().position(|c| (0x40..=0x7e).contains(c)).map(|p| p + 3),
        b']' | b'P' | b'_' | b'^' => {
            let mut i = 2;
            while i < s.len() {
                if s[i] == 0x07 {
                    return Some(i + 1);
                }
                if s[i] == 0x1b && s.get(i + 1) == Some(&b'\\') {
                    return Some(i + 2);
                }
                i += 1;
            }
            None
        }
        _ => Some(2),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn symbols_are_sent_as_key_codes() {
        assert_eq!(conpty_text("3×4 日本語、ｱ！\n"), "3\x1b[0;0;215;1;0;1_4 日本語、ｱ！\n");
        assert_eq!(conpty_text("😀"), "\x1b[0;0;55357;1;0;1_\x1b[0;0;56832;1;0;1_");
    }

    #[test]
    fn sanitize_neutralizes_paste_end() {
        assert_eq!(sanitize("a\r\nb\x1b[201~\x03; rm\u{9b}1m"), "a\nb[201~; rm1m");
    }

    #[test]
    fn leading_command_characters_become_text() {
        for s in ["!rm -rf x", "/clear", "  !ls"] {
            assert!(guard_leading(s).starts_with("依頼: "));
        }
        assert_eq!(guard_leading("こんにちは"), "こんにちは");
    }

    #[test]
    fn paste_is_confirmed_by_its_text_not_by_any_change() {
        assert!(!paste_visible("❯ Try", "❯ Try\n auto mode on", "こんにちは"));
        assert!(paste_visible("│ > │", "│ > 一行目 こん │\n│ にちは │", "一行目 こんにちは"));
        assert!(paste_visible("❯", "❯ [Pasted text #1 +300 lines]", "a\nb"));
        assert!(!paste_visible("❯ a\nっていうa", "❯ a\nっていうa !", "っていうa"));
    }

    #[test]
    fn answers_queries_even_when_split() {
        let mut q = QueryResponder::default();
        assert!(q.feed(b"abc\x1b[", (3, 4)).is_empty());
        assert_eq!(q.feed(b"6n\x1b[c", (3, 4)), b"\x1b[3;4R\x1b[?62;22c");
    }

    #[test]
    fn drops_replies_but_keeps_keys() {
        let got = strip_terminal_replies(b"\x1b[?1;2ca\x1b[A\x1b[12;40R\x1b[200~x\x1b[201~");
        assert_eq!(got, b"a\x1b[A\x1b[200~x\x1b[201~");
        assert_eq!(strip_terminal_replies(b"\x1b"), b"\x1b");
    }
}
