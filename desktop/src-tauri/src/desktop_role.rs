//! Process roles for DD-051's macOS desktop split.
//!
//! This module is intentionally free of Tauri types.  It is the executable
//! capability matrix which prevents a second desktop process from becoming a
//! second owner of serve, global shortcuts, feed or native windows.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DesktopRole {
    /// Explicit rollback/testing mode for the pre-DD-051 topology.
    Combined,
    Board,
    Overlay,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RoleCapabilities {
    pub manages_serve: bool,
    pub owns_board: bool,
    pub owns_overlay: bool,
    pub owns_tray_feed: bool,
    pub owns_work_hotkey: bool,
    pub owns_island_hotkey: bool,
    pub owns_dash_hotkey: bool,
    pub owns_reload_hotkey: bool,
}

impl DesktopRole {
    pub fn from_env() -> Self {
        match std::env::var("STRAY_DESKTOP_ROLE")
            .unwrap_or_else(|_| "overlay".into())
            .to_ascii_lowercase()
            .as_str()
        {
            "combined" => Self::Combined,
            "board" => Self::Board,
            "overlay" => Self::Overlay,
            other => {
                eprintln!("[shell] unknown STRAY_DESKTOP_ROLE={other:?}; using overlay");
                Self::Overlay
            }
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Combined => "combined",
            Self::Board => "board",
            Self::Overlay => "overlay",
        }
    }

    pub fn capabilities(self) -> RoleCapabilities {
        match self {
            Self::Combined => RoleCapabilities {
                manages_serve: true,
                owns_board: true,
                owns_overlay: true,
                owns_tray_feed: true,
                owns_work_hotkey: true,
                owns_island_hotkey: true,
                owns_dash_hotkey: true,
                owns_reload_hotkey: true,
            },
            Self::Board => RoleCapabilities {
                manages_serve: false,
                owns_board: true,
                owns_overlay: false,
                owns_tray_feed: false,
                owns_work_hotkey: false,
                owns_island_hotkey: false,
                owns_dash_hotkey: true,
                owns_reload_hotkey: false,
            },
            Self::Overlay => RoleCapabilities {
                manages_serve: true,
                owns_board: false,
                owns_overlay: true,
                owns_tray_feed: true,
                owns_work_hotkey: true,
                owns_island_hotkey: true,
                owns_dash_hotkey: false,
                owns_reload_hotkey: true,
            },
        }
    }
}

/// Isolated desktop candidates must not share locks/sockets with production.
/// The namespace is process-local configuration, not persistent state.
pub fn instance_namespace() -> String {
    let raw = std::env::var("STRAY_DESKTOP_INSTANCE").unwrap_or_else(|_| "prod".into());
    let clean: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_'))
        .take(48)
        .collect();
    if clean.is_empty() {
        "prod".into()
    } else {
        clean
    }
}

pub fn role_lock_path(role: DesktopRole, namespace: &str) -> PathBuf {
    #[cfg(target_os = "macos")]
    let uid = unsafe { libc::getuid() };
    #[cfg(not(target_os = "macos"))]
    let uid = 0_u32;
    std::env::temp_dir().join(format!(
        "claude-stray-desktop-{uid}-{namespace}-{}.lock",
        role.as_str()
    ))
}

#[cfg(target_os = "macos")]
fn lock_desktop_instance_mode(path: &Path, exclusive: bool) -> Result<std::fs::File, String> {
    use std::fs::OpenOptions;
    use std::io::Write;
    use std::os::fd::AsRawFd;

    let mut file = OpenOptions::new()
        .create(true)
        .read(true)
        .write(true)
        .open(path)
        .map_err(|e| format!("cannot open desktop instance lock {}: {e}", path.display()))?;
    let mode = if exclusive {
        libc::LOCK_EX
    } else {
        libc::LOCK_SH
    };
    let rc = unsafe { libc::flock(file.as_raw_fd(), mode | libc::LOCK_NB) };
    if rc != 0 {
        return Err(format!(
            "another {} desktop host is already running",
            path.file_stem().and_then(|s| s.to_str()).unwrap_or("stray")
        ));
    }
    if exclusive {
        let _ = file.set_len(0);
        let _ = write!(file, "{}\n", std::process::id());
    }
    Ok(file)
}

#[cfg(target_os = "macos")]
pub fn lock_desktop_instance(path: &Path) -> Result<std::fs::File, String> {
    lock_desktop_instance_mode(path, true)
}

#[cfg(target_os = "macos")]
pub struct DesktopInstanceGuard {
    _locks: Vec<std::fs::File>,
}

#[cfg(not(target_os = "macos"))]
pub struct DesktopInstanceGuard;

#[cfg(target_os = "macos")]
pub fn acquire_desktop_instance(
    role: DesktopRole,
    namespace: &str,
) -> Result<Option<DesktopInstanceGuard>, String> {
    if std::env::var("STRAY_DESKTOP_ALLOW_MULTIPLE").as_deref() == Ok("1") {
        return Ok(None);
    }
    let compatibility_path = role_lock_path(DesktopRole::Combined, namespace);
    let mut locks = Vec::with_capacity(2);
    if role == DesktopRole::Combined {
        locks.push(lock_desktop_instance_mode(&compatibility_path, true)?);
    } else {
        // Split roles share this compatibility lock. A combined rollback host
        // needs it exclusively, so it cannot coexist with either split host;
        // board and overlay can still coexist with one another.
        locks.push(lock_desktop_instance_mode(&compatibility_path, false)?);
        locks.push(lock_desktop_instance(&role_lock_path(role, namespace))?);
    }
    Ok(Some(DesktopInstanceGuard { _locks: locks }))
}

#[cfg(not(target_os = "macos"))]
pub fn acquire_desktop_instance(
    _role: DesktopRole,
    _namespace: &str,
) -> Result<Option<DesktopInstanceGuard>, String> {
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::{DesktopRole, RoleCapabilities};

    fn split_owners() -> (RoleCapabilities, RoleCapabilities) {
        (
            DesktopRole::Board.capabilities(),
            DesktopRole::Overlay.capabilities(),
        )
    }

    #[test]
    fn split_roles_have_one_owner_per_native_capability() {
        let (board, overlay) = split_owners();
        assert!(board.owns_board && !overlay.owns_board);
        assert!(!board.owns_overlay && overlay.owns_overlay);
        assert!(!board.manages_serve && overlay.manages_serve);
        assert!(!board.owns_tray_feed && overlay.owns_tray_feed);
        assert!(!board.owns_work_hotkey && overlay.owns_work_hotkey);
        assert!(!board.owns_island_hotkey && overlay.owns_island_hotkey);
        assert!(board.owns_dash_hotkey && !overlay.owns_dash_hotkey);
        assert!(!board.owns_reload_hotkey && overlay.owns_reload_hotkey);
    }

    #[test]
    fn combined_is_explicit_rollback_not_an_implicit_split_owner() {
        let combined = DesktopRole::Combined.capabilities();
        assert!(combined.owns_board);
        assert!(combined.owns_overlay);
        assert!(combined.manages_serve);
        assert!(combined.owns_tray_feed);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn split_roles_coexist_but_combined_is_mutually_exclusive() {
        let namespace = format!(
            "role-matrix-{}-{}",
            std::process::id(),
            std::thread::current().name().unwrap_or("test")
        );
        let board = super::acquire_desktop_instance(DesktopRole::Board, &namespace)
            .expect("board lock");
        let overlay = super::acquire_desktop_instance(DesktopRole::Overlay, &namespace)
            .expect("overlay lock");
        assert!(
            super::acquire_desktop_instance(DesktopRole::Combined, &namespace).is_err()
        );
        drop(board);
        drop(overlay);
        let _combined = super::acquire_desktop_instance(DesktopRole::Combined, &namespace)
            .expect("combined after split exits");
    }
}
