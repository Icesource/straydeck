# claude-stray macOS 桌面端（DD-044 + DD-051）

Mac 桌面端使用同一份 **Tauri 2** 二进制启动两个角色不同的宿主进程：

- `overlay`：唯一拥有灵动岛、全局桌宠、Opt-1 工作面、scrim、reader、托盘与 Agent feed；
- `board`：唯一拥有 Opt-3 大看板和 Dock/原生全屏身份；
- `combined`：仅用于紧急回退的旧单进程模式，不是生产默认。

Overlay 是进程树 owner，可按配置托管现有 `serve.py`；它启动的 Board 只能连接同一
HTTP 服务，绝不能启动或关闭第二个服务。两者只通过有界本机 command bus 传递
`OpenDashboard` / `OpenWorkSurface` / `Quit` 意图，不复制卡片、终端、资源或标签页
状态。完整边界见
[`DD-051`](../docs/design/DD-051-macos-dual-desktop-hosts.md)，交互模型见
[`DD-044`](../docs/design/DD-044-desktop-interaction.md)。

## 正式启动

仓库根目录的一键安装器会安装命令和 hooks，但不复制一份冻结的 App。日常运行：

```bash
stray desktop
```

`stray desktop` 直接委托给 `dev/run-real.sh`，每次先构建当前 Rust 源码，再运行最新
debug 二进制。已有 9876 服务时 Overlay 只连接；没有时由 Overlay 托管唯一的
`serve.py`；Board 永远是 connect-only。`stray serve` 是浏览器/LAN 兼容与排障入口，
不是 Mac 日常启动路径。启动桌面端需要 Rust，不需要 Node.js 或 App 打包步骤。

## 切片2 · 注意力优先三层模型(当前形态)

| 层 | 是什么 | 怎么用 |
|---|---|---|
| **① 灵动岛** | 常驻顶部、透明、浮全屏的注意力雷达 | L1 光谱条(余光实时)；**点岛→L2** 抬眼活跃卡；**⌃⌥Space→L3** 完整脑图；点岛外收回 |
| **② 工作面** | 点卡召唤的单实例工作窗(cockpit 聚焦单卡) | 点卡名→卡面 / 点终端图标→终端；**⌃⌥T** 召唤置顶等你卡 |
| **③ 大看板** | 全局管理(归档/历史/拖拽) | 右键托盘菜单 → 打开 |
| L0 | 菜单栏 `⚠N`/`◐M` 字形 | 最小常驻；左键托盘→切 L3 |

岛以**顶层卡**为单位,子卡 `needs_you` 上卷(⑃N 徽章),子卡舰队在工作面里。

### 跑(隔离 mock)
```bash
cd desktop && ./dev/run-dev.sh     # 岛出现在屏幕顶部中央(mock 5 卡)
```
### 对真实 9876 只读跑(看你真实任务)
```bash
cd desktop
STRAY_DESKTOP_MANAGE_SERVE=0 STRAY_PORTS=9876 npx tauri dev
```
`MANAGE_SERVE=0` → 壳不托管/不重启 serve,等同浏览器只读连你生产看板;⌘Q 只关壳。

---
以下为切片1(壳/宿主/菜单栏)文档,仍有效。设计另见 `../docs/design/DD-044-desktop-shell.md`。

## 架构与所有权

```
                    one binary / two role locks
┌───────────────────────────┐   command intent   ┌──────────────────────┐
│ Overlay host (Accessory)  │◀──────────────────▶│ Board host (Regular) │
│ island / Opt-1 / scrim    │                    │ Opt-3 main window    │
│ reader / tray / feed      │                    │ native fullscreen    │
│ optional serve child owner│                    │ connect-only Host    │
└─────────────┬─────────────┘                    └──────────┬───────────┘
              └────────────── 127.0.0.1 HTTP ──────────────┘
                                    │
                        ┌───────────▼───────────┐
                        │ serve.py + cockpit UI │
                        │ SQLite control plane  │
                        └───────────────────────┘
```

角色锁保证一个 namespace 内恰好一个 Overlay 和一个 Board；Combined 与拆分角色
互斥。Board 是 Overlay 的直接子进程，Overlay 退出或崩溃时 Board 的 watchdog 会
退出，避免残留旧二进制继续占快捷键。生产 namespace 是 `prod`；隔离开发必须设置
独立 `STRAY_DESKTOP_INSTANCE`，而不是绕过锁。

`feed.rs` 只运行在 Overlay。它自己订阅 SSE/轮询，是因为隐藏 WebView 会被 macOS
节流；`bands.rs` 只聚合服务端 `live_snapshot`，不另造卡片状态。

## 开发（隔离 serve，绝不碰生产 9876）

```bash
cd desktop
npm install            # 装 @tauri-apps/cli（一次）
./dev/run-dev.sh       # 起隔离 serve(随机端口+临时 cache，seed mock 卡) + 壳
./dev/run-dev.sh --no-seed   # 空看板
```

生产默认 namespace 跨 worktree 单实例。`run-dev.sh` 和 `run-mock.sh` 会自动生成独立
namespace，所以可以和生产并排验证而不争抢角色锁；仍应使用隔离端口和测试快捷键。
`STRAY_DESKTOP_ALLOW_MULTIPLE=1` 仅保留为底层应急诊断开关，日常开发不要使用。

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

## 测试（四层模型）

桌面壳大部分是 web，所以测试分三层、各归各位:

```bash
# ① UI 行为(沙箱·不抢鼠标·可进 CI):popover 当纯 web 在 headless Chromium 里跑,
#    mock window.__TAURI__(invoke/listen)→ 测渲染/点卡→focus_card/页脚/空态/实时
#    事件/转义。这就是浏览器那套 Playwright 闭环搬到桌面端。
cd desktop && npm install && npm run test:popover

# ② Rust 纯逻辑 + role/bus/宿主生命周期
#    覆盖单一窗口/快捷键所有权、IPC 去重、Board 不托管 serve
cd desktop/src-tauri && cargo test

# ③ serve 端点「数据契约」e2e(隔离 serve,断言 bands.rs 依赖的形状/语义)
python3 desktop/tests/test_desktop_feed.py

# ④ 真 macOS 隔离验收：独立 namespace + 19876，不碰生产 9876
STRAY_DESKTOP_INSTANCE=dd051-accept \
STRAY_DESKTOP_MANAGE_SERVE=0 STRAY_PORTS=19876 \
STRAY_HK_WORK='Ctrl+Alt+Shift+Digit1' \
STRAY_HK_ISLAND='Ctrl+Alt+Shift+Digit2' \
STRAY_HK_DASH='Ctrl+Alt+Shift+Digit3' \
desktop/src-tauri/target/debug/stray-desktop
```

桌宠输入需要额外跨过 AppKit、WKWebView 与 Tauri capability。调试构建可在隔离
`run-mock` 壳中设置 `STRAY_DESKTOP_PET_INPUT_PROBE=1`；探针会拒绝 `prod`
namespace，并分别输出原生 `click`、窗口 `drag` 和“闲聊”工作面链路的 PASS/FAIL。

**为什么 popover 能纯沙箱测**:它只通过 `window.__TAURI__.core.invoke` +
`event.listen` 跟原生层说话;mock 掉这俩,整个渲染+交互就能在浏览器里闭环,
无需真屏、不碰鼠标(见 `tests/popover/popover.spec.js`)。

## 原生壳的验证（少数逃不掉真屏的部分）

托盘图标像素、NSPanel 浮全屏、Board 原生全屏、OS 级失焦关闭和 IME 都是 macOS
专有 OS 行为，
WKWebView 又没有 WebDriver,**沙箱测不了**,需要真 GUI 一次性核对:

- **自动**(本机已授 Ghostty 屏幕录制 + 辅助功能时):用 `osascript` 发 dev 全局热键
  `Ctrl+Alt+Shift+P` 弹/收 popover + `screencapture` 截图判读——**不抢鼠标**。需要
  真点击(如「点外面→关闭」复核)时用 `dev/tools/devclick`(CGEvent 合成点击,会
  短暂占用鼠标;ad-hoc 签名,EDR 若拦按 cdhash 加白)。
- **手动**:`./dev/run-dev.sh` 后照下面清单肉眼过一遍。

> 多 Space/缩放双屏会让 `screencapture` 只截当前 Space、坐标错位;真要全自动核对
> 原生件,最省事是临时单屏跑(见下文清单注)。
  注：壳本身能起、能渲染已被功能性验证（serve 日志里 `GET /` 200 + feed 三个端点
  200）。

## 本机验收清单（原生件）

跑隔离角色实例，然后：

- [ ] 菜单栏图标随数据**变色**：有人等你=暖橙实心点 + 数字；只在跑=青色环 + 数字；
      全静=淡色环、无数字（颜色由图标承载——macOS 状态栏标题文字不吃自定义色）。
- [ ] 进程/日志显示同一 build identity 下恰好一个 `overlay` 和一个 `board`；Board
      只连接既有服务，没有第二个 `serve.py`/9876 或 19876 listener。
- [ ] 左键图标弹出 popover：列出「等你」卡（DD-031 / CR 两张）+ 计数 chips。
- [ ] **切到全屏应用**后再左键图标，popover 仍能浮出来（不再「点了没反应」）。
- [ ] popover 点一张卡 → 主窗到前台并滚到该卡、展开、橙色高亮（`#focus`）。
- [ ] Opt-3 保持原生全屏时，从桌面或其他全屏应用按 Opt-1：工作面出现但 Board
      不退出全屏；中文输入和数字/Shift+数字均不丢键。
- [ ] 收起 Opt-1 后回到召唤前的应用/Space，不跳到曾经打开过工作面的其他应用。
- [ ] popover 失焦自动收起；右键图标出 App 菜单（打开驾驶舱 / 退出）。
- [ ] 关主窗（红灯/⌘W）= 窗口隐藏，菜单栏图标仍在、serve 仍活。
- [ ] Overlay 退出后 Board 在 500ms 级跟随退出；外部 19876 保持运行。由 Overlay
      托管 serve 时，正常退出才应回收它自己的 serve 子进程。
- [ ] day-0 冒烟（干净隔离 HOME/cache + 至少一条近期真实格式会话）：首次源码构建
      的终端提示清楚；cockpit 列出 Agent 标识和同步进度；第一张卡在近 10 天、最新
      20 条、至少 1 次真实用户发言的门槛下出现；失败后可原地重试。
- [ ] 第一张卡出现后，Opt-3 大看板与 Opt-1 工作面都能打开；WKWebView 的 SSE
      实时刷新、ttyd 终端和 ⌘C 复制仍可用。

## 切片边界（DD-044 切片1）

- 登录自启和 App bundle 安装都未提供；用户通过 `stray desktop` 从 checkout 启动。
- Svelte 重写、通知、原生 PTY、签名公证：后续切片。
