//! 子孫ごと終わらせられる形で動かすプロセス。
use std::process::{Child, Command};

pub struct Tree {
    #[cfg(unix)]
    pid: i32,
    #[cfg(windows)]
    job: Option<crate::pane::job::Job>,
}

impl Tree {
    pub fn spawn(cmd: &mut Command) -> std::io::Result<(Child, Tree)> {
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(cmd, 0);
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(cmd, 0x0800_0000); // CREATE_NO_WINDOW
        let child = cmd.spawn()?;
        #[cfg(unix)]
        let tree = Tree { pid: child.id() as i32 };
        #[cfg(windows)]
        let tree = Tree { job: crate::pane::job::Job::for_process(child.id()) };
        Ok((child, tree))
    }

    /// 終わるよう頼む(Windows ではすぐに終わらせる)。
    pub fn terminate(&self) {
        #[cfg(unix)]
        unsafe {
            libc::killpg(self.pid, libc::SIGTERM);
        }
        #[cfg(windows)]
        self.kill();
    }

    pub fn kill(&self) {
        #[cfg(unix)]
        unsafe {
            libc::killpg(self.pid, libc::SIGKILL);
        }
        #[cfg(windows)]
        if let Some(j) = &self.job {
            j.terminate();
        }
    }
}
