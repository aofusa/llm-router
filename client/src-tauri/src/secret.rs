//! プロキシのパスワードだけを保管する。OS の資格情報ストアを使う。
use ac_core::SecretStore;
use anyhow::Result;
use std::path::PathBuf;
use std::sync::Arc;

pub fn open() -> Arc<dyn SecretStore> {
    #[cfg(any(windows, target_os = "macos"))]
    if std::env::var("APP_CONNECTOR_SECRET_STORE").as_deref() != Ok("file") {
        return Arc::new(OsStore);
    }
    Arc::new(FileStore(crate::data_dir().join("proxy-password")))
}

#[cfg(any(windows, target_os = "macos"))]
struct OsStore;

#[cfg(any(windows, target_os = "macos"))]
impl OsStore {
    fn entry() -> Result<keyring::Entry> {
        Ok(keyring::Entry::new("app-connector", "proxy-password")?)
    }
}

#[cfg(any(windows, target_os = "macos"))]
impl SecretStore for OsStore {
    fn get(&self) -> Option<String> {
        Self::entry().ok()?.get_password().ok()
    }
    fn set(&self, value: Option<&str>) -> Result<()> {
        match value {
            Some(v) => Self::entry()?.set_password(v)?,
            None => match Self::entry()?.delete_credential() {
                Ok(()) | Err(keyring::Error::NoEntry) => {}
                Err(e) => return Err(e.into()),
            },
        }
        Ok(())
    }
}

/// Linux と試験用。利用者だけが読めるファイルに置く。
struct FileStore(PathBuf);

impl SecretStore for FileStore {
    fn get(&self) -> Option<String> {
        std::fs::read_to_string(&self.0).ok().filter(|s| !s.is_empty())
    }
    fn set(&self, value: Option<&str>) -> Result<()> {
        match value {
            Some(v) => ac_session::ipc::write_private(&self.0, v.as_bytes()),
            None => {
                if self.0.exists() {
                    std::fs::remove_file(&self.0)?;
                }
                Ok(())
            }
        }
    }
}
