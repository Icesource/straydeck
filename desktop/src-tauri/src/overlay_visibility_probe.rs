//! Opt-in macOS acceptance: actual NSPanel visibility and WKWebView IPC. Run
//! only against an isolated external serve, with separate role locks/hotkeys.

use super::{is_visible, set_visible, toggle, toggle_island, VisibilityMenu};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, WebviewWindow};

type ProbeResult = Result<(), String>;

fn check(name: &str, passed: bool) -> ProbeResult {
    if !passed {
        return Err(name.to_string());
    }
    eprintln!("[visibility-probe] PASS {name}");
    Ok(())
}

fn wait(name: &str, mut ready: impl FnMut() -> bool) -> ProbeResult {
    let deadline = Instant::now() + Duration::from_secs(8);
    while !ready() {
        if Instant::now() >= deadline {
            return Err(format!("timed out: {name}"));
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    check(name, true)
}

fn main_thread(
    app: &AppHandle,
    action: impl FnOnce(&AppHandle) -> tauri::Result<()> + Send + 'static,
) -> ProbeResult {
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    let handle = app.clone();
    app.run_on_main_thread(move || {
        let _ = tx.send(action(&handle));
    })
    .map_err(|e| e.to_string())?;
    rx.recv_timeout(Duration::from_secs(8))
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())
}

fn marked(window: &WebviewWindow, marker: &str) -> bool {
    window
        .url()
        .ok()
        .is_some_and(|url| url.fragment() == Some(marker))
}

fn run(app: &AppHandle) -> ProbeResult {
    let pet = app
        .get_webview_window(crate::PET_LABEL)
        .ok_or("pet missing")?;
    let island = app
        .get_webview_window(crate::ISLAND_LABEL)
        .ok_or("island missing")?;
    wait("both pages ready", || {
        let _ = pet.eval("if(document.getElementById('hide-pet'))location.hash='pet-ready'");
        let _ = island.eval("if(window.__island)location.hash='island-ready'");
        marked(&pet, "pet-ready") && marked(&island, "island-ready")
    })?;
    let work_surface_before = crate::work_surface_is_visible(app);

    // The right-click crosses AppKit -> NSPanel -> WKWebView, not a browser mock.
    main_thread(app, |app| {
        crate::platform::probe_pet_right_click(&app.get_webview_window(crate::PET_LABEL).unwrap());
        Ok(())
    })?;
    wait("native pet right-click opens menu", || {
        let _ =
            pet.eval("if(!document.getElementById('pet-menu').hidden)location.hash='menu-open'");
        marked(&pet, "menu-open")
    })?;
    pet.eval("document.getElementById('hide-pet').click()")
        .map_err(|e| e.to_string())?;
    wait("pet hide crosses native IPC", || {
        pet.is_visible().ok() == Some(false)
    })?;
    check(
        "pet hide leaves island visible",
        island.is_visible().unwrap_or(false),
    )?;
    check(
        "tray reflects hidden pet",
        !app.state::<VisibilityMenu>()
            .pet
            .is_checked()
            .map_err(|e| e.to_string())?,
    )?;

    main_thread(app, |app| toggle(app, crate::PET_LABEL))?;
    wait("tray restores pet", || pet.is_visible().unwrap_or(false))?;
    check(
        "pet restore keeps keyboard focus elsewhere",
        !pet.is_focused().unwrap_or(true),
    )?;
    island
        .eval("document.getElementById('hide-island').click()")
        .map_err(|e| e.to_string())?;
    wait("island hide crosses native IPC", || {
        island.is_visible().ok() == Some(false)
    })?;
    check(
        "island hide leaves pet visible",
        pet.is_visible().unwrap_or(false),
    )?;
    check(
        "tray reflects hidden island",
        !app.state::<VisibilityMenu>()
            .island
            .is_checked()
            .map_err(|e| e.to_string())?,
    )?;

    island.eval("window.__TAURI__.core.invoke('island_resize',{w:548,h:220}).then(()=>location.hash='resize-finished')").map_err(|e| e.to_string())?;
    wait("hidden island processes resize", || {
        marked(&island, "resize-finished")
    })?;
    check(
        "resize never shows hidden island",
        !island.is_visible().unwrap_or(true),
    )?;
    island
        .eval("location.search='?visibility-probe-reload'")
        .map_err(|e| e.to_string())?;
    wait("hidden island reloads", || {
        // WKWebView suspends animation frames while hidden. Use the real IPC
        // round trip to acknowledge the new document without waiting for paint.
        let _ = island.eval("if(location.search==='?visibility-probe-reload'&&window.__island)window.__TAURI__.core.invoke('island_resize',{w:300,h:40}).then(()=>location.hash='reloaded')");
        marked(&island, "reloaded")
    })?;
    check(
        "reload never shows hidden island",
        !island.is_visible().unwrap_or(true),
    )?;

    main_thread(app, toggle_island)?;
    wait("hotkey/tray owner restores expanded island", || {
        let _ = island.eval("if(window.__island.getLevel()===3)location.hash='expanded'");
        island.is_visible().unwrap_or(false) && marked(&island, "expanded")
    })?;
    check(
        "tray reflects restored island",
        app.state::<VisibilityMenu>()
            .island
            .is_checked()
            .map_err(|e| e.to_string())?,
    )?;
    check(
        "island restore keeps keyboard focus elsewhere",
        !island.is_focused().unwrap_or(true),
    )?;
    main_thread(app, |app| toggle(app, crate::ISLAND_LABEL))?;
    check(
        "tray hides island independently",
        !is_visible(app, crate::ISLAND_LABEL).map_err(|e| e.to_string())?
            && pet.is_visible().unwrap_or(false),
    )?;
    main_thread(app, |app| toggle(app, crate::ISLAND_LABEL))?;
    check(
        "tray restores island independently",
        is_visible(app, crate::ISLAND_LABEL).map_err(|e| e.to_string())?,
    )?;
    main_thread(app, |app| {
        assert!(set_visible(app, crate::WS_LABEL, false).is_err());
        Ok(())
    })?;
    check(
        "work surface visibility unchanged",
        crate::work_surface_is_visible(app) == work_surface_before,
    )
}

pub(super) fn install(app: AppHandle) {
    if std::env::var("STRAY_DESKTOP_VISIBILITY_PROBE").as_deref() != Ok("1") {
        return;
    }
    let namespace = crate::desktop_role::instance_namespace();
    if !namespace.starts_with("visibility-")
        || std::env::var("STRAY_DESKTOP_MANAGE_SERVE").as_deref() != Ok("0")
        || app.state::<crate::BaseUrl>().0 == "http://127.0.0.1:9876"
    {
        eprintln!(
            "[visibility-probe] REFUSED: use visibility-* namespace and isolated external serve"
        );
        return;
    }
    std::thread::spawn(move || {
        match run(&app) {
            Ok(()) => eprintln!("[visibility-probe] ALL PASS"),
            Err(error) => eprintln!("[visibility-probe] FAIL {error}"),
        }
        let quit_app = app.clone();
        let _ = app.run_on_main_thread(move || crate::quit_desktop(&quit_app));
    });
}
