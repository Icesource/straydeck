# DD-044:Mac 桌面壳 —— 常驻工作台 + 原生注意力件

**Status**: Design 定稿(grill 收敛 2026-06-25,待实现)
**Author**: Claude (with user)
**相关**: 命题形态决策(CLAUDE.md「本地 App = 低后悔的未来选项」触发条件)、DD-018(webterminal)、
DD-040(多端 LAN,转休眠)、DD-041(Happy 多端,接棒多端)、DD-043(CR 评审,通知/分带的消费者)

## Why / 触发条件已满足

CLAUDE.md 写明本地 App 是"低后悔的未来选项,**仅当想要 OS 窗口摆放 / 菜单栏常驻 / 脱离浏览器标签时才升级**"。
用户现在要的——**全局桌宠、菜单栏一眼看分带、系统通知**——全部是浏览器给不了的 OS 级存在感,
触发条件到点。且 stray 已是用户的**常驻工作台**(不是边角工具),配得上一个真桌面端。

## 北极星校准(grill 末尾,定全局重心)

> **通知刻意做轻、不抢人。价值不在"被推送即处理",在"处理完一件事后,近零成本切进下一件"。**

用户工作模式是 **pull**(干完手上的再看别的),不是 **interrupt**(谁来就回);Agent 同理(某个跑完不必立刻去管)。
所以本 DD 的**主角 = 快速切换(菜单栏一瞥 + 全局热键唤出分诊)**;**通知 = 被动耳语**,降为轻量外围。这正是北极星
"我有 N 件在飞的活,怎么近零成本切进任意一件"的复述。

## 形态决议(grill 逐条)

### 框架:Tauri 2(2026 联网核实)
- 系统 WKWebView,体积/内存碾压 Electron——常驻菜单栏 + 桌宠的关键;`cockpit` 是 vanilla/web,WKWebView 够渲染。
- Wails 的杀手锏(Go↔JS IPC)对我们无用:后端逻辑全在 `serve.py`(HTTP),壳很薄、后端语言无所谓。
- Tauri 2 的 iOS/安卓是**休眠 bonus**(多端交给 Happy,不靠它)。
- 写 Rust 无所谓(AI 写啥都行)。

### UI:把 `cockpit.html` 干净重写成 Svelte 5 + Vite + TS
- **设计/交互是资产,代码粗糙该重写**;Svelte 编译器 + 细粒度反应 = 干净优雅、包最小、SSE 实时分带零 diff——正贴 stray profile;Vercel(Rich Harris 全职)背书、治理独立。
- 仍是 **web**(凭干净/复用/ttyd 可嵌/低后悔赢,不靠多端)。ttyd 仍是 iframe,重写不碰终端。
- **解耦**:壳加载"serve 提供的那份 UI",所以 Tauri 壳可**先包现有 cockpit** 跑起来,Svelte 重写作为**并行/后续**轨,壳无感。

### 多端:出局(交给 Happy / DD-041)
- stray **不再自己迭代多端**;`/m` + LAN + token **转休眠**(代码留着、不投入、不作设计约束)。
- 故本 App = **单 Mac 自包含宿主**,无 LAN/token 暴露。

### serve 关系:App 吞掉 serve 当宿主
- **App = 常驻宿主**:登录自启,把 `serve.py` 当**只跑 loopback 的托管子进程**起起来、关窗不停;webview 走 `127.0.0.1` 本地 HTTP 跟它说话(改动最小,白送"本机浏览器开一下"的退路)。
- **`stray serve` 命令 + 独立 launchd-serve 退休**;launchd 改为**托管这个 `.app`**(KeepAlive 自愈平移)。
- HTTP 服务 + 端口**仍在但纯内部**(不对外、端口可不固定 9876)。`serve.py` **复用不重写 Rust**。

### App / 窗口模型:Dock 工作台 + 菜单栏 + 后台宿主
- 它是**真 Dock 工作台应用**(你常驻的主窗),**不是**无 Dock 的 accessory——纠正过的定位。
- 同时挂**菜单栏状态图标**;**关主窗 = 隐藏**(宿主 + 菜单栏继续)、**⌘Q = 真退出**(连宿主停)、**登录自启**。

### 终端:T0 必做 / T1 后续 / T2 否决
- **T0(近期,web,全端受益)**:xterm 渲染器 DOM → **WebGL**(GPU 加速),封掉"比 Ghostty 差一点点"的大头;需把现有 DOM 复制手势改用 xterm 自带选择 + tmux copy-mode 手势。
- **T1(桌面壳后续可选)**:Tauri 内 Rust `portable-pty` 起原生 PTY 走 IPC,省掉 ttyd + WS + tmux holder,延迟更顺(命题"补原生 PTY"那步)。
- **T2 否决**:真·原生 GPU 终端(libghostty)——2026 只 vt 核心 ready、渲染/widget 未就绪;Mac-only 砍多端 + 维护两套;违背"终端=交接落点,别过度打磨"。

## 原生件(按用户重心排序)

1. **快速切换(头号杠杆)**:菜单栏 **popover**(分带计数 + 置顶「等你」卡 + 一键跳进)+ **全局热键**(任何 App 里唤出这个分诊快切面板)。直接服务"处理完一件如何快切下一件"。〔细节待细化:命令面板式 / ⌘-Tab 式卡间切换〕
2. **菜单栏状态图标**:自适应标题——`needs_you>0`→`⚠N`暖色(响);`=0`且`running>0`→`◐M`淡(轻);全平静→素字形(静)。左键 popover、右键 App 菜单、SSE 实时。
3. **全局桌宠**:置顶透明无边框小浮窗,复用那只猫,按顶层分带变色/姿态 + 角标数字,点→开 cockpit,可开关默认开,**余光氛围**信号(不抬头感知)。
4. **通知(刻意轻量、低优先)**:**默认只「等你」+ DD-043 自动推送**;**静默横幅**;突发**合并成一条摘要**;每跃迁只通知一次(per-card 去重);**自动尊重 macOS 专注模式** + 菜单栏一键静音;点→跳到那张卡。⚠ 与 Claude Code 自带 `Notification` 钩子粒度不同(卡级 vs 会话授权),互补偶有重叠,后续可去重。

## 分发 / 签名 / 更新

- **自用免费**(ad-hoc 签名 / 右键打开);**丝滑分发给外人** = Apple Developer **$99/年** 签名+公证,或 **Homebrew cask**(brew 去隔离属性)。OSS 暂停,分发是**后续阶段**。
- **App 自更新**:用 **Tauri updater**(独立于现有 `_updates.py` 的 git-tag CLI 更新——注意两套更新机制并存,后续统一)。

## 实现切片(建议;3 大块解耦)

1. **Tauri 壳 + 宿主生命周期**:空壳载**现有 cockpit**(loopback serve)、spawn/托管 serve、登录自启、菜单栏 `⚠N` + popover、关窗即隐。〔day-0 先 WKWebView 冒烟 cockpit:SSE/ttyd/⌘C 复制无坑〕
2. **原生件**:桌宠浮窗、通知、全局热键快切。
3. **终端 T0**:WebGL 渲染器 + 复制模型适配。
4. **Svelte 5 重写 cockpit**(大块,可并行/后续;壳无感)。
5. **后续**:T1 原生 PTY、分发/签名/公证、App 自更新。

## 开放问题

- 快速切换面板的具体形态(命令面板 / 卡间 ⌘-Tab / 全局热键键位)。
- WebGL 渲染器下复制/选择体验的具体适配(保住现有 mouse 双手势)。
- 两套更新机制(Tauri updater vs git-tag `_updates.py`)如何收敛。
- Svelte 重写的范围与节奏(是否连带把 `_assemble`/serve 的渲染假设一起理顺)。

## 不做(明确边界)

- 多端(Happy / DD-041 接棒;`/m`+LAN 休眠)。
- 把 UI 写成原生 SwiftUI(砍多端/复用,违背低后悔)。
- T2 原生 GPU 终端(2026 过早 + 违命题)。
- 把 serve 重写成 Rust(复用 `serve.py`)。
