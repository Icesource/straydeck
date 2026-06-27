//! Thin platform shims. Kept isolated so the rest of the shell stays
//! cross-platform-clean and free of `unsafe` / objc noise.

// NSWindowCollectionBehaviorCanJoinAllSpaces (1<<0) | FullScreenAuxiliary (1<<8)
#[cfg(target_os = "macos")]
const COLLECTION_BEHAVIOR: u64 = (1 << 0) | (1 << 8);
// NSPopUpMenuWindowLevel — above app windows AND another app's fullscreen content.
#[cfg(target_os = "macos")]
const POPUP_WINDOW_LEVEL: i64 = 101;
// NSWindowStyleMaskNonactivatingPanel — lets the panel show/become-key without
// activating our app (so it floats over another app's fullscreen Space).
#[cfg(target_os = "macos")]
const NS_NONACTIVATING_PANEL: u64 = 1 << 7;

/// Turn the popover's window into a non-activating **NSPanel**.
///
/// A plain background-app NSWindow simply cannot be shown over *another* app's
/// fullscreen Space (macOS only grants that to NSPanel / accessory apps — which
/// is why our right-click NSMenu works there but the left-click window didn't).
/// We reclass the live NSWindow to NSPanel (same instance layout — memory-safe,
/// the approach `tauri-nspanel` uses), flip on the non-activating style, and set
/// the float/level/collection behavior. Done once, right after the window is
/// built. No-op off macOS.
#[cfg(target_os = "macos")]
pub fn make_panel(win: &tauri::WebviewWindow) {
    use objc::class;
    use objc::runtime::{Class, Object, NO, YES};
    use objc::{msg_send, sel, sel_impl};

    // libobjc; objc 0.2 doesn't re-export this one, so declare it ourselves.
    extern "C" {
        fn object_setClass(obj: *mut Object, cls: *const Class) -> *const Class;
    }

    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        // reclass NSWindow → NSPanel (NSPanel adds no ivars; layout-compatible).
        let _ = object_setClass(ns, class!(NSPanel) as *const Class);

        let mask: u64 = msg_send![ns, styleMask];
        let _: () = msg_send![ns, setStyleMask: mask | NS_NONACTIVATING_PANEL];
        let _: () = msg_send![ns, setFloatingPanel: YES];
        // NSPanel defaults to hiding when the app deactivates; we're a background
        // app whenever a fullscreen app is up, so that would hide it instantly.
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: POPUP_WINDOW_LEVEL];
        // deliver mouseMoved to the webview while key, so CSS :hover updates as the
        // cursor moves BETWEEN rows (default is NO → :hover sticks on the first row).
        let _: () = msg_send![ns, setAcceptsMouseMovedEvents: YES];
    }
}

/// Re-assert the float properties and order the panel to the front of the
/// CURRENT Space on each show — Tauri's show/position path can reset collection
/// behavior, and `orderFrontRegardless` brings it up without activating our app
/// (so it lands on the active fullscreen Space, not the one it was created on).
#[cfg(target_os = "macos")]
pub fn show_over_fullscreen(win: &tauri::WebviewWindow) {
    use objc::runtime::{Object, NO};
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: POPUP_WINDOW_LEVEL];
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}

/// Collapse the always-on island back to L1 when the user clicks ANYWHERE outside
/// it (in any other app / the desktop). The island is a background non-activating
/// panel so it never gets focus/blur events; a persistent global mouse-down
/// monitor is the reliable signal. Emits `island-collapse` to the island window.
#[cfg(target_os = "macos")]
pub fn install_island_collapse(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    use tauri::Emitter;

    // NSEventMaskLeftMouseDown (1<<1) | NSEventMaskRightMouseDown (1<<3)
    const MASK: u64 = (1 << 1) | (1 << 3);
    let handler = ConcreteBlock::new(move |_event: *mut Object| {
        let _ = app.emit_to(crate::ISLAND_LABEL, "island-collapse", ());
    });
    let handler = handler.copy();
    unsafe {
        let _m: *mut Object = msg_send![
            class!(NSEvent),
            addGlobalMonitorForEventsMatchingMask: MASK
            handler: &*handler
        ];
    }
    std::mem::forget(handler); // app-lifetime monitor
}

/// Make a non-activating panel the key window (so its webview receives keyboard —
/// needed for the work-surface terminal) WITHOUT activating the app (no Space jump).
#[cfg(target_os = "macos")]
pub fn make_key(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, makeKeyWindow];
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn make_key(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_island_collapse(_app: tauri::AppHandle) {}

/// Hover-to-expand for the island: a global mouseMoved monitor (fires regardless
/// of which app is active — a background non-activating panel's own webview can't
/// track hover) detects the cursor entering/leaving the island's window rect and
/// emits `island-hover` (true/false). The island expands L1→L2 on enter, collapses
/// on leave — the silky prototype behaviour, restored via global tracking.
#[cfg(target_os = "macos")]
pub fn install_island_hover(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;
    use tauri::{Emitter, Manager};

    const MASK: u64 = 1 << 5; // NSEventMaskMouseMoved
    let prev = Arc::new(AtomicBool::new(false));
    let handler = ConcreteBlock::new(move |_event: *mut Object| {
        // compute (inside, cursor-relative-to-island in CSS px). A background
        // panel's webview never receives mouseMoved, so its own :hover can't track
        // between rows — instead we report the cursor position to the island JS,
        // which does elementFromPoint + a manual highlight class.
        let info = (|| {
            let cur = app.cursor_position().ok()?;
            let win = app.get_webview_window(crate::ISLAND_LABEL)?;
            let p = win.outer_position().ok()?;
            let s = win.outer_size().ok()?;
            let scale = win.scale_factor().unwrap_or(2.0);
            let inside = cur.x >= p.x as f64
                && cur.x <= (p.x as f64 + s.width as f64)
                && cur.y >= p.y as f64
                && cur.y <= (p.y as f64 + s.height as f64);
            let rx = (cur.x - p.x as f64) / scale;
            let ry = (cur.y - p.y as f64) / scale;
            Some((inside, rx, ry))
        })();
        let Some((inside, rx, ry)) = info else { return };
        let was = prev.swap(inside, Ordering::Relaxed);
        if inside {
            // emit continuously while inside so the JS can track the row under the cursor
            let _ = app.emit_to(
                crate::ISLAND_LABEL,
                "island-hover",
                serde_json::json!({ "inside": true, "x": rx, "y": ry }),
            );
        } else if was {
            let _ = app.emit_to(
                crate::ISLAND_LABEL,
                "island-hover",
                serde_json::json!({ "inside": false }),
            );
        }
    });
    let handler = handler.copy();
    unsafe {
        let _m: *mut Object = msg_send![
            class!(NSEvent),
            addGlobalMonitorForEventsMatchingMask: MASK
            handler: &*handler
        ];
    }
    std::mem::forget(handler);
}

#[cfg(not(target_os = "macos"))]
pub fn install_island_hover(_app: tauri::AppHandle) {}

// Cocoa geometry (points, bottom-left origin) for animated frame setting.
#[cfg(target_os = "macos")]
#[repr(C)]
#[derive(Clone, Copy)]
struct NSPoint {
    x: f64,
    y: f64,
}
#[cfg(target_os = "macos")]
#[repr(C)]
#[derive(Clone, Copy)]
struct NSSize {
    width: f64,
    height: f64,
}
#[cfg(target_os = "macos")]
#[repr(C)]
#[derive(Clone, Copy)]
struct NSRect {
    origin: NSPoint,
    size: NSSize,
}

/// Smoothly resize+recenter the island to (w,h) logical points, anchored at the
/// top-center of its screen, using NSWindow's native animated `setFrame:`. This
/// is what makes the L1↔L2↔L3 morph feel silky instead of a hard snap. Also makes
/// the panel key while expanded so WKWebView mouse-tracking (row :hover) works —
/// a background non-activating panel otherwise gets no hover.
#[cfg(target_os = "macos")]
pub fn island_set_frame(win: &tauri::WebviewWindow, w: f64, h: f64, expanded: bool) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    // Compute the centered-top frame from Tauri's monitor (logical points = Cocoa
    // points), so we only pass an NSRect ARGUMENT to setFrame: (struct return from
    // objc is unreliable on arm64; struct args are fine). Cocoa y is bottom-left
    // origin, so the window's bottom = screenHeight - height - top margin.
    let Ok(Some(mon)) = win.primary_monitor() else { return };
    let scale = mon.scale_factor();
    let screen_w = mon.size().width as f64 / scale;
    let screen_h = mon.size().height as f64 / scale;
    let x = (screen_w - w) / 2.0;
    let y = screen_h - h - 1.0;
    let target = NSRect {
        origin: NSPoint { x, y },
        size: NSSize { width: w, height: h },
    };
    let ns = ptr as *mut Object;
    unsafe {
        // Use the ASYNC animator proxy (not setFrame:animate:YES which blocks the
        // main thread and freezes the webview). Async lets WKWebView keep painting,
        // so the CSS content spring plays in sync with the window growing — silky.
        let animator: *mut Object = msg_send![ns, animator];
        let _: () = msg_send![animator, setFrame: target display: true];
        if expanded {
            // become key (without activating the app) so tracking areas fire → row :hover.
            let _: () = msg_send![ns, makeKeyWindow];
        }
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn island_set_frame(_win: &tauri::WebviewWindow, _w: f64, _h: f64, _expanded: bool) {}

#[cfg(not(target_os = "macos"))]
pub fn make_panel(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_outside_click_dismiss(_app: tauri::AppHandle) {}
