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

/// Dismiss-on-outside-click for the popover — the menu-bar-app standard.
///
/// A non-activating NSPanel doesn't reliably take key focus while our app is in
/// the background, so we can't lean on Focused(false). Instead we install a
/// persistent GLOBAL mouse-down monitor: it fires for clicks in OTHER apps / the
/// desktop (never for our own status item or the popover's own content), and we
/// just hide the popover if it's open. Installed once; lives for the app's life.
#[cfg(target_os = "macos")]
pub fn install_outside_click_dismiss(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::class;
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    use tauri::Manager;

    // NSEventMaskLeftMouseDown (1<<1) | NSEventMaskRightMouseDown (1<<3)
    const MASK: u64 = (1 << 1) | (1 << 3);

    let app_g = app.clone();
    let handler = ConcreteBlock::new(move |_event: *mut Object| {
        if let Some(w) = app_g.get_webview_window(crate::tray::POPOVER_LABEL) {
            if w.is_visible().unwrap_or(false) {
                let _ = w.hide();
            }
        }
    });
    let handler = handler.copy();
    unsafe {
        // AppKit copies + retains the handler; the returned monitor is kept for
        // the whole app lifetime (we never removeMonitor:).
        let _monitor: *mut Object = msg_send![
            class!(NSEvent),
            addGlobalMonitorForEventsMatchingMask: MASK
            handler: &*handler
        ];
    }
    // keep the block alive regardless of AppKit's own retain.
    std::mem::forget(handler);

    // LOCAL monitor: the global one only fires for OTHER apps. Clicking one of our
    // OWN windows (e.g. the main dashboard) must also dismiss the popover — but a
    // non-activating panel never steals focus, so we can't rely on focus events.
    // Catch the mouse-down here; if it's not on the popover window itself, hide it.
    let app2 = app.clone();
    let local = ConcreteBlock::new(move |event: *mut Object| -> *mut Object {
        if let Some(p) = app2.get_webview_window(crate::tray::POPOVER_LABEL) {
            if p.is_visible().unwrap_or(false) {
                let on_popover = match p.ns_window() {
                    Ok(ptr) if !ptr.is_null() => unsafe {
                        let ev_win: *mut Object = msg_send![event, window];
                        ev_win == ptr as *mut Object
                    },
                    _ => false,
                };
                if !on_popover {
                    let _ = p.hide();
                }
            }
        }
        event // pass the event through untouched
    });
    let local = local.copy();
    unsafe {
        let _m: *mut Object = msg_send![
            class!(NSEvent),
            addLocalMonitorForEventsMatchingMask: MASK
            handler: &*local
        ];
    }
    std::mem::forget(local);
}

#[cfg(not(target_os = "macos"))]
pub fn make_panel(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_outside_click_dismiss(_app: tauri::AppHandle) {}
