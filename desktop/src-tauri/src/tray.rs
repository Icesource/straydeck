//! Menu-bar status item — the headline of slice 1.
//!
//! * Adaptive title driven by [`BandState`]: `⚠N` (warm) / `◐M` (soft) / icon-
//!   only (quiet). See [`crate::bands`] for why the glyph (not color) carries
//!   urgency — macOS renders the status-item title in the system menu-bar color.
//! * Left-click → toggle the popover (the quick-switch triage panel).
//! * Right-click → the app menu (open dashboard / quit).

use crate::bands::BandState;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager};

pub const TRAY_ID: &str = "stray-main";
pub const MAIN_LABEL: &str = "main";

/// Build the tray icon, its right-click menu, and click handling.
/// `widget_on` = 持久化的「灵动岛左上角小组件模式」初值,用来勾上对应菜单项。
pub fn build(app: &AppHandle, widget_on: bool) -> tauri::Result<()> {
    let open_item = MenuItem::with_id(app, "open", "打开驾驶舱", true, None::<&str>)?;
    let widget_item = CheckMenuItem::with_id(
        app, "widget", "灵动岛 · 左上角小组件", true, widget_on, None::<&str>,
    )?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "退出 claude-stray", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open_item, &widget_item, &sep, &quit_item])?;
    // 切换小组件模式时回写勾选态(tauri 不自动翻)。
    let wi = widget_item.clone();

    // A dedicated monochrome ring glyph (not the colored Dock icon): rendered as
    // a macOS template so it adapts to light/dark menu bars like a native item.
    let icon = tauri::image::Image::from_bytes(include_bytes!("../icons/tray.png"))?;

    TrayIconBuilder::with_id(TRAY_ID)
        .icon(icon)
        // macOS: render the icon as a monochrome template that adapts to
        // light/dark menu bars (matches native status items).
        .icon_as_template(true)
        .menu(&menu)
        // left-click is OURS (toggle the island L3 mindmap); menu on right-click.
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "open" => show_main(app),
            "widget" => {
                // 读 WidgetMode 真状态翻转(不读菜单 checked —— muda 在 macOS 上点击会自动翻它,
                // 再 !is_checked() 就翻回去了 = 净零没反应)。
                let cur = app
                    .try_state::<crate::WidgetMode>()
                    .map(|s| s.on.load(std::sync::atomic::Ordering::Relaxed))
                    .unwrap_or(false);
                let on = !cur;
                let _ = wi.set_checked(on);
                crate::set_widget_mode(app, on);
            }
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                // 左键托盘 = 切灵动岛 L3 脑图(岛常驻,无需弹/收 popover)。
                let _ = tray
                    .app_handle()
                    .emit_to(crate::ISLAND_LABEL, "island-toggle-l3", ());
            }
        })
        .build(app)?;

    Ok(())
}

/// Push the current band state onto the tray. Called by the feed whenever the
/// aggregate changes.
///
/// Color comes from the ICON, not the title: macOS renders status-item title
/// text in the fixed system menu-bar color and ignores attributed colors set
/// via the title API, so urgency rides a colored, non-template icon (warm disc
/// for needs, teal ring for running) while the count stays in the title. Quiet
/// falls back to a monochrome template ring that adapts to light/dark bars.
pub fn apply_state(app: &AppHandle, state: &BandState) {
    use crate::bands::Tone;
    let Some(tray) = app.tray_by_id(TRAY_ID) else {
        return;
    };
    let tone = state.tone();

    let icon_bytes: &[u8] = match tone {
        Tone::Needs => include_bytes!("../icons/tray-needs.png"),
        Tone::Running => include_bytes!("../icons/tray-run.png"),
        Tone::Quiet => include_bytes!("../icons/tray.png"),
    };
    if let Ok(img) = tauri::image::Image::from_bytes(icon_bytes) {
        let _ = tray.set_icon(Some(img));
        // only the quiet ring is a template; colored cues must keep their color.
        let _ = tray.set_icon_as_template(matches!(tone, Tone::Quiet));
    }

    let title = match tone {
        Tone::Needs => Some(state.needs.to_string()),
        Tone::Running => Some(state.running.to_string()),
        Tone::Quiet => None,
    };
    let _ = tray.set_title(title.as_deref());

    let tip = match tone {
        Tone::Needs => format!("{} 张卡等你", state.needs),
        Tone::Running => format!("{} 张卡在跑", state.running),
        Tone::Quiet => "全部平静".to_string(),
    };
    let _ = tray.set_tooltip(Some(&tip));
}

/// Reveal + focus the main dashboard window (托盘菜单「打开驾驶舱」).
pub fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window(MAIN_LABEL) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}
