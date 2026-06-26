//! claude-stray Mac 桌面壳 (DD-044 · 切片 1).
//!
//! Module map (clean seams, no cross-talk):
//!   * [`bands`] — pure aggregation: server truth → menu-bar [`BandState`]. Tested.
//!   * [`host`]  — owns `serve.py` as a managed loopback child.
//!   * [`feed`]  — always-on SSE + poll subscription that drives the tray.
//!   * [`tray`]  — the menu-bar status item + popover toggle + app menu.
//! The webview just loads the existing cockpit over `127.0.0.1` HTTP; the shell
//! adds OS presence (window model, tray) and nothing of the dashboard's logic.

pub mod bands;
pub mod feed;
pub mod host;
pub mod platform;
pub mod tray;

use std::sync::Mutex;
use std::time::Duration;
use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

/// Tauri-managed wrapper so the exit handler can reach the host and stop serve.
struct HostState(Mutex<host::Host>);

/// The loopback base URL of the managed serve, for commands that talk to it.
struct BaseUrl(String);

/// Popover dimensions (logical px).
const POPOVER_W: f64 = 320.0;
const POPOVER_H: f64 = 420.0;

/// Dev global hotkey (Ctrl+Alt+Shift+P) that toggles the popover. Gated by env so
/// it's dev-only — lets the popover be driven by keyboard (osascript), which both
/// dodges the unreliable status-item click on scaled/multi-display rigs and avoids
/// a custom synthetic-click binary that corporate EDR flags.
const DEV_HOTKEY: &str = "Control+Alt+Shift+KeyP";

pub fn run() {
    let dev_hotkey = std::env::var("STRAY_DESKTOP_DEV_HOTKEY").is_ok();

    let mut builder = tauri::Builder::default();
    if dev_hotkey {
        use tauri_plugin_global_shortcut::ShortcutState;
        builder = builder.plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state() == ShortcutState::Pressed {
                        tray::toggle_popover_at_cursor(app);
                    }
                })
                .build(),
        );
    }

    builder
        .invoke_handler(tauri::generate_handler![
            feed::get_bands,
            focus_card,
            open_terminal,
            open_dashboard
        ])
        .setup(move |app| {
            if dev_hotkey {
                use tauri_plugin_global_shortcut::GlobalShortcutExt;
                if let Err(e) = app.global_shortcut().register(DEV_HOTKEY) {
                    eprintln!("[shell] dev hotkey register failed: {e}");
                } else {
                    eprintln!("[shell] dev hotkey active: {DEV_HOTKEY}");
                }
            }
            let handle = app.handle().clone();

            // 1. Start the managed serve and wait until it answers /ping.
            let host = host::Host::start()?;
            let base_url = host.base_url().to_string();
            if !host.wait_healthy(Duration::from_secs(20)) {
                eprintln!(
                    "[shell] serve at {base_url} did not become healthy in 20s — \
                     the window will load but may show a connection error."
                );
            }
            app.manage(HostState(Mutex::new(host)));
            app.manage(BaseUrl(base_url.clone()));

            // 2. Main window = the existing cockpit, over loopback HTTP.
            //    Built at runtime so the (possibly dynamic) serve port is honored.
            //    DEV: STRAY_DESKTOP_DEV_TERM=<sid> deep-links straight into that
            //    card's webterminal on load (used to smoke-test ttyd in WKWebView).
            let main_url = match std::env::var("STRAY_DESKTOP_DEV_TERM") {
                Ok(sid) if !sid.is_empty() => format!("{}/#term={}", base_url, sid),
                _ => base_url.clone(),
            };
            let main = WebviewWindowBuilder::new(
                app,
                tray::MAIN_LABEL,
                WebviewUrl::External(main_url.parse().expect("valid serve url")),
            )
            .title("claude-stray")
            .inner_size(1180.0, 800.0)
            .min_inner_size(720.0, 480.0)
            .build()?;

            // 关主窗 = 隐藏（宿主 + 菜单栏继续）；⌘Q 才真退出。
            let main_for_close = main.clone();
            main.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = main_for_close.hide();
                }
            });

            // 3. Popover window (hidden until the tray icon is clicked).
            let popover = WebviewWindowBuilder::new(
                app,
                tray::POPOVER_LABEL,
                WebviewUrl::App("index.html".into()),
            )
            .title("等你")
            .inner_size(POPOVER_W, POPOVER_H)
            .decorations(false)
            .always_on_top(true)
            .resizable(false)
            .skip_taskbar(true)
            .visible(false)
            .build()?;

            // make the popover a non-activating NSPanel so it can float over
            // fullscreen apps / all Spaces (a plain background-app window can't).
            platform::make_panel(&popover);
            // dismiss it when you click anywhere outside (the panel won't reliably
            // take key focus in the background, so we can't rely on blur alone).
            platform::install_outside_click_dismiss(handle.clone());

            // DEV ONLY (gated by env): auto-show the popover at a fixed spot on the
            // main display at launch, so it can be screenshotted/verified without
            // simulating a status-item click (unreliable across scaled multi-display
            // setups). Never set in production.
            if std::env::var("STRAY_DESKTOP_DEV_POPOVER").is_ok() {
                // fixed top-left of the main display in LOGICAL points — unambiguous
                // and always on-screen regardless of scaled/physical resolution.
                let _ = popover.set_position(tauri::LogicalPosition { x: 80.0, y: 60.0 });
                let _ = popover.show();
                platform::show_over_fullscreen(&popover);
            }

            // dismiss the popover when it loses focus (classic menu-bar behavior).
            let popover_for_blur = popover.clone();
            popover.on_window_event(move |event| {
                if let WindowEvent::Focused(false) = event {
                    let _ = popover_for_blur.hide();
                }
            });

            // 4. Tray icon + 5. live feed (registers SharedBands managed state).
            tray::build(&handle)?;
            let bands = feed::Feed::spawn(handle.clone(), base_url);
            app.manage(feed::SharedBands(bands));

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building stray-desktop")
        .run(|app, event| {
            if let RunEvent::ExitRequested { .. } = event {
                // ⌘Q / tray-quit → stop the managed serve before we go.
                if let Some(state) = app.try_state::<HostState>() {
                    if let Ok(mut h) = state.0.lock() {
                        h.shutdown();
                    }
                }
            }
        });
}

/// Popover → "一键跳进": reveal the dashboard and deep-link to a specific card.
/// Mirrors cockpit's hash convention by setting `#focus=<sid>`, which cockpit
/// listens for (scrolls the card into view + opens it).
#[tauri::command]
fn focus_card(app: tauri::AppHandle, sid: String) {
    tray::show_main(&app);
    if let Some(w) = app.get_webview_window(tray::MAIN_LABEL) {
        // sid is a session id (no quotes/backslashes in practice); guard anyway.
        let safe: String = sid
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
            .collect();
        let js = format!(
            "location.hash = 'focus={safe}'; \
             window.dispatchEvent(new HashChangeEvent('hashchange'));"
        );
        let _ = w.eval(&js);
    }
    if let Some(p) = app.get_webview_window(tray::POPOVER_LABEL) {
        let _ = p.hide();
    }
}

/// Popover card → "开终端": open JUST that card's webterminal as a floating window
/// centered on screen — the main dashboard stays closed. Asks serve to spawn the
/// ttyd for the session, then loads its proxied `/term/<sid>/` page directly (the
/// stray-customized ttyd, with the copy gestures). Reuses an already-open terminal
/// window for the same session.
#[tauri::command]
fn open_terminal(app: tauri::AppHandle, base: tauri::State<'_, BaseUrl>, sid: String, title: Option<String>) {
    // dismiss the popover right away
    if let Some(p) = app.get_webview_window(tray::POPOVER_LABEL) {
        let _ = p.hide();
    }
    let safe: String = sid
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect();
    if safe.is_empty() {
        return;
    }
    let label = format!("term-{safe}");
    // already open → just reveal it (no re-resume)
    if let Some(w) = app.get_webview_window(&label) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        return;
    }

    // POST /api/terminal can take a few seconds (claude resume + tmux), so do it
    // off the main thread; build the window back on the main thread when it returns.
    let app2 = app.clone();
    let api = format!("{}/api/terminal", base.0);
    let full_base = base.0.clone();
    let ttl = title.unwrap_or_else(|| "终端".to_string());
    std::thread::spawn(move || {
        let url = ureq::post(&api)
            .send_json(serde_json::json!({ "sid": safe }))
            .ok()
            .and_then(|r| r.into_json::<serde_json::Value>().ok())
            .and_then(|j| j.get("url").and_then(|u| u.as_str().map(str::to_string)));
        let Some(path) = url else {
            eprintln!("[shell] open_terminal: no terminal url for {safe}");
            return;
        };
        let full = format!("{}{}", full_base, path);
        let app3 = app2.clone();
        let _ = app2.run_on_main_thread(move || {
            let _ = WebviewWindowBuilder::new(
                &app3,
                &label,
                WebviewUrl::External(full.parse().expect("valid term url")),
            )
            .title(format!("终端 · {}", ttl))
            .inner_size(960.0, 620.0)
            .min_inner_size(480.0, 300.0)
            .center()
            .build();
        });
    });
}

/// Popover footer → just reveal the dashboard (no specific card).
#[tauri::command]
fn open_dashboard(app: tauri::AppHandle) {
    tray::show_main(&app);
    if let Some(p) = app.get_webview_window(tray::POPOVER_LABEL) {
        let _ = p.hide();
    }
}
