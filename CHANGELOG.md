# Changelog

All notable changes to this project will be documented here.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning follows [SemVer](https://semver.org) with the 0.x relaxation
described in [docs/RELEASE.md](docs/RELEASE.md).

## [Unreleased]

### Changed

- **退役 `.straypack` 完整迁机**：移除 `stray export`、`stray inspect-pack` 和
  `stray import`。真实开发环境中的 linked worktree、ignored 嵌套仓库、大体积
  transcript 与机器凭证无法由通用归档可靠恢复；驾驶舱的本地/远程数据源切换继续保留。
- **Day-zero 首次使用收口**：新安装会按本机已安装的 Agent 启用对应历史源，首次桌面
  同步统一扫描近 10 天最新的 20 条 Claude Code / Codex 会话；至少 1 次真实用户发言
  即可生成第一张卡，界面显示 Agent 标识与真实进度，不插入演示卡。
- **新用户流程改为源码桌面优先**：安装器默认跟随 `main` 并安装命令与 hooks；
  `stray desktop` 每次构建当前 checkout 后直接启动最新桌面二进制，避免 App bundle
  冻结旧代码。已有 9876 服务时 Overlay 复用它，没有时托管当前源码的唯一服务，Board
  始终只连接；`stray serve` 降为浏览器/LAN 兼容与排障入口。

### Fixed

- **Codex-only 与中断后首次同步不再卡在空看板**：缺少 Claude history 目录时仍会
  独立摄取 Codex rollout；所有 pipeline 层遵守隔离 cache；已有 summary 但尚未生成
  dashboard 的半成品会继续装配。同步失败后可在空态直接重试。
- **Codex-only 首次安装不再错误选择 Claude 后台 worker**：安装器会按本机可用
  CLI 为新配置选择默认 Agent；仅有 Codex 时直接写入 `default_agent=codex`，
  已有用户的显式选择保持不变。

## [v0.11.0] — 2026-07-21

### Added

- **Codex CLI 成为一等 Agent**：会话摄取、状态识别、新建/恢复、子卡、
  hook 和 AI 总结全链路按卡片 agent 分派，Claude/Codex 可在同一驾驶舱并存。
- **macOS 桌面注意力驾驶舱**：灵动岛、Opt 1 全屏悬浮工作面和 Opt 3
  大看板组成三层交互；工作面可在其他应用的全屏 Space 上召出并输入。
- **V3-light 卡片资料工作台**：保留卡片族、webterminal 和外部资源三栏，
  支持 Markdown/HTML/源码/Git diff、MR 等远程页面的内联阅读与分屏/聚焦。
- **卡片资源智能层**：从会话和工作区可证实地收集文档、变更、MR/Issue/
  发布单与 Git commit 时间线，异步生成中文标题、摘要、分类和状态，
  长时间运行的卡片以关键资料 + 更多资料控制密度。
- **真实隔离验收环境**：Docker/19876 使用独立会话、cache、tmux 和工作目录，
  可验证真实新建卡片、恢复会话和资源生命周期，不污染 9876 日常环境。

### Changed

- **工作面状态收敛为单一真源**：Opt 1、Opt 3 和 LAN 视图共享已打开 tab、
  顺序、当前卡、资源 reader 与终端恢复状态；延迟异步结果不得在切卡后窃取前台。
- **卡片运行时生命周期明确化**：卡片、Agent 会话、ttyd/tmux 终端和工作面视图
  解耦；关闭 tab 不删卡，新建卡先显示再异步就绪，恢复与刷新使用最新会话历史。
- **多子仓工作区被统一索引**：卡片关联 workspace root 后，可发现其下嵌套 Git 子仓，
  并聚合展示每个子仓的工作区变更与代码位置。

### Fixed

- **根治全屏应用下中文候选窗消失/前台无法点击**：启动时隐藏的全屏
  scrim 不再被 `orderFrontRegardless` 误送入 WindowServer 前台；暗幕配置与显示分离，
  工作面通过 generation 管理 AppKit key window、`NSTextInputContext` 和 WebView focus handoff。
- **工作面左右栏点击不再误收起**，资源 reader 关闭后 terminal 几何尺寸会恢复，
  转换卡片后迟到的 MR/资源窗不会跟到新卡。
- **新建/恢复卡片不再长时间留在空白终端**：修复 terminal owner 交接、预热与点击竞态，
  tab 立即出现并在 tab 内展示真实启动阶段。

- **桌面工作面暗幕重新支持点击收起**：除 WKWebView `pointerdown` 外增加按 scrim
  窗口号过滤的原生 Cocoa 点击兜底，macOS 吞掉非激活面板第一击时也能可靠关闭；同时
  左侧卡片族与右侧资料栏分别加宽至 248px / 280px，大屏内容簇扩至 1920px。
- **桌面壳跨子卡保持单实例**：三个开发/真实启动脚本会在已有实例运行时提前退出，
  二进制再以跨 worktree 的用户级 `flock` 关闭并发启动竞态；并行 UI 调试必须显式设置
  `STRAY_DESKTOP_ALLOW_MULTIPLE=1`。
- **Codex 子卡无需再对话一次才恢复父子关系**：父关系除 SID 外以创建时持久化的
  worktree 路径兜底；即使实际 rollout SID 尚待 hook 绑定，卡片和
  `stray subtasks` 也能在重启或刷新后立即恢复层级。
- **全屏工作面恢复中英文输入**：工作面使用明确允许成为 key window 的专属
  `NSPanel` 子类，保留跨全屏 Space 能力，同时让输入法提交事件正确进入 terminal。
- **重启或刷新后父子卡关系不再暂时消失**：装配时持久化 `parent_session_id`，并将
  `/api/data` 的父子关系恢复从 git/code-location 缓存中解耦。
- **桌面工作面可在其他应用的全屏 Space 正常召出**：工作面改为可激活的
  `NSPanel`，与暗幕一起进入当前 Space；仍保持低于输入法的 floating 层级并显式成为
  key window，terminal 键盘输入不受影响。
- **外部资源状态映射 4 处修正**(`60a3c2b`):`a1` 完成态 `FINISH` 现归一为已完成
  (此前只认 `FINISHED` → 漏档落 `pending` → 误显「待评审」);发布单 DP 的
  `pending` 标签按类型显示「发布中」而非「待评审」;`publish:<app>:<flow>` 发布单
  纳入实查(用 ref_id 走 `a1 app deploy-order get`);`cr`=变更单(`a1 app cr`)与
  代码评审 codereview 解耦 —— 裸变更单直接给 `change:<id>` 身份,不再被误重构成
  代码评审链接、也不再被 url-less 噪声清理规则误删。

## [v0.10.0] — 2026-06-24

### Added

- **i18n 运行时语言切换**:驾驶舱内中/英一键切换(确认先行),安装时按系统语言
  自动探测,并对已有卡片做 AI 重新翻译(逐卡实时翻转、真实进度条、可重试、刷新安全)。
- **`stray` 子命令式 CLI**:`stray serve / update / check-updates …`(旧 `--flag` 仍兼容);
  更新对齐到最新 semver tag(而非 main HEAD),带 `--force`、脏树/分叉拒绝、离线诚实
  提示、启动 24h 自检。
- **`bin/stray-testbox`**:一次性 Docker 测试盒,在任意 worktree 上以真 `claude` CLI
  端到端跑 stray(不碰本机 launchd 托管的 serve、不污染真实 cache)。
- **手动「闲置」+ 7 天陈旧自动沉**(`8505032`):卡片可手动降为「闲置」(对话一次自动
  复活,区别于「挂起」需手动解);超 7 天无真实活动的 `awaiting_user`/`needs_you`
  自动落「闲置」。

### Changed

- 笔记本窄屏精简表头,次要工具收进 ⚙ 菜单。

## [v0.9.1] — 2026-06-23

### Changed

- summarize 默认超时 120s → 180s:大会话(~30KB 提示词)在慢/代理网络下可能超
  120s 被 SIGALRM 杀(rc=-14)→ 首次同步静默丢卡。180s 给慢网约 50% 余量,快网
  不受影响(Haiku 秒级返回)。仍可经 `CLAUDE_WORKTREE_TIMEOUT` 覆盖。

## [v0.9.0] — 2026-06-21

### Fixed

- **`stray restart` 等就绪窗口 15s → 45s**:生产实例做全量后台初始化
  (first-sync/调度器/资源轮询)比 `STRAY_NO_BG` 冒烟慢,原 15s 窗口会把「慢启动
  但实际成功」误报为失败。

### Changed

- **DD-033: Layer-2 机械化——classify 从「作者」降为「装订工」**。
  跨会话 AI 分类器及其九道防御工序整体拆除;dashboard.json 改由
  `bin/_assemble.py` 机械装配:每条合格 session 一张 `card::<sid>` 卡
  (合格门闩 = hot 或 prior 已有卡,薄会话/墓碑会话不铸),按 cwd 分组
  workspace(worktree 归主仓),名字 prior 继承 → Layer-1 `title:`(新增,
  Rule 15,prior 回喂防抖)→ 目标首句,tasks/artifacts 对 prior 单调并集。
  classify 从分钟级 + 每轮 Haiku 成本变为亚秒 + 零成本,「准备中」窗口
  缩到秒级,卡消失/改名/复活整族时序 bug 根因消除。
  - `prompts/classify-cross-session.md` 删除;classify.py 2558→~1050 行,
    保留为 CLI 入口壳 + 共享解析库(layer2-trigger/pipeline 零改动)。
  - 存量迁移 `bin/_migrate_card_ids.py`:18 张 slug 卡 id 统一为
    `card::<sid>`,3 张「空 sessions AI 尸体卡」按 workspace 唯一性
    认领回真实会话(名字保留)或删除;迁移前整份 cache 备份。
  - thread 层级移除(降为 card);DD-016 手动合并卡(`/api/merge` +
    `initiative_links.json` + 「合并到…」按钮)退役——卡=session,无可合并。
  - 真实生产快照对照验收:差异全部归因为「机械更正确」(含救回一条
    98 轮从未被 AI 铸卡的会话);装配器 13 个单测 + 全套件绿。

### Added

- **DD-034: 子卡自己是合并 agent**(`cdff798`):砍掉「合并 ⊳」agent 卡 ——
  合并 = 把指令注入子卡自己的会话(活卡 send-keys / 死卡带全上下文 resume),
  在子卡分支上 merge 目标;落地 = FF 目标到子卡分支 tip;**落地后子卡保留**
  (可继续使用,手动 × 关闭)。落地后的新提交天然随落地带走。保留串行队列/
  三闸门/WIP 拦截/人类一闸。`/api/data` 暴露 merge_jobs,子卡行三态按钮。
- **P11.0: cache 写锁**(`c9853f5`):`bin/_cache_lock.py`;/api/save、delete、
  archive、tombstone 与 classify 的 overrides 消费走同一把 fcntl 锁。
- **UI 审视五项落地**(`0fc4ce0`):首访默认「按注意力」视图;脑图默认折叠;
  tips 气泡缩成猫图标 hover 展开;「待查看」HUD 权重对齐 RANK;idle 行内嵌
  artifact chip;全闲置提示;归档纵向排列。

### Added

- **落地自动追赶**(DD-031 跟进,`f77b88d`):落地遇「目标分支已前进(非 FF)」
  或「子卡在合并后又有新提交(会被静默丢弃)」时,不再只甩提示让人手动催 ——
  serve 直接把追赶指令注入合并 agent 的 tmux 会话,UI 提示「已自动通知,
  解完再点落地」。新增 catchup/abort 集成测试场景。
- **spawn trust 边界**(`1c5c5a3`):未被 Claude 信任过的仓库里 spawn 子卡会
  无声卡在 folder-trust 弹窗(`--dangerously-skip-permissions` 不豁免)。现在
  spawn 响应带启发式 trust_warning(警告不拦截);捕获线程 15s 无 sid 时探测
  pane,占位卡显示可操作的「⚠ 等 trust 确认」。
- **DD-032 发现点**:起子卡弹窗底部提示「对话里说拆子卡即可 fan out」。

### Fixed

- 子卡 running 不再传染主卡归带(只保留 needs_you 上卷;子卡活动由 ⑃ 徽章
  表达,主卡永远显示自己的真实状态)(`1041781`)。
- 关闭合并 agent 卡(或合并中的原子卡)现在会取消 merge job 并推进队列 ——
  此前 job 卡死 resolving 永久占住串行锁,之后所有合并被堵死(`1041781`)。
- 关卡删分支按真实分支名(合并 agent 在 merge-<slug> 上,旧代码硬编码
  worktree-<slug> 永远删不中)(`1041781`)。
- toast 提到 z-index 90,不再被终端遮罩盖住(`f77b88d`)。

### Changed

- **物理退役旧双表**(`0712976`):`pending-cards.json` 零读者 → 5 处写全删,
  `bin/_pending.py` + 其测试退役(-366 行);`subcards.json` 停写新条目,
  遗留读 union 与关卡清理保留。

### Added

- **DD-030: 创建卡统一身份** (commits `d5ab024` → `9848ef2` + `88571dc`).
  废弃了「占位卡 + 真卡交接」的双身份机制(bug 根源),改为一条 session
  一张 `card::<sid>` 卡、创建即定型。

  - `bin/_created.py` 统一缓冲注册表(取代 `pending-cards.json` /
    `subcards.json` 双表)。token→sid 捕获后卡 id 永不再变;父链接
    carry-forward 写进卡身上,稳态缓冲为空。
  - classify 对每个缓冲条目强制认领进 `card::<sid>`,AI 的好名字/进展
    同步拷贝,`dedup_by_session` 兜底保证不出现双卡。
  - 「准备中」降级为正交徽章:有没有 AI summary 决定是否显示 `准备中…`,
    band 永远走规范 live→classify 逻辑;删除 `bandFor` 里 `if(pending) return
    running` 等特例,彻底消除「状态转换一团糟」根因。
  - 创建卡(主+子)在 classify 认领前永不被噪声过滤器淘汰(`commit 60e3f6c`)。
  - 删除「准备中」卡能真正删掉(移植 task-ee1695 子卡发现的修法,
    `commit 88571dc`)。

- **DD-031: 子卡合并闭环** (commits `4f8200d` + `c291984`).
  黄金场景「fan out → 并行推进 → 一键合并回主干」首次真正闭合。

  - `bin/_merge.py`:串行队列(`merge-jobs.json` + fcntl 锁);
    `evaluate_precheck` 三道闸门(无新提交拒、目标不存在拒、未提交改动警告);
    `landing_plan` 判落地路径(干净→ff_here / 有 WIP→blocked_wip /
    未 checkout→push_refspec)。
  - **合并 agent**:点合并 → spawn 一张 `merge-<slug>` 子卡在独立
    worktree 里 `git merge + 解冲突 + commit`;解不动时转 `needs_you`。
  - **落地**:合并 agent 干完后人工点「落地▸」→ 主卡分支 FF;有 WIP 则
    409 拦截,让你先 commit/stash。落地成功自动关原子卡+合并 agent,
    并起串行队列里的下一个。
  - **cockpit** 两阶段按钮:普通子卡显示「合并」(内联目标分支选择),
    合并 agent 显示「落地▸」;subrow + 会话族侧栏两处均已接入。

- **DD-032: stray-subcards 独立 SKILL** (commit `745060d`).
  对话 fan out 子卡从用户私人 CLAUDE.md 指令块升格为产品。

  - `skills/stray-subcards/SKILL.md` 覆盖触发词、三原语
    (`stray spawn` / `stray subtasks` / `stray send`)、六步工作流、
    反模式(禁止用内置 Task 工具/后台 agent 替代 `stray spawn`)。
  - `bin/install-skill.sh` 同时安装 `stray` + `stray-subcards` 两个 skill;
    `bin/uninstall.sh` 同步移除。
  - 合并入口今轮不开对话触发,引导用户去驾驶舱点「合并」按钮(DD-031
    路径先经受真实使用)。

- **测试基建**:
  - `STRAY_*` 隔离 env 覆盖(commit `44ee940`):`STRAY_CACHE_DIR` /
    `STRAY_PROJECTS_DIR` / `STRAY_PORTS` / `STRAY_TMUX_SOCKET` /
    `STRAY_NO_BG` — serve.py 一套测试专用路径,生产实例零污染。
  - `tests/test_merge_e2e.py` 四场景集成测试(commit `fe4437d`):
    真实 serve + 真实 git repo + PATH 假 `claude`(执行 `DO:<shell>` /
    扮演合并 agent)。覆盖:单子卡合并落地、冲突解决、串行队列、
    主卡 WIP 拦截。

### Fixed

- **ttyd 闸门挡死子卡 spawn** (in commit `fe4437d`): `/api/new-session`
  的 ttyd 存在性检查一刀切拦截了子卡请求(子卡 spawn 不需要 ttyd)。
  修法:ttyd 检查移到非子卡分支。
- **落地 WIP 检查被未跟踪文件永久误报** (in commit `fe4437d`):
  `git status --porcelain` 把 `.claude/worktrees/` 等未跟踪目录算进脏改动
  → 任何 repo 落地永远被 `blocked_wip` 挡住。改用 `-uno` 只看已跟踪变更
  (FF 不碰未跟踪文件,路径冲突 git 自己会拒)。
- **teardown 中途双 HTTP 响应** (in commit `fe4437d`):
  teardown / subcard-close 内部调 `_handle_terminal_close` 时提前发出
  HTTP 200,客户端在服务端清理完成前就收到成功。改为抽出不回复的
  `_close_terminal` 供内部复用;teardown 失败日志打 stderr 不再静默。
- **落地竞速泄漏合并 worktree** (in commit `fe4437d`):
  合并 agent 的 worktree 在特定竞速下未被清理,已加确定性兜底清理。
- **子卡关闭后 claude 僵尸** (commit `42906ed`):
  spawn 的 holder 以 token 命名(`stray-<token8>`),sid 捕获后终端表
  重 key 成 sid,但 `_close_terminal` 仍用 `sid[:8]` 重构名字 →
  `kill-session` 永远打偏,子卡/合并 agent 的 claude 关闭后继续以
  僵尸 tmux 会话存活。修法:终端表每条记录显式存 holder 名,关闭时
  以记录为准。
- **live 状态误判「运行中」** (commit `f033467`):
  `os.path.getmtime(jsonl)` 被非 turn 事件(ai-title、file-history、
  子 agent sidechain 等)顶高 mtime → 没发消息也变 running。改为
  `_last_turn_epoch()` 只取最后一条真实主会话 turn 的时间戳。

### Changed

- **serve.py 路由表化** (commit `b4a2d34`): `do_GET` / `do_POST` 改为
  声明式路由表(`_GET_ROUTES` / `_POST_ROUTES`),18 + 11 个端点覆盖。
  子卡/合并家族(spawn / close / merge / land / subtasks,~500 行)
  整体迁入 `bin/_subcard_api.py` mixin,与主 serve.py 解耦,方便独立测试。

- **Three-tier work items** (DD-014, commits `d321620` + `270805d`).
  Every initiative now carries a `level` of `thread`, `card`, or
  `chip`, plus an optional `parent_thread_id` linking a card/chip into
  a thread. Schema is v3.

  The dashboard splits each workspace into three tiers:

  - **Threads** render as poker-style stacked decks at the top of the
    workspace, with two rotated backplate cards behind giving the
    "stack of paper" look. Hover spreads the stack; clicking opens
    the thread's full card. Member cards/chips appear as compact
    pills inside the deck.
  - **Cards** keep the existing grid layout, now scoped to
    initiatives without a parent thread.
  - **Chips** are compact pill-shaped tags for tiny work — 1-session
    lookups, one-off questions. They sit at the bottom of each
    workspace and open as a popover when clicked.

  Stability follows the DD-011/012/013 mechanical-floor pattern:

  - `apply_promotion_cooldown` forces every newly-discovered
    initiative to `chip` on its first round (no "fanfare for a
    one-off" failure mode).
  - `enforce_level_monotone` makes `level` a one-way ratchet —
    chip → card → thread only, never reverse. AI demotion attempts
    are reverted.
  - Cold initiatives freeze `level` / `parent_thread_id` /
    `level_set_at` byte-identically to PRIOR, matching the existing
    §5 cold rule.

  Migration is transparent: v2 dashboard.json renders as all-cards
  (the existing layout) until the next pipeline run produces real
  AI-assigned levels. `level: "card"` is the default for every
  v2 initiative.

## [v0.8.0] — 2026-06-06

自 v0.7.0 起 105 个提交。「外部资源采集 + 终端硬化 + 并行子卡设计」。

### Added

- **DD-021 外部资源采集**:源头收紧 artifact(砍 commit / 本地文件路径、doc 仅外链、
  新增 worktree),终端右侧资源面板(MR/CR/ISSUE 一键直达 + 去重 + 语义标题),
  安装时全局提示词让 claude 打印全 URL,识别 Aone 需求/CR/MR 链接。
- **DD-020 注意力模型**:`awaiting_user` / `next_step` / 机械进展。
- **DD-019 会话内分段(sealed)**:一条会话可浮出活卡 + 封存卡。
- **终端硬化**:holder(tmux)跨 serve 重启/页面刷新存活、DOM 渲染器修复复制、
  `-I` 注入抑制浏览器右键菜单、打开有加载态、「＋新建任务」(`/api/new-session`)。
- 卡片行:右钮一键直开终端、卡名可框选复制、收起全部、终端 tab 用语义名;
  笔记本窄屏资源面板停靠在终端旁;归档 = 完成进「今天完成」。

### Changed

- README(中英)、ARCHITECTURE、TROUBLESHOOTING 改为「注意力驾驶舱」形态。
- 设计文档 DD-022(worktree 一等公民)/ 023(环境式下一句)/ 024(测试体系 + 清理)
  / 025(并行子卡)落档。

## [v0.7.0] — 2026-05-26

A "make the dashboard tell the truth" release. Three classes of bugs
showed up after extended use: artifacts silently disappearing from
cards, task lists growing without bound, and `done` cards detaching
from continued session activity. Each got a design doc (DD-011 amend
through DD-013) and a mechanical guarantee — AI is now advisory; the
post-process is authoritative for anything the user cares about. Plus
an in-place auto-updater so users actually get future fixes.

### Added

- **Artifact monotonicity** (commit `c5452a0`). MR / PR / CR / issue /
  commit links no longer vanish when AI rewrites a card. After Layer 2,
  a mechanical aggregator unions PRIOR + every contributing session's
  frontmatter + AI output, keyed by `url → (type, ref_id) → (type, title)`.
  Once an artifact's status reaches `merged|closed|wontfix|released|
  stale|rolled-back|pushed`, it's frozen. Each artifact row in the
  modal grew a ✕ button writing to `user_overrides.json:hidden_artifacts`
  (persistent — only the user removes artifacts).
- **DD-012 — Layer 1 reuses PRIOR task wordings** (commit `679d366`).
  `bin/summarize.py` now feeds the session's existing initiative tasks
  back into the Layer 1 prompt; Rule 12 in `prompts/summarize-session.md`
  forbids translating, retagging (`[F1-body]`), or expanding a PRIOR
  title. Stops the unbounded growth where every Layer 1 rerun produced
  a slightly-different phrasing that became a new permanent task.
- **DD-012 tail — Consolidate-duplicates button** (commit `e02fc84`).
  When a card has ≥ 8 pending tasks, a ✨ "Consolidate duplicates"
  button appears in the footer. Click → Haiku scans the list, returns
  groups of `{keep, cancel}` with reasons → preview modal → confirm
  pushes cancellations through the existing `task_toggles` override.
  Tested on a 41-pending card: 7 groups, 9 cancels, ~$0.01.
- **DD-013 — `init.status` is mechanically derived** (commit `0963540`).
  AI was carrying `PRIOR.status: done` forward even when the underlying
  session had clearly resumed. New `enforce_hot_initiative_status` in
  `classify.py` recomputes status for every hot initiative directly
  from contributing sessions' `status_guess`, overwriting AI's output.
  Done cards no longer freeze when work continues.
- **Auto-update** (this release).
  - `stray --check-updates` — print installed vs. latest tag.
  - `stray --update` — `git pull --ff-only` to the latest tag.
  - `stray --serve` startup checks at most every 24h and, when running
    interactively, prompts `y/N` to upgrade in place.
  - Dashboard green banner when a new version is available, with an
    "Update now" button (POST `/api/update`) and "Not today" dismissal
    that stays hidden until a newer version ships.
  - Backed by `bin/_updates.py` + `cache/update_state.json` + a daemon
    thread in `serve.py` that re-checks every 24 hours.

### Fixed

- **Archive zone bucketing** (commit `6cc7eef`). Cards archived today
  were appearing under "上周归档" / "更早归档" because the UI keyed
  buckets on `init.last_activity_at` (when the work happened) instead
  of `archived_at` (when the card was archived). The persisted
  timestamp is now preferred. Buckets older than this week also
  collapse by default; click the header to expand.
- **Frontmatter parser robustness** (in commit `0963540`). Layer 1
  sometimes drops the closing `---` fence on a summary file. The
  strict parser then treated the whole file as bodiless, which made
  `is_hot()` return False and silently dropped the session out of
  every Layer 2 batch. The parser now falls back to the first
  markdown heading (`^# `) as the boundary.

### Changed

- **`stray --serve` auto-syncs on first run** (commit `c4d02b2`). When
  `cache/dashboard.json` is missing or empty, serve kicks
  `pipeline-run.sh --all-dirty --force-classify` in the background so
  a fresh install reaches a populated dashboard within a minute or two
  without the user having to know about `--refresh`.
- **`/stray-refresh` slash command retired** (in commit `c4d02b2`).
  Redundant alongside `stray --refresh` from the shell, the dashboard's
  🔄 button, and the new auto-sync. `bin/install.sh` sweeps up the
  obsolete file on the next install; `bin/uninstall.sh` already
  cleaned it.
- **README rewritten for a wider audience** (commit `f038ff0`). Both
  English and Chinese open with the user problem ("you're juggling
  five things in Claude Code, they blur together") and position the
  tool as a Claude Code plugin that auto-summarizes and classifies.
  Implementation jargon (`jsonl`, "3-layer Haiku pipeline", DD-XXX,
  etc.) is gone from the top-level README and tucked under `docs/`.

### Promo / docs

- **Promo screenshots** for both English and Chinese README
  (`docs/assets/screenshots/{en,zh-CN}/01-overview.png` ... `05-filter-active.png`).
- **Reproducer kit** at `bin/_screenshots/` — mock-data generators
  (`make-mock-zh-CN.py`, `make-mock-en.py`), the Playwright capture
  script (`playwright-shots.js`), and a README that walks through the
  "pause + stash + RO-lock + shoot + restore" dance.

## [v0.6.1] — 2026-05-20

Hotfix: safer install story. v0.6.0's recommended "paste `Read URL
and install it` into Claude Code" pattern is correctly blocked by
Claude Code's prompt-injection guard and shouldn't have been the
default. Replaced with a plain `curl | bash` flow, and moved the
default install location out of the user's project directory.

### Added

- **`bin/quick-install.sh`** — one-line installer. Standard usage:
  ```
  curl -fsSL https://raw.githubusercontent.com/Icesource/claude-stray/main/bin/quick-install.sh | bash
  ```
  Pre-flight checks (git, python3 ≥ 3.9, claude CLI), clones to
  `~/.claude-stray/` (override via `INSTALL_DIR`), runs
  `bin/install.sh` + `bin/install-skill.sh`. Tweakable via
  `INSTALL_REF` (branch/tag), `LANG_CHOICE`, `NO_SKILL=1`.

### Changed

- **Default install location: `~/.claude-stray/`** (was `~/Code/claude-stray/`).
  Matches the `~/.fzf` / `~/.nvm` / `~/.oh-my-zsh` convention — the
  directory is the tool's own home, not the user's dev workspace.
  Existing installs at the old path keep working (install.sh
  operates on whatever directory it's run from); the change applies
  only to new installs via `quick-install.sh`.
- **README install path** (en + zh-CN): "Option A" is now the
  `curl … | bash` one-liner. The "Read URL and install it" prompt-
  in-Claude-Code pattern is gone — Claude Code correctly flags it as
  prompt injection.
- **SKILL.md** Install section: instructs the agent to send users to
  a terminal command, NOT to suggest pasting "Read URL and install"
  into the chat. Install path references updated to `~/.claude-stray/`.

## [v0.6.0] — 2026-05-20

Rebrand + SKILL-based install + tips quality pass.

### Changed

- **Rename: `claude-code-worktree` → `claude-stray`.** The project is
  rebranded to `claude-stray` — short, references the pixel cat
  mascot, and (intentionally) signals "Claude Code companion tool" via
  the `claude-` prefix. Touches the project name, the CLI binary
  (`mindmap` → `stray`), slash commands (`/mindmap*` → `/stray*`), and
  canonical data files (`cache/mindmap.json` → `cache/dashboard.json`,
  `cache/mindmap.html` → `cache/dashboard.html`).
- Tips additions: rotation cadence is 2h (was 6h), batch size is 20
  with intentional 8/6/3/3 split (curiosity-heavy), required
  `source_url` on curiosity + wisdom tips, anti-fabrication prompt
  rule, scenic wisdom tone.
- Tips bubble UI: walking pixel cat mascot (CC0 sprite from
  OpenGameArt), draggable position with localStorage persistence,
  inline `↗` source link per tip, Fisher-Yates shuffle so categories
  don't cluster across rotations.

### Added

- **`SKILL.md` for one-line install via the main Claude Code agent.**
  `bin/install-skill.sh` drops the markdown into
  `~/.claude/skills/stray/`. The SKILL is deliberately restrained:
  its frontmatter leads with "read primarily by the HUMAN, not by
  you" so the agent doesn't try to narrate the dashboard. Activates
  only for install/uninstall and the small set of management
  actions (open, refresh, pause/resume the plugin, check this
  plugin's own cost). Includes a "What this is NOT" table that
  steers the agent away from over-reaching prompts like "how much
  have I spent on Claude" (the plugin only tracks ITS OWN AI cost,
  not total Claude usage) or "pause Claude" (the plugin can only
  pause its own pipeline).
- **README rewrite** (English + zh-CN) — dashboard-first framing,
  SKILL install promoted as the recommended path, per-layer cost
  table updated, troubleshooting points at `stray --diagnose`.
- **`stable` branch + `v0.5.0` tag.** `docs/RELEASE.md` documents the
  branch model (`main` for dev / `stable` for daily-use / topic
  branches for features), SemVer rules, release checklist, and
  hotfix path. Daily use should now run `git checkout stable`.
- Legacy aliases preserved through the rename: `~/.local/bin/mindmap`
  symlinks to `bin/stray`, and `/mindmap` + `/mindmap-refresh` slash
  commands install alongside `/stray` + `/stray-refresh`. Both will
  be removed in v0.7.0.
- `bin/_migrate_to_stray.sh` — one-shot migration script that renames
  local cache files, updates `~/.claude/settings.json` hook paths,
  and moves `~/.claude/skills/mindmap/` if present.
- `bin/uninstall.sh --purge` mode for squeaky-clean removal: also
  wipes `cache/`, prompts y/N before deleting the Claude Code
  session transcripts at
  `~/.claude/projects/-Users-<you>-Code-claude-stray/`, and prints
  the `rm -rf` command for the repo source itself. Default
  uninstall now also removes `~/.claude/skills/stray/` (was leaking
  before) and warns if `bin/serve.py` is still running.

### Fixed

- **Artifact URL synthesis.** Layer 1 (`prompts/summarize-session.md`)
  was reading the URL-pattern table as a construction template
  whenever a session mentioned an MR/CR/issue by number only.
  Result: hallucinated URLs like
  `code.devops.example.com/merge_requests/<id>` for environments
  whose real code host is
  `code.example.com/<group>/<repo>/codereview/<id>`. Both prompts
  now lead with "NEVER synthesize a URL" and accept artifacts with
  `ref_id` but no `url`. Layer 2 dedup falls back to (`type`,
  `ref_id`) when `url` is absent on either side.

### Roadmap

- `P16 — Tips quiz (spaced reinforcement)`: persist every shown tip,
  weekly cloze / MC / free-recall quiz so the rotating content
  actually sticks. Source URL is the trust anchor on every answer.
- `P17 — Persona accretion (digital twin prompt)`: hook-driven
  distillation of the user's tone, style, frustration triggers into
  an accumulating persona file that can seed any future agent with
  the user's voice.

## [v0.5.0] — 2026-05-19

First versioned release. Everything from project inception through the
tips-bubble redesign is collapsed into this single entry — earlier
commits weren't grouped under a tag.

### Added

- **AI pipeline (DD-001 → DD-002)**: three-layer extract / summarize /
  classify pipeline, hot/cold session stratification, dirty tracking,
  coalesced Layer-2 triggers via `pipeline-run.sh`.
- **Card dashboard** (`bin/render-html.py`): per-initiative cards,
  workspaces sidebar, status filter chips, search, sticky toolbar.
- **Card detail modal (DD-003)**: artifact extraction (CR / MR / PR /
  issue / branch / commit / tag / doc), blocker tracking, blocker chip
  on cards.
- **Lifecycle pause/resume (DD-005)**: opt-in pipeline lifecycle —
  the user can pause AI work from the dashboard (`POST /api/lifecycle`),
  banner appears when paused, all background AI calls become no-ops
  until resumed.
- **Cost alarm (DD-004 partial)**: cost-log snapshot helper, console
  warning on serve startup when daily budget is hot.
- **Derived AI features (DD-006)**: weekly report (`bin/derived/
  weekly_report.py`), next-steps suggestions, tips ticker, wellness
  nudges. All run on the in-serve scheduler.
- **Tips bubble (multiple iterations)**: header ticker → bottom-right
  banner → floating speech bubble with walking pixel cat (CC0 asset
  from OpenGameArt, inlined as data URL). Draggable to any position
  with localStorage persistence. Per-tip `↗` source link opens
  canonical references in a new tab.
- **Local server** (`bin/serve.py`): unified HTTP front for the
  dashboard, override saves, AI refresh trigger, derived scheduler.
- **Task model (DD-008 → DD-011)**: tri-state status
  (`pending | done | cancelled`) stored only in `mindmap.json`. AI is
  additive-only; user has full toggle/delete authority. Earlier DDs
  (008/009/010) superseded by DD-011's single-store design.
- **Versioning & release docs** (this release): branch model
  (`main` for dev, `stable` for what runs locally, topic branches for
  features), SemVer 0.x rules, `CHANGELOG.md`. See
  [docs/RELEASE.md](docs/RELEASE.md).

### Changed

- **Tip cadence** reduced from 6h to 2h (`bin/serve.py`,
  `bin/derived/tips.py`) so the rotation feels fresh across a workday.
- **Tip batch size** raised from 4 to 20 with an intentional 8/6/3/3
  split (curiosity-heavy) and required `source_url` on every curiosity
  and wisdom tip; anti-fabrication rules in the prompt.
- **Tips rotation order** shuffled (Fisher-Yates) so categories don't
  cluster in a single block.

### Removed

- `cache/task_archive/` directory and `/api/task-history` endpoint
  (folded back into `mindmap.json` per DD-011). Migration handled by
  `bin/_migrate_dd011_tasks.py`.

### Fixed

- `task_archive` getting wiped to `[]` when a round had zero current
  tasks (pre-DD-011, but kept here for historical context).
- `pollAndApply` not refreshing lifecycle state until the mindmap
  itself changed.
- Archive expander button doing nothing because of browser dialog
  suppression on `window.confirm` — replaced with a custom in-page
  modal.

[Unreleased]: https://github.com/Icesource/claude-stray/compare/v0.10.0...HEAD
[v0.10.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.10.0
[v0.9.1]: https://github.com/Icesource/claude-stray/releases/tag/v0.9.1
[v0.9.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.9.0
[v0.8.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.8.0
[v0.7.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.7.0
[v0.6.1]: https://github.com/Icesource/claude-stray/releases/tag/v0.6.1
[v0.6.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.6.0
[v0.5.0]: https://github.com/Icesource/claude-stray/releases/tag/v0.5.0
