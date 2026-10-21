fn main() {
    // Cockpit is served from http://127.0.0.1:<port>, so Tauri treats it as a
    // remote origin. Tauri 2 rejects custom app commands from remote origins
    // unless the app manifest declares them and a matching capability grants
    // them. Keep this list in lockstep with generate_handler! in lib.rs.
    const COMMANDS: &[&str] = &[
        "get_base_url",
        "island_resize",
        "hide_companion",
        "open_work_surface",
        "summon_work_surface",
        "close_work_surface",
        "peek_work_surface",
        "restore_work_surface",
        "request_work_surface_input",
        "work_surface_focus_diagnostics",
        "open_dashboard",
        "open_external",
        "open_resource_viewer",
        "position_resource_viewer",
        "hide_resource_viewer",
        "get_widget_mode",
        "toggle_widget_mode",
        "sync_tray",
        "drag_begin",
        "drag_to",
    ];
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to build Tauri app manifest")
}
