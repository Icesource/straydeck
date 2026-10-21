//! claude-stray Mac 桌面壳 (DD-044 · 切片 2 · 注意力优先).
//!
//! 三层模型(见 docs/design/DD-044-desktop-interaction.md):
//!   ① 灵动岛 [`island`]  —— 常驻雷达,透明非激活 NSPanel,顶部居中,浮全屏。
//!   ② 工作面            —— 点击召唤,复用 cockpit 聚焦单卡(主窗)。
//!   ③ cockpit 大看板    —— 按需召唤(主窗 board 态)。
//! 模块:[`bands`] 纯聚合 · [`host`] 托管 serve · [`feed`] 驱动托盘 · [`tray`] 菜单栏 · [`platform`] objc。

pub mod bands;
pub mod desktop_bus;
pub mod desktop_role;
pub mod feed;
pub mod host;
mod overlay_visibility;
pub mod platform;
pub mod tray;

use std::collections::HashMap;
use std::process::{Child, Command};
use std::sync::Mutex;
use std::sync::mpsc;
use std::time::Duration;

use desktop_bus::{CommandBus, CommandEnvelope, HostCommand};
use desktop_role::DesktopRole;
use serde::{Deserialize, Serialize};
use tauri::{
    Emitter, LogicalPosition, LogicalSize, Manager, RunEvent, WebviewBuilder, WebviewUrl,
    WebviewWindowBuilder, WindowEvent,
};

struct HostState(Mutex<host::Host>);
struct DesktopRoleState(DesktopRole);
struct DesktopBusState(CommandBus);
struct DesktopPeerState(Mutex<Option<Child>>);
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum WorkSurfacePhase {
    Hidden,
    Showing,
    Visible,
    Hiding,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum WorkSurfaceInputMode {
    Activating,
    NonActivating,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct WorkSurfacePresentation {
    regular: bool,
    input_mode: WorkSurfaceInputMode,
}

impl WorkSurfacePresentation {
    fn requires_active_app(self) -> bool {
        self.input_mode == WorkSurfaceInputMode::Activating
    }

    fn nonactivating_panel(self) -> bool {
        self.input_mode == WorkSurfaceInputMode::NonActivating
    }
}

#[derive(Debug, Clone, Copy)]
struct WorkSurfaceLifecycle {
    generation: u64,
    phase: WorkSurfacePhase,
    origin_pid: Option<i32>,
    presentation: WorkSurfacePresentation,
}

impl WorkSurfaceLifecycle {
    fn begin_show(
        &mut self,
        discovered_origin: Option<i32>,
        presentation: WorkSurfacePresentation,
    ) -> u64 {
        if matches!(self.phase, WorkSurfacePhase::Showing | WorkSurfacePhase::Visible) {
            return self.generation;
        }
        if self.phase != WorkSurfacePhase::Hiding || self.origin_pid.is_none() {
            self.origin_pid = discovered_origin;
        }
        self.presentation = presentation;
        self.generation = self.generation.wrapping_add(1).max(1);
        self.phase = WorkSurfacePhase::Showing;
        self.generation
    }

    fn begin_hide(&mut self, restore_pid: Option<i32>) -> Option<(u64, Option<i32>)> {
        if matches!(self.phase, WorkSurfacePhase::Hidden | WorkSurfacePhase::Hiding) {
            return None;
        }
        self.generation = self.generation.wrapping_add(1).max(1);
        self.phase = WorkSurfacePhase::Hiding;
        Some((self.generation, restore_pid))
    }

    fn finish_show(&mut self, generation: u64) -> bool {
        if self.generation != generation || self.phase != WorkSurfacePhase::Showing {
            return false;
        }
        self.phase = WorkSurfacePhase::Visible;
        true
    }

    fn finish_hide(&mut self, generation: u64) -> bool {
        if self.generation != generation || self.phase != WorkSurfacePhase::Hiding {
            return false;
        }
        self.phase = WorkSurfacePhase::Hidden;
        self.origin_pid = None;
        true
    }
}

/// One authoritative lifecycle for the native work-surface cluster.  Every
/// queued AppKit transaction carries `generation`; an old hide/show callback
/// therefore cannot order out or refocus a newer Opt-1 invocation.
struct WorkSurfaceController(Mutex<WorkSurfaceLifecycle>);
/// Last native resource command accepted for each parent window.  A cookie
/// lookup / navigation started for card A may finish after the user switched
/// to card B; monotonically increasing request ids make that old command a
/// no-op instead of letting its child WebView reappear over the new card.
struct ResourceViewerEpoch(Mutex<HashMap<String, u64>>);
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct WorkSurfaceInputReady {
    generation: u64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct WorkSurfaceFocusDiagnostics {
    generation: u64,
    phase: WorkSurfacePhase,
    origin_pid: Option<i32>,
    input_mode: WorkSurfaceInputMode,
    activation_policy: i64,
    app_active: bool,
    can_become_key: bool,
    key_window: bool,
    main_window: bool,
    on_active_space: bool,
    window_number: i64,
    frontmost_pid: i32,
    first_responder: String,
    has_input_context: bool,
    input_context_client: String,
}
/// 托管 serve 的 loopback 基址,给 get_base_url / 工作面用。
struct BaseUrl(String);
/// 灵动岛一旦渲染,就接管托盘计数(岛用富 band 规则 + 子卡上卷,数字才和菜单栏对得上)。
/// 置位后 feed 的简易 aggregate 不再覆盖托盘,避免两套计数打架(见 sync_tray / feed::recompute)。
pub struct TrayFromIsland(pub std::sync::atomic::AtomicBool);

pub const ISLAND_LABEL: &str = "island";
pub const PET_LABEL: &str = "pet";
pub const RESOURCE_LABEL: &str = "resource-inline";
/// 灵动岛 L1 初始尺寸(逻辑 px);L2/L3 由 island_resize 报告内容尺寸后调整。
const ISLAND_W0: f64 = 240.0;
const ISLAND_H0: f64 = 54.0;
const PET_W: f64 = 430.0;
const PET_H: f64 = 150.0;

/// 全局热键(常驻):⌃⌥G 切 L3 完整任务结构;⌃⌥T 召唤置顶等你卡工作面。
/// 不用 ⌃⌥Space —— 那常被中文输入法/系统的「切换输入源」占用,按了没反应。
/// (L3 也可点 L2 底部「看全部」展开,不依赖热键。)
// 全局热键 = 单 ⌥ + 数字(单手、不组合、不占 ⌘/⌃):⌥+数字在 macOS 只是打特殊字符
// (¡™£),不是任何 app 的命令键,注册成全局只让掉这几个基本不打的符号,其余零冲突。
// 按使用频率编号:⌥1 工作面(最常用)/ ⌥2 灵动岛 / ⌥3 大看板;dev 重载 ⌃⌥⇧R。
// 每个默认值都可被环境变量覆盖 —— 让 run-mock 的【沙盒桌面壳】绑另一套键(⌃⌥1/2/3),
// 不和你正式的桌面端抢全局快捷键(用户 2026-07-14)。正式端不设 env → 用默认,零影响。
fn hotkey_from_env(var: &str, default: &str) -> String {
    std::env::var(var).ok().filter(|s| !s.is_empty()).unwrap_or_else(|| default.to_string())
}

fn current_desktop_role(app: &tauri::AppHandle) -> DesktopRole {
    app.try_state::<DesktopRoleState>()
        .map(|state| state.0)
        .unwrap_or(DesktopRole::Combined)
}

fn send_desktop_intent(
    app: &tauri::AppHandle,
    target: DesktopRole,
    command: HostCommand,
) -> Result<String, String> {
    let bus = app
        .try_state::<DesktopBusState>()
        .ok_or_else(|| "desktop command bus is not ready".to_string())?;
    CommandBus::send(bus.0.namespace(), target, command).map_err(|err| {
        format!(
            "cannot send desktop intent from {} to {}: {err}",
            bus.0.role().as_str(),
            target.as_str()
        )
    })
}

fn spawn_board_peer(base_url: &str, namespace: &str) -> std::io::Result<Child> {
    let socket = desktop_bus::socket_path(DesktopRole::Board, namespace);
    if socket.exists() {
        match CommandBus::send(namespace, DesktopRole::Board, HostCommand::Quit) {
            Ok(command_id) => {
                eprintln!(
                    "[shell] retiring stale board peer command={command_id} namespace={namespace}"
                );
                let deadline = std::time::Instant::now() + Duration::from_secs(2);
                while socket.exists() && std::time::Instant::now() < deadline {
                    std::thread::sleep(Duration::from_millis(20));
                }
            }
            Err(_) => {
                // A socket path without a receiver is not state. The new board
                // owner will bind a fresh path after it acquires the role lock.
                let _ = std::fs::remove_file(&socket);
            }
        }
    }
    let executable = std::env::current_exe()?;
    eprintln!(
        "[shell] spawning board peer binary={} serve={} namespace={}",
        executable.display(),
        base_url,
        namespace
    );
    let child = Command::new(executable)
        .env("STRAY_DESKTOP_ROLE", "board")
        .env("STRAY_DESKTOP_INSTANCE", namespace)
        .env("STRAY_DESKTOP_MANAGE_SERVE", "0")
        .env("STRAY_DESKTOP_PARENT_PID", std::process::id().to_string())
        .env_remove("STRAY_DESKTOP_ALLOW_MULTIPLE")
        .spawn()?;
    // Do not block AppKit's setup hook waiting for the second AppKit process.
    // Readiness remains bounded and observable, but is checked off the setup
    // thread so launching Board cannot stall Overlay initialization.
    let ready_socket = socket.clone();
    let ready_namespace = namespace.to_string();
    let _ = std::thread::Builder::new()
        .name("stray-board-readiness".into())
        .spawn(move || {
            let deadline = std::time::Instant::now() + Duration::from_secs(20);
            while !ready_socket.exists() && std::time::Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(20));
            }
            if ready_socket.exists() {
                eprintln!("[shell] board peer ready namespace={ready_namespace}");
            } else {
                eprintln!(
                    "[shell] board peer IPC not ready within 20s namespace={ready_namespace}"
                );
            }
        });
    Ok(child)
}

fn spawn_desktop_command_receiver(
    app: tauri::AppHandle,
    commands: mpsc::Receiver<CommandEnvelope>,
) {
    std::thread::Builder::new()
        .name(format!(
            "stray-{}-command-dispatch",
            current_desktop_role(&app).as_str()
        ))
        .spawn(move || {
            while let Ok(envelope) = commands.recv() {
                let handle = app.clone();
                let command_id = envelope.command_id.clone();
                let _ = app.run_on_main_thread(move || {
                    let role = current_desktop_role(&handle);
                    match (role, envelope.command) {
                        (DesktopRole::Board, HostCommand::OpenDashboard { sid })
                        | (DesktopRole::Combined, HostCommand::OpenDashboard { sid }) => {
                            open_dashboard_local(&handle, sid);
                        }
                        (
                            DesktopRole::Overlay,
                            HostCommand::OpenWorkSurface {
                                sid,
                                view,
                                name,
                                band,
                            },
                        )
                        | (
                            DesktopRole::Combined,
                            HostCommand::OpenWorkSurface {
                                sid,
                                view,
                                name,
                                band,
                            },
                        ) => {
                            let Some(base) = handle.try_state::<BaseUrl>() else {
                                eprintln!(
                                    "[shell] command {command_id} rejected: serve URL not ready"
                                );
                                return;
                            };
                            open_work_surface_local(
                                &handle,
                                &base.0,
                                sid,
                                view,
                                name,
                                band,
                            );
                        }
                        (DesktopRole::Board, HostCommand::Quit) => {
                            if let Some(bus) = handle.try_state::<DesktopBusState>() {
                                let _ = std::fs::remove_file(desktop_bus::socket_path(
                                    DesktopRole::Board,
                                    bus.0.namespace(),
                                ));
                            }
                            handle.exit(0);
                        }
                        (DesktopRole::Overlay, HostCommand::Quit)
                        | (DesktopRole::Combined, HostCommand::Quit) => {
                            quit_desktop(&handle);
                        }
                        (_, command) => {
                            eprintln!(
                                "[shell] command {command_id} rejected by role={}: {:?}",
                                role.as_str(),
                                command
                            );
                        }
                    }
                });
            }
        })
        .expect("spawn desktop command receiver");
}

fn spawn_overlay_parent_watchdog(app: tauri::AppHandle) {
    if current_desktop_role(&app) != DesktopRole::Board {
        return;
    }
    let Some(parent_pid) = std::env::var("STRAY_DESKTOP_PARENT_PID")
        .ok()
        .and_then(|raw| raw.parse::<i32>().ok())
        .filter(|pid| *pid > 1)
    else {
        return;
    };
    std::thread::Builder::new()
        .name("stray-board-parent-watchdog".into())
        .spawn(move || loop {
            std::thread::sleep(Duration::from_millis(500));
            #[cfg(unix)]
            let parent_alive = unsafe {
                libc::kill(parent_pid, 0) == 0
                    || std::io::Error::last_os_error().raw_os_error() == Some(libc::EPERM)
            };
            #[cfg(not(unix))]
            let parent_alive = true;
            if !parent_alive {
                eprintln!(
                    "[shell] overlay parent pid={parent_pid} exited; stopping board peer"
                );
                app.exit(0);
                break;
            }
        })
        .expect("spawn board parent watchdog");
}

pub(crate) fn request_dashboard(app: &tauri::AppHandle, sid: Option<String>) {
    match current_desktop_role(app) {
        DesktopRole::Overlay => {
            if let Err(err) = send_desktop_intent(
                app,
                DesktopRole::Board,
                HostCommand::OpenDashboard { sid },
            ) {
                eprintln!("[shell] {err}");
            }
        }
        DesktopRole::Board | DesktopRole::Combined => open_dashboard_local(app, sid),
    }
}

pub(crate) fn quit_desktop(app: &tauri::AppHandle) {
    let namespace = app
        .try_state::<DesktopBusState>()
        .map(|state| state.0.namespace().to_string());
    if current_desktop_role(app) == DesktopRole::Overlay {
        if let Err(err) = send_desktop_intent(app, DesktopRole::Board, HostCommand::Quit) {
            eprintln!("[shell] board quit intent failed: {err}");
        }
    }
    if let Some(namespace) = namespace {
        let _ = std::fs::remove_file(desktop_bus::socket_path(
            current_desktop_role(app),
            &namespace,
        ));
    }
    app.exit(0);
}

fn shutdown_desktop_peer(app: &tauri::AppHandle) {
    if current_desktop_role(app) == DesktopRole::Overlay {
        let _ = send_desktop_intent(app, DesktopRole::Board, HostCommand::Quit);
    }
    let Some(state) = app.try_state::<DesktopPeerState>() else {
        return;
    };
    let Ok(mut peer) = state.0.lock() else {
        return;
    };
    let Some(mut child) = peer.take() else {
        return;
    };
    let deadline = std::time::Instant::now() + Duration::from_millis(300);
    while std::time::Instant::now() < deadline {
        if child.try_wait().ok().flatten().is_some() {
            return;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    let _ = child.kill();
    let _ = child.wait();
}

pub fn run() {
    let role = DesktopRole::from_env();
    let capabilities = role.capabilities();
    let instance_namespace = desktop_role::instance_namespace();
    // Keep this role-specific guard in `run`'s stack until the event loop
    // exits. Board and overlay may coexist; a second owner of either role may
    // not bind its bus, register its hotkeys or show duplicate windows.
    let _instance_guard =
        match desktop_role::acquire_desktop_instance(role, &instance_namespace) {
        Ok(guard) => guard,
        Err(reason) => {
            eprintln!("[shell] {reason}; exiting duplicate instance.");
            return;
        }
    };
    let (desktop_bus, desktop_commands) =
        match CommandBus::bind(role, &instance_namespace) {
            Ok(pair) => pair,
            Err(err) => {
                eprintln!("[shell] cannot bind {role:?} desktop bus: {err}");
                return;
            }
        };
    eprintln!(
        "[shell] desktop role={} namespace={} pid={} binary={}",
        role.as_str(),
        instance_namespace,
        std::process::id(),
        std::env::current_exe()
            .map(|path| path.display().to_string())
            .unwrap_or_else(|_| "unknown".into())
    );
    use tauri_plugin_global_shortcut::ShortcutState;
    let hk_work_s = hotkey_from_env("STRAY_HK_WORK", "Alt+Digit1");
    let hk_island_s = hotkey_from_env("STRAY_HK_ISLAND", "Alt+Digit2");
    let hk_dash_s = hotkey_from_env("STRAY_HK_DASH", "Alt+Digit3");
    let hk_reload_s = hotkey_from_env("STRAY_HK_RELOAD", "Ctrl+Alt+Shift+KeyR");
    let hk_work: tauri_plugin_global_shortcut::Shortcut = hk_work_s.parse().expect("valid HK_WORK");
    let hk_island: tauri_plugin_global_shortcut::Shortcut =
        hk_island_s.parse().expect("valid HK_ISLAND");
    let hk_dash: tauri_plugin_global_shortcut::Shortcut = hk_dash_s.parse().expect("valid HK_DASH");
    let hk_reload: tauri_plugin_global_shortcut::Shortcut =
        hk_reload_s.parse().expect("valid HK_RELOAD");
    let shortcut_role = role;
    let shortcut_capabilities = capabilities;

    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    if shortcut_capabilities.owns_work_hotkey && shortcut == &hk_work {
                        let _ = app.emit_to(ISLAND_LABEL, "island-open-top", ());
                    } else if shortcut_capabilities.owns_island_hotkey && shortcut == &hk_island {
                        if let Err(error) = overlay_visibility::toggle_island(app) {
                            eprintln!("[island] cannot toggle visibility: {error}");
                        }
                    } else if shortcut_capabilities.owns_dash_hotkey && shortcut == &hk_dash {
                        if shortcut_role == DesktopRole::Board {
                            open_dashboard_local(app, None);
                        } else {
                            let _ = app.emit_to(ISLAND_LABEL, "island-open-dash", ());
                        }
                    } else if shortcut_capabilities.owns_reload_hotkey && shortcut == &hk_reload {
                        // Reloading the reused work-surface WKWebView invalidates
                        // its NSTextInputClient while the native NSPanel keeps
                        // the old first-responder chain. That leaves macOS IME
                        // with a stale mach port until the desktop shell exits.
                        // Keep the live input surface intact; normal dashboard
                        // and island views remain safe to hot reload.
                        for (label, w) in app.webview_windows() {
                            if label == WS_LABEL {
                                continue;
                            }
                            let _ = w.eval("location.reload()");
                        }
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            get_base_url,
            island_resize,
            overlay_visibility::hide_companion,
            open_work_surface,
            summon_work_surface,
            close_work_surface,
            peek_work_surface,
            restore_work_surface,
            request_work_surface_input,
            work_surface_focus_diagnostics,
            open_dashboard,
            open_external,
            open_resource_viewer,
            position_resource_viewer,
            hide_resource_viewer,
            get_widget_mode,
            toggle_widget_mode,
            sync_tray,
            drag_begin,
            drag_to,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();

            // DD-051: activation policy is immutable within each split host.
            // Combined is an explicit rollback mode and retains the legacy
            // transitions.
            #[cfg(target_os = "macos")]
            let _ = app.set_activation_policy(if role == DesktopRole::Board {
                tauri::ActivationPolicy::Regular
            } else {
                tauri::ActivationPolicy::Accessory
            });

            // Only overlay/combined may own serve. Board is always an external
            // HTTP client, even if STRAY_DESKTOP_MANAGE_SERVE was accidentally
            // inherited as "1".
            let host = if capabilities.manages_serve {
                host::Host::start()?
            } else {
                host::Host::connect()?
            };
            let base_url = host.base_url().to_string();
            if !host.wait_healthy(Duration::from_secs(20)) {
                eprintln!("[shell] serve at {base_url} not healthy in 20s — UI may show errors.");
            }
            // Start the peer before transferring Host into Tauri state. If
            // peer setup fails, the still-local Host drops and reaps its serve
            // child instead of leaking it through Tauri's setup panic path.
            let peer = if role == DesktopRole::Overlay {
                Some(spawn_board_peer(&base_url, &instance_namespace)?)
            } else {
                None
            };
            app.manage(HostState(Mutex::new(host)));
            app.manage(BaseUrl(base_url.clone()));
            app.manage(DesktopRoleState(role));
            app.manage(DesktopBusState(desktop_bus));
            app.manage(DesktopPeerState(Mutex::new(peer)));
            spawn_overlay_parent_watchdog(handle.clone());
            app.manage(DockLabel(Mutex::new(("工作面".into(), String::new()))));
            app.manage(DragOrigin(Mutex::new((0.0, 0.0))));
            app.manage(WorkSurfaceController(Mutex::new(WorkSurfaceLifecycle {
                generation: 0,
                phase: WorkSurfacePhase::Hidden,
                origin_pid: None,
                presentation: WorkSurfacePresentation {
                    regular: false,
                    input_mode: WorkSurfaceInputMode::Activating,
                },
            })));
            app.manage(ResourceViewerEpoch(Mutex::new(HashMap::new())));
            app.manage(TrayFromIsland(std::sync::atomic::AtomicBool::new(false)));
            let widget_on = load_widget_mode(&handle);
            app.manage(WidgetMode {
                on: std::sync::atomic::AtomicBool::new(widget_on),
                anchor: Mutex::new((18.0, 18.0)),
            });

            if capabilities.owns_board {
                // DD-051 board host: one Regular process, one native-fullscreen
                // board window. Overlay windows are never created in this
                // process, so hiding the board cannot alter their activation
                // policy or Space.
                let mut main_builder = WebviewWindowBuilder::new(
                    app,
                    tray::MAIN_LABEL,
                    WebviewUrl::External(base_url.parse().expect("valid serve url")),
                )
                .title("claude-stray")
                .inner_size(1180.0, 800.0)
                .min_inner_size(720.0, 480.0)
                .visible(false);
                if role_uses_dashboard_html_drag_drop(role) {
                    // Tauri's native file-drop handler consumes the macOS
                    // NSDraggingDestination callbacks before WKWebView can
                    // deliver HTML dragstart/dragover/drop.  The dashboard
                    // owns in-page Card/work-line dragging and does not accept
                    // native file drops, so leave those callbacks to WebKit.
                    main_builder = main_builder.disable_drag_drop_handler();
                }
                let main = main_builder.build()?;
                platform::allow_native_fullscreen(&main);
                let main_for_close = main.clone();
                let combined = role == DesktopRole::Combined;
                main.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = main_for_close.hide();
                        if combined {
                            set_policy(false);
                        }
                    }
                });
            }

            if capabilities.owns_overlay {
                // DD-051 overlay host: island, global pet, scrim and work
                // surface live in one immutable Accessory process. No board
                // window exists here.
                let island = WebviewWindowBuilder::new(
                    app,
                    ISLAND_LABEL,
                    WebviewUrl::App("index.html".into()),
                )
                .title("stray 灵动岛")
                .inner_size(ISLAND_W0, ISLAND_H0)
                .decorations(false)
                .transparent(true)
                .shadow(false)
                .always_on_top(true)
                .resizable(false)
                .skip_taskbar(true)
                .build()?;
                platform::make_panel(&island);
                platform::show_over_fullscreen(&island);
                if widget_on {
                    position_island_widget(&handle, &island);
                    platform::set_island_movable(&island, true);
                } else {
                    center_island_top(&island, ISLAND_W0);
                }
                let isl_app = handle.clone();
                island.on_window_event(move |e| {
                    if let WindowEvent::Moved(pos) = e {
                        if let Some(st) = isl_app.try_state::<WidgetMode>() {
                            if st.on.load(std::sync::atomic::Ordering::Relaxed) {
                                let scale = isl_app
                                    .get_webview_window(ISLAND_LABEL)
                                    .and_then(|w| w.scale_factor().ok())
                                    .unwrap_or(2.0);
                                if let Ok(mut g) = st.anchor.lock() {
                                    *g = (pos.x as f64 / scale, pos.y as f64 / scale);
                                }
                            }
                        }
                    }
                });
                platform::install_island_collapse(handle.clone());
                platform::install_island_hover(handle.clone());
                platform::install_ws_deactivation_monitor(handle.clone());

                // DD-044 global companion: one transparent, non-activating
                // panel on every Space. It loads only /api/derived instead of
                // another full cockpit snapshot.
                let pet = WebviewWindowBuilder::new(
                    app,
                    PET_LABEL,
                    WebviewUrl::App("pet.html".into()),
                )
                .title("stray 桌宠")
                .inner_size(PET_W, PET_H)
                .decorations(false)
                .transparent(true)
                .shadow(false)
                .always_on_top(true)
                .resizable(false)
                .skip_taskbar(true)
                // The pet is a non-activating NSPanel. Without this, AppKit
                // consumes every click as an activation click and WKWebView
                // never sees cat/balloon/chat pointer events.
                .accept_first_mouse(true)
                .visible(false)
                .build()?;
                platform::make_interactive_panel(&pet);
                position_pet_bottom_left(&pet);
                platform::show_over_fullscreen(&pet);
                platform::install_pet_input_probe(handle.clone(), &pet);

                let (mw, mh, mx, my) = active_monitor_bounds(&handle);
                let scrim = WebviewWindowBuilder::new(
                    app,
                    SCRIM_LABEL,
                    WebviewUrl::App("scrim.html".into()),
                )
                .title("stray scrim")
                .inner_size(mw, mh)
                .position(mx, my)
                .decorations(false)
                .transparent(true)
                .shadow(false)
                .resizable(false)
                .skip_taskbar(true)
                .visible(false)
                .build()?;
                platform::make_scrim(&scrim);
                platform::install_scrim_dismiss(handle.clone(), &scrim);
            }

            if capabilities.owns_tray_feed {
                tray::build(&handle, widget_on)?;
                overlay_visibility::install_probe(&handle);
                let bands = feed::Feed::spawn(handle.clone(), base_url);
                app.manage(feed::SharedBands(bands));
            }

            {
                use tauri_plugin_global_shortcut::GlobalShortcutExt;
                let gs = app.global_shortcut();
                let mut registered = Vec::new();
                if capabilities.owns_work_hotkey {
                    match gs.register(hk_work_s.as_str()) {
                        Ok(()) => registered.push(format!("{hk_work_s}=work")),
                        Err(err) => eprintln!("[shell] cannot register work hotkey: {err}"),
                    }
                }
                if capabilities.owns_island_hotkey {
                    match gs.register(hk_island_s.as_str()) {
                        Ok(()) => registered.push(format!("{hk_island_s}=island")),
                        Err(err) => eprintln!("[shell] cannot register island hotkey: {err}"),
                    }
                }
                if capabilities.owns_dash_hotkey {
                    match gs.register(hk_dash_s.as_str()) {
                        Ok(()) => registered.push(format!("{hk_dash_s}=board")),
                        Err(err) => eprintln!("[shell] cannot register board hotkey: {err}"),
                    }
                }
                if capabilities.owns_reload_hotkey {
                    match gs.register(hk_reload_s.as_str()) {
                        Ok(()) => registered.push(format!("{hk_reload_s}=reload")),
                        Err(err) => eprintln!("[shell] cannot register reload hotkey: {err}"),
                    }
                }
                eprintln!(
                    "[shell] role={} hotkeys: {}",
                    role.as_str(),
                    registered.join(", ")
                );
            }

            spawn_desktop_command_receiver(handle, desktop_commands);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building stray-desktop")
        .run(|app, event| {
            if let RunEvent::ExitRequested { .. } = event {
                shutdown_desktop_peer(app);
                if let Some(state) = app.try_state::<HostState>() {
                    if let Ok(mut h) = state.0.lock() {
                        h.shutdown();
                    }
                }
            }
        });
}

/// 把灵动岛水平居中、贴主显示器顶部(逻辑坐标,避开缩放/多屏歧义)。
fn center_island_top(win: &tauri::WebviewWindow, w_logical: f64) {
    if let Ok(Some(mon)) = win.primary_monitor() {
        let scale = mon.scale_factor();
        let mon_w = mon.size().width as f64 / scale;
        let mon_x = mon.position().x as f64 / scale;
        let mon_y = mon.position().y as f64 / scale;
        let x = mon_x + (mon_w - w_logical) / 2.0;
        let _ = win.set_position(LogicalPosition { x, y: mon_y + 1.0 });
    }
}

/// Keep the companion above ordinary/fullscreen apps without tying it to the
/// Board window. Coordinates are logical points and include monitor origin so
/// the placement remains correct when the primary display is not at (0, 0).
fn position_pet_bottom_left(win: &tauri::WebviewWindow) {
    if let Ok(Some(mon)) = win.primary_monitor() {
        let scale = mon.scale_factor();
        let x = mon.position().x as f64 / scale + 18.0;
        let y = mon.position().y as f64 / scale + mon.size().height as f64 / scale
            - PET_H
            - 24.0;
        let _ = win.set_position(LogicalPosition { x, y });
    }
}

/// 岛把它当前层级的内容尺寸报告上来 → 调窗大小并重新居中(只覆盖可见内容,
/// 避免大透明窗挡住下面 app 的点击)。
#[tauri::command]
fn island_resize(app: tauri::AppHandle, w: f64, h: f64) {
    if let Some(win) = app.get_webview_window(ISLAND_LABEL) {
        let w = w.max(120.0);
        let h = h.max(40.0);
        // 原生动画 resize(丝滑);默认顶部居中,小组件模式锚定 anchor 左上角。
        let anchor = app.try_state::<WidgetMode>().and_then(|s| {
            if s.on.load(std::sync::atomic::Ordering::Relaxed) {
                s.anchor.lock().ok().map(|g| *g)
            } else {
                None
            }
        });
        platform::island_set_frame(&win, w, h, h > 70.0, anchor);
    }
}

/// 岛向 Rust 要真实 serve 基址(岛是 Tauri App 页,location.origin=tauri://)。
#[tauri::command]
fn get_base_url(base: tauri::State<'_, BaseUrl>) -> String {
    base.0.clone()
}

fn sanitize(sid: &str) -> String {
    sid.chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect()
}

pub const WS_LABEL: &str = "worksurface";
pub const DOCK_LABEL: &str = "dock";
pub const SCRIM_LABEL: &str = "scrim";

/// Logical bounds of the display receiving keyboard input. Opt+1 is a keyboard
/// action, so on a multi-display setup it must follow the frontmost app's key
/// window. The pointer may legitimately remain parked on another display.
/// Finder has no meaningful key window, so desktop summons retain the pointer
/// fallback. `primary_monitor()` alone keeps stale laptop/external geometry.
fn active_monitor_bounds(app: &tauri::AppHandle) -> (f64, f64, f64, f64) {
    let cursor = app.cursor_position().ok();
    let monitors = app
        .get_webview_window(ISLAND_LABEL)
        .and_then(|w| w.available_monitors().ok())
        .unwrap_or_default();
    let frontmost_bundle = platform::frontmost_application_bundle_id();
    let keyboard_monitor = (frontmost_bundle.as_deref() != Some("com.apple.finder"))
        .then(platform::frontmost_screen_monitor_name)
        .flatten();
    let mon = keyboard_monitor
        .as_ref()
        .and_then(|name| monitors.iter().find(|m| m.name() == Some(name)))
        .or_else(|| {
            cursor.and_then(|p| {
                monitors.iter().find(|m| {
                    let o = m.position();
                    let s = m.size();
                    p.x >= o.x as f64
                        && p.x < (o.x as f64 + s.width as f64)
                        && p.y >= o.y as f64
                        && p.y < (o.y as f64 + s.height as f64)
                })
            })
        })
        .or_else(|| monitors.first());
    mon.map(|m| {
        let scale = m.scale_factor();
        (
            m.size().width as f64 / scale,
            m.size().height as f64 / scale,
            m.position().x as f64 / scale,
            m.position().y as f64 / scale,
        )
    })
    .unwrap_or((1440.0, 900.0, 0.0, 0.0))
}

/// The work-surface host paints the dim layer itself. Both native windows must
/// therefore cover the whole current display, including after moving between a
/// laptop and an external monitor.
fn fit_work_surface_to_active_monitor(app: &tauri::AppHandle) {
    let (w, h, x, y) = active_monitor_bounds(app);
    for label in [SCRIM_LABEL, WS_LABEL] {
        if let Some(win) = app.get_webview_window(label) {
            let _ = win.set_position(LogicalPosition { x, y });
            let _ = win.set_size(LogicalSize::new(w, h));
        }
    }
}

fn current_work_surface_origin(app: &tauri::AppHandle) -> Option<i32> {
    let board_focused = app
        .get_webview_window(tray::MAIN_LABEL)
        .and_then(|w| w.is_focused().ok())
        .unwrap_or(false);
    let frontmost_pid = platform::frontmost_application_pid().unwrap_or(0);
    let own_pid = std::process::id() as i32;
    work_surface_origin_pid(board_focused, frontmost_pid, own_pid)
}

fn work_surface_origin_pid(
    board_focused: bool,
    frontmost_pid: i32,
    own_pid: i32,
) -> Option<i32> {
    (!board_focused && frontmost_pid > 0 && frontmost_pid != own_pid)
        .then_some(frontmost_pid)
}

/// Return to the app displaced by an activating Opt-1 presentation only while
/// Stray still owns the foreground at the moment the user hides it. If the user
/// has moved to another app since opening Opt-1, that newer foreground choice
/// is authoritative and must never be overwritten by the stale origin.
fn work_surface_restore_pid(
    origin_pid: Option<i32>,
    presentation: WorkSurfacePresentation,
    frontmost_pid: i32,
    own_pid: i32,
) -> Option<i32> {
    (presentation.requires_active_app() && frontmost_pid == own_pid)
        .then_some(origin_pid)
        .flatten()
        .filter(|pid| *pid > 0 && *pid != own_pid)
}

fn work_surface_restore_pid_for_hide(
    restore_displaced_origin: bool,
    origin_pid: Option<i32>,
    presentation: WorkSurfacePresentation,
    frontmost_pid: i32,
    own_pid: i32,
) -> Option<i32> {
    if restore_displaced_origin {
        work_surface_restore_pid(origin_pid, presentation, frontmost_pid, own_pid)
    } else {
        None
    }
}

fn begin_work_surface_show(
    app: &tauri::AppHandle,
    presentation: WorkSurfacePresentation,
) -> u64 {
    let discovered_origin = current_work_surface_origin(app);
    let Some(controller) = app.try_state::<WorkSurfaceController>() else {
        return 0;
    };
    let Ok(mut state) = controller.0.lock() else {
        return 0;
    };
    let generation = state.begin_show(discovered_origin, presentation);
    eprintln!(
        "[shell] work surface generation={} hidden->showing origin_pid={:?} presentation={:?}",
        generation, state.origin_pid, state.presentation
    );
    generation
}

fn begin_work_surface_hide(
    app: &tauri::AppHandle,
    restore_displaced_origin: bool,
) -> Option<(u64, Option<i32>)> {
    let controller = app.try_state::<WorkSurfaceController>()?;
    let mut state = controller.0.lock().ok()?;
    let frontmost_pid = platform::frontmost_application_pid().unwrap_or(0);
    let own_pid = std::process::id() as i32;
    let restore_pid = work_surface_restore_pid_for_hide(
        restore_displaced_origin,
        state.origin_pid,
        state.presentation,
        frontmost_pid,
        own_pid,
    );
    let transition = state.begin_hide(restore_pid)?;
    eprintln!(
        "[shell] work surface generation={} visible->hiding origin_pid={:?} \
         frontmost_pid={} restore_pid={:?}",
        state.generation, state.origin_pid, frontmost_pid, restore_pid
    );
    Some(transition)
}

fn work_surface_lifecycle(app: &tauri::AppHandle) -> WorkSurfaceLifecycle {
    app.try_state::<WorkSurfaceController>()
        .and_then(|controller| controller.0.lock().ok().map(|state| *state))
        .unwrap_or(WorkSurfaceLifecycle {
            generation: 0,
            phase: WorkSurfacePhase::Hidden,
            origin_pid: None,
            presentation: WorkSurfacePresentation {
                regular: false,
                input_mode: WorkSurfaceInputMode::Activating,
            },
        })
}

fn work_surface_generation_is(
    app: &tauri::AppHandle,
    generation: u64,
    phases: &[WorkSurfacePhase],
) -> bool {
    let state = work_surface_lifecycle(app);
    state.generation == generation && phases.contains(&state.phase)
}

fn finish_work_surface_show(app: &tauri::AppHandle, generation: u64) -> bool {
    let Some(controller) = app.try_state::<WorkSurfaceController>() else {
        return false;
    };
    let Ok(mut state) = controller.0.lock() else {
        return false;
    };
    state.finish_show(generation)
}

fn finish_work_surface_hide(app: &tauri::AppHandle, generation: u64) -> bool {
    let Some(controller) = app.try_state::<WorkSurfaceController>() else {
        return false;
    };
    let Ok(mut state) = controller.0.lock() else {
        return false;
    };
    state.finish_hide(generation)
}

fn cancel_work_surface_show(app: &tauri::AppHandle, generation: u64) {
    let Some(controller) = app.try_state::<WorkSurfaceController>() else {
        return;
    };
    let Ok(mut state) = controller.0.lock() else {
        return;
    };
    if state.generation == generation && state.phase == WorkSurfacePhase::Showing {
        state.phase = WorkSurfacePhase::Hidden;
        state.origin_pid = None;
    }
}

/// 当前工作面的卡名/分带 —— 收起时给恢复胶囊显示用。
pub struct DockLabel(pub Mutex<(String, String)>);

/// 工作面收起 → 浮出胶囊(重定位以防显示器变了 + 浮全屏,和灵动岛同款集合行为)。
/// 显示前把当前卡名/分带 eval 进胶囊。
pub(crate) fn show_dock(app: &tauri::AppHandle) {
    // The persistent bottom restore capsule duplicated Option-1 and became
    // visual residue across Spaces. Keep this compatibility hook as a strict
    // hide so old call sites and upgrades cannot resurrect an existing dock.
    if let Some(d) = app.get_webview_window(DOCK_LABEL) {
        let _ = d.hide();
    }
}
fn hide_dock(app: &tauri::AppHandle) {
    if let Some(d) = app.get_webview_window(DOCK_LABEL) {
        let _ = d.hide();
    }
}

/// 灵动岛「左上角小组件模式」开关(配置,持久化到 app 配置目录的 desktop.json)。
/// anchor = 小组件左上角(逻辑坐标);resize 锚定它(不读窗口实时位置——借壳 NSPanel 的
/// set_position 是异步的,实时读会拿到旧值导致位置乱飘),拖动时由 Moved 监听更新它。
pub struct WidgetMode {
    pub on: std::sync::atomic::AtomicBool,
    pub anchor: Mutex<(f64, f64)>,
}

fn widget_cfg_path(app: &tauri::AppHandle) -> Option<std::path::PathBuf> {
    app.path().app_config_dir().ok().map(|d| d.join("desktop.json"))
}
fn load_widget_mode(app: &tauri::AppHandle) -> bool {
    widget_cfg_path(app)
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.get("widget").and_then(|b| b.as_bool()))
        .unwrap_or(false)
}
fn save_widget_mode(app: &tauri::AppHandle, on: bool) {
    if let Some(p) = widget_cfg_path(app) {
        if let Some(dir) = p.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let _ = std::fs::write(p, format!("{{\"widget\": {on}}}"));
    }
}
/// 把小组件锚到当前显示器左上角(留 18 边):重置 anchor + set_position。
fn position_island_widget(app: &tauri::AppHandle, win: &tauri::WebviewWindow) {
    if let Ok(Some(mon)) = win.primary_monitor() {
        let s = mon.scale_factor();
        let (ax, ay) = (mon.position().x as f64 / s + 18.0, mon.position().y as f64 / s + 18.0);
        if let Some(st) = app.try_state::<WidgetMode>() {
            if let Ok(mut g) = st.anchor.lock() {
                *g = (ax, ay);
            }
        }
        let _ = win.set_position(LogicalPosition { x: ax, y: ay });
    }
}
/// 应用/切换小组件模式:CSS 更透(body.widget)+ 可拖背景 + 左上角(关则回顶部居中)。
pub fn set_widget_mode(app: &tauri::AppHandle, on: bool) {
    if let Some(st) = app.try_state::<WidgetMode>() {
        st.on.store(on, std::sync::atomic::Ordering::Relaxed);
    }
    save_widget_mode(app, on);
    if let Some(win) = app.get_webview_window(ISLAND_LABEL) {
        let _ = win.eval(&format!("document.body&&document.body.classList.toggle('widget',{on})"));
        platform::set_island_movable(&win, on);
        if on {
            position_island_widget(app, &win);
        } else {
            center_island_top(&win, ISLAND_W0);
        }
    }
}
/// 岛页加载时读它,决定要不要加 body.widget(避免 setup 期 eval 早于 body 就绪)。
#[tauri::command]
fn get_widget_mode(app: tauri::AppHandle) -> bool {
    app.try_state::<WidgetMode>()
        .map(|s| s.on.load(std::sync::atomic::Ordering::Relaxed))
        .unwrap_or(false)
}
/// 岛上的切换按钮:顶部居中 ↔ 左上角浮动小组件 互切(和托盘勾选同一个 set_widget_mode)。
#[tauri::command]
fn toggle_widget_mode(app: tauri::AppHandle) {
    let cur = app
        .try_state::<WidgetMode>()
        .map(|s| s.on.load(std::sync::atomic::Ordering::Relaxed))
        .unwrap_or(false);
    set_widget_mode(&app, !cur);
}

/// 点岛上的卡 → 召唤工作面:一个**可激活 · 浮全屏 · 透明**的专用面板,载
/// 后台 pre-warm 一张卡的终端:点卡瞬间就 POST /api/terminal,把 `claude --resume` 的冷启
/// 提前到 webview/cockpit 还在加载时并行进行(fire-and-forget,不阻塞召唤)。serve 端对同一
/// sid 有复用判定 → 之后 cockpit 自己那次 POST 命中复用、秒回。sid 已 sanitize(仅 [\w-]),
/// 直接内嵌 JSON 安全。超时给足 claude 冷启时间。
fn prewarm_terminal(base: &str, sid: &str) {
    let url = format!("{base}/api/terminal");
    let body = format!("{{\"sid\":\"{sid}\"}}");
    std::thread::spawn(move || {
        let _ = ureq::post(&url)
            .timeout(Duration::from_secs(30))
            .set("Content-Type", "application/json")
            .send_string(&body);
    });
}

/// `cockpit#surface=<sid>`(surface 模式藏掉大看板,只留终端浮层 → 和 main 一模一样:
/// 浮动子卡家族[含合并按钮+git徽章]/中央终端/浮动资源+代码位置/底部缩略条)。单实例:
/// 已开则切卡。card/terminal 都进同一面(卡面信息在 cockpit 内)。
#[tauri::command]
fn open_work_surface(
    app: tauri::AppHandle,
    base: tauri::State<'_, BaseUrl>,
    sid: String,
    view: Option<String>,
    name: Option<String>,
    band: Option<String>,
) {
    if current_desktop_role(&app) == DesktopRole::Board {
        if let Err(err) = send_desktop_intent(
            &app,
            DesktopRole::Overlay,
            HostCommand::OpenWorkSurface {
                sid,
                view,
                name,
                band,
            },
        ) {
            eprintln!("[shell] {err}");
        }
        return;
    }
    open_work_surface_local(&app, &base.0, sid, view, name, band);
}

fn open_work_surface_local(
    app: &tauri::AppHandle,
    base: &str,
    sid: String,
    view: Option<String>,
    name: Option<String>,
    band: Option<String>,
) {
    let safe = sanitize(&sid);
    if safe.is_empty() {
        return;
    }
    // 首次创建工作面时并行 pre-warm 这张卡，让 ttyd + tmux 冷启与 WebView 加载重叠。
    // 已有工作面则不再由原生层重复 POST：其持久 iframe/registry 状态比 Rust 更清楚
    // 这张卡是否已连接，surfaceOpen 会直接切 tab，冷卡才显式打开。旧逻辑每次从看板点
    // 一个已经打开的终端也 prewarm，虽然服务端最终 reused，却制造了多余请求和“又在加载”
    // 的竞态观感。
    // chat/new-session callers already own a live ttyd; presenting that terminal
    // must not also run the normal card-resume prewarm path.  Card clicks and
    // Opt-1's first fallback keep the existing prewarm behaviour.
    let surface_exists = app.get_webview_window(WS_LABEL).is_some();
    if view.as_deref() != Some("existing") && !surface_exists {
        prewarm_terminal(base, &safe);
    }
    // Card clicks can also summon an already-created but currently hidden
    // surface. Preserve where this invocation came from before the native
    // input claim activates Stray; switching cards inside an already-visible
    // surface must not overwrite that origin.
    let proposed = work_surface_presentation(app);
    let (generation, presentation) = current_visible_work_surface(app)
        .unwrap_or_else(|| {
            let generation = begin_work_surface_show(app, proposed);
            (generation, proposed)
        });
    // 记下卡名/分带,收起时给恢复胶囊显示。
    if let Some(st) = app.try_state::<DockLabel>() {
        if let Ok(mut g) = st.0.lock() {
            *g = (
                name.filter(|s| !s.is_empty()).unwrap_or_else(|| "工作面".into()),
                band.unwrap_or_default(),
            );
        }
    }
    // 已存在 → 切卡 + 复位(从半隐恢复)+ 召回(单实例)
    if let Some(w) = app.get_webview_window(WS_LABEL) {
        let _ = w.eval(&format!(
            "location.hash='surface={safe}'; window.dispatchEvent(new HashChangeEvent('hashchange'));\
             document.body&&document.body.classList.remove('ws-peeked');\
             window.dispatchEvent(new Event('stray:foreground'));"
        ));
        present_work_surface(app, generation, presentation);
        hide_dock(app); // 工作面起来了,收掉恢复胶囊
        return;
    }
    // 首次 → 建面板,铺满主显示器(termmask 浮层 + 两侧浮动面板按视口居中,需大窗)。
    // 从已显示的灵动岛窗拿主显示器尺寸(刚建的隐藏窗 primary_monitor 可能为 None),
    // builder 里定好 inner_size+position(set_size 对借壳 NSPanel 的窗无效)。
    let (ww, wh, px, py) = active_monitor_bounds(app);
    let url = format!("{}/#surface={}", base, safe);
    let Ok(win) = WebviewWindowBuilder::new(
        app,
        WS_LABEL,
        WebviewUrl::External(url.parse().expect("valid surface url")),
    )
    .title("工作面")
    .decorations(false)
    .transparent(true)
    .shadow(false)
    // V3-light:整窗必须真的透明。只让中央终端和左右卡片自己拥有深色材质；若给整个
    // NSWindow 挂 HudWindow effect,四周本应透出 IDE 的空白会变成一整块灰色毛玻璃板。
    .skip_taskbar(true)
    .inner_size(ww, wh)
    .position(px, py)
    .visible(false)
    .build() else {
        cancel_work_surface_show(app, generation);
        return;
    };
    present_work_surface(app, generation, presentation);
    hide_dock(app); // 工作面起来了,收掉恢复胶囊
    // 关窗 = 隐藏(下次召唤复用,不重载 cockpit)。不能再用 Focused(false) 收起：WKWebView
    // 首次创建/切 key window 时会产生一次瞬时 focus false，旧逻辑会在 400ms 后把刚显示的
    // 工作面吃掉，表现为「看板点 terminal 后什么也没打开」。真正切换到另一个应用由
    // NSApplicationDidResignActive 处理；窗口内部焦点/通知抖动不应关闭工作面。
    let wapp = app.clone();
    win.on_window_event(move |e| {
        if let WindowEvent::CloseRequested { api, .. } = e {
            api.prevent_close();
            eprintln!("[shell] work surface hide requested by window close event");
            hide_work_surface(&wapp);
        }
    });
}

/// surface 模式里点「关闭」→ 隐藏工作面面板(壳命令)。
#[tauri::command]
fn close_work_surface(app: tauri::AppHandle) {
    eprintln!("[shell] work surface hide requested by web close command");
    hide_work_surface(&app);
}

/// 失焦 → 工作面收起:直接隐藏(不缩窗)。原本想缩成右下角胶囊,但这种透明无边框窗在
/// 多屏下死活不肯 resize(objc setFrame / Tauri set_size 都缩不动),会变成一大片暗块。
/// 隐藏不需要 resize、绝对可靠;点灵动岛的卡再召回(窗保持原尺寸,show 即复位)。
#[tauri::command]
fn peek_work_surface(app: tauri::AppHandle) {
    eprintln!("[shell] work surface hide requested by web peek command");
    hide_work_surface(&app);
    // 点工作面收起时,顺手把灵动岛收回 L1(点工作面是【本 app 内】事件,岛的 collapse
    // 全局监听只对【别的 app】触发 → 不会自己收,这里显式通知)。
    let _ = app.emit_to(ISLAND_LABEL, "island-collapse", ());
}

/// Hide the whole work-surface cluster atomically.  The inline resource is a
/// native child WebView, so DOM-only close paths cannot be trusted to remove it
/// or reset its visibility.  The scrim is hidden synchronously as well instead
/// of waiting for the visibility poll.
pub(crate) fn hide_work_surface(app: &tauri::AppHandle) {
    hide_work_surface_with_restore(app, true);
}

/// The user already selected another application, so hiding must never restore
/// the application that Opt-1 displaced when it was originally summoned.
pub(crate) fn hide_work_surface_after_deactivation(app: &tauri::AppHandle) {
    hide_work_surface_with_restore(app, false);
}

fn hide_work_surface_with_restore(app: &tauri::AppHandle, restore_displaced_origin: bool) {
    let Some((generation, return_to_pid)) =
        begin_work_surface_hide(app, restore_displaced_origin)
    else {
        return;
    };
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if !work_surface_generation_is(&handle, generation, &[WorkSurfacePhase::Hiding]) {
            eprintln!("[shell] ignore stale work surface hide generation={generation}");
            return;
        }
        if let Some(w) = handle.get_webview_window(WS_LABEL) {
            let _ = w.eval("window.hideNativeResource&&window.hideNativeResource()");
        }
        if let Some(child) = handle.get_webview(&resource_label(WS_LABEL)) {
            // Destroy, do not merely hide, the child WKWebView. A focused child
            // can keep its reclassified NSPanel ordered on screen even after
            // Tauri reports the parent hidden. Reader state will recreate it on
            // the next summon.
            let _ = child.close();
        }
        if let Some(w) = handle.get_webview_window(WS_LABEL) {
            let _ = w.hide();
            platform::order_out(&w);
        }
        if let Some(s) = handle.get_webview_window(SCRIM_LABEL) {
            let _ = s.hide();
            platform::order_out(&s);
        }
        if !finish_work_surface_hide(&handle, generation) {
            eprintln!("[shell] abort stale work surface hide completion generation={generation}");
            return;
        }
        if let Some(pid) = return_to_pid.filter(|pid| *pid > 0) {
            platform::restore_application(pid);
        }
        eprintln!("[shell] work surface generation={generation} hidden");
    });
}

pub(crate) fn work_surface_is_visible(app: &tauri::AppHandle) -> bool {
    matches!(
        work_surface_lifecycle(app).phase,
        WorkSurfacePhase::Showing | WorkSurfacePhase::Visible
    )
}

fn current_visible_work_surface(app: &tauri::AppHandle) -> Option<(u64, WorkSurfacePresentation)> {
    let state = work_surface_lifecycle(app);
    matches!(state.phase, WorkSurfacePhase::Showing | WorkSurfacePhase::Visible)
        .then_some((state.generation, state.presentation))
}

fn current_visible_work_surface_generation(app: &tauri::AppHandle) -> Option<u64> {
    current_visible_work_surface(app).map(|(generation, _)| generation)
}

fn emit_work_surface_input_ready(app: &tauri::AppHandle, generation: u64) {
    let _ = app.emit_to(
        WS_LABEL,
        "work-surface-input-ready",
        WorkSurfaceInputReady { generation },
    );
}

fn work_surface_needs_input_retry(
    native: &platform::WorkSurfaceNativeFocus,
    presentation: WorkSurfacePresentation,
) -> bool {
    // NSTextInputContext is created by WKWebView only *after* the matching
    // work-surface-input-ready event focuses xterm's hidden textarea. Treating
    // its absence as a reason to withhold that event deadlocked the exact path
    // that was supposed to create it (especially when another Stray window had
    // a fullscreen Space). Native readiness ends at active-app + key-window;
    // the web event owns the subsequent text-client binding. An activating
    // presentation additionally requires NSApplication ownership; a
    // non-activating panel deliberately requires only the key window.
    (presentation.requires_active_app() && !native.app_active) || !native.key_window
}

/// Changing NSApplicationActivationPolicy and activating over another app's
/// fullscreen Space are not atomic inside AppKit. If the immediate claim loses
/// that race, retry once after the policy transition settles. The generation
/// guard prevents a delayed retry from resurrecting a surface the user hid.
fn retry_work_surface_input(
    app: &tauri::AppHandle,
    generation: u64,
    presentation: WorkSurfacePresentation,
) {
    let delayed = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(90));
        let handle = delayed.clone();
        let _ = delayed.run_on_main_thread(move || {
            if !work_surface_generation_is(
                &handle,
                generation,
                &[WorkSurfacePhase::Showing, WorkSurfacePhase::Visible],
            ) {
                return;
            }
            let Some(surface) = handle.get_webview_window(WS_LABEL) else {
                return;
            };
            platform::make_float(&surface, presentation.nonactivating_panel());
            platform::ws_show(&surface);
            let native = platform::claim_work_surface_input(
                &surface,
                presentation.requires_active_app(),
            );
            eprintln!(
                "[shell] work surface generation={generation} input-retry {:?}",
                native
            );
            if !work_surface_needs_input_retry(&native, presentation) {
                emit_work_surface_input_ready(&handle, generation);
            }
        });
    });
}

fn present_work_surface(
    app: &tauri::AppHandle,
    generation: u64,
    presentation: WorkSurfacePresentation,
) {
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if !work_surface_generation_is(
            &handle,
            generation,
            &[WorkSurfacePhase::Showing, WorkSurfacePhase::Visible],
        ) {
            eprintln!("[shell] ignore stale work surface show generation={generation}");
            return;
        }
        // Split hosts have immutable process-wide activation policies. Only the
        // explicit combined rollback mode retains the legacy policy switch.
        if current_desktop_role(&handle) == DesktopRole::Combined {
            platform::set_activation_policy(presentation.regular);
        }
        fit_work_surface_to_active_monitor(&handle);
        if let Some(scrim) = handle.get_webview_window(SCRIM_LABEL) {
            let _ = scrim.show();
            platform::show_scrim(&scrim);
        }
        let Some(surface) = handle.get_webview_window(WS_LABEL) else {
            cancel_work_surface_show(&handle, generation);
            return;
        };
        platform::make_float(&surface, presentation.nonactivating_panel());
        let _ = surface.show();
        platform::ws_show(&surface);
        let native = platform::claim_work_surface_input(
            &surface,
            presentation.requires_active_app(),
        );
        let _ = finish_work_surface_show(&handle, generation);
        eprintln!(
            "[shell] work surface generation={generation} input-ready {:?}",
            native
        );
        if work_surface_needs_input_retry(&native, presentation) {
            retry_work_surface_input(&handle, generation, presentation);
        } else {
            emit_work_surface_input_ready(&handle, generation);
        }
    });
}

/// Restore the native window ordering invariant: external app < scrim < work
/// surface. Adding/focusing a child WKWebView can make AppKit reorder panels,
/// so resource open explicitly repairs the two parent layers.
fn reassert_work_surface_layers(app: &tauri::AppHandle) {
    // `open_resource_viewer` is an async command and is polled on a Tokio
    // worker. AppKit window ordering is main-thread-only and traps the whole
    // process (SIGTRAP: "Must only be used from the main thread") if the raw
    // objc shims below are called from that worker.
    let Some(generation) = current_visible_work_surface_generation(app) else {
        return;
    };
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        // A late resource-open completion must never resurrect a surface the
        // user has already dismissed via backdrop, close, or Option-1.
        if !work_surface_generation_is(
            &handle,
            generation,
            &[WorkSurfacePhase::Showing, WorkSurfacePhase::Visible],
        ) {
            return;
        }
        if let Some(s) = handle.get_webview_window(SCRIM_LABEL) {
            let _ = s.show();
            platform::show_scrim(&s);
        }
        if let Some(w) = handle.get_webview_window(WS_LABEL) {
            platform::ws_show(&w);
        }
    });
}

/// Web content calls this after installing its event listener, and again after
/// closing a native reader that owned first responder. The native transaction
/// is generation-guarded; the matching event performs exactly one xterm focus.
#[tauri::command]
fn request_work_surface_input(app: tauri::AppHandle) {
    let Some((generation, presentation)) = current_visible_work_surface(&app) else {
        return;
    };
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if !work_surface_generation_is(
            &handle,
            generation,
            &[WorkSurfacePhase::Showing, WorkSurfacePhase::Visible],
        ) {
            return;
        }
        let Some(surface) = handle.get_webview_window(WS_LABEL) else {
            return;
        };
        platform::make_float(&surface, presentation.nonactivating_panel());
        platform::ws_show(&surface);
        let native = platform::claim_work_surface_input(
            &surface,
            presentation.requires_active_app(),
        );
        eprintln!(
            "[shell] work surface generation={generation} input-reclaim {:?}",
            native
        );
        if work_surface_needs_input_retry(&native, presentation) {
            retry_work_surface_input(&handle, generation, presentation);
        } else {
            emit_work_surface_input_ready(&handle, generation);
        }
    });
}

#[tauri::command]
fn work_surface_focus_diagnostics(app: tauri::AppHandle) -> WorkSurfaceFocusDiagnostics {
    let state = work_surface_lifecycle(&app);
    let native = app
        .get_webview_window(WS_LABEL)
        .map(|surface| platform::work_surface_input_snapshot(&surface))
        .unwrap_or(platform::WorkSurfaceNativeFocus {
            activation_policy: -1,
            app_active: false,
            can_become_key: false,
            key_window: false,
            main_window: false,
            on_active_space: false,
            window_number: 0,
            frontmost_pid: 0,
            first_responder: "missing-window".into(),
            has_input_context: false,
            input_context_client: "missing-window".into(),
        });
    WorkSurfaceFocusDiagnostics {
        generation: state.generation,
        phase: state.phase,
        origin_pid: state.origin_pid,
        input_mode: state.presentation.input_mode,
        activation_policy: native.activation_policy,
        app_active: native.app_active,
        can_become_key: native.can_become_key,
        key_window: native.key_window,
        main_window: native.main_window,
        on_active_space: native.on_active_space,
        window_number: native.window_number,
        frontmost_pid: native.frontmost_pid,
        first_responder: native.first_responder,
        has_input_context: native.has_input_context,
        input_context_client: native.input_context_client,
    }
}

/// 手动窗口拖动 —— External URL 下 Tauri 不注入 data-tauri-drag-region,且 start_dragging() 异步调用
/// 在借壳非激活 NSPanel 上不灵。改成最稳的两段式:页面 pointerdown 调 drag_begin 记下窗当前左上角,
/// pointermove 把累计位移传进 drag_to → set_position(起点 + 位移)。set_position 在岛/工作面都验过可用。
pub struct DragOrigin(pub Mutex<(f64, f64)>);

#[tauri::command]
fn drag_begin(app: tauri::AppHandle, label: String) {
    if let Some(w) = app.get_webview_window(&label) {
        if let Ok(pos) = w.outer_position() {
            let s = w.scale_factor().unwrap_or(2.0);
            if let Some(st) = app.try_state::<DragOrigin>() {
                if let Ok(mut g) = st.0.lock() {
                    *g = (pos.x as f64 / s, pos.y as f64 / s);
                }
            }
        }
    }
}
#[tauri::command]
fn drag_to(app: tauri::AppHandle, label: String, dx: f64, dy: f64) {
    if let Some(w) = app.get_webview_window(&label) {
        let (ox, oy) = app
            .try_state::<DragOrigin>()
            .and_then(|s| s.0.lock().ok().map(|g| *g))
            .unwrap_or((0.0, 0.0));
        let _ = w.set_position(LogicalPosition { x: ox + dx, y: oy + dy });
    }
}

/// 呼出工作面(⌃⌥T / ⌘~ / L3 头部 ›_ 按钮):已存在就【原样召回】(保持上次的卡/位置/状态,不切卡);
/// 从没开过才用兜底卡(岛报上来的最该处理那张)开一次。
#[tauri::command]
fn summon_work_surface(
    app: tauri::AppHandle,
    base: tauri::State<'_, BaseUrl>,
    sid: String,
    name: Option<String>,
    band: Option<String>,
) {
    if let Some(w) = app.get_webview_window(WS_LABEL) {
        // It may have been hidden while another view opened/closed terminals.
        // Pull serve's single source of truth before ⌥1 shows the old panel.
        let _ = w.eval("window.syncOpenTerminals&&window.syncOpenTerminals()");
        if work_surface_is_visible(&app) {
            // 再按一次 = 隐藏(收起 → 收灵动岛 + 浮出恢复胶囊)
            eprintln!("[shell] work surface hide requested by summon toggle");
            hide_work_surface(&app);
            let _ = app.emit_to(ISLAND_LABEL, "island-collapse", ());
            show_dock(&app);
        } else {
            let presentation = work_surface_presentation(&app);
            let generation = begin_work_surface_show(&app, presentation);
            let _ = w.eval("setTimeout(()=>{if(typeof currentReaderCard==='function'&&typeof renderReader==='function')renderReader(currentReaderCard())},0)");
            present_work_surface(&app, generation, presentation);
            hide_dock(&app);
        }
    } else if !sanitize(&sid).is_empty() {
        open_work_surface(app, base, sid, None, name, band);
    }
}

/// 用系统默认浏览器打开外部链接。Tauri webview 不会把 `<a target=_blank>` 转交系统浏览器
/// (点了没反应),cockpit 在壳里时拦截 http(s) 链接的点击走这里。只放行 http/https(挡掉
/// file:// 或任意 scheme);`open` 把 url 当单参传,无 shell 注入。
#[tauri::command]
fn open_external(url: String) {
    let low = url.to_ascii_lowercase();
    if !(low.starts_with("http://") || low.starts_with("https://")) {
        return;
    }
    #[cfg(target_os = "macos")]
    let _ = std::process::Command::new("open").arg(&url).spawn();
}

/// 把远程资料作为原生子 WebView 嵌进调用方工作面的中央 reader。它在视觉上属于
/// 工作面，但不是跨站 iframe，所以企业 SSO 仍处在顶层浏览上下文。每个工作面只保留
/// 一个子 WebView，连续切 MR 只 navigate，不创建窗口或系统浏览器 tab。
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct BrowserCookie {
    name: String,
    value: String,
    domain: Option<String>,
    path: Option<String>,
    secure: Option<bool>,
    http_only: Option<bool>,
}

fn apply_browser_cookies(webview: &tauri::Webview, cookies: Vec<BrowserCookie>) {
    for c in cookies {
        if c.name.is_empty() { continue; }
        let mut b = tauri::webview::Cookie::build((c.name, c.value));
        if let Some(domain) = c.domain.filter(|v| !v.is_empty()) { b = b.domain(domain); }
        if let Some(path) = c.path.filter(|v| !v.is_empty()) { b = b.path(path); }
        if let Some(secure) = c.secure { b = b.secure(secure); }
        if let Some(http_only) = c.http_only { b = b.http_only(http_only); }
        let _ = webview.set_cookie(b.build());
    }
}

#[tauri::command]
async fn open_resource_viewer(
    app: tauri::AppHandle,
    webview: tauri::Webview,
    epochs: tauri::State<'_, ResourceViewerEpoch>,
    url: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    request_id: u64,
    cookies: Option<Vec<BrowserCookie>>,
) -> Result<(), String> {
    if !role_owns_resource_viewer(current_desktop_role(&app)) {
        return Err("resource viewer is owned by the overlay desktop host".into());
    }
    let is_work_surface = webview.window().label() == WS_LABEL;
    if is_work_surface && !work_surface_is_visible(&app) {
        return Err("work surface was dismissed".into());
    }
    let parsed = resource_url(&url).ok_or_else(|| "only http(s) resources are allowed".to_string())?;
    let label = resource_label(webview.window().label());
    let mut epoch_map = epochs.0.lock().map_err(|_| "resource epoch lock poisoned".to_string())?;
    let current = epoch_map.entry(label.clone()).or_insert(0);
    if request_id < *current { return Ok(()); }
    *current = request_id;
    let pos = LogicalPosition::new(x.max(0.0), y.max(0.0));
    let size = LogicalSize::new(width.max(1.0), height.max(1.0));
    if let Some(child) = app.get_webview(&label) {
        apply_browser_cookies(&child, cookies.unwrap_or_default());
        child.navigate(parsed).map_err(|e| e.to_string())?;
        child.set_position(pos).map_err(|e| e.to_string())?;
        child.set_size(size).map_err(|e| e.to_string())?;
        if is_work_surface && !work_surface_is_visible(&app) {
            let _ = child.hide();
            return Err("work surface was dismissed".into());
        }
        child.show().map_err(|e| e.to_string())?;
        reassert_work_surface_layers(&app);
        return Ok(());
    }

    let child = webview
        .window()
        .add_child(WebviewBuilder::new(label, WebviewUrl::External("about:blank".parse().unwrap())), pos, size)
        .map_err(|e| e.to_string())?;
    apply_browser_cookies(&child, cookies.unwrap_or_default());
    child.navigate(parsed).map_err(|e| e.to_string())?;
    if is_work_surface && !work_surface_is_visible(&app) {
        let _ = child.hide();
        return Err("work surface was dismissed".into());
    }
    reassert_work_surface_layers(&app);
    Ok(())
}

#[tauri::command]
fn position_resource_viewer(
    app: tauri::AppHandle,
    webview: tauri::Webview,
    epochs: tauri::State<'_, ResourceViewerEpoch>,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    request_id: u64,
) -> Result<(), String> {
    let label = resource_label(webview.window().label());
    let epoch_map = epochs.0.lock().map_err(|_| "resource epoch lock poisoned".to_string())?;
    if epoch_map.get(&label).copied().unwrap_or(0) != request_id { return Ok(()); }
    if let Some(child) = app.get_webview(&label) {
        child
            .set_position(LogicalPosition::new(x.max(0.0), y.max(0.0)))
            .map_err(|e| e.to_string())?;
        child
            .set_size(LogicalSize::new(width.max(1.0), height.max(1.0)))
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn hide_resource_viewer(app: tauri::AppHandle, webview: tauri::Webview, epochs: tauri::State<'_, ResourceViewerEpoch>, request_id: u64) -> Result<(), String> {
    let label = resource_label(webview.window().label());
    let mut epoch_map = epochs.0.lock().map_err(|_| "resource epoch lock poisoned".to_string())?;
    let current = epoch_map.entry(label.clone()).or_insert(0);
    if request_id < *current { return Ok(()); }
    *current = request_id;
    if let Some(child) = app.get_webview(&label) {
        child.hide().map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn resource_label(window_label: &str) -> String {
    format!("{RESOURCE_LABEL}-{window_label}")
}

fn resource_url(raw: &str) -> Option<tauri::Url> {
    let url: tauri::Url = raw.parse().ok()?;
    matches!(url.scheme(), "http" | "https").then_some(url)
}

fn role_owns_resource_viewer(role: DesktopRole) -> bool {
    role.capabilities().owns_overlay
}

fn role_uses_dashboard_html_drag_drop(role: DesktopRole) -> bool {
    matches!(role, DesktopRole::Board | DesktopRole::Combined)
}

/// 切 app 激活策略。true=Regular(大看板 = 普通主应用窗:Dock 图标 + Cmd+Tab + 原生全屏,
/// 不浮在别人全屏上);false=Accessory(工作面浮到外部 app 全屏之上 + 成 key 打字不跳桌面)。
/// 灵动岛是非激活面板 + canJoinAllSpaces,浮全屏与策略无关,两态下都常驻。
///
/// **同步执行**(命令上下文在主线程):必须在 show/focus 前切,否则 show
/// 那刻策略还没变、看板拉不到前台(⌥3 切不过去的旧 bug)。
///
/// 【只由显式召唤动作调用,绝不挂 Focused/Resized 窗口事件】—— 那会在全屏 Space 间纯划动时
/// 被误触发、且 is_fullscreen() 切换瞬间返回错值,把看板误降 Accessory 踢出全屏(踩过两版)。
fn set_policy(regular: bool) {
    platform::set_activation_policy(regular);
}

/// 召唤工作面时该用哪种策略:
/// - **看板当前聚焦 → 保持 Regular**，Opt-1 作为同一 app 的辅助面板出现。
/// - **后台看板仍是原生全屏 → 保持 Regular**。无论前台是 Finder 还是其他
///   应用，把整个 app 从 Regular 降成 Accessory 都会让 WindowServer 把主窗
///   从独立 fullscreen Space 搬回普通 Space；此时 `is_fullscreen()` /
///   AXFullScreen 仍可能返回 true，不能据此误判全屏仍被保留。
/// - **看板不是全屏且其他应用在前台 → Accessory**，保持普通工作面的跨
///   fullscreen 浮层语义。
///
/// macOS 的输入法 text client 归属取决于具体窗口模式。普通工作面必须由
/// `claim_work_surface_input` 激活 Stray 并取得 key window；后台全屏看板场景
/// 则必须保持 app Regular，并由 non-activating NSPanel 只取得 key window，
/// 否则激活整个 Stray 会切回看板自己的 fullscreen Space。
/// Accessory 只在用户显式召唤工作面且没有后台 fullscreen 看板时切换；
/// 看板窗口本身不 hide、不 toggleFullscreen。工作面 NSPanel 的
/// CanJoinAllSpaces + FullScreenAuxiliary 负责落入当前外部 fullscreen Space，
/// 不能再用破坏看板 Space 的全局策略切换代替窗口级行为。
///
/// 这里只在用户显式召唤工作面时读取状态,不在 Fullscreen/Focused 窗口事件的切换瞬间读取;
/// 后者会拿到过渡态假值,是之前两版掉全屏 bug 的来源。
fn work_surface_presentation(app: &tauri::AppHandle) -> WorkSurfacePresentation {
    if current_desktop_role(app) == DesktopRole::Overlay {
        return WorkSurfacePresentation {
            regular: false,
            input_mode: WorkSurfaceInputMode::Activating,
        };
    }
    let Some(board) = app.get_webview_window(tray::MAIN_LABEL) else {
        return WorkSurfacePresentation {
            regular: false,
            input_mode: WorkSurfaceInputMode::Activating,
        };
    };
    let focused = board.is_focused().unwrap_or(false);
    let fullscreen = board.is_fullscreen().unwrap_or(false);
    let frontmost_bundle = platform::frontmost_application_bundle_id();
    let presentation = dashboard_work_surface_presentation(focused, fullscreen);
    eprintln!(
        "[shell] work-surface policy: focused={focused} fullscreen={fullscreen} \
         origin={} -> {:?}",
        frontmost_bundle.as_deref().unwrap_or("unknown"),
        presentation
    );
    presentation
}

fn dashboard_work_surface_presentation(
    focused: bool,
    fullscreen: bool,
) -> WorkSurfacePresentation {
    WorkSurfacePresentation {
        regular: focused || fullscreen,
        // A background fullscreen dashboard must keep the application Regular
        // so WindowServer leaves its dedicated Space intact.  The work surface
        // therefore claims key input as a non-activating NSPanel: this is the
        // window-level escape hatch for both Finder's desktop and another
        // application's fullscreen Space.  Activating Stray here would select
        // the dashboard's Space instead of the panel the user just summoned.
        input_mode: if fullscreen && !focused {
            WorkSurfaceInputMode::NonActivating
        } else {
            WorkSurfaceInputMode::Activating
        },
    }
}

#[cfg(test)]
mod resource_viewer_tests {
    use super::{
        resource_url, role_owns_resource_viewer, role_uses_dashboard_html_drag_drop,
    };
    use crate::desktop_role::DesktopRole;

    #[test]
    fn accepts_web_resources_only() {
        assert!(resource_url("https://code.example/mr/1").is_some());
        assert!(resource_url("http://127.0.0.1:9876/").is_some());
        assert!(resource_url("file:///tmp/secret").is_none());
        assert!(resource_url("javascript:alert(1)").is_none());
    }

    #[test]
    fn reader_can_only_be_created_by_the_overlay_owner() {
        assert!(role_owns_resource_viewer(DesktopRole::Overlay));
        assert!(role_owns_resource_viewer(DesktopRole::Combined));
        assert!(!role_owns_resource_viewer(DesktopRole::Board));
    }

    #[test]
    fn dashboard_leaves_native_drag_callbacks_to_webkit() {
        assert!(role_uses_dashboard_html_drag_drop(DesktopRole::Board));
        assert!(role_uses_dashboard_html_drag_drop(DesktopRole::Combined));
        assert!(!role_uses_dashboard_html_drag_drop(DesktopRole::Overlay));
    }
}

/// 灵动岛把它算好的顶层卡 band 计数推给托盘 —— 托盘计数从此以岛为准(富规则 + 子卡上卷),
/// 和菜单栏、看板对得上。首次调用即接管(置位 TrayFromIsland),feed 的简易 aggregate 让位。
#[tauri::command]
fn sync_tray(
    app: tauri::AppHandle,
    needs: u32,
    running: u32,
    idle: u32,
) {
    let Some(owner) = app.try_state::<TrayFromIsland>() else {
        return;
    };
    let Some(shared) = app.try_state::<feed::SharedBands>() else {
        return;
    };
    owner.0.store(true, std::sync::atomic::Ordering::Relaxed);
    // 更新共享的托盘计数,算好 tone 应用到托盘图标 + 标题。
    let state = {
        let mut g = match shared.0.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        g.needs = needs;
        g.running = running;
        g.idle = idle;
        g.clone()
    };
    tray::apply_state(&app, &state);
}

/// 点恢复胶囊 → 把收起的工作面召回(显示 + 复位 + 成 key 可打字)+ 收掉胶囊。
#[tauri::command]
fn restore_work_surface(app: tauri::AppHandle) {
    if let Some(w) = app.get_webview_window(WS_LABEL) {
        let presentation = work_surface_presentation(&app);
        let generation = begin_work_surface_show(&app, presentation);
        let _ = w.eval("window.dispatchEvent(new Event('stray:foreground'));setTimeout(()=>{if(typeof currentReaderCard==='function'&&typeof renderReader==='function')renderReader(currentReaderCard())},0)");
        present_work_surface(&app, generation, presentation);
    }
    hide_dock(&app);
}

/// 召唤 cockpit 大看板(③层,board 态)。
/// - 带 sid(点卡片 ▦ 定位)→ 永远显示 + 滚动高亮那张卡。
/// - 无 sid(⌥3 / 托盘菜单 / 头部 ▦)→ **toggle**:已在前台(可见且有焦点)就隐藏、
///   返回上一个界面;否则显示 + 聚焦(回全局看板)。
#[tauri::command]
fn open_dashboard(app: tauri::AppHandle, sid: Option<String>) {
    request_dashboard(&app, sid);
}

fn open_dashboard_local(app: &tauri::AppHandle, sid: Option<String>) {
    let Some(w) = app.get_webview_window(tray::MAIN_LABEL) else {
        return;
    };
    let combined = current_desktop_role(app) == DesktopRole::Combined;
    // 三视图闭环:点灵动岛的卡名 → 大看板定位到那张卡(focus=<sid> → cockpit 滚动高亮)。
    if let Some(safe) = sid.map(|s| sanitize(&s)).filter(|s| !s.is_empty()) {
        if combined {
            set_policy(true);
        }
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        let _ = w.eval(&format!(
            "location.hash='focus={safe}'; window.dispatchEvent(new HashChangeEvent('hashchange'));\
             window.dispatchEvent(new Event('stray:foreground'));"
        ));
        return;
    }
    // 无 sid = toggle:已在前台 → 隐藏返回;否则召唤到前台。
    let front = w.is_visible().unwrap_or(false) && w.is_focused().unwrap_or(false);
    if front {
        // 原生全屏的看板【绝不 hide】—— 隐藏一个全屏窗会强制退出它的 Space,表现为「按 ⌥3
        // 就自行退出全屏」(用户 2026-07-14)。⌥3 对齐 cmd+tab 语义:已经站在看板上就待着、
        // 什么都不做;只有【非全屏】(普通窗)才保留「再按一下隐藏返回上一个 app」的 toggle。
        // is_fullscreen() 在这里可靠:是用户主动按 ⌥3 时同步读的,不是全屏切换瞬间的窗口事件
        // (那种才会返回错值,见主窗注释)。
        if w.is_fullscreen().unwrap_or(false) {
            let _ = w.eval("window.dispatchEvent(new Event('stray:foreground'));");
            return;
        }
        let _ = w.hide(); // 隐藏 → macOS 切回上一个 Space/app
        if combined {
            set_policy(false);
        }
    } else {
        if combined {
            set_policy(true);
        }
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        let _ = w.eval("if(location.hash){location.hash='';}window.dispatchEvent(new Event('stray:foreground'));");
    }
}

#[cfg(test)]
mod policy_tests {
    use super::{
        dashboard_work_surface_presentation, work_surface_needs_input_retry,
        work_surface_origin_pid, work_surface_restore_pid, work_surface_restore_pid_for_hide,
        WorkSurfaceInputMode, WorkSurfaceLifecycle, WorkSurfacePhase, WorkSurfacePresentation,
    };

    fn activating_presentation(regular: bool) -> WorkSurfacePresentation {
        WorkSurfacePresentation {
            regular,
            input_mode: WorkSurfaceInputMode::Activating,
        }
    }

    fn hidden_lifecycle() -> WorkSurfaceLifecycle {
        WorkSurfaceLifecycle {
            generation: 0,
            phase: WorkSurfacePhase::Hidden,
            origin_pid: None,
            presentation: activating_presentation(false),
        }
    }

    #[test]
    fn presentation_separates_app_policy_from_background_fullscreen_input() {
        assert_eq!(
            dashboard_work_surface_presentation(false, true),
            WorkSurfacePresentation {
                regular: true,
                input_mode: WorkSurfaceInputMode::NonActivating,
            }
        );
        assert_eq!(
            dashboard_work_surface_presentation(true, false),
            activating_presentation(true)
        );
        assert_eq!(
            dashboard_work_surface_presentation(false, false),
            activating_presentation(false)
        );
    }

    #[test]
    fn native_focus_retry_is_required_when_activation_or_key_window_claim_loses() {
        let healthy = crate::platform::WorkSurfaceNativeFocus {
            activation_policy: 1,
            app_active: true,
            can_become_key: true,
            key_window: true,
            main_window: true,
            on_active_space: true,
            window_number: 41,
            frontmost_pid: std::process::id() as i32,
            first_responder: "webview".into(),
            has_input_context: true,
            input_context_client: "webview".into(),
        };
        let activating = activating_presentation(true);
        let nonactivating = WorkSurfacePresentation {
            regular: true,
            input_mode: WorkSurfaceInputMode::NonActivating,
        };
        assert!(!work_surface_needs_input_retry(&healthy, activating));
        assert!(work_surface_needs_input_retry(
            &crate::platform::WorkSurfaceNativeFocus {
                app_active: false,
                ..healthy.clone()
            },
            activating,
        ));
        assert!(!work_surface_needs_input_retry(
            &crate::platform::WorkSurfaceNativeFocus {
                app_active: false,
                ..healthy.clone()
            },
            nonactivating,
        ));
        assert!(work_surface_needs_input_retry(
            &crate::platform::WorkSurfaceNativeFocus {
                key_window: false,
                ..healthy.clone()
            },
            nonactivating,
        ));
        // The web-side input-ready event creates WKWebView's text context, so
        // context absence before that event must not suppress the event.
        assert!(!work_surface_needs_input_retry(
            &crate::platform::WorkSurfaceNativeFocus {
                has_input_context: false,
                ..healthy
            },
            activating,
        ));
    }

    #[test]
    fn work_surface_remembers_the_exact_external_frontmost_application() {
        assert_eq!(work_surface_origin_pid(false, 4242, 9000), Some(4242));
        assert_eq!(work_surface_origin_pid(true, 4242, 9000), None);
        assert_eq!(work_surface_origin_pid(false, 9000, 9000), None);
        assert_eq!(work_surface_origin_pid(false, 0, 9000), None);
    }

    #[test]
    fn stale_hide_cannot_complete_after_a_new_show_generation() {
        let mut state = hidden_lifecycle();
        let first_show = state.begin_show(Some(4242), activating_presentation(false));
        assert!(state.finish_show(first_show));
        let (old_hide, _) = state
            .begin_hide(Some(4242))
            .expect("visible surface hides");
        let new_show = state.begin_show(None, activating_presentation(false));

        assert!(new_show > old_hide);
        assert!(!state.finish_hide(old_hide));
        assert_eq!(state.phase, WorkSurfacePhase::Showing);
        assert_eq!(state.origin_pid, Some(4242));
        assert!(state.finish_show(new_show));
        assert_eq!(state.phase, WorkSurfacePhase::Visible);
    }

    #[test]
    fn repeated_show_and_hide_are_idempotent_within_one_generation() {
        let mut state = hidden_lifecycle();
        let presentation = activating_presentation(false);
        let show = state.begin_show(Some(77), presentation);
        assert_eq!(state.begin_show(Some(88), presentation), show);
        assert_eq!(state.origin_pid, Some(77));
        assert!(state.finish_show(show));
        assert_eq!(state.begin_show(Some(99), presentation), show);

        let hide = state.begin_hide(Some(77)).expect("first hide");
        assert!(state.begin_hide(Some(77)).is_none());
        assert!(state.finish_hide(hide.0));
        assert_eq!(state.phase, WorkSurfacePhase::Hidden);
        assert_eq!(state.origin_pid, None);
    }

    #[test]
    fn hide_restores_only_the_origin_displaced_by_this_surface() {
        let own_pid = 9000;
        let activating = activating_presentation(true);
        let nonactivating = WorkSurfacePresentation {
            regular: true,
            input_mode: WorkSurfaceInputMode::NonActivating,
        };

        assert_eq!(
            work_surface_restore_pid(Some(4242), activating, own_pid, own_pid),
            Some(4242)
        );
        assert_eq!(
            work_surface_restore_pid(Some(4242), activating, 5151, own_pid),
            None,
            "a newer external foreground app wins over the stale origin"
        );
        assert_eq!(
            work_surface_restore_pid(Some(4242), nonactivating, 4242, own_pid),
            None,
            "a non-activating panel never displaced the origin"
        );
        assert_eq!(
            work_surface_restore_pid(None, activating, own_pid, own_pid),
            None
        );
        assert_eq!(
            work_surface_restore_pid_for_hide(false, Some(4242), activating, own_pid, own_pid),
            None,
            "application deactivation must not steal focus back from Cmd-Tab"
        );
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn desktop_instance_lock_is_exclusive_and_released_on_drop() {
        let path = std::env::temp_dir().join(format!(
            "claude-stray-desktop-test-{}-{}.lock",
            std::process::id(),
            std::thread::current().name().unwrap_or("lock")
        ));
        let first = crate::desktop_role::lock_desktop_instance(&path).expect("first lock");
        assert!(crate::desktop_role::lock_desktop_instance(&path).is_err());
        drop(first);
        let _again =
            crate::desktop_role::lock_desktop_instance(&path).expect("lock after drop");
        let _ = std::fs::remove_file(path);
    }
}
