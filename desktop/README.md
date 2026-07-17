# claude-stray 桌面壳（DD-044）

Mac 桌面端：薄 **Tauri 2** 壳，把现有 `serve.py` 当托管子进程拉起，桌面端以
**注意力**为核心的三层模型(切片2,见 `../docs/design/DD-044-desktop-interaction.md`)。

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

桌面壳默认跨 worktree 单实例：任一启动脚本发现已有 `stray-desktop` 就会直接退出，
避免多个子卡各起一套灵动岛/工作面。只有明确要并排做原生 UI 对照时，才临时设置
`STRAY_DESKTOP_ALLOW_MULTIPLE=1`。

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

## 测试（三层模型）

桌面壳大部分是 web，所以测试分三层、各归各位:

```bash
# ① UI 行为(沙箱·不抢鼠标·可进 CI):popover 当纯 web 在 headless Chromium 里跑,
#    mock window.__TAURI__(invoke/listen)→ 测渲染/点卡→focus_card/页脚/空态/实时
#    事件/转义。这就是浏览器那套 Playwright 闭环搬到桌面端。
cd desktop && npm install && npm run test:popover

# ② Rust 纯逻辑 + 宿主生命周期(真起 serve→健康→kill 无泄漏)
cd desktop/src-tauri && cargo test

# ③ serve 端点「数据契约」e2e(隔离 serve,断言 bands.rs 依赖的形状/语义)
python3 desktop/tests/test_desktop_feed.py
```

**为什么 popover 能纯沙箱测**:它只通过 `window.__TAURI__.core.invoke` +
`event.listen` 跟原生层说话;mock 掉这俩,整个渲染+交互就能在浏览器里闭环,
无需真屏、不碰鼠标(见 `tests/popover/popover.spec.js`)。

## 原生壳的验证（少数逃不掉真屏的部分）

托盘图标像素、NSPanel 浮全屏、OS 级失焦关闭这些是 macOS 专有 OS 行为,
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
