//! CLI を対話画面のまま常駐させるペインと、外部からの接続口。
pub mod ipc;
mod pane;
mod shell;
pub mod text;
mod tree;

pub use pane::{Manager, Pane, PaneInfo, PaneKind, PaneSpec, SubmitError};
pub use shell::{default_shell, login_path, Shell};
pub use tree::Tree;
