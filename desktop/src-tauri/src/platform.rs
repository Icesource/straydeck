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
#[cfg(target_os = "macos")]
pub fn float_over_fullscreen(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};

    // NSWindowCollectionBehaviorCanJoinAllSpaces (1<<0) | FullScreenAuxiliary (1<<8)
    const COLLECTION_BEHAVIOR: u64 = (1 << 0) | (1 << 8);
    // NSStatusWindowLevel — above app windows + fullscreen content.
    const STATUS_WINDOW_LEVEL: i64 = 25;

    match win.ns_window() {
        Ok(ptr) if !ptr.is_null() => {
            let ns = ptr as *mut Object;
            unsafe {
                let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
                let _: () = msg_send![ns, setLevel: STATUS_WINDOW_LEVEL];
            }
        }
        _ => {}
    }
}

#[cfg(not(target_os = "macos"))]
pub fn float_over_fullscreen(_win: &tauri::WebviewWindow) {}
