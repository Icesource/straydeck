//! Thin platform shims. Kept isolated so the rest of the shell stays
//! cross-platform-clean and free of `unsafe` / objc noise.

// NSWindowCollectionBehaviorCanJoinAllSpaces (1<<0) | FullScreenAuxiliary (1<<8)
#[cfg(target_os = "macos")]
const COLLECTION_BEHAVIOR: u64 = (1 << 0) | (1 << 8);
// NSPopUpMenuWindowLevel — above app windows AND another app's fullscreen content.
#[cfg(target_os = "macos")]
const POPUP_WINDOW_LEVEL: i64 = 101;
// NSFloatingWindowLevel — 浮在普通窗(IDE)之上,但【低于输入法候选框层(约 25)】,
// 所以输入法弹得出来。工作面用这个(放弃浮在别人全屏之上 = 跳桌面再唤),岛仍用 101。
#[cfg(target_os = "macos")]
const WS_WINDOW_LEVEL: i64 = 3;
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

/// Make the panel the key window WITHOUT activating our app (same call the island
/// uses on expand). A non-activating panel can be the system key window while its
/// app stays inactive — so the work surface receives the user's keystrokes (→ you
/// can type in the terminal) without stealing the active app or jumping out of its
/// fullscreen Space. The grill's "点终端自然成 key" never fired because nothing ever
/// made the work surface key; this does it explicitly.
#[cfg(target_os = "macos")]
pub fn make_key(win: &tauri::WebviewWindow) {
    use objc::runtime::{Object, YES};
    use objc::{class, msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        // WKWebView 只在 app 激活时才处理键盘事件 —— 非激活面板光 makeKey 不够(P0 spike
        // 用 raw CGEvent「验证可打字」是假象:真键盘走的是 active-app 路由)。所以工作面
        // 显示时激活 app + 成 key window,终端才真能打字。面板的 canJoinAllSpaces + 浮全屏
        // 集合行为让它仍落在当前 Space(含全屏),激活不切 Space。
        let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
        let _: () = msg_send![nsapp, activateIgnoringOtherApps: YES];
        let _: () = msg_send![ns, makeKeyWindow];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn make_key(_win: &tauri::WebviewWindow) {}

/// 工作面 = NORMAL、可激活的窗(不是非激活面板)。WKWebView 只在 app 激活时收键盘,
/// 所以工作面必须能激活(点它/显示时激活)才能在终端打字 —— 这跟灵动岛(只显示、永不抢
/// 焦点 → 非激活面板)相反。窗用 floating 层(WS_WINDOW_LEVEL),浮在 IDE 之上但低于输入法
/// 候选框层(101 会盖住输入法)。**不再追求浮在别人 app 的全屏之上**(那需要非激活面板,
/// 和打字冲突);要在全屏里用就跳桌面再唤。
#[cfg(target_os = "macos")]
pub fn make_float(win: &tauri::WebviewWindow) {
    use objc::runtime::{Object, NO};
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: WS_WINDOW_LEVEL];
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn make_float(_win: &tauri::WebviewWindow) {}

/// 工作面专用的「显示到当前 Space 前面」—— 同 show_over_fullscreen,但用 WS_WINDOW_LEVEL
/// (floating 3)而非 POPUP(101)。101 会盖住输入法候选框,工作面用低层让 IME 弹得出来。
#[cfg(target_os = "macos")]
pub fn ws_show(win: &tauri::WebviewWindow) {
    use objc::runtime::{Object, NO};
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: WS_WINDOW_LEVEL];
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn ws_show(_win: &tauri::WebviewWindow) {}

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

/// Set a window's frame (Cocoa points, bottom-left origin) + alpha in one go.
/// Used for the work-surface 失焦半隐:聚焦态铺大 alpha 1,半隐态缩到右下角 alpha .5。
/// Tauri's set_size/opacity don't reliably hit our reclassed NSPanel, so objc.
#[cfg(target_os = "macos")]
pub fn set_frame_alpha(win: &tauri::WebviewWindow, x: f64, y: f64, w: f64, h: f64, alpha: f64) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let target = NSRect {
        origin: NSPoint { x, y },
        size: NSSize { width: w, height: h },
    };
    let ns = ptr as *mut Object;
    unsafe {
        let animator: *mut Object = msg_send![ns, animator];
        let _: () = msg_send![animator, setFrame: target display: true];
        let _: () = msg_send![animator, setAlphaValue: alpha];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn set_frame_alpha(_win: &tauri::WebviewWindow, _x: f64, _y: f64, _w: f64, _h: f64, _a: f64) {}

/// 工作面两态几何(sw/sh = 主显示器逻辑尺寸 = Cocoa 点):
/// 聚焦态 = 84%×86% 居中、不透明(四周露出 IDE);半隐态 = 缩到右下角 ~34%、半透。
#[cfg(target_os = "macos")]
pub fn ws_set_mode(win: &tauri::WebviewWindow, sw: f64, sh: f64, peek: bool) {
    if peek {
        // 半隐 = 屏幕右下角一根细胶囊(只显当前卡名),不挡屏;之前缩 38% 还是盖掉一大片。
        let w = 264.0_f64.min(sw - 40.0);
        let h = 46.0;
        set_frame_alpha(win, sw - 18.0 - w, 18.0, w, h, 1.0);
    } else {
        // 留 32 边的大窗(不铺满,避开全屏 1x 缩放 bug):足够宽 → cockpit 走「浮动」
        // 布局(>1640),终端真居中、两侧面板悬浮;84% 在某些屏会掉进窄版 docked → 没居中。
        set_frame_alpha(win, 32.0, 32.0, sw - 64.0, sh - 64.0, 1.0);
    }
}

#[cfg(not(target_os = "macos"))]
pub fn ws_set_mode(_win: &tauri::WebviewWindow, _sw: f64, _sh: f64, _peek: bool) {}

/// 失焦半隐:全局鼠标按下监听,当工作面在聚焦态(大窗)且点击落在它之外(= 你的全屏
/// IDE)→ 把它缩到右下角半隐 + 通知 cockpit(加 ws-peeked 类)。点回半隐窗由 cockpit 处理。
#[cfg(target_os = "macos")]
pub fn install_ws_peek_monitor(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    use tauri::{Emitter, Manager};

    const MASK: u64 = (1 << 1) | (1 << 3); // left | right mouse down
    let handler = ConcreteBlock::new(move |_event: *mut Object| {
        let Some(win) = app.get_webview_window(crate::WS_LABEL) else {
            return;
        };
        if !win.is_visible().unwrap_or(false) {
            return;
        }
        let p = match win.outer_position() {
            Ok(v) => v,
            _ => return,
        };
        let s = match win.outer_size() {
            Ok(v) => v,
            _ => return,
        };
        let cur = match app.cursor_position() {
            Ok(v) => v,
            _ => return,
        };
        let mon = match app
            .get_webview_window(crate::ISLAND_LABEL)
            .and_then(|w| w.primary_monitor().ok().flatten())
        {
            Some(m) => m,
            None => return,
        };
        let scale = mon.scale_factor();
        let sw_phys = mon.size().width as f64;
        // 已是半隐(小窗)→ 不重复;只在聚焦态(大窗)响应。
        if (s.width as f64) <= sw_phys * 0.5 {
            return;
        }
        let inside = cur.x >= p.x as f64
            && cur.x <= (p.x as f64 + s.width as f64)
            && cur.y >= p.y as f64
            && cur.y <= (p.y as f64 + s.height as f64);
        if inside {
            return; // 点在工作面内 → 不是失焦
        }
        ws_set_mode(&win, sw_phys / scale, mon.size().height as f64 / scale, true);
        let _ = app.emit_to(crate::WS_LABEL, "ws-peeked", ());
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
pub fn install_ws_peek_monitor(_app: tauri::AppHandle) {}

#[cfg(not(target_os = "macos"))]
pub fn make_panel(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_outside_click_dismiss(_app: tauri::AppHandle) {}
