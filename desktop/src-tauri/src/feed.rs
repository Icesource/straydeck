//! Live feed — the desktop's OWN, always-on subscription to serve.
//!
//! The menu bar must stay current even while the main window is hidden ("关窗
//! 即隐"). A hidden WKWebView gets its JS timers/SSE throttled by macOS, so we
//! must NOT derive the tray from the cockpit's webview. Instead this runs a
//! native, throttle-immune subscription on background threads:
//!   * an SSE reader on `/api/events` (instant on every live-status change), and
//!   * a slow poll of `/api/data` (refreshes card titles / membership).
//! Each update folds the two together via [`bands::aggregate`], stores the
//! result in shared state (so the popover can read it), pushes the tray title,
//! and emits `bands-changed` so an open popover live-updates.

use crate::bands::{self, BandState, Dashboard, LiveMap};
use std::io::{BufRead, BufReader, Read};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

/// Tauri-managed handle to the latest [`BandState`], read by the `get_bands`
/// command the popover calls.
#[derive(Clone)]
pub struct SharedBands(pub Arc<Mutex<BandState>>);

/// Internal mutable view both threads update, guarded together so a recompute
/// always sees a consistent (dashboard, live) pair.
struct Inner {
    dashboard: Dashboard,
    live: LiveMap,
}

pub struct Feed {
    base_url: String,
    inner: Arc<Mutex<Inner>>,
    bands: Arc<Mutex<BandState>>,
}

impl Feed {
    /// Spawn the feed threads. Returns the shared band handle to register as
    /// Tauri managed state. `app` is used to push the tray title + emit events.
    pub fn spawn(app: AppHandle, base_url: String) -> Arc<Mutex<BandState>> {
        let bands = Arc::new(Mutex::new(BandState {
            needs: 0,
            running: 0,
            idle: 0,
            needs_cards: Vec::new(),
        }));
        let feed = Arc::new(Feed {
            base_url,
            inner: Arc::new(Mutex::new(Inner {
                dashboard: Dashboard {
                    workspaces: Vec::new(),
                },
                live: LiveMap::new(),
            })),
            bands: bands.clone(),
        });

        // Prime once synchronously-ish (cheap, bounded) so the tray isn't blank
        // before the first SSE frame / poll tick lands.
        {
            let f = feed.clone();
            let a = app.clone();
            std::thread::spawn(move || {
                f.refresh_dashboard();
                f.refresh_live_once();
                f.recompute(&a);
            });
        }

        // Poll /api/data for card membership/titles.
        {
            let f = feed.clone();
            let a = app.clone();
            std::thread::spawn(move || loop {
                f.refresh_dashboard();
                f.recompute(&a);
                std::thread::sleep(Duration::from_secs(10));
            });
        }

        // SSE: instant live-status changes, with reconnect backoff.
        {
            let f = feed.clone();
            let a = app.clone();
            std::thread::spawn(move || f.run_sse(a));
        }

        bands
    }

    fn refresh_dashboard(&self) {
        let url = format!("{}/api/data", self.base_url);
        if let Ok(resp) = ureq::get(&url).timeout(Duration::from_secs(10)).call() {
            if let Ok(body) = resp.into_string() {
                let d = bands::parse_dashboard(&body);
                if let Ok(mut inner) = self.inner.lock() {
                    inner.dashboard = d;
                }
            }
        }
    }

    fn refresh_live_once(&self) {
        let url = format!("{}/api/live", self.base_url);
        if let Ok(resp) = ureq::get(&url).timeout(Duration::from_secs(5)).call() {
            if let Ok(body) = resp.into_string() {
                let m = bands::parse_live_response(&body);
                if let Ok(mut inner) = self.inner.lock() {
                    inner.live = m;
                }
            }
        }
    }

    /// Recompute bands from the current (dashboard, live) pair, store it, push
    /// the tray title, and notify any open popover.
    fn recompute(&self, app: &AppHandle) {
        let state = {
            let inner = match self.inner.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            bands::aggregate(&inner.dashboard, &inner.live)
        };
        let changed = {
            let mut cur = match self.bands.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            if *cur != state {
                *cur = state.clone();
                true
            } else {
                false
            }
        };
        if changed {
            // 灵动岛渲染后接管托盘计数(富规则 + 子卡上卷,和菜单栏对得上)——此后 feed 的
            // 简易 aggregate 不再覆盖托盘图标,只在岛还没起来的启动窗口里兜底。popover 若在用,
            // bands-changed 仍照发。
            let island_owns = app
                .try_state::<crate::TrayFromIsland>()
                .map(|s| s.0.load(std::sync::atomic::Ordering::Relaxed))
                .unwrap_or(false);
            if !island_owns {
                crate::tray::apply_state(app, &state);
            }
            let _ = app.emit("bands-changed", &state);
        }
    }

    fn run_sse(&self, app: AppHandle) {
        let url = format!("{}/api/events", self.base_url);
        loop {
            match ureq::get(&url)
                .set("Accept", "text/event-stream")
                .timeout(Duration::from_secs(3600))
                .call()
            {
                Ok(resp) => {
                    let reader = BufReader::new(resp.into_reader());
                    self.consume_sse(reader, &app);
                }
                Err(_) => {}
            }
            // dropped or failed — back off and reconnect.
            std::thread::sleep(Duration::from_secs(2));
        }
    }

    fn consume_sse<R: Read>(&self, mut reader: BufReader<R>, app: &AppHandle) {
        let mut line = String::new();
        loop {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => return, // EOF → reconnect
                Ok(_) => {
                    let l = line.trim_end();
                    if let Some(payload) = l.strip_prefix("data: ") {
                        let m = bands::parse_live_payload(payload);
                        if let Ok(mut inner) = self.inner.lock() {
                            inner.live = m;
                        }
                        self.recompute(app);
                    }
                    // `: keepalive` and blank separator lines are ignored.
                }
                Err(_) => return,
            }
        }
    }
}

/// The `get_bands` command: the popover reads the current band state on open.
#[tauri::command]
pub fn get_bands(state: tauri::State<'_, SharedBands>) -> BandState {
    state
        .0
        .lock()
        .map(|g| g.clone())
        .unwrap_or(BandState {
            needs: 0,
            running: 0,
            idle: 0,
            needs_cards: Vec::new(),
        })
}
