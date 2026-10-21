# DD-044 桌面端 · 注意力优先的交互设计(grill 定稿 2026-06-27)

> **2026-07-29 ownership update**: DD-051 supersedes this document wherever
> it describes one Tauri process switching between Regular and Accessory.
> The interaction and visual model below remains authoritative; native process
> ownership is now immutable: Board/Opt-3 is Regular, Overlay/Opt-1 is
> Accessory, and the two exchange commands without mirroring state. Historical
> incident notes are retained as diagnosis context, not as implementation
> instructions.

**Status**: 定稿,据此通宵自主实现(切片2)。grill 全程收敛,见下决策记录。
**前置**: 切片1(Tauri 壳 + 宿主 + 菜单栏 popover + 浮动终端)已实现。本文是切片2的权威设计。
**北极星**: 「N 件在飞的活,近零成本切进任意一件」。卡 = 单 session 身份。

---

## 一、核心模型:按「注意力距离」分三层

桌面端 = **一条常驻注意力雷达 + 按需召唤的工作面**。模型 A(灵动岛是家,其余按需召唤)。

### ① 常驻雷达层 —— 灵动岛(永远在顶 · 半透 · 浮于一切含全屏)
- **L0** 菜单栏字形(⚠N 暖 / ◐M 淡 / 素)—— 绝对最小,即使岛隐藏也在。
- **L1** 两排注意力光谱 —— 上排只放主卡分段条,每段按分带上色(暖橙=等你 / 青=在跑 / 灰=闲置 / 绿=完成);下排在各主卡正下方用小点表示其子卡状态。主卡条有稳定的可读基线宽度,并随子卡点数量自动伸长,所有点都必须收在它所属的主卡条下。子卡不单独占主卡段、不进入头数;右侧 `⚠N ◐M` 仍只计主卡;等你段柔脉冲。**余光实时**。
- **L2** hover 抬眼 —— 活跃卡(等你+在跑)**单行**列表:`● 卡名　当前卡点(省略号截断)　时间`。闲置折叠成「+N 闲置」。
- **L3** ⌥Space —— 完整脑图:顶层卡按工作区分组 + 含闲置 + **每卡带当前步骤/卡点**(等你卡点橙色)。单行。
- **取代切片1的菜单栏 popover**(popover 本质是粗糙 L2/L3)。

2026-09-20 展示修正（覆盖上述旧配色与脉冲约定）：L1–L3 与看板统一为绿色待续、黄色未读、
青色运行，只有运行持续动画。单卡 `scan_line / progress / next_step` 优先于通用状态文案，
执行失败、输入请求等具体原因仍优先显示。L3 标题和分类计数分行，计数覆盖当前工作集的
Card（含子卡，不含闲聊），包含挂起；标题显示与左翼相同的工作项与 family 数量。
主卡自身状态和子卡归属沿用既有规则。全量任务范围已由 DD-060 §6.3 的后续用户决策替换为
当前工作集：与左翼共用成员、family / 子卡顺序和当前项，不再按状态重排或隐藏闲置子卡。

2026-10-21 显示控制：桌宠右键菜单提供「隐藏桌宠」，灵动岛每个层级的右上角提供隐藏按钮。
两者独立隐藏，本次桌面进程运行期间生效；重启后默认显示。菜单栏右键菜单中的
「显示桌宠 / 显示灵动岛」可分别恢复，⌥2 或左键点菜单栏图标也能恢复灵动岛并展开 L3。
隐藏只改变原生窗口可见性，保留工作面、会话与服务。菜单勾选投影原生窗口状态；
内容刷新、尺寸调整、WebView 重载和鼠标经过原位置都不能唤回隐藏的窗口。

### ② 召唤工作层 —— 工作面浮窗(grill 2026-06-27 定稿)

**本质**:把 cockpit 既有的终端浮层(`.termmask`:左 `.termside` 子卡家族 / 中 `.termbox` 终端标签+ttyd / 右 `.termres` 资源+代码位置)**单独拎成一个桌面浮窗、藏掉后面的大看板**。不重写,复用 cockpit 的 `openTerminal / renderTermSide / renderTermRes / renderTermTabs / setActiveTerm` 那套渲染。

**窗体**:**按上下文选择输入模式的 NSPanel · 浮于全屏**——普通场景用 activating panel，由 Stray 临时取得键盘/输入法所有权；后台 Opt-3 仍占原生全屏 Space 时用 non-activating panel，只取得工作面的 key-window 所有权，避免激活整个 Stray 把用户切回看板 Space。收起后精确归还原应用。

**布局(四区)**:
- **顶部**:① 终端标签栏(复用 `.termtabs`,**只收已打开终端的卡**,点标签切)+ ② 状态条(当前卡 · 卡点一句 · 操作按钮如 `合并`/`归档`)。
- **左**:子卡家族(`.termside`):主卡 + 子卡舰队,点子卡 → 终端切到那张子卡会话。
- **中**:终端(ttyd iframe,`/term/<sid>/`)。
- **右**:外部资源(MR/PR/CR…)+ 代码位置(branch/worktree)。

**状态机(失焦半隐 + 轻变暗背景)**:
- **聚焦态**:三栏实体 + 居中 + **后面一层轻变暗**(聚焦工作面)。读/打字/管理。
- **半隐态(点外/失焦)**:工作面**变半透 + 缩到边角**,暗背景退掉 → 你能边看全屏 IDE 边把它当余光参照;点它 → 恢复聚焦态。
- **关闭**:`Esc` / `关闭`按钮 / 再按召唤键 / 点灵动岛 → 真收起。
- **单实例替换**:岛上点另一张顶层卡 → 工作面原地换成它(不堆窗)。

**入口**:岛行内点**卡名** 或 **终端图标** → 都进工作面(终端三栏 + 顶部状态条);⌥T → 置顶等你卡工作面。(卡面总览那些「进展/下一步/操作」浓缩进顶部状态条,不另开总览页。)

**退役**:切片1 浮动终端 + 切片2 `open_bare_terminal` 裸 ttyd(都被这个完整工作面吸收;裸态浮全屏的 spike 结论留作未来沉浸态备用)。

### ③ 全局管理层 —— cockpit 大看板(极少召唤 · 普通窗 · 保留不退役)
- 归档 / 历史 / 本周完成 / 拖拽分带 / 批量 / 里程碑 —— 岛和工作面覆盖不了的全局管理。
- 平时不开;右键托盘菜单 或 热键召唤。**沿用现有 cockpit,不重写**。

---

## 二、主卡子卡(grill 关键决策)

**岛以「顶层卡」为计数单位**:
- L1 上排、L2 只列顶层卡;L1 下排的子卡小点和 L3 展开的子卡明细只表达归属,不增加顶层计数。一个顶层卡的段色 = {它自己 + 它所有子卡} 里最响的分带。
- 主子归属以控制面的稳定 `parent_id` 为权威,`parent_session_id` 只是旧数据兼容。父卡退出当前投影后,子卡仍是子卡,不得因投影时机临时升根并污染岛/看板计数。
- **卡片族状态（由 DD-059 修订）**:顶层卡段只展示主卡自身
  `work_state + agent_activity`；子卡只形成独立的 `family_attention` 数量摘要，绝不覆盖
  父卡颜色或状态。`snoozed/archived` 主卡也不会被子卡活动唤醒。
- **子卡的并发结构放进工作面**:点顶层卡 → 工作面左侧「子卡面板」(图#12 那个子卡列表)→ 点子卡 → 在工作面里进它的卡面/终端。
- 即:**岛=顶层雷达,工作面=钻进去看子卡舰队**。

---

## 三、闭环 · 透明度 · 热键(委托我定的部分)

**交互闭环**:余光看岛见橙 → hover 抬眼看是哪件 → 点它工作面浮出看清卡点 → 进终端做事 → 做完即隐回余光。⌥Space 随时全局脑图;偶尔召唤大看板管理。每层只在需要时更深一步。

**透明度/浮全屏映射**:
- 灵动岛:半透,浮全屏(只显示+hover,不收键盘 → 复用 popover 的 NSPanel 机制,已验证可行)。
- 工作面浮窗:**可取得 key window 的 NSPanel**(要读/打字/管理),开在当前 Space(含外部应用全屏 Space)；是否激活整个 app 由一次召唤的 presentation 决定。
- 裸终端态:半透 + 浮全屏 + 可打字 —— **唯一技术未知**(见五·spike)。
- cockpit 大看板:普通窗。

**动画**:岛用 spring 物理过渡(overshoot);hover L1→L2、⌥Space →L3 用「内容在固定大小透明窗内 CSS 展开」避免窗 resize 卡顿;状态跳变(某卡 在跑→等你)时对应光谱段变橙 + 岛轻脉冲一下(「余光实时」的体感关键)。

**热键**:
- `⌥Space` → toggle L3(完整脑图)。
- `⌥T` → 直接召唤「最该处理那张卡」(置顶等你卡)的工作面 @ 卡面。
- 右键托盘 → 管理菜单(打开大看板 / 退出)。

---

## 四、grill 决策记录(树根→叶,逐个收敛)

1. **Q1 重心** → **A**:灵动岛是家,cockpit/终端按需召唤。
2. **Q2 召唤** → 完整工作面**单实例替换** + **A2-分**(卡名→工作面 / 终端图标→终端)。
3. **Q3 收敛** → 卡面/终端/完整工作面收敛成**一个工作面浮窗多视图**;卡面=默认门,不加独立按钮。
4. **Q4 主卡子卡** → 岛以**顶层卡**为单位,子卡上卷 + 放工作面子卡面板。
5. **Q5「工作区」** → 即工作面,非新概念;整体交互交我设计。
6. **末confirm**:① 大看板保留;② spike-first 键盘浮全屏、不成降级、无论如何交付;③ 隔离 mock 开发、交付默认 mock + 一条命令切真实 9876;④ 今晚边界=真灵动岛+工作面召唤+三层闭环,大看板沿用,Svelte/原生PTY 不在。

---

## 五、今晚实现计划(优先级 = 最有价值先交)

**P0 · spike 键盘浮全屏(先做,gate 裸终端)**:起一个非激活 NSPanel 浮全屏、载能打字的网页,验 webview 在全屏 Space 上收不收键盘。成→裸终端浮全屏可打字;不成→工作面/裸终端退化成普通窗,只岛浮全屏。无论如何不阻塞交付。

**P1 · 真灵动岛 L0/L1/L2/L3**(头号):
- 一个常驻 Tauri 透明 NSPanel webview,顶部居中(刘海下/兼容无刘海),非激活、浮全屏、不抢焦点。
- 内容载新 `island/index.html`(复用 popover 的 mock-`__TAURI__` 测试法 + Playwright 沙箱)。
- 吃壳里常驻 feed 的 BandState/顶层卡数据,SSE 实时;状态跳变脉冲。
- L1 默认;hover→L2;⌥Space→L3;**单行**(用户定的)。
- **退役切片1 popover**。

**P2 · 点击召唤工作面**(复用 cockpit 聚焦单卡):
- 点卡名 → 工作面窗 @ 卡面;点终端图标 → @ 终端。单实例(切卡换内容)。
- 工作面 = cockpit 以单卡布局呈现(复用现有 cockpit 的卡面/终端/子卡/代码位置渲染,加一个 standalone/focus 模式;能省则复用,别重写)。

**P3 · 三层闭环 plumbing**:⌥Space / ⌥T 热键;右键托盘 → 召唤大看板;过渡动画。

**P4 · 裸终端浮全屏**(gated by P0)。

**P5 · 打磨 + 自检**:Playwright 沙箱测岛 UI + cargo 测纯逻辑 + screencapture 真机截图体验;迭代界面到「简洁优雅不退步」。

**验收基线(明早交付)**:灵动岛真能跑(连数据、浮全屏、四级、点击召唤工作面),三层闭环通,截图体验过,测试齐,每逻辑切片一提交走驾驶舱合并。

---

## 五·补 实现记录(2026-06-27 通宵)

**已实现并真机验证(隔离 mock)**:
- 灵动岛常驻顶部、透明非激活 NSPanel、浮全屏、SSE 实时(`island/index.html` + `lib.rs`/`platform.rs`);顶层卡 + 子卡上卷(⑃N 徽章);状态跳变脉冲。
- 工作面召唤(`open_work_surface`,主窗 cockpit 聚焦单卡 #focus/#term)、单实例、主窗启动即隐。
- 三层热键:`⌃⌥Space`→L3、`⌃⌥T`→置顶卡工作面;左键托盘→L3、右键托盘→大看板。
- 测试:Playwright 沙箱 5 用例(上卷/计数/光谱/点卡召唤)+ cockpit 沙箱 + cargo。

**关键实现决策修正(真机暴露)**:
- **hover 用全局监听实现(不是 webview hover)**:岛是后台非激活面板、app 永不激活 → WKWebView 自身的 hover 追踪在 app 非激活时不触发。先误判「hover 不可达、改纯点击」,后用**全局 mouseMoved 监听**(无论哪个 app 激活都触发)算「光标是否在岛矩形内」→ 移上展 L2、移开收 L1,**hover 体验回归**(`install_island_hover`)。展开时 `makeKeyWindow`(不激活 app)让行 :hover 也回来。点击兜底保留。
- **唤出/消失丝滑**:`setFrame:animate:YES` 会阻塞主线程冻结 webview(内容硬切),改用 **NSWindow 异步 animator 代理**,webview 在窗口动画期持续重绘 → CSS spring 与窗口生长同步。

**P0 spike 结果:✅ 通过**(2026-06-27):非激活 NSPanel 被点/成 key 后,其 webview **能收键盘**(raw HID key → 岛变红验证),即便 app 非激活。→ 裸终端浮全屏可打字**可行**。

**P4 裸终端:已实现**(`open_bare_terminal`:POST /api/terminal → 非激活、浮全屏、可打字的浮窗;岛上终端图标触发)。组件级全部验证(ttyd-in-WKWebView 渲染、面板浮全屏、key 面板收键盘 spike、/api/terminal curl 通、岛→invoke 沙箱通);**完整「点终端图标→裸终端浮出」可视化 e2e 受测试环境所限未单独截到**(多实例叠岛 + 裸 binary 启动渲染怪癖,均为测试法问题非代码问题),留更干净的 harness 复验。半透明(让 ttyd 本身透)= 后续打磨。

**工作面浮窗:已实现**(2026-06-27,grill 定稿 + 用户验原型，2026-07-28 补全全屏看板共存策略):专用面板载 `cockpit#surface=<sid>`(cockpit 加 surface 模式藏大看板、只留终端浮层 → 样式=main:浮动子卡家族[git 徽章 ✎未提交/⎌N未合并/✓已合并 + 合并按钮]/中央终端/浮动资源+代码位置/底部缩略条)。`CanJoinAllSpaces | FullScreenAuxiliary` 让它进入外部应用全屏 Space，floating(3) 层低于输入法候选框；使用覆写 `canBecomeKeyWindow=YES` 的专属子类。普通场景显示后显式激活并成为 key window；后台 Opt-3 仍处于原生全屏时保持 app Regular，工作面改用 non-activating panel 成为 key window，避免选择 Opt-3 自己的 Space。单实例切卡、关闭联动；收起时恢复来源应用。
- **坑**:① 工作面浮窗**铺满全屏**时透明 webview 按 1x 渲染(只画左上 1/4)→ 改 84% 居中即正常 2x;② 左侧 `.termside` 子卡面板原无背景,浮在 IDE 上透字 → surface 模式补磨砂面板底;③ Tauri set_size 对借壳 NSPanel 无效 → 用 objc setFrame。
- **待用户真机验**:① 真 9876 上子卡/git徽章/资源的丰富度;② 真全屏 IDE 上召唤不跳出全屏 + 终端打字;③ 点半隐小窗复位手感。

**仍 deferred**:full `bandFor` 奇偶(parked/stale/7天)→ 后续把 bandFor 抽成共享 JS,岛/cockpit 同源。

**美术打磨轮(2026-06-27 夜,用户反馈驱动)**:
- **去大黑底**:`html,body` 都是 `var(--bg)` 深色,surface 只透明化 `body` → `html` 那层透不过去成大黑块。给 `html` 加 `.surface-host` 类一起透明 → 真露出 IDE/桌面。
- **三件套统一毛玻璃(灵动岛语言)**:中央终端盒 `rgba(23,23,29,.82)`+blur24、左右面板 `rgba(21,21,27,.60)`+blur32,细描边+顶部高光+柔阴影;子卡 pill/资源 chip 减轻自身底色(玻璃为主、条目为轻)。原 `.tside-item` 本就自带底色,之前多加的整块 `.termside` 面板底是画蛇添足,已去。
- **终端居中**:84% 窗在宽屏恰好掉进 cockpit 窄版 docked(<1640)→ 终端被侧栏挤偏。改回**留 32 边的 sw-64 大窗** → 够宽走浮动布局,终端真居中、两侧悬浮、构图平衡。
- **召唤反馈**:加 `wsIn` 淡入(blur→clear)+ 首屏「⟳ 召唤工作面…」毛玻璃占位(终端浮层一出现就撤,接 cockpit 自己的 resume spinner)→ 召唤全程不空白。
- **demo 完善**:`seed_mock` 加 3 张子卡(parent=DD-031)+ 外部资源(CR/MR/IS)+ 代码位置 + 自写可 resume 的 cwd jsonl;`run-dev.sh` 塞假 claude shim → **一条 `./dev/run-dev.sh` 走通完整交互**(随机端口、和老 9876 互不影响)。
- **回滚锚点**:`dd044-rollback-floating-pills`(用户验过的「悬浮 pill + 无大黑底」那版)。
- **测试**:cargo 10 + playwright 12 全绿;生产 9876 全程未碰。

## 五·补2 全屏浮层 + 两个不能动的窗口常量(2026-07-01,spike 成功)

**问题**:全屏 app 各占独立 Space,普通「会激活」窗抢激活(`activateIgnoringOtherApps`)会把你甩回桌面 Space、盖不到别的 app 的全屏之上。切片 1/2 搁置。

**解法(改动极小,`lib.rs` setup 一行)**:把 app 设为 **Accessory 激活策略**(`app.set_activation_policy(ActivationPolicy::Accessory)`)。accessory app「激活」时**不切 Space**,而工作面本就带 `fullScreenAuxiliary` 集合行为 → 直接浮到别的 app 全屏之上;app 仍 active、终端(WKWebView)照常收键盘,输入法也出得来。自测全屏 TextEdit 之上成功浮出 + 用户实测打字/输入法均正常。

**代价 / 副作用(可接受)**:去 Dock 图标 + 不进 Cmd+Tab —— 对一个托盘+灵动岛常驻的工具反而更合适;大看板照旧从托盘「打开驾驶舱」进。

**⚠️ 副作用之二:大看板不能原生全屏 → 动态切策略(2026-07-06,含 07-07 修正)**:accessory app 没菜单栏,macOS 因此**禁掉其窗口的原生全屏**(绿灯变 zoom / 无效)。但大看板(③)和岛/工作面(①②)诉求相反:岛/工作面要「浮在别人全屏之上」→ 需要 Accessory;**大看板是你切进去独占看的目的地,想要的正是成为一个真正的全屏 app(独立 Space)**。解法:**跟着大看板窗动态切激活策略**,补 `FullScreenPrimary` 集合行为(主窗建于 Accessory 期,那时 macOS 不默认给这个位)。只动**主窗**,不碰岛/工作面。

**判定规则(07-07 三次修正 —— 用户 grill 定稿。心智:看板=普通主应用窗[Chrome 式],只有岛+工作面浮)**:
- **踩过的两条错路**(别再回去):① 纯 `Focused(false)→Accessory`;② `可见 && (全屏||焦点)` 公式在 `Focused`/`Resized` 事件里查 `is_fullscreen` 再切。**两者都在全屏 Space 间纯划动时把看板踢出全屏** —— 划动误触发窗口事件 + `is_fullscreen()` 切换瞬间返回错值 → 误降 Accessory → 无菜单栏不能持有全屏 → 被踢。**根因是把整个 app 默认设成 Accessory,看板被迫跟着反复横跳。**
- **定稿模型**:
  - **默认策略**:启动 Accessory(此刻只有岛,免多余 Dock 图标)。
  - **灵动岛**:非激活面板 + `canJoinAllSpaces`(见 `make_panel`),**浮全屏与 app 策略无关**,Regular/Accessory 两态都常驻浮全屏 → 岛永远不需要为策略操心。
  - **看板 = 普通 Regular 主应用窗**:召唤看板(`open_dashboard` 显示)→ 同步切 **Regular**(Dock 图标 + Cmd+Tab + 绿灯原生全屏),只有 `FullScreenPrimary` 集合行为、**不加浮全屏行为 → 不浮在别人全屏上**。隐藏看板 → Accessory。
  - **工作面按看板状态切**:`work_surface_presentation(app)` 同时决定 app 策略和工作面的输入模式。看板正聚焦时保持 Regular + activating panel；后台看板仍处于原生全屏时保持 Regular + non-activating panel；只有看板非全屏且外部应用在前台时用 Accessory + activating panel。2026-07-28 真机通过 WindowServer Space 归属确认：只要后台看板仍是原生全屏，把整个 app 降为 Accessory 就可能将主窗从独立 fullscreen Space 搬回普通 Space，而 `is_fullscreen()` / AXFullScreen 仍错误地保持 true；反过来，保持 Regular 后再激活整个 Stray 又会选中看板自己的 Space。工作面进入来源 fullscreen Space 并取得 key window 是 `NSPanel + CanJoinAllSpaces + FullScreenAuxiliary + NonactivatingPanel` 的窗口级职责，不能再用破坏看板 Space 的全局策略切换代替。一次召唤选定的 presentation 必须随 generation 贯穿显示、90ms 重试和输入 reclaim，异步阶段不得重算。只在按召唤键这一稳定时刻读取状态，绝不在窗口切换事件里读取过渡态。
  - **多显示器目标**:Opt-1 是键盘动作，工作面优先跟随前台应用 key window 所在显示器；鼠标可能停在另一块显示器，不能作为唯一依据。Finder 桌面没有可靠 key window 时才回退鼠标位置。
- **⌥3 切看板必须同步切策略**:`set_policy` 同步执行(命令在主线程),**在 `show/focus` 之前**。旧 bug 是策略切换走了异步主线程队列、show 那刻还是 Accessory → 看板拉不到前台。
- **主窗 `on_window_event` 只留 `CloseRequested→hide+Accessory`,无 Focused/Resized 策略分支** → 纯划动完全不碰策略,看板稳在全屏。
- **2026-07-28 Space 归属纠偏**:仅检查 `is_fullscreen()` / AXFullScreen 得出的结论不可靠。真实失败现场中两个标志仍是 true，但 `CGSCopySpacesForWindows` 已显示 Opt-3 主窗从独立 fullscreen Space 被搬回 desktop Space 1，视觉上就是退出全屏。最终契约是：Opt-3 只要仍全屏就保持整个 App 为 Regular，不因 Finder 或外部应用来源而降级。原生验收必须同时检查 WindowServer Space 归属和截图，不能再用一个布尔标志替代用户可见行为。
- API:`platform::set_activation_policy(bool)` + `allow_native_fullscreen(win)`;`set_policy(bool)` / `work_surface_presentation(app)`。

**⚠️ 两个不能动的窗口常量(踩坑攒出来的,谁抬谁踩雷)**:
1. **工作面 window level 恒 = `NSFloatingWindowLevel`(3),绝不抬高**。抬高(曾用 101 `NSPopUpMenuWindowLevel`)会把**输入法候选窗**盖在下面 → 全屏下能打字但输入法不显示。**Ghostty quick terminal 就栽在这**:层级抬太高把输入法挡死了。floating=3 刚好够高能靠 fullScreenAuxiliary 浮上去、又足够低让输入法候选窗渲染在它之上。
2. **靠窗口级 fullscreenAuxiliary/non-activating 能力浮全屏,不靠抬层级**。普通场景可用 Accessory + activating panel；后台 Opt-3 仍全屏时必须保持 Regular + non-activating panel。两者都依赖 `fullScreenAuxiliary`，**不是**靠 window level。别为了「更靠上」去抬 level 或加更高的 collectionBehavior —— 会重新撞上「挡输入法」的坑。

**2026-07-20 · 输入法生命周期收口**:
- 普通场景由“Accessory + activating NSPanel”让窗口落在外部全屏 Space；后台 Opt-3 仍全屏时由“Regular + non-activating NSPanel”保留看板 Space 并让工作面取得 key window。两条路径都不得在隐藏/重开时把原生 first responder 强制清成 nil；`ea16f68` 的这项尝试会让拉丁字符仍可输入、但 macOS 中文候选窗消失，已按用户确认可用的 `d38230d` 行为回退。
- 工作面显示/隐藏改为单一 generation 状态机。激活策略、暗幕、工作面层级、`makeKeyAndOrderFront` 和输入就绪事件都在同一个主线程事务中完成；旧 hide/show 回调不得作用于新 generation。移除暗幕轮询重排。
- activating presentation 显示期间 Stray 临时成为 active app；non-activating presentation 不改变 active app。两者收起后都按召唤前记录的 PID 精确恢复原应用，不用无目标的 `NSApplication.deactivate()`。
- 前端只在原生层确认 active + key 后做一次 xterm focus handoff。iframe 未加载时由 load 消费 pending generation；IME composition 期间延后。禁止用多轮 `setTimeout(focus)` 掩盖时序问题。
- `request_work_surface_input` 用于首次 WebView 握手和关闭原生 reader 后重新取得输入；`work_surface_focus_diagnostics` 暴露 phase/generation、激活策略、key window、first responder 和 input context，真机问题必须以这组原生状态定位，不能只断言 DOM `activeElement`。

**2026-07-21 · 全屏中文输入法根因复盘（后续必须遵守）**:

表面症状是“Opt 1 在其他全屏应用上无中文候选框、不能选中或输入”，真正根因却不在 xterm 或输入法：桌面壳启动时创建了 `visible(false)` 的全屏透明 scrim，但名为“配置窗口”的 `make_scrim()` 又无条件执行 `orderFrontRegardless`。结果是本应隐藏的 scrim 被送入 WindowServer 前台排序；再叠加 `CanJoinAllSpaces | FullScreenAuxiliary` 和不随失活隐藏，它成了跟随全屏 Space 的透明“幽灵点击盾”，同时扰乱 AppKit 的 key-window / `NSTextInputContext` 链。DOM 内的 textarea 甚至仍可能显示为 focused，因此纯浏览器测试会误判为正常。

**窗口生命周期不变量**:
- `make_*` / `configure_*` 函数只能设置窗口类型、level、collection behavior 和样式，**不得** `show`、`orderFront*`、`makeKey*` 或激活 app。“配置”与“呈现”必须是两个 API。
- 启动期间 `visible(false)` 的 scrim 必须真正不在 WindowServer onscreen 列表中。只有显式召唤工作面时才允许 `show_scrim()` 执行 `orderFrontRegardless`；收起必须 `orderOut`。
- scrim 始终低于工作面，工作面始终保持 `NSFloatingWindowLevel`(3)。不得用抬高 level 修复“盖不住全屏”，否则会再次覆盖原生输入法候选窗。
- 显示顺序固定为：切激活策略 → 显示并排序 scrim → 显示工作面 → 成为 key window → 确认 input context → 通知 WebView 做一次 focus handoff。全部由一个 generation 保护，延时重试不得复活已隐藏的世代。
- 不得在隐藏/重开时清空 WKWebView 的 first responder，不得热重载正在复用的工作面 WebView，不得用无界轮询或多个 blind focus timer “碰运气”。

**诊断顺序（从 OS 向 DOM 下钻，不得反过来）**:
1. 先查 WindowServer onscreen 窗口：冷启动后只能看到灵动岛，scrim/工作面不得可见。
2. 再查桌面壳是否为当前真正运行的新二进制；`stray restart` 会先验证候选 serve 与桌面二进制，再依次替换 9876 serve、Overlay 和 Board。它保留 Agent、tmux holder 与 ttyd adapter，由新 serve 按持久化所有权重新收养。
3. 然后看 `work_surface_focus_diagnostics`：activation policy、app active、key window、first responder、input context。
4. 最后才看 iframe/xterm textarea 的 DOM focus。`activeElement` 正常不能证明 macOS 候选窗正常。

**桌面修改的最小真机验收矩阵**:
- 冷启动 Stray，不召唤工作面：鼠标、键盘与中文输入法必须完全属于当前外部应用。
- 在其他应用的全屏 Space 中首次召唤 Opt 1，输入中文、选候选词、提交。
- 收起后再次召唤，重复中文输入；同时验证原应用焦点被准确归还。
- 打开/收起资源 reader、切换卡片、点击左右栏、再关闭工作面，不得留下透明拦截窗。
- 必须用真实 macOS 桌面壳验证候选窗；Playwright 只负责状态机、事件与 DOM 回归，不得代替原生验收。

**2026-07-29 · 数字行输入所有权**:
- xterm 的 `_keyDownSeen` 竞态不只影响中文全角标点。旧补丁为避免空格
  双发而把全部 ASCII 交回 xterm，结果数字和 `Shift+数字` 产生的符号仍可能
  在 WebKit 的 `keydown` / `insertText` 交错中被丢弃。
- 不得重新接管所有 ASCII `input` 事件。Stray 优先在 xterm helper textarea 的
  捕获阶段接管物理 `Digit0–9` keydown，用 `event.key` 向 PTY 发送一次，并阻断
  xterm 对同一 keydown 的重复处理。macOS 输入法有时不暴露可打印 keydown、只提交
  ASCII `insertText`；该兜底只允许 `0–9` 与 `!@#$%^&*()`，并与同一事件周期内
  已发送的 keydown 去重。空格和普通字母不得进入这个兜底。
- `isComposing` / keyCode 229、Option、Control、Command 必须直接放行；因此中文
  候选数字、全局 `⌥1`/`⌥3` 和终端控制组合键仍归原所有者。
- 真机验收必须覆盖普通数字与 `!@#$%^&*()`，并在至少五次 Opt-1
  收起/重开后重复；只验证中文候选框出现并不足以证明键盘链路完整。

## 五·补3 V3-light 卡片资料阅读器(2026-07-16 定稿)

工作面不再只是 webterminal 容器,而是「当前卡片的轻量工作台」:左侧卡片族、中央终端、右侧资源栏都保留;点右侧资源后,资料在终端旁分栏展开。默认窗口为 **1860px × 87vh**(小屏自动留边),资源标题保持单行,左侧卡片族顶部对齐。V3-light 是首发视觉;已验收的 V2 原型保留在 `desktop/design/card-resource-workbench-v2.html`,后续只加视觉切换,不得复制业务逻辑或另建状态源。

这里的 **1860px × 87vh 指内容簇**,不是透明原生宿主窗。宿主窗接近铺满显示器,否则宿主先取 87vh、页面再取 87vh 会错误缩成约 76%。背景保留一层 42% 的纯色暗幕用于聚焦和接住窗外点击,但不使用 `HudWindow` / `NSVisualEffectView` 毛玻璃;中央与左右三块的尺寸、间距和字号以 V3-light 原型为准。

**资源边界与采集**:
- 一张卡关联一个 workspace root;root 下可有任意多个独立嵌套 git 仓库。自动发现所有子仓,但排除 `.claude/worktrees/` 与 `git-worktree/`(卡本身就在其中时除外)。
- 自动收录会话编辑过的文件、所有子仓当前变更、已有外部资源。不依赖 Agent 输出绝对路径:相对路径优先按会话 cwd 机械解析并做存在性校验。
- Markdown/常见文本与源码、HTML、图片、PDF 可内读;其他二进制只展示元数据/交给系统打开。HTML 允许脚本、相对资源、网络与 localStorage,但用服务端签发的 opaque resource id 和隔离 iframe,浏览器不能传任意本地路径读取文件。
- MR/网页首版直接加载原页面 iframe;a1 只补元数据与状态。确认目标站拒绝嵌入后,才考虑专用 MR 阅读器。

**共享状态与刷新**:
- 标签集合、顺序、当前标签、隐藏/分栏/聚焦模式、分栏比例均为 card-scoped,由服务端持久化,看板和桌面工作面共享同一视图。
- 本地资源与工作区变更自动刷新。服务端对完整资源快照做短 TTL、仓库发现做长 TTL,避免在 `hsf-workspace` 这类多子仓工作区持续重扫。
- HTML/远程 iframe 最多保活最近 5 个,超出按 LRU 释放;文本变化自动重读,HTML 自动 reload。
- 宽屏终端+阅读器并排;中屏阅读器占中央区;窄屏两翼转抽屉。阅读器只读,编辑/评论/审批/合并仍回原工具完成。

**原型资产(必须保留)**:
- V3-light:`desktop/design/card-resource-workbench-v3-light.html`(定稿尺寸 1860×87vh)。
- V2:`desktop/design/card-resource-workbench-v2.html`(保留尺寸 1780×88vh,第二阶段视觉模式)。
- 初版探索:`desktop/design/card-resource-workbench.html`。

V3-light 的生产对齐约束：顶部 session tab 只承载一级卡片族，左栏标题是该一级主卡、二级列表只放真实子卡，禁止把主卡再复制成一条“子卡”；进度条下固定显示 `webterminal · 当前卡名 / agent · connected` 身份栏。右栏从身份栏顶边开始，底边不得越过中央工作面；本地资料只收录会话明确编辑、读取、打开或提及的文件，每个当前/嵌套 git 仓库另聚合成一个完整 diff 入口，不能把 `git status`（尤其 `??`）机械铺成文件清单。滚动条默认透明，仅 hover/滚动期间显示 6px 低对比度 thumb。资源 id 由卡 id + 资源身份稳定派生，轮询必须保留第一次点击刚打开的 reader tab。

闲聊仍是 revisioned Workbench 中的 typed system tab，不是 DD-059 Card，也不进入
Card family、注意力分带或资源归属。但只要它在当前工作集中，就必须与 Card 一样出现在
左翼持久顺序中，可一跳进入或移出；进入闲聊不得让左右翼消失。右翼展示稳定的会话空态，
不得为统一视觉而伪造 Card id、父子关系或资源事实。
闲聊的实时状态使用独立的 typed-system-tab 投影，以 `chat::<agent>` 和当前
token/SID 绑定。只有精确当前 holder 驱动的 Hook 能改变它，并复用 UI 的
`idle/running/needs_you/done_unread` 词汇；该投影不得写 Card Attention、不得进入
Card 分带统计，Codex Stop 仍必须等匹配 rollout `task_complete` 才能完成。
同一闲聊 Driver 发出的临时 Codex SID 不等于真实用户回合：无 transcript 的别名
UserPromptSubmit/Stop 复用普通 Card 的精确 turn 校验，先有匹配的 rollout 边界才能
写状态；短暂缺失走有界重试，仍无证据则仅记审计并消费。忽略或等待的 Hook 不得
重绑闲聊状态。已确认的别名事件也使用精确 holder 的公开 token/SID 写投影，避免
再次打开闲聊时在原 SID 和别名间反复绑定、抬高 observed_at 或遗留假 running。

## 六、铁律(通宵恪守)

- **绝不碰生产 9876 / 真实 cache / 真实会话 / launchd**;开发测试全用隔离 mock(随机端口+临时 cache+隔离 tmux socket+NO_BG;假 claude 用于终端冒烟)。
- **代码干净优雅模块化**,别在屎山叠屎山;能复用 cockpit/serve 就复用,别重写。
- **界面简洁优雅不退步**,延续 cockpit 暗色暖橙气质。
- **测试不能少**;每逻辑切片真跑、真截图自检。
- **原生窗口事实高于 DOM 焦点**:全屏/输入法问题必须先查 WindowServer 可见窗口与 AppKit key/input context；启动时配置窗口绝不得顺便 `orderFront*`，详见“2026-07-21 · 全屏中文输入法根因复盘”。
- **每逻辑切片一提交**,走驾驶舱「合并」落地(别 cd 回主仓、别 push main)。
- spike 不成就**降级交付**,绝不卡死在一个未知上。
- **工作面 window level 恒为 floating(3)、靠 Accessory 策略浮全屏**(见五·补2):抬高层级会挡输入法候选窗(Ghostty quick terminal 之鉴),绝不为「更靠上」去动它。
