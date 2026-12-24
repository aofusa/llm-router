use ac_core::Engine;
use ac_session::ipc::{call, load_endpoint, Request};
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Arc, OnceLock};
use tauri::{AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_opener::OpenerExt;

struct Smoke(Option<PathBuf>);

/// 画面からの操作はすべてここを通る。時間のかかるものがあるので別スレッドで動かす。
#[tauri::command]
async fn rpc(engine: State<'_, Arc<Engine>>, name: String, args: Value) -> Result<Value, String> {
    let e = engine.inner().clone();
    tauri::async_runtime::spawn_blocking(move || e.call(&name, &args).map_err(|e| format!("{e:#}"))).await.map_err(|e| e.to_string())?
}

#[tauri::command]
fn open_url(app: AppHandle, url: String) -> Result<(), String> {
    if !(url.starts_with("https://") || url.starts_with("http://")) || url.chars().any(char::is_control) {
        return Err("開けない URL です".into());
    }
    app.opener().open_url(url, None::<&str>).map_err(|e| e.to_string())
}

/// 書き出し先は、必ず利用者がダイアログで選ぶ。
#[tauri::command]
async fn save_text(app: AppHandle, name: String, text: String) -> Result<bool, String> {
    use tauri_plugin_dialog::DialogExt;
    let picked = tauri::async_runtime::spawn_blocking(move || app.dialog().file().set_file_name(name).blocking_save_file()).await.map_err(|e| e.to_string())?;
    let Some(p) = picked else { return Ok(false) };
    std::fs::write(p.into_path().map_err(|e| e.to_string())?, text).map_err(|e| e.to_string())?;
    Ok(true)
}

#[tauri::command]
fn licenses() -> Value {
    json!({
        "gemma": concat!(include_str!("../../licenses/GEMMA_NOTICE.txt"), "\n\n", include_str!("../../licenses/GEMMA_TERMS.txt")),
        "gemma_terms": "https://gemma.ai/resources/terms",
        "third_party": include_str!("../../licenses/THIRD_PARTY.txt"),
        "bundled": ac_local_llm::is_bundled(),
    })
}

/// 窓が隠れているとページのタイマーは間引かれるので、診断の待機は本体側で行う。
#[tauri::command]
async fn smoke_sleep(ms: u64) {
    let _ = tauri::async_runtime::spawn_blocking(move || std::thread::sleep(std::time::Duration::from_millis(ms.min(60_000)))).await;
}

#[tauri::command]
fn smoke_report(app: AppHandle, smoke: State<'_, Smoke>, engine: State<'_, Arc<Engine>>, report: Value) {
    let Some(out) = &smoke.0 else { return };
    let _ = std::fs::write(out, serde_json::to_vec_pretty(&report).unwrap_or_default());
    engine.shutdown();
    app.exit(0);
}

pub fn run(smoke: Option<PathBuf>) -> Result<()> {
    #[cfg(windows)]
    detach_console();
    let dir = crate::data_dir();
    std::fs::create_dir_all(&dir).context("データの保存先を作れません")?;
    // 二重起動なら、動いている方を前に出して終わる
    match load_endpoint(&dir).and_then(|ep| call(&ep, Request::Show)) {
        Ok(r) if r.ok => return Ok(()),
        Ok(_) => {
            // 同じデータを二重に開くと壊れるので、窓なしの本体があるうちは開かない
            alert();
            bail!("窓なしの app-connector が動いています。app-connector serve --stop で終えてから開いてください");
        }
        Err(_) => {}
    }
    let handle: Arc<OnceLock<AppHandle>> = Arc::default();
    let sink = handle.clone();
    let engine = crate::host::open(true, move |v| {
        let Some(app) = sink.get() else { return };
        if v["type"] == "show" {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
            return;
        }
        let _ = app.emit("ac", v);
    })?;
    let (e, is_smoke) = (engine.clone(), smoke.is_some());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(engine.clone())
        .manage(Smoke(smoke))
        .invoke_handler(tauri::generate_handler![rpc, open_url, save_text, licenses, smoke_report, smoke_sleep])
        .setup(move |app| {
            let _ = handle.set(app.handle().clone());
            let mut w = WebviewWindowBuilder::new(app, "main", WebviewUrl::default())
                .title("app-connector")
                .inner_size(1180.0, 780.0)
                .min_inner_size(720.0, 480.0)
                // 状態はすべて自前の DB に置くので、WebView 側には残さない
                .incognito(true)
                // macOS は隠れた窓の処理を止める。応答の受け取りが滞らないようにする
                .background_throttling(tauri::utils::config::BackgroundThrottlingPolicy::Disabled)
                .data_directory(dir.join("webview"))
                .on_navigation(|u| matches!(u.scheme(), "tauri" | "about") || u.host_str() == Some("tauri.localhost"));
            if is_smoke {
                w = w.initialization_script("globalThis.__ERRORS = []; addEventListener('error', (e) => __ERRORS.push(String(e.message ?? e.target?.src)), true); addEventListener('unhandledrejection', (e) => __ERRORS.push(String(e.reason?.stack ?? e.reason)));");
                let var = |k: &str| std::env::var(k).unwrap_or_default();
                let conf = json!({ "mock": var("APP_CONNECTOR_SMOKE_MOCK"), "real": !var("APP_CONNECTOR_SMOKE_REAL").is_empty(), "hold": var("APP_CONNECTOR_SMOKE_HOLD").parse::<u64>().unwrap_or(0) });
                w = w.on_page_load(move |w, p| {
                    if p.event() == tauri::webview::PageLoadEvent::Finished {
                        let _ = w.eval(format!("globalThis.__SMOKE = {conf}; import('/smoke.js').catch((e) => __TAURI__.core.invoke('smoke_report', {{ report: {{ errors: [String(e), String(e.stack)] }} }}))"));
                    }
                });
            }
            w.build()?;
            if is_smoke {
                let app = app.handle().clone();
                std::thread::spawn(move || {
                    let limit = std::env::var("APP_CONNECTOR_SMOKE_LIMIT").ok().and_then(|v| v.parse().ok()).unwrap_or(150);
                    std::thread::sleep(std::time::Duration::from_secs(limit));
                    eprintln!("自己診断が時間内に終わりませんでした");
                    // 途中までの結果と画面の様子を残す
                    if let Some(w) = app.get_webview_window("main") {
                        let _ = w.eval("__TAURI__.core.invoke('smoke_report', { report: { timeout: true, partial: globalThis.__REPORT, errors: globalThis.__ERRORS, url: location.href, ready: document.readyState, data: { ...document.documentElement.dataset }, hidden: document.hidden, text: document.body?.innerText.slice(0, 1500) } })");
                    }
                    std::thread::sleep(std::time::Duration::from_secs(3));
                    app.exit(3);
                });
            }
            std::thread::spawn(move || {
                e.refresh_providers();
                e.prewarm();
            });
            Ok(())
        })
        .build(tauri::generate_context!())?;
    app.run(move |_, ev| {
        if let tauri::RunEvent::Exit = ev {
            engine.shutdown();
        }
    });
    Ok(())
}

/// 画面だけを使うときは、開いてしまった端末の窓を閉じる。端末から起動したときは閉じない。
#[cfg(windows)]
fn detach_console() {
    use windows_sys::Win32::System::Console::{FreeConsole, GetConsoleProcessList};
    let mut ids = [0u32; 2];
    unsafe {
        if GetConsoleProcessList(ids.as_mut_ptr(), 2) == 1 {
            FreeConsole();
        }
    }
}

fn alert() {
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION};
        let w = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
        let text = w("窓なしの app-connector が動いています。\nコマンドで app-connector serve --stop を実行してから開いてください。");
        MessageBoxW(std::ptr::null_mut(), text.as_ptr(), w("app-connector").as_ptr(), MB_ICONINFORMATION);
    }
    #[cfg(target_os = "macos")]
    let _ = std::process::Command::new("/usr/bin/osascript")
        .args(["-e", "display alert \"窓なしの app-connector が動いています\" message \"app-connector serve --stop を実行してから開いてください。\""])
        .status();
}
