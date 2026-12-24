//! 会話・保存・ルーティング。画面の仕組み(Tauri)には依存しない。
mod attachments;
mod cli;
mod connectors;
mod dispatch;
pub mod engine;
mod handoff;
pub mod proxy;
mod rpc;
mod services;
pub mod settings;
pub mod store;

pub use engine::{Engine, EngineOptions, Judge, SecretStore};
pub use settings::Settings;

pub fn now_ms() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_millis() as i64)
}

pub fn new_id() -> String {
    uuid::Uuid::new_v4().to_string()
}
