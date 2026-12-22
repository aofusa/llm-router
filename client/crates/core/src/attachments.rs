use crate::new_id;
use crate::store::Attachment;
use anyhow::{bail, Context, Result};
use std::path::{Path, PathBuf};

const IMAGE_MAX: u64 = 10 * 1024 * 1024;
const PDF_MAX: u64 = 30 * 1024 * 1024;
const TEXT_MAX: u64 = 10 * 1024 * 1024;

/// 保存先で安全な名前にする。空白や日本語は残す。
fn safe_name(name: &str) -> String {
    let base = name.rsplit(['/', '\\']).next().unwrap_or(name);
    let mut s: String = base.chars().map(|c| if c.is_control() || r#"<>:"|?*"#.contains(c) { '_' } else { c }).take(120).collect();
    s = s.trim_matches([' ', '.']).to_string();
    let stem = s.split('.').next().unwrap_or("").to_uppercase();
    if s.is_empty() || ["CON", "PRN", "AUX", "NUL"].contains(&stem.as_str()) {
        s = format!("file_{s}");
    }
    s
}

/// 中身から種類を判断し、扱えないものは送信前に断る。
fn inspect(name: &str, data: &[u8]) -> Result<&'static str> {
    let size = data.len() as u64;
    let mb = |n: u64| n / 1024 / 1024;
    let mime = match data {
        d if d.starts_with(b"\x89PNG\r\n\x1a\n") => "image/png",
        d if d.starts_with(b"\xff\xd8\xff") => "image/jpeg",
        d if d.starts_with(b"GIF8") => "image/gif",
        d if d.len() > 12 && d.starts_with(b"RIFF") && &d[8..12] == b"WEBP" => "image/webp",
        d if d.starts_with(b"%PDF-") => "application/pdf",
        d if !d.contains(&0) && std::str::from_utf8(d).is_ok() => "text/plain",
        _ => bail!("「{name}」は対応していない種類です。画像(PNG・JPEG・GIF・WebP)、PDF、UTF-8 のテキストを添付できます"),
    };
    let max = match mime {
        "application/pdf" => PDF_MAX,
        "text/plain" => TEXT_MAX,
        _ => IMAGE_MAX,
    };
    if size == 0 {
        bail!("「{name}」は空のファイルです");
    }
    if size > max {
        bail!("「{name}」は大きすぎます({} MB まで)", mb(max));
    }
    Ok(mime)
}

pub fn read_source(path: &Path) -> Result<Vec<u8>> {
    let meta = std::fs::metadata(path).context("ファイルを開けません")?;
    if !meta.is_file() {
        bail!("ファイルを選んでください");
    }
    if meta.len() > PDF_MAX {
        bail!("ファイルが大きすぎます({} MB まで)", PDF_MAX / 1024 / 1024);
    }
    std::fs::read(path).context("ファイルを読めません")
}

pub fn save(root: &Path, conversation: &str, name: &str, data: &[u8]) -> Result<Attachment> {
    let mime = inspect(name, data)?;
    let id = new_id();
    let dir: PathBuf = root.join(conversation).join(&id[..8]);
    std::fs::create_dir_all(&dir)?;
    let file = dir.join(safe_name(name));
    std::fs::write(&file, data)?;
    Ok(Attachment {
        id,
        conversation_id: conversation.into(),
        message_id: String::new(),
        name: safe_name(name),
        path: file.to_string_lossy().into_owned(),
        mime: mime.into(),
        size: data.len() as i64,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names_and_kinds() {
        assert_eq!(safe_name("../../会議 メモ.txt"), "会議 メモ.txt");
        assert_eq!(safe_name("a:b?.txt"), "a_b_.txt");
        assert_eq!(safe_name("CON.txt"), "file_CON.txt");
        assert_eq!(safe_name(".."), "file_");
        assert!(inspect("a.exe", b"MZ\0\0").is_err());
        assert!(inspect("a.txt", b"").is_err());
        assert_eq!(inspect("a.txt", "日本語".as_bytes()).unwrap(), "text/plain");
        assert!(inspect("big.txt", &vec![b'a'; TEXT_MAX as usize + 1]).is_err());
    }
}
