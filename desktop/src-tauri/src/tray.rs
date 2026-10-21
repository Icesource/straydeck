//! Menu-bar status item — the headline of slice 1.
//!
//! * Adaptive title driven by [`BandState`]: `⚠N` (warm) / `◐M` (soft) / icon-
//!   only (quiet). See [`crate::bands`] for why the glyph (not color) carries
//!   urgency — macOS renders the status-item title in the system menu-bar color.
//! * Left-click → show the island or toggle its L3 mind-map.
//! * Right-click → the app menu, including independent island/pet visibility.

use crate::bands::BandState;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager};

fn submit_restart() {
    let Some(repo) = std::env::var_os("STRAY_REPO_ROOT") else {
        eprintln!("[tray] cannot restart: STRAY_REPO_ROOT is missing");
        return;
    };
    let command = std::path::PathBuf::from(repo).join("bin/stray");
    match std::process::Command::new(&command)
        .arg("restart")
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
    {
        Ok(_) => eprintln!("[tray] submitted rebuild+restart via {}", command.display()),
        Err(error) => eprintln!("[tray] cannot submit rebuild+restart: {error}"),
    }
}

pub const TRAY_ID: &str = "stray-main";
pub const MAIN_LABEL: &str = "main";

/// Build the tray icon, its right-click menu, and click handling.
/// `widget_on` = 持久化的「灵动岛左上角小组件模式」初值,用来勾上对应菜单项。
pub fn build(app: &AppHandle, widget_on: bool) -> tauri::Result<()> {
    let open_item = MenuItem::with_id(app, "open", "打开驾驶舱", true, None::<&str>)?;
    let widget_item = CheckMenuItem::with_id(
        app,
        "widget",
        "灵动岛 · 左上角小组件",
        true,
        widget_on,
        None::<&str>,
    )?;
    let restart_item = MenuItem::with_id(app, "restart", "重新构建并重启…", true, None::<&str>)?;
    let (island_item, pet_item) = crate::overlay_visibility::menu_items(app)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "退出 claude-stray", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &open_item,
            &island_item,
            &pet_item,
            &widget_item,
            &restart_item,
            &sep,
            &quit_item,
        ],
    )?;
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
            "open" => crate::request_dashboard(app, None),
            "show-island" | "show-pet" => {
                let label = if event.id().as_ref() == "show-island" {
                    crate::ISLAND_LABEL
                } else {
                    crate::PET_LABEL
                };
                if let Err(error) = crate::overlay_visibility::toggle(app, label) {
                    eprintln!("[tray] cannot toggle {label}: {error}");
                }
            }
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
            "restart" => submit_restart(),
            "quit" => crate::quit_desktop(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                if let Err(error) = crate::overlay_visibility::toggle_island(tray.app_handle()) {
                    eprintln!("[tray] cannot show island: {error}");
                }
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
        Tone::Needs => format!("{} 张卡待处理", state.needs),
        Tone::Running => format!("{} 张卡处理中", state.running),
        Tone::Quiet => "全部平静".to_string(),
    };
    let _ = tray.set_tooltip(Some(&tip));
}
