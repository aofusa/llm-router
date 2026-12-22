use regex::Regex;
use std::sync::LazyLock;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CliKind {
    Claude,
    Grok,
    /// 旧 Cursor の CLI。`agent` という名前が Grok と重なる。
    CursorLegacy,
    Mock,
    Unknown,
}

/// `--version` の出力から CLI の種類を決める。名前では判断しない。
pub fn identify(version_output: &str) -> CliKind {
    static CURSOR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d{4}\.\d{2}\.\d{2}([-.]\w+)*$").unwrap());
    for line in version_output.lines().map(str::trim) {
        if line.contains("(Claude Code)") {
            return CliKind::Claude;
        }
        if line.contains("(Mock CLI)") {
            return CliKind::Mock;
        }
        if line.to_lowercase().starts_with("grok ") {
            return CliKind::Grok;
        }
        if CURSOR.is_match(line) {
            return CliKind::CursorLegacy;
        }
    }
    CliKind::Unknown
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tells_grok_from_cursor() {
        assert_eq!(identify("grok 1.0.112 (abc) [stable]"), CliKind::Grok);
        assert_eq!(identify("2026.06.19-abcdef0"), CliKind::CursorLegacy);
        assert_eq!(identify("2.1.355 (Claude Code)"), CliKind::Claude);
        assert_eq!(identify("command not found: agent"), CliKind::Unknown);
    }
}
