//! Host lifecycle — the desktop app owns `serve.py` as a loopback-only managed
//! child process.
//!
//! Clean seam: this module knows NOTHING about cockpit, tray, or bands. It only
//! starts the Python HTTP server, tells callers its loopback base URL, and
//! guarantees the child dies when the app exits (⌘Q). The webview then talks to
//! that URL over plain `127.0.0.1` HTTP — exactly as a browser would — so the
//! Rust↔Python boundary stays a thin process/HTTP line, never a tangle.
//!
//! Config comes entirely from the environment so the same binary runs against a
//! throwaway isolated serve in dev/CI and the real one in production:
//!   * `STRAY_DESKTOP_MANAGE_SERVE` — "0" to NOT spawn (serve already running,
//!      e.g. integration tests point us at their own Harness serve). Default on.
//!   * `STRAY_SERVE_PY`   — optional explicit path to `bin/serve.py`.
//!   * `STRAY_PYTHON`     — interpreter (default `python3`).
//!   * `STRAY_PORTS`      — serve's port list; we connect to the first. Default 9876.
//! All the isolation knobs (`STRAY_CACHE_DIR`, `STRAY_PROJECTS_DIR`,
//! `STRAY_TMUX_SOCKET`, `STRAY_NO_BG`) are passed through untouched — the dev
//! wrapper sets them, we just inherit our own environment into the child.

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::time::{Duration, Instant};

pub struct Host {
    child: Option<Child>,
    base_url: String,
}

impl Host {
    /// Resolve the loopback port the desktop should talk to (serve's first port).
    fn resolve_port() -> u16 {
        std::env::var("STRAY_PORTS")
            .ok()
            .and_then(|s| {
                s.replace(',', " ")
                    .split_whitespace()
                    .next()
                    .and_then(|p| p.parse::<u16>().ok())
            })
            .unwrap_or(9876)
    }

    fn manage_serve() -> bool {
        std::env::var("STRAY_DESKTOP_MANAGE_SERVE").as_deref() != Ok("0")
    }

    /// Locate the Python host without requiring Finder/launchd to inherit a
    /// shell-only environment.  The installed app carries a tiny pointer to
    /// its source checkout; the standard ~/.claude-stray location is the final
    /// compatibility fallback.
    fn resolve_serve_py() -> std::io::Result<PathBuf> {
        let mut candidates = Vec::new();
        if let Some(path) = std::env::var_os("STRAY_SERVE_PY") {
            candidates.push(PathBuf::from(path));
        }
        if let Some(root) = std::env::var_os("STRAY_REPO_ROOT") {
            candidates.push(PathBuf::from(root).join("bin/serve.py"));
        }
        if let Ok(executable) = std::env::current_exe() {
            if let Some(contents) = executable.parent().and_then(Path::parent) {
                let pointer = contents.join("Resources/stray-repo-root");
                if let Ok(root) = std::fs::read_to_string(pointer) {
                    let root = root.trim();
                    if !root.is_empty() {
                        candidates.push(PathBuf::from(root).join("bin/serve.py"));
                    }
                }
            }
        }
        if let Some(home) = std::env::var_os("HOME") {
            candidates.push(PathBuf::from(home).join(".claude-stray/bin/serve.py"));
        }
        if let Some(path) = candidates.iter().find(|path| path.is_file()) {
            return Ok(path.clone());
        }
        Err(std::io::Error::new(
            std::io::ErrorKind::NotFound,
            format!(
                "cannot locate bin/serve.py; reinstall the desktop app or set STRAY_SERVE_PY (tried: {})",
                candidates
                    .iter()
                    .map(|path| path.display().to_string())
                    .collect::<Vec<_>>()
                    .join(", ")
            ),
        ))
    }

    /// GUI apps receive a much smaller PATH than an interactive shell.  Add
    /// the conventional user/Homebrew locations so the managed serve can find
    /// the already-installed Agent, ttyd and tmux binaries.
    fn managed_path() -> String {
        let mut dirs = Vec::<PathBuf>::new();
        if let Some(home) = std::env::var_os("HOME") {
            let home = PathBuf::from(home);
            dirs.push(home.join(".local/bin"));
            dirs.push(home.join(".cargo/bin"));
        }
        dirs.push(PathBuf::from("/opt/homebrew/bin"));
        dirs.push(PathBuf::from("/usr/local/bin"));
        dirs.push(PathBuf::from("/usr/bin"));
        dirs.push(PathBuf::from("/bin"));
        dirs.push(PathBuf::from("/usr/sbin"));
        dirs.push(PathBuf::from("/sbin"));
        if let Some(existing) = std::env::var_os("PATH") {
            dirs.extend(std::env::split_paths(&existing));
        }
        let mut unique = Vec::new();
        for dir in dirs {
            if !unique.contains(&dir) {
                unique.push(dir);
            }
        }
        std::env::join_paths(unique)
            .map(|path| path.to_string_lossy().into_owned())
            .unwrap_or_else(|_| "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin".into())
    }

    /// Build the host and, unless told otherwise, spawn the managed serve child.
    /// Does NOT block on health — call [`Host::wait_healthy`] for that.
    pub fn start() -> std::io::Result<Self> {
        Self::start_with_ownership(true)
    }

    /// Connect to the configured serve without ever becoming its lifecycle
    /// owner. DD-051's board host must use this path so the second desktop
    /// process cannot spawn or kill a second server.
    pub fn connect() -> std::io::Result<Self> {
        Self::start_with_ownership(false)
    }

    fn start_with_ownership(allow_managed_child: bool) -> std::io::Result<Self> {
        let port = Self::resolve_port();
        let base_url = format!("http://127.0.0.1:{}", port);

        let child = if allow_managed_child && Self::manage_serve() {
            let serve_py = Self::resolve_serve_py()?;
            let python = std::env::var("STRAY_PYTHON").unwrap_or_else(|_| "python3".to_string());
            eprintln!(
                "[host] spawning serve: {} {} --no-open",
                python,
                serve_py.display()
            );
            let child = Command::new(python)
                .arg(&serve_py)
                .arg("--no-open")
                .env(
                    "STRAY_REPO_ROOT",
                    serve_py
                        .parent()
                        .and_then(Path::parent)
                        .unwrap_or(Path::new(".")),
                )
                .env("PATH", Self::managed_path())
                // inherit our environment verbatim — the dev wrapper has already
                // planted the STRAY_* isolation knobs into it.
                .spawn()?;
            Some(child)
        } else {
            let reason = if allow_managed_child {
                "STRAY_DESKTOP_MANAGE_SERVE=0"
            } else {
                "desktop role is a read-only serve client"
            };
            eprintln!("[host] {reason} — using external serve at {base_url}");
            None
        };

        Ok(Host { child, base_url })
    }

    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    /// Block until `/ping` answers 200 or the deadline passes.
    pub fn wait_healthy(&self, timeout: Duration) -> bool {
        let deadline = Instant::now() + timeout;
        let url = format!("{}/ping", self.base_url);
        while Instant::now() < deadline {
            if let Ok(resp) = ureq::get(&url).timeout(Duration::from_secs(2)).call() {
                if resp.status() == 200 {
                    // drain so the connection can be reused/closed cleanly
                    let mut s = String::new();
                    let _ = resp.into_reader().take(4096).read_to_string(&mut s);
                    return true;
                }
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        false
    }

    /// Kill the managed serve child (idempotent). Called on app exit.
    pub fn shutdown(&mut self) {
        if let Some(mut child) = self.child.take() {
            eprintln!("[host] stopping managed serve (pid {})", child.id());
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for Host {
    fn drop(&mut self) {
        self.shutdown();
    }
}
