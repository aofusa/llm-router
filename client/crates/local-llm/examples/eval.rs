//! 事例集で、ルールのみ / モデルのみ / 併用の正解数と速度を比べる。
//!   cargo run --release -p ac-local-llm --example eval -- <model.gguf> <cases.jsonl>
use ac_local_llm::{Classifier, Label};
use ac_providers::{classify_error_text, classify_known_error, FailKind};
use std::time::Instant;

fn main() -> anyhow::Result<()> {
    let a: Vec<String> = std::env::args().collect();
    let t = Instant::now();
    let c = Classifier::load(a[1].as_ref())?;
    println!("load {:?}", t.elapsed());
    let (mut n, mut rule, mut model, mut both, mut ms) = (0, 0, 0, 0, vec![]);
    for line in std::fs::read_to_string(&a[2])?.lines() {
        let v: serde_json::Value = serde_json::from_str(line)?;
        let (want, text) = (v["label"].as_str().unwrap(), v["text"].as_str().unwrap());
        if want == "ok" {
            // 回答文がエラー扱いされないことだけを見る
            let bad = classify_error_text(text).is_some();
            println!("answer {} {}", if bad { "NG" } else { "ok" }, text.chars().take(50).collect::<String>());
            continue;
        }
        let r = classify_known_error(text).map(|k| match k {
            FailKind::RateLimited => "rate",
            FailKind::AuthRequired => "auth",
            _ => "error",
        });
        let t = Instant::now();
        let (l, margin) = c.classify(text)?;
        ms.push(t.elapsed().as_millis());
        let m = match l {
            Label::RateLimited => "rate",
            Label::LoginRequired => "auth",
            Label::TemporaryError => "error",
        };
        let ruled = r.unwrap_or("-");
        // 併用: ルールで決まればそれを使い、決まらないときだけモデルに聞く
        let combined = r.unwrap_or(m);
        n += 1;
        rule += (ruled == want) as i32;
        model += (m == want) as i32;
        both += (combined == want) as i32;
        println!("{want:5} rule={ruled:5} model={m:5} {margin:5.2} {}", text.chars().take(50).collect::<String>());
    }
    ms.sort();
    println!("n={n} rule={rule} model={model} both={both} median={}ms max={}ms", ms[ms.len() / 2], ms[ms.len() - 1]);
    Ok(())
}
