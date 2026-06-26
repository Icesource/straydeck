//! Menu-bar status item — the headline of slice 1.
//!
//! * Adaptive title driven by [`BandState`]: `⚠N` (warm) / `◐M` (soft) / icon-
//!   only (quiet). See [`crate::bands`] for why the glyph (not color) carries
//!   urgency — macOS renders the status-item title in the system menu-bar color.
//! * Left-click → toggle the popover (the quick-switch triage panel).
//! * Right-click → the app menu (open dashboard / quit).

use crate::bands::BandState;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, PhysicalPosition};

pub const TRAY_ID: &str = "stray-main";
pub const POPOVER_LABEL: &str = "popover";
pub const MAIN_LABEL: &str = "main";

/// Build the tray icon, its right-click menu, and click handling.
pub fn build(app: &AppHandle) -> tauri::Result<()> {
    let open_item = MenuItem::with_id(app, "open", "打开驾驶舱", true, None::<&str>)?;
    let quit_item = MenuItem::with_id(app, "quit", "退出 claude-stray", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open_item, &quit_item])?;

    // A dedicated monochrome ring glyph (not the colored Dock icon): rendered as
    // a macOS template so it adapts to light/dark menu bars like a native item.
    let icon = tauri::image::Image::from_bytes(include_bytes!("../icons/tray.png"))?;

    TrayIconBuilder::with_id(TRAY_ID)
        .icon(icon)
        // macOS: render the icon as a monochrome template that adapts to
        // light/dark menu bars (matches native status items).
        .icon_as_template(true)
        .menu(&menu)
        // left-click is OURS (popover); the menu only opens on right-click.
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => show_main(app),
            "quit" => app.exit(0),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                rect,
                ..
            } = event
            {
                let app = tray.app_handle();
                toggle_popover(app, rect.position, rect.size);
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

/// Toggle the popover anchored at the current mouse position. Used by the dev
/// global hotkey (and a natural fit for a future quick-switch hotkey): triggering
/// by keyboard sidesteps simulating a status-item click on scaled/multi-display
/// setups, and the popover lands on the ACTIVE Space (so it's visible + capturable).
pub fn toggle_popover_at_cursor(app: &AppHandle) {
    let Some(win) = app.get_webview_window(POPOVER_LABEL) else {
        return;
    };
    if win.is_visible().unwrap_or(false) {
        let _ = win.hide();
        return;
    }
    if let Ok(pos) = app.cursor_position() {
        let _ = win.set_position(PhysicalPosition { x: pos.x, y: pos.y });
    }
    let _ = win.show();
    crate::platform::show_over_fullscreen(&win);
}

/// Reveal + focus the main dashboard window.
pub fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window(MAIN_LABEL) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// Show/hide the popover, anchored just below the clicked tray icon.
fn toggle_popover(
    app: &AppHandle,
    icon_pos: tauri::Position,
    icon_size: tauri::Size,
) {
    let Some(win) = app.get_webview_window(POPOVER_LABEL) else {
        return;
    };
    if win.is_visible().unwrap_or(false) {
        let _ = win.hide();
        return;
    }
    position_under_icon(&win, icon_pos, icon_size);
    let _ = win.show();
    // NB: do NOT call win.set_focus() — Tauri's set_focus activates the whole
    // app, which drags the main window's (desktop) Space to the front and yanks
    // you out of the fullscreen app. Instead show_over_fullscreen orders the
    // panel front + makes it key WITHOUT activating the app (so no Space jump,
    // and key state still drives blur-to-dismiss).
    crate::platform::show_over_fullscreen(&win);
}

/// Place the popover's top edge under the menu-bar icon, right-aligned to it,
/// clamped to stay on-screen.
fn position_under_icon(
    win: &tauri::WebviewWindow,
    icon_pos: tauri::Position,
    icon_size: tauri::Size,
) {
    let scale = win.scale_factor().unwrap_or(1.0);
    let icon = icon_pos.to_physical::<f64>(scale);
    let isize = icon_size.to_physical::<f64>(scale);
    let win_w = win
        .outer_size()
        .map(|s| s.width as f64)
        .unwrap_or(340.0 * scale);

    // right-align the popover to the icon, then nudge left so it isn't clipped.
    let mut x = icon.x + isize.width - win_w;
    if x < 8.0 {
        x = 8.0;
    }
    let y = icon.y + isize.height + 2.0;
    let _ = win.set_position(PhysicalPosition { x, y });
}
