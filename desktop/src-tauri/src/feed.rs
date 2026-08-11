//! Live feed — the desktop's OWN, always-on subscription to serve.
//!
//! The menu bar must stay current even while the main window is hidden ("关窗
//! 即隐"). A hidden WKWebView gets its JS timers/SSE throttled by macOS, so we
//! must NOT derive the tray from the cockpit's webview. Instead this runs a
//! native, throttle-immune subscription on background threads:
//!   * an SSE reader on `/api/events` used only as an invalidation signal, and
//!   * a slow poll of `/api/data` as the sole CardView/state source.
//! Each update folds the authoritative DD-059 Card projections via
//! [`bands::aggregate`] and pushes the counts onto the tray.

use crate::bands::{self, BandState, Dashboard};
use std::io::{BufRead, BufReader, Read};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{AppHandle, Manager};

/// Tauri-managed handle to the latest tray [`BandState`] counts. Written by the
/// feed (fallback before the island loads) and by the island's `sync_tray`.
#[derive(Clone)]
pub struct SharedBands(pub Arc<Mutex<BandState>>);

struct Inner {
    dashboard: Dashboard,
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
        }));
        let feed = Arc::new(Feed {
            base_url,
            inner: Arc::new(Mutex::new(Inner {
                dashboard: Dashboard {
                    workspaces: Vec::new(),
                },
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

        // SSE: instant invalidation, with reconnect backoff. Its legacy
        // per-session payload is intentionally ignored.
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

    /// Recompute bands from the current authoritative CardView, store it, push
    /// the tray glyph/title (fallback until the island takes ownership).
    fn recompute(&self, app: &AppHandle) {
        let state = {
            let inner = match self.inner.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            bands::aggregate(&inner.dashboard)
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
            // 简易 aggregate 不再覆盖托盘图标,只在岛还没起来的启动窗口里兜底。
            let island_owns = app
                .try_state::<crate::TrayFromIsland>()
                .map(|s| s.0.load(std::sync::atomic::Ordering::Relaxed))
                .unwrap_or(false);
            if !island_owns {
                crate::tray::apply_state(app, &state);
            }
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
                    if l.starts_with("data: ") {
                        self.refresh_dashboard();
                        self.recompute(app);
                    }
                    // `: keepalive` and blank separator lines are ignored.
                }
                Err(_) => return,
            }
        }
    }
}
