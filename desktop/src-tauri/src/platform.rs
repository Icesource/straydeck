//! Thin platform shims. Kept isolated so the rest of the shell stays
//! cross-platform-clean and free of `unsafe` / objc noise.

// NSWindowCollectionBehaviorCanJoinAllSpaces (1<<0) | FullScreenAuxiliary (1<<8)
#[cfg(target_os = "macos")]
const COLLECTION_BEHAVIOR: u64 = (1 << 0) | (1 << 8);
// NSPopUpMenuWindowLevel — above app windows AND another app's fullscreen content.
#[cfg(target_os = "macos")]
const POPUP_WINDOW_LEVEL: i64 = 101;
// NSFloatingWindowLevel — 浮在普通窗(IDE)之上,但【低于输入法候选框层(约 25)】,
// 所以输入法弹得出来。工作面靠 NSPanel + collection behavior 浮全屏，不靠 101 高层；
// 岛仍用 101。
#[cfg(target_os = "macos")]
const WS_WINDOW_LEVEL: i64 = 3;
// 蒙版层:压在工作面(3)正下方、普通窗(IDE,0)之上。浮到全屏 app 之上靠集合行为不靠层级。
#[cfg(target_os = "macos")]
const SCRIM_WINDOW_LEVEL: i64 = 2;
// NSWindowStyleMaskNonactivatingPanel — lets the panel show/become-key without
// activating our app (so it floats over another app's fullscreen Space).
#[cfg(target_os = "macos")]
const NS_NONACTIVATING_PANEL: u64 = 1 << 7;

/// NSPanel itself refuses key status for some borderless configurations. Tao's
/// original `TaoWindow` subclass overrides `canBecomeKeyWindow`, but changing the
/// live object's class to plain NSPanel discards that override. Keep a tiny panel
/// subclass for the work surface so IME commit events reach its WKWebView.
#[cfg(target_os = "macos")]
fn work_surface_panel_class() -> &'static objc::runtime::Class {
    use objc::declare::ClassDecl;
    use objc::runtime::{Class, Object, Sel, BOOL, YES};
    use objc::{class, sel, sel_impl};

    extern "C" fn can_become_key(_this: &Object, _cmd: Sel) -> BOOL {
        YES
    }

    if let Some(cls) = Class::get("StrayWorkSurfacePanel") {
        return cls;
    }
    let mut decl = ClassDecl::new("StrayWorkSurfacePanel", class!(NSPanel))
        .expect("register StrayWorkSurfacePanel once");
    unsafe {
        decl.add_method(
            sel!(canBecomeKeyWindow),
            can_become_key as extern "C" fn(&Object, Sel) -> BOOL,
        );
    }
    decl.register()
}

/// Turn a background window into a non-activating **NSPanel** (island/dock/scrim).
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

/// Lock this window's NSAppearance to Dark (NSAppearanceNameDarkAqua) so any
/// vibrancy material renders as DARK frosted glass regardless of the system's
/// light/dark setting. Without this, materials like HudWindow FOLLOW the system
/// appearance and, in Light mode, render as a pale opaque slab instead of the
/// intended dark frosted glass (踩过:2026-07-13「一大片白色背景」). The named
/// constant's string value IS the literal "NSAppearanceNameDarkAqua", so we can
/// look it up by that string without linking the extern global. No-op off macOS.
#[cfg(target_os = "macos")]
pub fn force_dark(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let Ok(cname) = std::ffi::CString::new("NSAppearanceNameDarkAqua") else { return };
        let name: *mut Object = msg_send![class!(NSString), stringWithUTF8String: cname.as_ptr()];
        let appearance: *mut Object = msg_send![class!(NSAppearance), appearanceNamed: name];
        if !appearance.is_null() {
            let _: () = msg_send![ns, setAppearance: appearance];
        }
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

#[derive(Debug, Clone)]
pub struct WorkSurfaceNativeFocus {
    pub activation_policy: i64,
    pub app_active: bool,
    pub can_become_key: bool,
    pub key_window: bool,
    pub main_window: bool,
    pub on_active_space: bool,
    pub window_number: i64,
    pub frontmost_pid: i32,
    pub first_responder: String,
    pub has_input_context: bool,
    pub input_context_client: String,
}

#[cfg(target_os = "macos")]
unsafe fn object_class_name(value: *mut objc::runtime::Object) -> String {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    if value.is_null() {
        return "nil".into();
    }
    let cls: *mut Object = msg_send![value, class];
    let actual: *mut Object = msg_send![cls, description];
    if actual.is_null() {
        return "unknown".into();
    }
    let bytes: *const std::os::raw::c_char = msg_send![actual, UTF8String];
    if bytes.is_null() {
        "unknown".into()
    } else {
        std::ffi::CStr::from_ptr(bytes).to_string_lossy().into_owned()
    }
}

#[cfg(target_os = "macos")]
unsafe fn nsstring_value(value: *mut objc::runtime::Object) -> Option<String> {
    use objc::{msg_send, sel, sel_impl};
    if value.is_null() {
        return None;
    }
    let bytes: *const std::os::raw::c_char = msg_send![value, UTF8String];
    if bytes.is_null() {
        None
    } else {
        Some(
            std::ffi::CStr::from_ptr(bytes)
                .to_string_lossy()
                .into_owned(),
        )
    }
}

/// Atomically claim AppKit keyboard/IME ownership for the reused work surface.
/// The caller runs this on the main thread after ordering the surface onto the
/// current Space. Activating presentations claim NSApplication + key-window
/// ownership. A background fullscreen dashboard instead uses a non-activating
/// panel so key-window ownership does not select the dashboard's own Space.
/// Merely focusing xterm's DOM textarea cannot repair a stale
/// WKContentView/NSTextInputClient left behind by `orderOut:`.
#[cfg(target_os = "macos")]
pub fn claim_work_surface_input(
    win: &tauri::WebviewWindow,
    activate_app: bool,
) -> WorkSurfaceNativeFocus {
    use objc::runtime::{Object, BOOL, NO, YES};
    use objc::{class, msg_send, sel, sel_impl};
    let empty = || WorkSurfaceNativeFocus {
        activation_policy: -1,
        app_active: false,
        can_become_key: false,
        key_window: false,
        main_window: false,
        on_active_space: false,
        window_number: 0,
        frontmost_pid: 0,
        first_responder: "unavailable".into(),
        has_input_context: false,
        input_context_client: "unavailable".into(),
    };
    let Ok(ptr) = win.ns_window() else {
        return empty();
    };
    if ptr.is_null() {
        return empty();
    }
    let ns = ptr as *mut Object;
    unsafe {
        let mask: u64 = msg_send![ns, styleMask];
        let next_mask = if activate_app {
            mask & !NS_NONACTIVATING_PANEL
        } else {
            mask | NS_NONACTIVATING_PANEL
        };
        let _: () = msg_send![ns, setStyleMask: next_mask];
        let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
        // `-[NSApplication activateIgnoringOtherApps:]` is deprecated and can
        // be ignored while an Accessory app is transitioning to Regular on top
        // of another app's fullscreen Space. NSRunningApplication is the
        // supported activation path and reports whether the request was
        // accepted. Keep the legacy call only as a fallback for older macOS.
        if activate_app {
            let running: *mut Object = msg_send![class!(NSRunningApplication), currentApplication];
            let activated: BOOL = if running.is_null() {
                NO
            } else {
                msg_send![running, activateWithOptions: 2_u64]
            };
            if activated == NO {
                let _: () = msg_send![nsapp, activateIgnoringOtherApps: YES];
            }
        }
        // Do not clear the native first responder here. The user-confirmed
        // d38230d implementation preserved WKWebView's NSTextInputClient across
        // an Opt-1 hide/show. Clearing it to nil (ea16f68) coincides exactly
        // with the regression where Latin input still works but the macOS IME
        // candidate window no longer appears.
        let _: () = msg_send![ns, makeKeyAndOrderFront: std::ptr::null::<Object>()];
        let can_key: BOOL = msg_send![ns, canBecomeKeyWindow];
        let is_key: BOOL = msg_send![ns, isKeyWindow];
        let is_main: BOOL = msg_send![ns, isMainWindow];
        let on_active_space: BOOL = msg_send![ns, isOnActiveSpace];
        let window_number: i64 = msg_send![ns, windowNumber];
        let app_active: BOOL = msg_send![nsapp, isActive];
        let activation_policy: i64 = msg_send![nsapp, activationPolicy];
        let responder: *mut Object = msg_send![ns, firstResponder];
        let context: *mut Object = msg_send![class!(NSTextInputContext), currentInputContext];
        let context_client: *mut Object = if context.is_null() {
            std::ptr::null_mut()
        } else {
            msg_send![context, client]
        };
        let snapshot = WorkSurfaceNativeFocus {
            activation_policy,
            app_active: app_active != NO,
            can_become_key: can_key != NO,
            key_window: is_key != NO,
            main_window: is_main != NO,
            on_active_space: on_active_space != NO,
            window_number,
            frontmost_pid: frontmost_application_pid().unwrap_or(0),
            first_responder: object_class_name(responder),
            has_input_context: !context.is_null(),
            input_context_client: object_class_name(context_client),
        };
        if can_key == NO || is_key == NO {
            eprintln!("[shell] work surface input claim failed: {:?}", snapshot);
        }
        snapshot
    }
}
#[cfg(not(target_os = "macos"))]
pub fn claim_work_surface_input(
    win: &tauri::WebviewWindow,
    _activate_app: bool,
) -> WorkSurfaceNativeFocus {
    let _ = win.set_focus();
    WorkSurfaceNativeFocus {
        activation_policy: -1,
        app_active: true,
        can_become_key: true,
        key_window: true,
        main_window: true,
        on_active_space: true,
        window_number: 0,
        frontmost_pid: std::process::id() as i32,
        first_responder: "webview".into(),
        has_input_context: true,
        input_context_client: "webview".into(),
    }
}

#[cfg(target_os = "macos")]
pub fn work_surface_input_snapshot(win: &tauri::WebviewWindow) -> WorkSurfaceNativeFocus {
    use objc::runtime::{Object, BOOL, NO};
    use objc::{class, msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else {
        return WorkSurfaceNativeFocus {
            activation_policy: -1,
            app_active: false,
            can_become_key: false,
            key_window: false,
            main_window: false,
            on_active_space: false,
            window_number: 0,
            frontmost_pid: 0,
            first_responder: "unavailable".into(),
            has_input_context: false,
            input_context_client: "unavailable".into(),
        };
    };
    if ptr.is_null() {
        return WorkSurfaceNativeFocus {
            activation_policy: -1,
            app_active: false,
            can_become_key: false,
            key_window: false,
            main_window: false,
            on_active_space: false,
            window_number: 0,
            frontmost_pid: 0,
            first_responder: "unavailable".into(),
            has_input_context: false,
            input_context_client: "unavailable".into(),
        };
    }
    unsafe {
        let ns = ptr as *mut Object;
        let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
        let can_key: BOOL = msg_send![ns, canBecomeKeyWindow];
        let is_key: BOOL = msg_send![ns, isKeyWindow];
        let is_main: BOOL = msg_send![ns, isMainWindow];
        let on_active_space: BOOL = msg_send![ns, isOnActiveSpace];
        let window_number: i64 = msg_send![ns, windowNumber];
        let app_active: BOOL = msg_send![nsapp, isActive];
        let activation_policy: i64 = msg_send![nsapp, activationPolicy];
        let responder: *mut Object = msg_send![ns, firstResponder];
        let context: *mut Object = msg_send![class!(NSTextInputContext), currentInputContext];
        let context_client: *mut Object = if context.is_null() {
            std::ptr::null_mut()
        } else {
            msg_send![context, client]
        };
        WorkSurfaceNativeFocus {
            activation_policy,
            app_active: app_active != NO,
            can_become_key: can_key != NO,
            key_window: is_key != NO,
            main_window: is_main != NO,
            on_active_space: on_active_space != NO,
            window_number,
            frontmost_pid: frontmost_application_pid().unwrap_or(0),
            first_responder: object_class_name(responder),
            has_input_context: !context.is_null(),
            input_context_client: object_class_name(context_client),
        }
    }
}

#[cfg(not(target_os = "macos"))]
pub fn work_surface_input_snapshot(win: &tauri::WebviewWindow) -> WorkSurfaceNativeFocus {
    let _ = win;
    WorkSurfaceNativeFocus {
        activation_policy: -1,
        app_active: true,
        can_become_key: true,
        key_window: true,
        main_window: true,
        on_active_space: true,
        window_number: 0,
        frontmost_pid: std::process::id() as i32,
        first_responder: "webview".into(),
        has_input_context: true,
        input_context_client: "webview".into(),
    }
}

/// PID of the application that currently receives key events.
#[cfg(target_os = "macos")]
pub fn frontmost_application_pid() -> Option<i32> {
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    unsafe {
        let workspace: *mut Object = msg_send![class!(NSWorkspace), sharedWorkspace];
        let application: *mut Object = msg_send![workspace, frontmostApplication];
        if application.is_null() {
            None
        } else {
            let pid: i32 = msg_send![application, processIdentifier];
            (pid > 0).then_some(pid)
        }
    }
}

#[cfg(not(target_os = "macos"))]
pub fn frontmost_application_pid() -> Option<i32> {
    None
}

/// Bundle identifier of the application that owns the current Space.
///
/// This is intentionally sampled only during an explicit Opt-1 invocation.
/// Window focus/fullscreen callbacks observe transitional AppKit state and must
/// not use this helper to drive activation policy.
#[cfg(target_os = "macos")]
pub fn frontmost_application_bundle_id() -> Option<String> {
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    unsafe {
        let workspace: *mut Object = msg_send![class!(NSWorkspace), sharedWorkspace];
        let application: *mut Object = msg_send![workspace, frontmostApplication];
        if application.is_null() {
            return None;
        }
        let identifier: *mut Object = msg_send![application, bundleIdentifier];
        nsstring_value(identifier)
    }
}

#[cfg(not(target_os = "macos"))]
pub fn frontmost_application_bundle_id() -> Option<String> {
    None
}

/// Resolve the display containing the current key window before Stray
/// activates itself and return the same model-based name Tao exposes through
/// Tauri's public Monitor value.
///
/// This follows keyboard ownership, not the pointer. On a multi-display setup
/// the user can invoke Opt-1 from a fullscreen app while the pointer remains
/// parked on another display.
#[cfg(target_os = "macos")]
pub fn frontmost_screen_monitor_name() -> Option<String> {
    use core_graphics::display::CGDisplay;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    unsafe {
        let screen: *mut Object = msg_send![class!(NSScreen), mainScreen];
        if screen.is_null() {
            return None;
        }
        let description: *mut Object = msg_send![screen, deviceDescription];
        if description.is_null() {
            return None;
        }
        let key: *mut Object = msg_send![
            class!(NSString),
            stringWithUTF8String: b"NSScreenNumber\0".as_ptr()
        ];
        let number: *mut Object = msg_send![description, objectForKey: key];
        if number.is_null() {
            return None;
        }
        let display_id: u32 = msg_send![number, unsignedIntValue];
        Some(format!("Monitor #{}", CGDisplay::new(display_id).model_number()))
    }
}

#[cfg(not(target_os = "macos"))]
pub fn frontmost_screen_monitor_name() -> Option<String> {
    None
}

/// Return key-event ownership to the exact application that was frontmost
/// before Opt-1. Merely deactivating Stray is ambiguous when Stray also owns a
/// fullscreen dashboard: AppKit may select that dashboard and change Spaces.
#[cfg(target_os = "macos")]
pub fn restore_application(pid: i32) {
    use objc::runtime::{Object, BOOL, NO};
    use objc::{class, msg_send, sel, sel_impl};
    unsafe {
        let application: *mut Object = msg_send![
            class!(NSRunningApplication),
            runningApplicationWithProcessIdentifier: pid
        ];
        if !application.is_null() {
            // NSApplicationActivateIgnoringOtherApps. Do not include
            // ActivateAllWindows: for a fullscreen app we want the exact active
            // Space/window, not all of its windows raised across displays.
            let activated: BOOL = msg_send![application, activateWithOptions: 2_u64];
            if activated != NO {
                return;
            }
        }
        // The originating app may have quit while Opt-1 was open.
        let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
        let _: () = msg_send![nsapp, deactivate];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn restore_application(_pid: i32) {}

/// 大看板(③)专用:切换 app 的激活策略。
///
/// 整个 app 平时是 **Accessory**(见 lib.rs setup)—— 这让灵动岛/工作面能浮在别的
/// app 的全屏 Space 之上而不把你甩回桌面。但 accessory app 没有菜单栏,macOS 因此
/// **禁掉它窗口的原生全屏**(绿灯变 zoom / 无效)。大看板是你「切进去」独占看的目的地,
/// 想要的正是成为一个真正的全屏 app。解法:大看板拿到焦点 → 临时切 **Regular**(补回菜单栏
/// → 原生全屏可用);它失焦 → 切回 **Accessory**(岛/工作面继续浮全屏)。焦点驱动、自我纠正:
/// 无论你从大看板的全屏 Space 划走还是划回,策略都跟着对。
/// NSApplicationActivationPolicy: Regular = 0, Accessory = 1.
#[cfg(target_os = "macos")]
pub fn set_activation_policy(regular: bool) {
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    unsafe {
        let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
        let policy: i64 = if regular { 0 } else { 1 };
        let _: () = msg_send![nsapp, setActivationPolicy: policy];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn set_activation_policy(_regular: bool) {}

/// 大看板专用:给主窗的 collectionBehavior 补上 **FullScreenPrimary**(1<<7),这样绿灯
/// 稳定提供原生全屏(进独立 Space)。主窗是在 app 还是 Accessory 时建的,那时 macOS 不会
/// 默认给它这个位;补上后,配合 set_activation_policy(true) 切 Regular,绿灯全屏才真生效。
/// 只加 FullScreenPrimary,不动其它 —— 岛/工作面的层级/浮全屏行为不受影响(它们是别的窗)。
#[cfg(target_os = "macos")]
pub fn allow_native_fullscreen(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        const FULLSCREEN_PRIMARY: u64 = 1 << 7; // NSWindowCollectionBehaviorFullScreenPrimary
        let cur: u64 = msg_send![ns, collectionBehavior];
        let _: () = msg_send![ns, setCollectionBehavior: cur | FULLSCREEN_PRIMARY];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn allow_native_fullscreen(_win: &tauri::WebviewWindow) {}

/// 工作面 = 可激活的 NSPanel。普通 NSWindow 即使带 FullScreenAuxiliary 也进不了另一个
/// app 的全屏 Space；NSPanel 才能和暗幕一样落到当前 Space。是否加入
/// NSWindowStyleMaskNonactivatingPanel 由一次召唤的 presentation 决定，并在
/// 显示、重试、reclaim 全链路保持一致。层级保持 floating(3)，低于输入法候选框，
/// 避免旧版用 popup (101) 时把中文候选框盖住。
#[cfg(target_os = "macos")]
pub fn make_float(win: &tauri::WebviewWindow, nonactivating: bool) {
    use objc::runtime::{Class, Object, NO, YES};
    use objc::{msg_send, sel, sel_impl};
    extern "C" {
        fn object_setClass(obj: *mut Object, cls: *const Class) -> *const Class;
    }
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        // Reclass the existing Tauri NSWindow in place. NSPanel adds no ivars
        // (the same layout-compatible technique used by make_panel). The exact
        // activating/non-activating mode is a per-summon lifecycle decision.
        let _ = object_setClass(ns, work_surface_panel_class() as *const Class);
        let mask: u64 = msg_send![ns, styleMask];
        let next_mask = if nonactivating {
            mask | NS_NONACTIVATING_PANEL
        } else {
            mask & !NS_NONACTIVATING_PANEL
        };
        let _: () = msg_send![ns, setStyleMask: next_mask];
        let _: () = msg_send![ns, setFloatingPanel: YES];
        let _: () = msg_send![ns, setBecomesKeyOnlyIfNeeded: NO];
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: WS_WINDOW_LEVEL];
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn make_float(_win: &tauri::WebviewWindow, _nonactivating: bool) {}

/// Configure the scrim as a non-activating panel without changing whether it is
/// visible.  This function is also called during startup, while the full-screen
/// scrim is deliberately hidden, so it must never order the window on screen.
/// `show_scrim` owns the separate, explicit raise operation.
#[cfg(target_os = "macos")]
pub fn make_scrim(win: &tauri::WebviewWindow) {
    use objc::runtime::{Class, Object, NO};
    use objc::{class, msg_send, sel, sel_impl};
    extern "C" {
        fn object_setClass(obj: *mut Object, cls: *const Class) -> *const Class;
    }
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _ = object_setClass(ns, class!(NSPanel) as *const Class);
        let mask: u64 = msg_send![ns, styleMask];
        let _: () = msg_send![ns, setStyleMask: mask | NS_NONACTIVATING_PANEL];
        let _: () = msg_send![ns, setHidesOnDeactivate: NO];
        let _: () = msg_send![ns, setCollectionBehavior: COLLECTION_BEHAVIOR];
        let _: () = msg_send![ns, setLevel: SCRIM_WINDOW_LEVEL];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn make_scrim(_win: &tauri::WebviewWindow) {}

/// Raise an already-shown scrim on the current Space. Keeping this separate
/// from `make_scrim` prevents the hidden startup scrim from becoming a
/// full-screen transparent click shield.
#[cfg(target_os = "macos")]
pub fn show_scrim(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    make_scrim(win);
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn show_scrim(_win: &tauri::WebviewWindow) {}

/// Dismiss the work surface when Cocoa assigns a click to the scrim panel.
///
/// A non-activating NSPanel may consume its first click before WKWebView emits
/// `pointerdown`, so scrim.html alone is not a reliable close path. A local
/// NSEvent monitor sees that first click. Filtering by `windowNumber` is the
/// important guard: clicks inside the work surface, terminal, or rails continue
/// normally and never reach this branch.
#[cfg(target_os = "macos")]
pub fn install_scrim_dismiss(app: tauri::AppHandle, scrim: &tauri::WebviewWindow) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    use tauri::Emitter;

    let Ok(ptr) = scrim.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let scrim_number: i64 = unsafe { msg_send![ptr as *mut Object, windowNumber] };
    const MASK: u64 = (1 << 1) | (1 << 3); // left | right mouse down
    let handler = ConcreteBlock::new(move |event: *mut Object| -> *mut Object {
        if !event.is_null() {
            let event_number: i64 = unsafe { msg_send![event, windowNumber] };
            if event_number == scrim_number {
                eprintln!("[shell] work surface hide requested by native scrim click");
                crate::hide_work_surface(&app);
                let _ = app.emit_to(crate::ISLAND_LABEL, "island-collapse", ());
                crate::show_dock(&app);
            }
        }
        event
    });
    let handler = handler.copy();
    unsafe {
        let _monitor: *mut Object = msg_send![
            class!(NSEvent),
            addLocalMonitorForEventsMatchingMask: MASK
            handler: &*handler
        ];
    }
    std::mem::forget(handler); // app-lifetime monitor
}

#[cfg(not(target_os = "macos"))]
pub fn install_scrim_dismiss(_app: tauri::AppHandle, _scrim: &tauri::WebviewWindow) {}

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

/// Force a panel out of the Window Server ordering list. Tauri's `hide()` can
/// leave a reclassified NSPanel onscreen after an embedded WKWebView has taken
/// focus; AppKit `orderOut:` is the authoritative primitive for that case.
#[cfg(target_os = "macos")]
pub fn order_out(win: &tauri::WebviewWindow) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, orderOut: std::ptr::null::<Object>()];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn order_out(win: &tauri::WebviewWindow) {
    let _ = win.hide();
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

/// Hover-to-expand for the island: a global mouseMoved monitor (fires regardless
/// of which app is active — a background non-activating panel's own webview can't
/// track hover) detects the cursor entering/leaving the island's window rect and
/// emits `island-hover` (true/false). The island expands L1→L2 on enter, collapses
/// on leave — the silky prototype behaviour, restored via global tracking.
/// 算光标相对灵动岛的位置,发 island-hover(inside/outside)。背景非激活面板的 webview 收不到
/// mouseMoved,所以由壳把光标位置报给岛 JS,岛用 elementFromPoint + 手动高亮类追踪当前行。
#[cfg(target_os = "macos")]
fn emit_island_hover(app: &tauri::AppHandle, prev: &std::sync::atomic::AtomicBool) {
    use std::sync::atomic::Ordering;
    use tauri::{Emitter, Manager};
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
        Some((inside, (cur.x - p.x as f64) / scale, (cur.y - p.y as f64) / scale))
    })();
    let Some((inside, rx, ry)) = info else { return };
    let was = prev.swap(inside, Ordering::Relaxed);
    if inside {
        let _ = app.emit_to(crate::ISLAND_LABEL, "island-hover",
            serde_json::json!({ "inside": true, "x": rx, "y": ry }));
    } else if was {
        let _ = app.emit_to(crate::ISLAND_LABEL, "island-hover",
            serde_json::json!({ "inside": false }));
    }
}

#[cfg(target_os = "macos")]
pub fn install_island_hover(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    use std::sync::atomic::AtomicBool;
    use std::sync::Arc;

    const MASK: u64 = 1 << 5; // NSEventMaskMouseMoved
    let prev = Arc::new(AtomicBool::new(false)); // 全局/本地共用同一 inside 状态,过渡一致

    // 全局:发给【别的 app】的鼠标移动(点在桌面/IDE 上时)。
    let (app_g, prev_g) = (app.clone(), prev.clone());
    let gh = ConcreteBlock::new(move |_e: *mut Object| emit_island_hover(&app_g, &prev_g));
    let gh = gh.copy();
    // 本地:发给【本 app】的鼠标移动(工作面/大看板/dock)。补全「光标从岛移到本 app 别的窗」
    // 这种全局监听收不到、导致岛 hover 高亮残留的情况。本地 handler 必须原样返回事件(否则吞掉)。
    let (app_l, prev_l) = (app.clone(), prev.clone());
    let lh = ConcreteBlock::new(move |e: *mut Object| -> *mut Object {
        emit_island_hover(&app_l, &prev_l);
        e
    });
    let lh = lh.copy();
    unsafe {
        let _: *mut Object = msg_send![class!(NSEvent),
            addGlobalMonitorForEventsMatchingMask: MASK handler: &*gh];
        let _: *mut Object = msg_send![class!(NSEvent),
            addLocalMonitorForEventsMatchingMask: MASK handler: &*lh];
    }
    std::mem::forget(gh);
    std::mem::forget(lh);

    // 兜底轮询:事件监听偶尔漏掉「离开那一下」(光标移出岛后停住、不再有 mouseMoved)→ hover 残留。
    // 每 150ms 在主线程主动算一次 cursor vs 岛 rect(共享 prev,只在【状态跳变】时发)→ 补上漏掉的离开。
    let (app_p, prev_p) = (app.clone(), prev.clone());
    std::thread::spawn(move || loop {
        std::thread::sleep(std::time::Duration::from_millis(150));
        let (a, p) = (app_p.clone(), prev_p.clone());
        if app_p.run_on_main_thread(move || emit_island_hover(&a, &p)).is_err() {
            break; // app 退出
        }
    });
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
pub fn island_set_frame(
    win: &tauri::WebviewWindow,
    w: f64,
    h: f64,
    expanded: bool,
    anchor: Option<(f64, f64)>,
) {
    use objc::runtime::Object;
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    // Compute the target frame from Tauri's monitor (logical points = Cocoa points),
    // so we only pass an NSRect ARGUMENT to setFrame: (struct return from objc is
    // unreliable on arm64; struct args are fine). Cocoa y is bottom-left origin.
    let Ok(Some(mon)) = win.primary_monitor() else { return };
    let scale = mon.scale_factor();
    let screen_w = mon.size().width as f64 / scale;
    let screen_h = mon.size().height as f64 / scale;
    // 小组件模式:锚定 anchor 左上角(逻辑坐标,顶固定、往右下长 → 拖到哪停哪)。
    // 默认(顶部居中)模式:水平居中、贴顶。Cocoa 原点在左下,故 y = 屏高 - 高 - 顶距。
    let (x, y) = match anchor {
        Some((ax, atop)) => (ax, screen_h - h - atop),
        None => ((screen_w - w) / 2.0, screen_h - h - 1.0),
    };
    let target = NSRect {
        origin: NSPoint { x, y },
        size: NSSize { width: w, height: h },
    };
    let ns = ptr as *mut Object;
    unsafe {
        use objc::class;
        // ASYNC animator(不是 setFrame:animate:YES——那会阻塞主线程冻结 webview)。显式
        // 包一层 NSAnimationContext 把窗口 resize 时长定到 0.3s,和 CSS 内容过渡(.3s)同步,
        // webview 持续重绘 → 窗口和内容一起长,丝滑。
        let ctx_cls = class!(NSAnimationContext);
        let _: () = msg_send![ctx_cls, beginGrouping];
        let ctx: *mut Object = msg_send![ctx_cls, currentContext];
        let _: () = msg_send![ctx, setDuration: 0.3_f64];
        let animator: *mut Object = msg_send![ns, animator];
        let _: () = msg_send![animator, setFrame: target display: true];
        let _: () = msg_send![ctx_cls, endGrouping];
        // 不再 makeKeyWindow:行高亮已用 JS .jshover(全局 mouseMoved + elementFromPoint)实现,
        // 不靠 :hover;而岛抢 key 会让工作面失焦 → 触发失焦收起。岛保持永不抢焦点。
        let _ = expanded;
        let _: () = msg_send![ns, orderFrontRegardless];
    }
}

#[cfg(not(target_os = "macos"))]
pub fn island_set_frame(
    _win: &tauri::WebviewWindow,
    _w: f64,
    _h: f64,
    _expanded: bool,
    _anchor: Option<(f64, f64)>,
) {
}

/// 小组件模式:让灵动岛可以拖背景移动(setMovableByWindowBackground)。
#[cfg(target_os = "macos")]
pub fn set_island_movable(win: &tauri::WebviewWindow, movable: bool) {
    use objc::runtime::{Object, NO, YES};
    use objc::{msg_send, sel, sel_impl};
    let Ok(ptr) = win.ns_window() else { return };
    if ptr.is_null() {
        return;
    }
    let ns = ptr as *mut Object;
    unsafe {
        let _: () = msg_send![ns, setMovableByWindowBackground: if movable { YES } else { NO }];
    }
}
#[cfg(not(target_os = "macos"))]
pub fn set_island_movable(_win: &tauri::WebviewWindow, _movable: bool) {}

/// 工作面两态几何 —— Tauri 逻辑坐标,相对【窗口当前所在显示器】定位(多屏安全)。
/// 之前用绝对 Cocoa 坐标 + 假定主屏在原点,多屏下半隐胶囊落到错的屏/错的角(变成一大片
/// 暗块)。工作面虽借壳 NSPanel，但当前仅靠 hide/show，不再运行时 resize。
/// 失焦半隐:全局鼠标按下监听,当工作面在聚焦态(大窗)且点击落在它之外(= 你的全屏
/// IDE)→ 把它缩到右下角半隐 + 通知 cockpit(加 ws-peeked 类)。点回半隐窗由 cockpit 处理。
#[cfg(target_os = "macos")]
pub fn install_ws_peek_monitor(app: tauri::AppHandle) {
    use block::ConcreteBlock;
    use objc::runtime::Object;
    use objc::{class, msg_send, sel, sel_impl};
    const MASK: u64 = (1 << 1) | (1 << 3); // left | right mouse down
    // 全局监听只对【发给别的 app 的鼠标按下】触发(点工作面自己的面板 = 本 app 事件,
    // 不会触发)。所以它一响 = 你点到了工作面之外(别的 app / 桌面 / 穿透到后面的 IDE)
    // = 失焦 → 直接收起。不再判断「在不在窗内」—— 那个判断会把「点穿透到后面那一下」
    // (鼠标坐标确实落在工作面透明窗内)误判成「点在窗内」而不收。
    let handler = ConcreteBlock::new(move |_event: *mut Object| {
        use tauri::Emitter;
        // WKWebView/ttyd and native child-webviews may be delivered by another
        // WebKit process, so their mouse-down can also appear in a global event
        // monitor.  The old unconditional branch consequently dismissed Opt-1
        // when the user clicked *inside* the terminal.  Internal interaction
        // keeps Stray active; a real click into another app deactivates it.
        let active = unsafe {
            let nsapp: *mut Object = msg_send![class!(NSApplication), sharedApplication];
            let value: objc::runtime::BOOL = msg_send![nsapp, isActive];
            value != objc::runtime::NO
        };
        if should_dismiss_global_click(crate::work_surface_is_visible(&app), active) {
            crate::hide_work_surface(&app);
            let _ = app.emit_to(crate::ISLAND_LABEL, "island-collapse", ());
            crate::show_dock(&app);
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
pub fn install_ws_peek_monitor(_app: tauri::AppHandle) {}

fn should_dismiss_global_click(work_surface_visible: bool, stray_app_active: bool) -> bool {
    // The work surface and its two translucent rails are non-activating
    // panels. AppKit can therefore report a rail click while NSApp is still
    // inactive, which made this global heuristic dismiss valid interaction.
    // Backdrop/scrim and explicit close already own dismissal deterministically.
    let _ = (work_surface_visible, stray_app_active);
    false
}

#[cfg(test)]
mod work_surface_event_tests {
    use super::should_dismiss_global_click;

    #[test]
    fn internal_webview_click_never_dismisses_the_active_work_surface() {
        assert!(!should_dismiss_global_click(true, true));
    }

    #[test]
    fn global_activity_heuristics_never_override_explicit_backdrop_dismissal() {
        assert!(!should_dismiss_global_click(true, false));
        assert!(!should_dismiss_global_click(false, false));
    }
}

#[cfg(not(target_os = "macos"))]
pub fn make_panel(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn show_over_fullscreen(_win: &tauri::WebviewWindow) {}

#[cfg(not(target_os = "macos"))]
pub fn install_outside_click_dismiss(_app: tauri::AppHandle) {}
