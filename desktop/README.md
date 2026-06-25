# claude-stray 桌面壳（DD-044 · 切片 1）

Mac 桌面端：一个薄 **Tauri 2** 壳，把现有 `serve.py` 当托管子进程拉起、用系统
WKWebView 载现有 cockpit，并挂一个**菜单栏注意力件**（自适应 `⚠N`/`◐M` 图标 +
popover 快切）。设计见 `../docs/design/DD-044-desktop-shell.md`。

## 架构（清晰分层，互不搅）

```
┌─ Tauri 壳 (Rust, src-tauri/) ──────────────────────────────┐
│  host.rs   把 serve.py 当 loopback 托管子进程：spawn /      │
│            /ping 健康检查 / ⌘Q 时 kill                       │
│  feed.rs   壳自己的常驻订阅：SSE(/api/events)+轮询(/api/data)│
│            —— 窗口隐藏也不停（WKWebView 隐藏会被节流，故不    │
│            依赖网页），喂给托盘 + popover                     │
│  bands.rs  纯聚合(无 IO)：服务端真相 → BandState(⚠N/◐M/列表) │
│            ← 唯一被单测覆盖的核心                             │
│  tray.rs   菜单栏图标 + 左键 popover + 右键 App 菜单         │
│  lib.rs    装配：主窗(载 cockpit) / popover / 关窗即隐 / ⌘Q  │
└────────────────────────────────────────────────────────────┘
        │ 127.0.0.1 HTTP（和浏览器打开一模一样的边界）
┌───────▼─────────────┐   ┌─ popover/index.html ─────────────┐
│  serve.py（复用，不   │   │  轻量看板：复用 cockpit 配色，    │
│  重写 Rust）+ cockpit │   │  列「等你」卡 + 一键跳进          │
└─────────────────────┘   └──────────────────────────────────┘
```

**为什么菜单栏不复用网页算的分带**：主窗「关窗即隐」后 WKWebView 的 JS 定时器/SSE
会被 macOS 节流，菜单栏就会变陈旧。所以 `feed.rs` 自己开一条**原生、不被节流**的
订阅；`bands.rs` 用 `live_snapshot` 的服务端 `status`（和 cockpit 的 `bandFor` 同源
真相）聚合成 `⚠N/◐M`，**不在 Rust 重抄 `bandFor`**（避免逻辑分裂/漂移）。

## 开发（隔离 serve，绝不碰生产 9876）

```bash
cd desktop
npm install            # 装 @tauri-apps/cli（一次）
./dev/run-dev.sh       # 起隔离 serve(随机端口+临时 cache，seed mock 卡) + 壳
./dev/run-dev.sh --no-seed   # 空看板
```

`run-dev.sh` 用和 `tests/test_merge_e2e.py` 同款的 `STRAY_*` 隔离（随机端口 +
临时 `cache/projects` + 隔离 tmux socket + `NO_BG`），并 `STRAY_REPO_ROOT` 把 serve
钉在**本 worktree**（否则 `repo_root()` 会顺着共享 `.git` 走到主 checkout、载错
cockpit）。Ctrl-C 会按进程组把整棵树（含 serve 子进程）收干净。

图标可重生成：`python3 dev/gen_icons.py --icons-only`（只重画菜单栏三态图标，秒级）；
要连 app/Dock 图标一起重出：`python3 dev/gen_icons.py && npx tauri icon src-tauri/icons/icon_src.png -o src-tauri/icons`。

### 对真实 9876「只读」验收（验 ttyd 终端 / ⌘C，mock 验不了）

```bash
STRAY_DESKTOP_MANAGE_SERVE=0 STRAY_PORTS=9876 npx tauri dev
```

`MANAGE_SERVE=0` → 壳**不托管** serve（不 spawn / 不 kill），等同浏览器开一个指向你
生产看板的 tab：⌘Q 只关壳、**绝不停**你 launchd 的生产 serve。它会显示你真实的卡，
所以**别在里面点会真改东西的操作**（挂起/归档/删除/合并）。

## 测试

```bash
# Rust：纯聚合单测 + 宿主生命周期(真起 serve→健康→kill 无泄漏)集成测试
cd desktop/src-tauri && cargo test
# Python：桌面壳消费的 serve 端点「数据契约」e2e（隔离 serve）
python3 desktop/tests/test_desktop_feed.py
```

## headless 截图的可行性与限制（如实）

- ✅ **cockpit 网页**：playwright 对隔离 serve 全自动截图（已覆盖看板 + `#focus`
  深链）。
- ⚠️ **原生件**（菜单栏 `⚠N` 图标、popover、Tauri 主窗）：本仓的自动化 agent 进程
  **没有 Screen Recording 权限**，`screencapture` 取不到实时画面；菜单栏 popover 又
  是点击触发的瞬态层、无法纯程序化截。**这部分留给你本机肉眼验收**（下面清单）。
  注：壳本身能起、能渲染已被功能性验证（serve 日志里 `GET /` 200 + feed 三个端点
  200）。

## 本机验收清单（原生件）

跑 `./dev/run-dev.sh`，然后：

- [ ] 菜单栏图标随数据**变色**：有人等你=暖橙实心点 + 数字；只在跑=青色环 + 数字；
      全静=淡色环、无数字（颜色由图标承载——macOS 状态栏标题文字不吃自定义色）。
- [ ] 左键图标弹出 popover：列出「等你」卡（DD-031 / CR 两张）+ 计数 chips。
- [ ] **切到全屏应用**后再左键图标，popover 仍能浮出来（不再「点了没反应」）。
- [ ] popover 点一张卡 → 主窗到前台并滚到该卡、展开、橙色高亮（`#focus`）。
- [ ] popover 失焦自动收起；右键图标出 App 菜单（打开驾驶舱 / 退出）。
- [ ] 关主窗（红灯/⌘W）= 窗口隐藏，菜单栏图标仍在、serve 仍活。
- [ ] ⌘Q = 真退出，且 serve 子进程一起停（`pgrep -f bin/serve.py` 不再有本 worktree 的）。
- [ ] day-0 冒烟（建议用「指向真实 9876」模式，mock 没有真会话）：cockpit 在
      WKWebView 里 SSE 实时刷新、ttyd 终端能开、⌘C 复制可用。

## 切片边界（DD-044 切片1）

- 登录自启 / launchd 托管 `.app`：**只实现机制，不真装到本机登录项/launchd**。
- Svelte 重写、桌宠、通知、全局热键、原生 PTY、签名公证：后续切片。
