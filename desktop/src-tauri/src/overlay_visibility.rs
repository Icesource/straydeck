//! Session-local visibility of the two desktop companions. The native window
//! owns visibility; tray checks only reflect it. Hiding never ends a host or Card.

use tauri::menu::CheckMenuItem;
use tauri::{AppHandle, Emitter, Manager, WebviewWindow, Wry};

#[cfg(all(target_os = "macos", debug_assertions))]
#[path = "overlay_visibility_probe.rs"]
mod probe;

pub fn install_probe(_app: &AppHandle) {
    #[cfg(all(target_os = "macos", debug_assertions))]
    probe::install(_app.clone());
}

struct VisibilityMenu {
    island: CheckMenuItem<Wry>,
    pet: CheckMenuItem<Wry>,
}

pub fn menu_items(app: &AppHandle) -> tauri::Result<(CheckMenuItem<Wry>, CheckMenuItem<Wry>)> {
    let island = CheckMenuItem::with_id(
        app,
        "show-island",
        "显示灵动岛",
        true,
        is_visible(app, crate::ISLAND_LABEL)?,
        None::<&str>,
    )?;
    let pet = CheckMenuItem::with_id(
        app,
        "show-pet",
        "显示桌宠",
        true,
        is_visible(app, crate::PET_LABEL)?,
        None::<&str>,
    )?;
    app.manage(VisibilityMenu {
        island: island.clone(),
        pet: pet.clone(),
    });
    Ok((island, pet))
}

fn companion(app: &AppHandle, label: &str) -> tauri::Result<WebviewWindow> {
    if !matches!(label, crate::ISLAND_LABEL | crate::PET_LABEL) {
        return Err(tauri::Error::WindowNotFound);
    }
    app.get_webview_window(label)
        .ok_or(tauri::Error::WindowNotFound)
}

pub fn is_visible(app: &AppHandle, label: &str) -> tauri::Result<bool> {
    companion(app, label)?.is_visible()
}

/// Only explicit user actions may show a companion. Geometry, feed updates,
/// hover and WebView reloads must preserve the current native visibility.
pub fn set_visible(app: &AppHandle, label: &str, visible: bool) -> tauri::Result<()> {
    let window = companion(app, label)?;
    let result = if visible {
        // Tauri's macOS show() calls makeKeyAndOrderFront. Companions must
        // return without taking keyboard focus from an editor or work surface.
        #[cfg(target_os = "macos")]
        {
            crate::platform::show_over_fullscreen(&window);
            Ok(())
        }
        #[cfg(not(target_os = "macos"))]
        window.show()
    } else {
        window.hide()
    };
    // macOS toggles a check item before delivering its event, so even a failed
    // hide/show must restore the check from the actual window, never invert it.
    if let Some(menu) = app.try_state::<VisibilityMenu>() {
        let item = if label == crate::ISLAND_LABEL {
            &menu.island
        } else {
            &menu.pet
        };
        item.set_checked(window.is_visible()?)?;
    }
    result
}

pub fn toggle(app: &AppHandle, label: &str) -> tauri::Result<()> {
    set_visible(app, label, !is_visible(app, label)?)
}

/// Opt-2 and left-clicking the tray always recover a hidden island. Once shown,
/// they retain the existing expanded/compact toggle instead of hiding it again.
pub fn toggle_island(app: &AppHandle) -> tauri::Result<()> {
    if is_visible(app, crate::ISLAND_LABEL)? {
        app.emit_to(crate::ISLAND_LABEL, "island-toggle-l3", ())
    } else {
        set_visible(app, crate::ISLAND_LABEL, true)?;
        app.emit_to(crate::ISLAND_LABEL, "island-set-level", 3)
    }
}

/// The caller can hide only its own companion, never a work surface or Board.
#[tauri::command]
pub fn hide_companion(window: WebviewWindow) -> Result<(), String> {
    set_visible(window.app_handle(), window.label(), false).map_err(|error| error.to_string())
}
