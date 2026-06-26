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

#[cfg(not(target_os = "macos"))]
pub fn make_panel(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_outside_click_dismiss(_app: tauri::AppHandle) {}
