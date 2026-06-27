//! claude-stray Mac 桌面壳 (DD-044 · 切片 2 · 注意力优先).
//!
//! 三层模型(见 docs/design/DD-044-desktop-interaction.md):
//!   ① 灵动岛 [`island`]  —— 常驻雷达,透明非激活 NSPanel,顶部居中,浮全屏。
//!   ② 工作面            —— 点击召唤,复用 cockpit 聚焦单卡(主窗)。
//!   ③ cockpit 大看板    —— 按需召唤(主窗 board 态)。
//! 模块:[`bands`] 纯聚合 · [`host`] 托管 serve · [`feed`] 驱动托盘 · [`tray`] 菜单栏 · [`platform`] objc。

pub mod bands;
pub mod feed;
pub mod host;
pub mod platform;
pub mod tray;

use std::sync::Mutex;
use std::time::Duration;
use tauri::{Emitter, LogicalPosition, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

struct HostState(Mutex<host::Host>);
/// 托管 serve 的 loopback 基址,给 get_base_url / 工作面用。
struct BaseUrl(String);

pub const ISLAND_LABEL: &str = "island";
/// 灵动岛 L1 初始尺寸(逻辑 px);L2/L3 由 island_resize 报告内容尺寸后调整。
const ISLAND_W0: f64 = 240.0;
const ISLAND_H0: f64 = 54.0;

/// 全局热键(常驻):⌃⌥Space 切 L3 脑图;⌃⌥T 召唤置顶等你卡工作面。
/// 用 Ctrl+Alt 而非裸 ⌥Space,避免和文本输入的不间断空格冲突。
const HK_L3: &str = "Control+Alt+Space";
const HK_TOP: &str = "Control+Alt+KeyT";

pub fn run() {
    use tauri_plugin_global_shortcut::ShortcutState;
    let hk_l3: tauri_plugin_global_shortcut::Shortcut = HK_L3.parse().expect("valid HK_L3");
    let hk_top: tauri_plugin_global_shortcut::Shortcut = HK_TOP.parse().expect("valid HK_TOP");

    tauri::Builder::default()
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed {
                        return;
                    }
                    if shortcut == &hk_l3 {
                        let _ = app.emit_to(ISLAND_LABEL, "island-toggle-l3", ());
                    } else if shortcut == &hk_top {
                        let _ = app.emit_to(ISLAND_LABEL, "island-open-top", ());
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            get_base_url,
            island_resize,
            open_work_surface,
            open_bare_terminal,
            open_dashboard,
            feed::get_bands,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();

            // 1. 托管 serve,等健康。
            let host = host::Host::start()?;
            let base_url = host.base_url().to_string();
            if !host.wait_healthy(Duration::from_secs(20)) {
                eprintln!("[shell] serve at {base_url} not healthy in 20s — UI may show errors.");
            }
            app.manage(HostState(Mutex::new(host)));
            app.manage(BaseUrl(base_url.clone()));

            // 2. 主窗 = cockpit(工作面 ② + 大看板 ③ 共用),模型 A 下**启动即隐**,按需召唤。
            let main = WebviewWindowBuilder::new(
                app,
                tray::MAIN_LABEL,
                WebviewUrl::External(base_url.parse().expect("valid serve url")),
            )
            .title("claude-stray")
            .inner_size(1180.0, 800.0)
            .min_inner_size(720.0, 480.0)
            .visible(false)
            .build()?;
            // 关主窗 = 隐藏(岛/宿主继续);⌘Q 才真退出。
            let main_for_close = main.clone();
            main.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = main_for_close.hide();
                }
            });

            // 3. 灵动岛 —— 常驻透明非激活 NSPanel,顶部居中,浮全屏。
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
            platform::make_panel(&island); // 非激活面板 + 浮全屏集合行为
            center_island_top(&island, ISLAND_W0);
            platform::show_over_fullscreen(&island);
            // 点岛外任意处 → 岛收回 L1(岛是后台面板,无 focus/blur,靠全局监听)。
            platform::install_island_collapse(handle.clone());
            // 鼠标移上岛 → 展开 L2(全局 mouseMoved 追踪,后台面板自身 webview 追不到)。
            platform::install_island_hover(handle.clone());

            // 4. 托盘(L0 字形)+ feed 驱动标题。左键 → 切 L3;右键 → 菜单。
            tray::build(&handle)?;
            let bands = feed::Feed::spawn(handle.clone(), base_url);
            app.manage(feed::SharedBands(bands));

            // 5. 注册常驻热键。
            {
                use tauri_plugin_global_shortcut::GlobalShortcutExt;
                let gs = app.global_shortcut();
                let _ = gs.register(HK_L3);
                let _ = gs.register(HK_TOP);
                eprintln!("[shell] hotkeys: {HK_L3} → L3 脑图, {HK_TOP} → 置顶卡工作面");
            }

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building stray-desktop")
        .run(|app, event| {
            if let RunEvent::ExitRequested { .. } = event {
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

/// 岛把它当前层级的内容尺寸报告上来 → 调窗大小并重新居中(只覆盖可见内容,
/// 避免大透明窗挡住下面 app 的点击)。
#[tauri::command]
fn island_resize(app: tauri::AppHandle, w: f64, h: f64) {
    if let Some(win) = app.get_webview_window(ISLAND_LABEL) {
        let w = w.max(120.0);
        let h = h.max(40.0);
        // 原生动画 resize+居中(丝滑);展开时成 key 让行 :hover 生效。
        platform::island_set_frame(&win, w, h, h > 70.0);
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

/// 点岛上的卡 → 召唤工作面:复用主窗 cockpit 聚焦单卡。
/// view=card → #focus(卡面);view=terminal → #term(终端)。单实例(就是主窗)。
#[tauri::command]
fn open_work_surface(app: tauri::AppHandle, sid: String, view: Option<String>) {
    let Some(w) = app.get_webview_window(tray::MAIN_LABEL) else {
        return;
    };
    let _ = w.show();
    let _ = w.unminimize();
    let _ = w.set_focus();
    let safe = sanitize(&sid);
    if safe.is_empty() {
        return;
    }
    let hash = match view.as_deref() {
        Some("terminal") => format!("term={safe}"),
        _ => format!("focus={safe}"),
    };
    let js = format!(
        "location.hash='{hash}'; window.dispatchEvent(new HashChangeEvent('hashchange'));"
    );
    let _ = w.eval(&js);
}

/// 岛上卡的终端图标 → 召唤「裸终端」:把该卡的 ttyd 开成一个非激活、浮全屏的
/// 浮窗,点进去即可打字(不激活 app、不跳出你的全屏)—— P0 spike 已验证非激活面板
/// 成 key 后 webview 能收键盘。单实例(切卡换内容)。
#[tauri::command]
fn open_bare_terminal(app: tauri::AppHandle, base: tauri::State<'_, BaseUrl>, sid: String) {
    let safe = sanitize(&sid);
    if safe.is_empty() {
        return;
    }
    let label = format!("bareterm-{safe}");
    if let Some(w) = app.get_webview_window(&label) {
        let _ = w.show();
        platform::show_over_fullscreen(&w);
        return;
    }
    let app2 = app.clone();
    let api = format!("{}/api/terminal", base.0);
    let full_base = base.0.clone();
    std::thread::spawn(move || {
        let url = ureq::post(&api)
            .send_json(serde_json::json!({ "sid": safe }))
            .ok()
            .and_then(|r| r.into_json::<serde_json::Value>().ok())
            .and_then(|j| j.get("url").and_then(|u| u.as_str().map(str::to_string)));
        let Some(path) = url else {
            eprintln!("[shell] open_bare_terminal: no terminal url for {safe}");
            return;
        };
        let full = format!("{}{}", full_base, path);
        let app3 = app2.clone();
        let _ = app2.run_on_main_thread(move || {
            if let Ok(w) = WebviewWindowBuilder::new(
                &app3,
                &label,
                WebviewUrl::External(full.parse().expect("valid term url")),
            )
            .title("终端")
            .inner_size(900.0, 540.0)
            .min_inner_size(420.0, 240.0)
            .decorations(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .center()
            .build()
            {
                // 非激活面板 + 浮全屏 + 成 key 可打字(spike 验证)。
                platform::make_panel(&w);
                platform::show_over_fullscreen(&w);
            }
        });
    });
}

/// 托盘菜单「打开驾驶舱」/⌥? → 召唤 cockpit 大看板(③层,board 态)。
#[tauri::command]
fn open_dashboard(app: tauri::AppHandle) {
    if let Some(w) = app.get_webview_window(tray::MAIN_LABEL) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
        // 清掉聚焦 hash → 回到全局看板
        let _ = w.eval("if(location.hash){location.hash='';}");
    }
}
