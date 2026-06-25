//! Thin platform shims. Kept isolated so the rest of the shell stays
//! cross-platform-clean and free of `unsafe` / objc noise.

/// Make a window able to appear over fullscreen Spaces and float above normal
/// content — needed for the menu-bar popover: the status item is global, but a
/// plain NSWindow lives on one Space, so clicking the tray from inside a
/// fullscreen app would pop it on the *other* Space (looks like "no reaction").
///
/// Sets `NSWindowCollectionBehaviorCanJoinAllSpaces | FullScreenAuxiliary` and
/// raises the level to `NSStatusWindowLevel`, the standard combo for a menu-bar
/// extra panel. No-op off macOS.
// NSWindowCollectionBehaviorCanJoinAllSpaces (1<<0) | FullScreenAuxiliary (1<<8)
#[cfg(target_os = "macos")]
const COLLECTION_BEHAVIOR: u64 = (1 << 0) | (1 << 8);
// NSPopUpMenuWindowLevel — above app windows AND another app's fullscreen content
// (NSStatusWindowLevel=25 wasn't always enough to sit over a fullscreen app).
#[cfg(target_os = "macos")]
const POPUP_WINDOW_LEVEL: i64 = 101;

/// Set the popover's collection behavior + level so it CAN live over fullscreen
/// Spaces. Applied once at creation. Necessary but not sufficient — the window
/// also has to be ordered front from a background app: see [`show_over_fullscreen`].
#[cfg(target_os = "macos")]
pub fn float_over_fullscreen(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    if let Ok(ptr) = win.ns_window() {
        if !ptr.is_null() {
            let ns = ptr as *mut Object;
            unsafe {
                let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
                let _: () = msg_send![ns, setLevel: POPUP_WINDOW_LEVEL];
            }
        }
    }
}

/// Order the popover to the front of the CURRENT Space — even when another app
/// (in fullscreen) is active and ours is in the background. `orderFrontRegardless`
/// shows the window WITHOUT activating our app (so it won't yank you out of the
/// fullscreen Space); combined with FullScreenAuxiliary the window lands on the
/// fullscreen Space instead of the one it was created on. Re-asserts the level
/// in case it was reset while hidden.
#[cfg(target_os = "macos")]
pub fn show_over_fullscreen(win: &tauri::WebviewWindow) {
    use objc::runtime::{Object, NO};
    use objc::{msg_send, sel, sel_impl};
    if let Ok(ptr) = win.ns_window() {
        if !ptr.is_null() {
            let ns = ptr as *mut Object;
            unsafe {
                // Re-assert EVERY show: Tauri can reset these on its show/position
                // path, dropping FullScreenAuxiliary so the window only tries to
                // appear on its home Space (invisible from a fullscreen Space).
                let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
                let _: () = msg_send![ns, setLevel: POPUP_WINDOW_LEVEL];
                // our app is NOT active while a fullscreen app is — don't let the
                // window auto-hide on deactivate, and order it front without
                // activating us (so we don't yank you out of the fullscreen Space).
                let _: () = msg_send![ns, setHidesOnDeactivate: NO];
                let _: () = msg_send![ns, orderFrontRegardless];
            }
        }
    }
}

#[cfg(not(target_os = "macos"))]
pub fn float_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}
