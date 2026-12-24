//! 本体(エンジン)の用意と、窓なしでの起動。
use ac_core::{Engine, EngineOptions, Judge};
use ac_local_llm::{Classifier, Label};
use ac_providers::FailKind;
use ac_session::ipc::{call, load_endpoint, Request};
use anyhow::{bail, Context, Result};
use serde_json::Value;
use std::sync::mpsc::channel;
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

/// 「制限」「要ログイン」と決めるのに要る、2 位との差。事例集(contracts/eval)で決めた。
const MARGIN: f32 = 4.0;

/// モデルは初めて必要になったときに読み込む。なければルールだけで動く。
fn judge() -> Judge {
    static MODEL: OnceLock<Option<Classifier>> = OnceLock::new();
    Arc::new(|text| {
        let c = MODEL.get_or_init(|| Classifier::load(&ac_local_llm::ensure_model(&crate::data_dir()).ok()?).ok()).as_ref()?;
        let (label, margin) = c.classify(text).ok()?;
        Some(match label {
            Label::RateLimited if margin >= MARGIN => FailKind::RateLimited,
            Label::LoginRequired if margin >= MARGIN => FailKind::AuthRequired,
            _ => FailKind::Error,
        })
    })
}

pub fn open(window: bool, on_event: impl Fn(Value) + Send + Sync + 'static) -> Result<Arc<Engine>> {
    let shell = ac_session::default_shell();
    let engine = Engine::new(EngineOptions {
        data_dir: crate::data_dir(),
        hook_exe: std::env::current_exe()?.to_string_lossy().into_owned(),
        on_event: Arc::new(on_event),
        judge: Some(judge()),
        secrets: crate::secret::open(),
        path: ac_session::login_path(&shell),
        window,
        extra_env: vec![],
    })?;
    // 初回の展開(約 300 MB)は待たせずに済ませる
    std::thread::spawn(|| {
        if ac_local_llm::is_bundled() {
            let _ = ac_local_llm::ensure_model(&crate::data_dir());
        }
    });
    Ok(engine)
}

pub fn serve() -> Result<()> {
    let dir = crate::data_dir();
    std::fs::create_dir_all(&dir).context("データの保存先を作れません")?;
    if load_endpoint(&dir).and_then(|ep| call(&ep, Request::Ping)).is_ok() {
        bail!("app-connector はすでに動いています");
    }
    let (tx, rx) = channel();
    let tx = Mutex::new(tx);
    let engine = open(false, move |v| {
        if v["type"] == "quit" {
            let _ = tx.lock().unwrap().send(());
        }
    })?;
    println!("app-connector を窓なしで起動しました。終えるときは app-connector serve --stop");
    let e = engine.clone();
    std::thread::spawn(move || {
        e.refresh_providers();
        e.prewarm();
    });
    let _ = rx.recv();
    // 終了の返事を送り終えるのを待つ
    std::thread::sleep(Duration::from_millis(200));
    engine.shutdown();
    Ok(())
}

pub fn stop() -> Result<()> {
    let ep = load_endpoint(&crate::data_dir())?;
    let r = call(&ep, Request::Quit)?;
    if !r.ok {
        bail!("{}", r.data.as_str().unwrap_or("終えられませんでした"));
    }
    let t = Instant::now();
    while call(&ep, Request::Ping).is_ok() {
        if t.elapsed() > Duration::from_secs(20) {
            bail!("時間内に終わりませんでした");
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    println!("終えました");
    Ok(())
}
