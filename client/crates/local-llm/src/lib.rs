//! 同梱の FunctionGemma による補助判定。CLI のエラー表示が曖昧なときの分類だけに使い、回答は作らない。
use anyhow::{bail, Context, Result};
use llama_cpp_2::context::params::LlamaContextParams;
use llama_cpp_2::llama_backend::LlamaBackend;
use llama_cpp_2::llama_batch::LlamaBatch;
use llama_cpp_2::model::params::LlamaModelParams;
use llama_cpp_2::model::LlamaModel;
use sha2::{Digest, Sha256};
use std::io::{Read, Write};
use std::num::NonZeroU32;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub const MODEL_FILE: &str = "functiongemma-270m-it-q8_0.gguf";
pub const MODEL_SIZE: u64 = 291_557_792;
pub const MODEL_SHA256: &str = "83940d4dd9676710856f43523bed096164a595a96f6b34771610a03937de5270";

#[cfg(feature = "bundled-model")]
static BUNDLED: Option<&[u8]> = Some(include_bytes!("../../../models/functiongemma-270m-it-q8_0.gguf"));
#[cfg(not(feature = "bundled-model"))]
static BUNDLED: Option<&[u8]> = None;

pub fn is_bundled() -> bool {
    BUNDLED.is_some()
}

fn sha256(path: &Path) -> Result<String> {
    let mut f = std::fs::File::open(path)?;
    let (mut h, mut b) = (Sha256::new(), vec![0u8; 1 << 20]);
    loop {
        let n = f.read(&mut b)?;
        if n == 0 {
            break;
        }
        h.update(&b[..n]);
    }
    Ok(h.finalize().iter().map(|x| format!("{x:02x}")).collect())
}

/// モデルをデータ領域に用意する。途中で止まった展開や壊れたファイルは作り直す。
/// 毎回の全体検査は遅いので、検査済みの印(大きさと更新時刻)があれば省く。
pub fn ensure_model(data_dir: &Path) -> Result<PathBuf> {
    ensure(data_dir, BUNDLED, MODEL_SIZE, MODEL_SHA256)
}

fn ensure(data_dir: &Path, bundled: Option<&[u8]>, size: u64, hash: &str) -> Result<PathBuf> {
    let dir = data_dir.join("models");
    let path = dir.join(MODEL_FILE);
    let mark = dir.join(format!("{MODEL_FILE}.ok"));
    let stamp = |p: &Path| -> Option<String> {
        let m = std::fs::metadata(p).ok()?;
        let t = m.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos();
        Some(format!("{hash} {} {t}", m.len()))
    };
    let current = stamp(&path);
    if current.is_some() && std::fs::read_to_string(&mark).ok() == current {
        return Ok(path);
    }
    let valid = |p: &Path| std::fs::metadata(p).is_ok_and(|m| m.len() == size) && sha256(p).is_ok_and(|h| h == hash);
    if !valid(&path) {
        let Some(data) = bundled else { bail!("モデルがありません: {}", path.display()) };
        std::fs::create_dir_all(&dir)?;
        // 書き終えて検査したものだけを正式な名前にする
        let tmp = dir.join(format!("{MODEL_FILE}.part"));
        let write = || -> Result<()> {
            let mut f = std::fs::File::create(&tmp)?;
            f.write_all(data)?;
            f.sync_all()?;
            Ok(())
        };
        write().context("モデルを展開できません(約 300 MB の空きが必要です)")?;
        if !valid(&tmp) {
            bail!("展開したモデルが壊れています");
        }
        std::fs::rename(&tmp, &path)?;
    }
    if let Some(s) = stamp(&path) {
        std::fs::write(&mark, s)?;
    }
    Ok(path)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Label {
    RateLimited,
    LoginRequired,
    TemporaryError,
}

/// (関数名, 説明)。モデルには「どの関数を呼ぶか」として選ばせる。
const FUNCTIONS: [(Label, &str, &str); 3] = [
    (Label::RateLimited, "report_usage_limit", "The account used up its quota, credits, plan or rate limit. It must wait for a reset or upgrade."),
    (Label::LoginRequired, "report_login_required", "The user is signed out, or the token or API key is invalid or expired. The user must sign in again."),
    (Label::TemporaryError, "report_temporary_error", "The server, network or program failed: overloaded, timeout, connection reset, internal error."),
];

pub struct Classifier {
    model: LlamaModel,
    threads: i32,
    /// 中身のない文に対する各関数の点。モデル自身の偏りとして差し引く。
    prior: [f32; 3],
}

fn backend() -> Result<&'static LlamaBackend> {
    static B: OnceLock<Option<LlamaBackend>> = OnceLock::new();
    B.get_or_init(|| {
        let mut b = LlamaBackend::init().ok()?;
        b.void_logs();
        Some(b)
    })
    .as_ref()
    .context("llama.cpp を初期化できません")
}

impl Classifier {
    pub fn load(path: &Path) -> Result<Classifier> {
        let model = LlamaModel::load_from_file(backend()?, path, &LlamaModelParams::default().with_n_gpu_layers(0))?;
        let cores = std::thread::available_parallelism().map_or(2, |n| n.get());
        let mut c = Classifier { model, threads: (cores / 2).clamp(1, 6) as i32, prior: [0.0; 3] };
        c.prior = c.scores("Error.")?;
        Ok(c)
    }

    /// 偏りを引いた点を比べ、もっとも高いものと、2 位との差を返す。
    pub fn classify(&self, text: &str) -> Result<(Label, f32)> {
        let s = self.scores(text)?;
        let mut v: Vec<(f32, Label)> = (0..3).map(|i| (s[i] - self.prior[i], FUNCTIONS[i].0)).collect();
        v.sort_by(|a, b| b.0.total_cmp(&a.0));
        Ok((v[0].1, v[0].0 - v[1].0))
    }

    /// 各関数名の対数確率。
    fn scores(&self, text: &str) -> Result<[f32; 3]> {
        let text: String = text.chars().filter(|c| !c.is_control() || *c == '\n').take(1200).collect::<String>().replace(['<', '>'], " ");
        let mut prompt = String::from("<start_of_turn>developer\nYou are a model that can do function calling with the following functions");
        for (_, name, desc) in FUNCTIONS {
            prompt += &format!(
                "<start_function_declaration>declaration:{name}{{description:<escape>{desc}<escape>,parameters:{{type:<escape>OBJECT<escape>}}}}<end_function_declaration>"
            );
        }
        prompt += &format!("<end_of_turn>\n<start_of_turn>user\nA command line AI tool failed with this message. Report what it means.\n{text}<end_of_turn>\n<start_of_turn>model\n<start_function_call>call:");
        let base = self.model.vocab().tokenize(prompt.as_bytes(), true, true);
        let names: Vec<_> = FUNCTIONS
            .iter()
            .map(|(_, n, _)| {
                let full = self.model.vocab().tokenize(format!("{prompt}{n}{{").as_bytes(), true, true);
                full[base.len().min(full.len())..].to_vec()
            })
            .collect();
        let total = base.len() + names.iter().map(Vec::len).sum::<usize>();
        let size = NonZeroU32::new((total + 16).max(512) as u32);
        let params = LlamaContextParams::default().with_n_ctx(size).with_n_batch(total as u32 + 16).with_n_threads(self.threads).with_n_threads_batch(self.threads);
        let mut ctx = self.model.new_context(backend()?, params)?;
        let mut out = [0.0; 3];
        for (i, tokens) in names.iter().enumerate() {
            if i == 0 {
                let mut b = LlamaBatch::new(base.len(), 1);
                for (p, t) in base.iter().enumerate() {
                    b.add(*t, p as i32, &[0], p + 1 == base.len())?;
                }
                ctx.decode(&mut b)?;
            } else {
                // 共通の前文は残し、関数名の部分だけ入れ替える。最後の 1 語は確率を取り直すため送り直す
                ctx.clear_kv_cache_seq(Some(0), Some(base.len() as u32 - 1), None)?;
                let mut b = LlamaBatch::new(1, 1);
                b.add(base[base.len() - 1], base.len() as i32 - 1, &[0], true)?;
                ctx.decode(&mut b)?;
            }
            let mut score = 0.0;
            for (k, t) in tokens.iter().enumerate() {
                let logits = ctx.get_logits();
                let max = logits.iter().copied().fold(f32::MIN, f32::max);
                let sum: f32 = logits.iter().map(|l| (l - max).exp()).sum();
                score += logits[t.0 as usize] - max - sum.ln();
                if k + 1 < tokens.len() {
                    let mut b = LlamaBatch::new(1, 1);
                    b.add(*t, (base.len() + k) as i32, &[0], true)?;
                    ctx.decode(&mut b)?;
                }
            }
            out[i] = score;
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recovers_from_partial_and_corrupt_files() {
        let dir = std::env::temp_dir().join(format!("ac-model-{}", std::process::id()));
        let data = b"weights".as_slice();
        let hash: String = Sha256::digest(data).iter().map(|x| format!("{x:02x}")).collect();
        let go = || ensure(&dir, Some(data), data.len() as u64, &hash).unwrap();
        std::fs::create_dir_all(dir.join("models")).unwrap();
        std::fs::write(dir.join("models").join(format!("{MODEL_FILE}.part")), b"wei").unwrap();
        let p = go();
        assert_eq!(std::fs::read(&p).unwrap(), data);
        // 同じ大きさで中身だけ壊れた場合も直す
        std::thread::sleep(std::time::Duration::from_millis(20));
        std::fs::write(&p, b"WEIGHTS").unwrap();
        assert_eq!(std::fs::read(go()).unwrap(), data);
        std::fs::write(&p, b"x").unwrap();
        assert_eq!(std::fs::read(go()).unwrap(), data);
        assert!(ensure(&dir.join("none"), None, 1, "x").is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
