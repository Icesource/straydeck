//! Integration test for the host lifecycle (no GUI needed): the desktop must be
//! able to spawn the real `serve.py` as an isolated loopback child, see it go
//! healthy, and KILL it on shutdown (the ⌘Q path). Runs fully headless.
//!
//! Everything is isolated (random port + temp cache/projects + STRAY_NO_BG) and
//! pinned to THIS worktree via STRAY_REPO_ROOT — it never touches production
//! 9876 or the real cache.

use std::net::TcpListener;
use std::path::PathBuf;
use std::time::Duration;
use stray_desktop::host::Host;

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port()
}

/// worktree root = <manifest>/../..  (desktop/src-tauri → desktop → worktree)
fn worktree_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf()
}

// One test fn on purpose: both phases mutate process-global env, so they must
// not run on parallel test threads.
#[test]
fn host_lifecycle() {
    external_serve_mode_does_not_spawn();
    connect_mode_never_spawns_even_when_management_is_enabled();
    spawns_serve_then_kills_it_on_shutdown();
}

fn spawns_serve_then_kills_it_on_shutdown() {
    let root = worktree_root();
    let serve_py = root.join("bin").join("serve.py");
    if !serve_py.exists() {
        eprintln!("skip: serve.py not found at {}", serve_py.display());
        return;
    }
    // require python3; skip cleanly on a box without it.
    if std::process::Command::new("python3")
        .arg("--version")
        .output()
        .is_err()
    {
        eprintln!("skip: python3 not available");
        return;
    }

    let tmp = std::env::temp_dir().join(format!("stray-host-it-{}", std::process::id()));
    let cache = tmp.join("cache");
    let projects = tmp.join("projects");
    std::fs::create_dir_all(&cache).unwrap();
    std::fs::create_dir_all(&projects).unwrap();

    let port = free_port();

    // SAFETY: single-threaded test; we set isolation env then start the host.
    std::env::set_var("STRAY_DESKTOP_MANAGE_SERVE", "1");
    // Finder does not inherit shell configuration. Production resolves the
    // checkout pointer recorded in the app bundle; STRAY_REPO_ROOT exercises
    // the same no-STRAY_SERVE_PY fallback without needing a GUI bundle here.
    std::env::remove_var("STRAY_SERVE_PY");
    std::env::set_var("STRAY_PYTHON", "python3");
    std::env::set_var("STRAY_PORTS", port.to_string());
    std::env::set_var("STRAY_REPO_ROOT", &root);
    std::env::set_var("STRAY_CACHE_DIR", &cache);
    std::env::set_var("STRAY_PROJECTS_DIR", &projects);
    std::env::set_var("STRAY_NO_BG", "1");
    std::env::set_var("STRAY_TMUX_SOCKET", format!("st-host-it-{}", std::process::id()));

    let mut host = Host::start().expect("host should spawn serve");
    assert_eq!(host.base_url(), format!("http://127.0.0.1:{port}"));

    // it should become healthy
    assert!(
        host.wait_healthy(Duration::from_secs(20)),
        "serve never answered /ping"
    );

    // shutdown must stop the child — /ping should stop answering shortly after
    host.shutdown();
    let ping = format!("http://127.0.0.1:{port}/ping");
    let mut still_up = true;
    for _ in 0..20 {
        match ureq::get(&ping).timeout(Duration::from_millis(500)).call() {
            Ok(_) => std::thread::sleep(Duration::from_millis(250)),
            Err(_) => {
                still_up = false;
                break;
            }
        }
    }
    assert!(!still_up, "serve still answering after shutdown — child leaked");

    // shutdown is idempotent
    host.shutdown();

    let _ = std::fs::remove_dir_all(&tmp);
}

fn external_serve_mode_does_not_spawn() {
    // MANAGE_SERVE=0 → Host must not require STRAY_SERVE_PY and must not spawn.
    std::env::set_var("STRAY_DESKTOP_MANAGE_SERVE", "0");
    std::env::remove_var("STRAY_SERVE_PY");
    std::env::set_var("STRAY_PORTS", "61999");
    let host = Host::start().expect("external mode should not error");
    assert_eq!(host.base_url(), "http://127.0.0.1:61999");
    // nothing was spawned, so there's nothing to be healthy; just drop cleanly.
    drop(host);
    std::env::remove_var("STRAY_DESKTOP_MANAGE_SERVE");
}

fn connect_mode_never_spawns_even_when_management_is_enabled() {
    // DD-051 board hosts inherit the overlay environment but are always
    // read-only serve clients. A missing STRAY_SERVE_PY must therefore be
    // irrelevant even when the inherited management flag says "1".
    std::env::set_var("STRAY_DESKTOP_MANAGE_SERVE", "1");
    std::env::remove_var("STRAY_SERVE_PY");
    std::env::set_var("STRAY_PORTS", "61998");
    let host = Host::connect().expect("connect-only host must not try to spawn serve");
    assert_eq!(host.base_url(), "http://127.0.0.1:61998");
    drop(host);
    std::env::remove_var("STRAY_DESKTOP_MANAGE_SERVE");
}
