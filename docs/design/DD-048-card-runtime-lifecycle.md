# DD-048: 卡片运行时状态模型、生命周期与用户流程

**Status**: Accepted — P1 已通过隔离验收并切换生产 9876
**Date**: 2026-07-18（2026-08-10 更新运行态权威与 `/clear` 语义）
**Supersedes**: DD-030 中 `pending::<token> → card::<sid>`、失败占位卡 TTL 自动消失和“按 sid 才能打开”语义
**Completes**: DD-046（卡身份与 Session 解耦）、DD-047（工作面客户端状态内核）
**Keeps**: DD-020 的注意力分带目标、DD-033 的机械装配、DD-045 的多 Agent 接口

---

## 0. 结论先行

Stray 目前的问题不是某一个 loading 或 terminal bug，而是五个不同概念被同一个 `sid/status`
隐式代表：

1. 卡片是否存在；
2. Agent 会话是否创建并绑定；
3. Agent 当前在做什么；
4. webterminal 是否可交互；
5. 用户是否打开了工作面。

新模型把它们拆成正交状态，并确定唯一所有者：

| 层 | 回答的问题 | 权威所有者 |
|---|---|---|
| Card | 这件工作是否存在、叫什么、在哪个仓库、是否归档 | Card Store |
| Launch Attempt | 这一次启动进行到哪一步、为什么失败 | Card Store |
| Session | 这张卡绑定了哪段 Claude/Codex 对话 | Card Store；SessionStart 是绑定证据 |
| Agent Turn | AI 在跑、等人、完成待看，还是可继续 | SQLite Attention + 当前 Card 所有的 live driver 观测 |
| Terminal | holder/ttyd/WebSocket 是否可交互 | Terminal Supervisor |
| Workbench | 哪些卡被打开、当前 tab、reader 内容 | Workbench State |

**硬原则**：

- 卡在点击“创建”时就获得永久 `card_id`，永不因 sid 到达而改名。
- 卡可以在没有 Session、没有 terminal、Agent 已退出时继续存在并可打开。
- Session 可以恢复或换段；terminal 可以随时重建；二者都不是卡本身。
- 关闭 tab 只关闭视图，不删除卡、不杀 Agent、不清 Session。
- 失败启动永不静默消失。原卡原地显示失败阶段，可重试或删除。
- “闲置”只表示一张**已经有可继续对话**的卡当前没有待办；没有 sid 的新卡绝不叫闲置。

---

## 1. 触发本设计的真实故障

隔离 Docker 中创建新卡后，用户看到 terminal 变灰、无法输入；关闭 tab 后从看板重开，提示
“没有关联对话”；新卡同时落入“闲置”。现场数据为：

```text
created-cards.json: token=new-028660f5, sid=null
terminals.json:     token 对应 ttyd pid/port 仍在注册表
live/:              没有该卡的 Session live 记录
dashboard:          id=pending::new-028660f5, sessions=[]
```

这里没有一个状态能够表达“卡已创建，但 Agent/Session 没建立，terminal 看似存活却不可交互”。
因此当前系统分别做出了三个局部正确、整体错误的判断：

- 看板：没有 live 信号，只能按普通 `active` 卡落入闲置；
- terminal：pid 仍在，所以认为可复用；
- 重开：没有 sid，所以认为没有对话可 resume。

请求日志持续返回 200，说明并非整个服务卡死，而是**多份状态已经分叉**。继续修单个 if/timeout
只能改变下一次分叉的形状。

当前状态源与目标归属：

| 当前来源 | 当前承担的职责 | 问题 | 目标 |
|---|---|---|---|
| `cards.json`（`_cards.py`） | 稳定卡 id 与 Session 链 | 新建路径没有完整使用 | Card Store 的 `cards/sessions` |
| `created-cards.json` | token、sid、父子、占位卡 | 同时像注册表、状态机和渲染源 | 只迁为 Card + Attempt，不再存在 |
| `terminals.json` + `_TERMINALS` | pid/port/holder | pid alive 被误当 interactive | Terminal Supervisor 的 observed state |
| `live/<sid>.json` | Agent turn 状态 | 无 sid 时整张卡无状态；旧 sid 可打架 | 当前 Session 的 attention 输入 |
| `dashboard.json` | 卡片与状态 read model | 被当成部分权威源，刷新有交接 | 纯派生，只负责展示内容 |
| `terminal-tabs.json/localStorage/DOM` | 工作面 tab | 多入口各自恢复、异步覆盖 | 单一 Workbench State + revision |

---

## 2. 领域对象与身份

### 2.1 Card：用户工作的永久容器

```jsonc
{
  "id": "card::<uuid4>",
  "name": "排查 Flink UDF 依赖污染",
  "agent": "codex",
  "cwd": "/workspace/sandbox",
  "parent_id": null,
  "worktree": null,
  "work_state": "active",
  "runtime_policy": "active",
  "created_at": "...",
  "current_session_id": null,
  "current_attempt_id": "attempt::<uuid4>",
  "generation": 1
}
```

- `card_id` 在 `CreateCard` 事务内生成，API 返回前已经持久化。
- 旧卡的 `card::<sid>` 字符串原样保留，但从此只当不透明 id，不再从中解析 sid。
- 唯一例外是兼容入口收到一个形如 `card::<sid>` 的旧引用，而 `sessions.sid` 已明确属于
  另一张稳定 Card：Session 唯一索引优先，旧引用解析到稳定 Card，不能让后来导入的机械
  id 铸出第二张影子卡。
- 主卡、子卡和自动发现卡使用同一个对象。子卡只多 `parent_id/worktree`，不另造生命周期。
- 一张卡是一条连续工作线，可以由多个物理 Session 段续接；不是多个不相关任务的聚类。

### 2.2 Session：可追加的对话段

```jsonc
{
  "sid": "019f...",
  "card_id": "card::<uuid4>",
  "agent": "codex",
  "source": "startup | resume | fork | external",
  "ordinal": 1,
  "transcript_path": "...",
  "started_at": "...",
  "ended_at": null
}
```

- `ordinal` 最大的 Session 是 current；只有 current 参与实时分带和 terminal resume。
- 历史 Session 不删除，卡片刷新/Agent fork 后仍能查看此前历史。
- Hook 只知道 sid，因此 Store 维护 `sid → card_id` 唯一索引。

### 2.3 Launch Attempt：每次启动的可审计过程

```jsonc
{
  "id": "attempt::<uuid4>",
  "card_id": "card::<uuid4>",
  "generation": 1,
  "launch_token": "launch::<uuid4>",
  "phase": "waiting_session",
  "phase_since": "...",
  "error_code": null,
  "error_detail": null
}
```

重试会产生新 attempt 并递增 `card.generation`。旧 attempt 的迟到 Hook、pid 回报或 iframe
事件因为 generation 不匹配而被记录但不能覆盖当前状态。

### 2.4 Terminal Instance：可抛弃、可重建的适配器

Terminal 不等于 Session。它由两层组成：

1. **holder**：tmux 内运行 Agent，是对话进程的家；浏览器断开不应杀它；
2. **adapter**：ttyd/WebSocket，把浏览器连接到 holder；坏了可以原地重建。

这两层也不能共用一条“当前终端”记录。实现中分别保留四种事实：

- `terminal_instances`：面向 Card 的 holder/transport 生命周期观察；
- `terminal_runtime`：当前 adapter 的路由投影，只回答“这个身份现在连到哪里”；
- `terminal_adapter_instances`：每一次 ttyd spawn 的持久化进程台账。旧 adapter 被替换后，
  台账仍保留到它被精确停止并进入终态。
- `terminal_holder_instances`：每个 `holder_kind + namespace + name` 的持久化所有权台账。
  即使 tab/current runtime 消失，Card 删除仍可按该精确身份停止 holder。

```jsonc
{
  "id": "terminal::<uuid4>",
  "card_id": "card::<uuid4>",
  "attempt_id": "attempt::<uuid4>",
  "session_id": "019f... | null",
  "holder_phase": "starting | alive | exited | unknown",
  "transport_phase": "absent | starting | connecting | interactive | disconnected | failed",
  "pid": 123,
  "port": 456,
  "heartbeat_at": "..."
}
```

pid 存活只证明进程存在，不能证明浏览器可输入。`interactive` 必须由真实 WebSocket + ttyd
握手/首帧确认，而不是由“spawn 没报错”推断。

每次 spawn 必须先写入带唯一 `adapter_id` 的 `reserved` 台账，再启动进程并回填精确
`pid + port`，最后进入 `active`。token 绑定为真实 sid 时，当前身份可以原地 rekey，但
`adapter_id`、路由、端口和进程所有权不能改变。替换或移除当前投影只把旧 adapter 标记为
`retiring`；只有持有当前 cache owner lease 的服务，在台账的 `route + port + pid` 与真实
argv 全部一致时，才允许停止它并写入 `stopped/failed` 终态。

holder 没有可复用的稳定 PID，因此以 tmux socket（namespace）或 screen namespace 加
session name 作为精确进程槽身份；它只能由唯一 `holder_id` 认领。token 绑定 sid 时只更新
当前 identity/session，`holder_id + namespace + name + Card/generation` 不变。关闭 tab 不结束
holder 台账；显式刷新、Card 删除或确认失败才把它提交为 `stopped/failed`。schema v7
迁移会创建空 holder 台账并给 current runtime 增加引用，但不会从旧投影或进程扫描猜测历史
所有权；唯一 serve owner 恢复并核对当前行时才登记精确 holder。

tmux/screen session name 是可复用的进程槽，不是实例 id。同名 holder 丢失后恢复时，必须
再次绕过缓存确认该精确 namespace/name 仍不存在，先把旧 holder 台账提交为 `failed`，再为
新进程分配新的 `holder_id`。若二次确认时 holder 已重新出现，则拒绝覆盖，既不能把旧实例
误结案，也不能杀掉刚出现的 Agent。

反过来也同样成立：一次瞬时 TCP connect 失败不能证明仍存活的 ttyd 已死亡。后台 reaper、
`/api/terminals` 等 read model 轮询只允许基于可重复观察的进程/holder 事实更新展示，不能
在普通读路径里把一次短超时升级成清注册表、杀进程或让 tab 变灰的生命周期命令。只有服务
启动 reconcile 或用户显式 `OpenTerminal` 这样的正确性边界，才允许用有界重试诊断 adapter；
确认 transport 不可用后只替换 ttyd adapter，holder、Agent、Session、Card 和 tab 均保持
不变。

同一 runtime cache 还必须只有一个长驻 `serve.py` owner，端口不同不等于状态隔离。两个
server 会分别持有 `_TERMINALS` 内存快照；其中一个的 orphan sweep 会把另一个刚创建的
ttyd 当成重复残骸，并形成严格的周期性全 tab 断链。生产启动以
`cache/.locks/serve-owner.lock` 非阻塞抢占所有权，已被占用就快速失败；并行开发/验收必须
使用独立 `STRAY_CACHE_DIR`（Docker testbox 天然满足），不能只换 HTTP 端口。

进程扫描只能用于诊断和核对，不能反向发明所有权。`tmux` 的 detached 状态只表示当前没有
客户端 attach；它可能仍承载活跃 Agent，绝不是“孤儿”的充分证据。schema v6 升级只为
升级时仍是 current 且已知 `pid/port` 的 adapter 建立迁移台账；更老的未登记 ttyd 必须通过
显式离线维护按 cache、argv 和 current 投影逐个核对，普通启动/reaper 不得猜测领养或批量杀死。

---

## 3. 五条正交状态轴

### 3.1 工作状态 `work_state`（用户意图，持久）

```text
active ↔ parked ↔ completed → archived
                  archived → active（用户恢复）
任意非 deleted → deleting → deleted
```

- `completed` 是工作完成，不代表 terminal/Session 被删除。
- `archived` 从主看板移出但可恢复。
- `deleted` 是墓碑终态，只能由显式删除触发。

`work_state` 只表达工作语义，不能从 AI/旧 read model 推导是否允许进程继续运行。Card 另有
持久的 `runtime_policy=active|hibernated`：

- 用户明确执行挂起、完成、归档或删除时，在同一权威事务中提交 `hibernated`；
- 用户明确继续、解挂或恢复时提交 `active`；
- `hibernated` 禁止 terminal resume 和消息注入，Card 仍可打开只读历史；
- 迁移旧库时全部默认 `active`，即使旧卡已被 AI 标成 `completed`。只有新的用户命令才能
  产生破坏性休眠意图，避免把派生分类误当成杀 Agent 的授权。

状态提交成功后，当前 cache owner 才按 Card 的持久化 adapter/holder 台账做精确收敛。若
进程身份在收敛边界发生变化，命令必须返回“已提交、可重试”，不能回滚用户意图，也不能
用进程扫描猜测并停止别的会话。

### 3.2 启动阶段 `attempt.phase`（系统过程，持久）

```text
queued
  → provisioning_worktree
  → spawning_holder
  → spawning_terminal
  → starting_agent
  → waiting_session
  → ready

任一非终态 → failed | cancelled
failed → RetryLaunch → 新 attempt.queued
```

每一步都有 `phase_since` 和耗时。UI 不能再把五步压成一句无限期“正在恢复会话”。

### 3.3 Session 绑定 `conversation_phase`（派生）

| 值 | 定义 |
|---|---|
| `unbound` | 卡从未绑定 sid，且没有活跃 attempt |
| `binding` | 当前 attempt 正在启动/等待 sid |
| `bound` | `current_session_id` 存在且可找到 transcript/Agent 元数据 |
| `broken` | 记录了 sid，但 transcript、Agent 或映射不一致 |

### 3.4 Agent Turn `attention_phase`（当前 Session 实时状态）

| 值 | 含义 |
|---|---|
| `not_started` | Agent/terminal 已可用，但用户还没发第一句 |
| `running` | 已收到 UserPromptSubmit，且没有可验证的终止边界 |
| `needs_user` | 等授权、选择或补充输入 |
| `done_unread` | Agent 完成一轮，用户尚未查看/确认 |
| `idle` | 已查看且当前没有动作在执行，可随时继续 |
| `ended` | Agent 进程退出，但 Session 可 resume |
| `error` | Agent 级错误，需要用户处理或重试 |
| `unknown` | 暂时没有可靠遥测；不能自动等同 idle |

“用户已查看”的 acknowledgement 是显式事件，不能用“打开过页面”或定时器猜。

`attention` 表是唯一持久化投影，但 Hook 不是唯一事实源。直连 TUI 模式下没有一个可从旁路
查询另一个 Codex/Claude Code 进程内存状态的官方 API；因此当前显示态按以下证据层级合成，
这些观测不能反向创造 Card、Session 或生命周期命令：

1. 当前 Card 唯一的 live driver：精确 holder/process 存活与稳定 TUI 工作面；
2. Hook 提交的因果事件（Prompt、Stop、Permission、SessionStart/End）；
3. transcript/rollout 的持久化 turn 边界，只用于确认和恢复；
4. 缺少可验证 driver 时的有界 stale 降级。

若未来 Stray 改为自己通过 Codex app-server 或 Claude Agent SDK 驱动会话，则该同一 driver
发出的结构化 turn/thread 状态可提升为第 1 层权威。单独启动另一个 app-server 只能看到它
自己加载的 thread，不能权威查询当前直连 TUI。Codex 的持久化 goal 表示工作目标，不表示
此刻是否仍有 turn 在执行；它与 Card `work_state`、Agent Turn 必须继续分轴。

Codex 的 `Stop` 是候选边界，不是可直接提交的完成事实：Hook 返回后同一 turn 仍可能继续，
真正的终止事实是 rollout 中同一 `turn_id` 的 `task_complete`（`turn_aborted` 只表示中止，
不得伪装成完成）。Hook 信封必须保留收到的 `turn_id` 和 `transcript_path`，由 cache owner
延迟一个短确认窗后读取有界 transcript tail；Codex hook 只给 `turn_id`、没有
`transcript_path` 时，由 serve owner 通过当前 Card 的 Session aliases 解析原始 rollout；
未确认或无法解析的 Stop 只写 `CandidateStopIgnored` 审计事件，
不改变 Attention。续聊产生多个 SID 时，当前 Session 的 transcript 可以回落到同一稳定
Card 的历史 Session 路径，但看板/SSE 只用 `current_session_id` 决定当前 Attention；只有
`source=resume|compact` 允许这个 transcript alias。`source=clear` 表示新上下文：它追加新
Session、保持 Card/Attempt/generation/holder/terminal route，并把当前 Attention 重置为 idle，
绝不继承旧 Session 的 transcript 或 `task_started`。第一条新 Prompt 再转为 running。

### 3.5 Workbench View（用户视图，持久但不控制运行时）

```jsonc
{
  "profile": "default",
  "open_card_ids": ["card::A", "card::B"],
  "active_card_id": "card::B",
  "reader_by_card": {"card::B": {"open": [], "active": null, "mode": "hidden"}},
  "revision": 42
}
```

- Opt1、Opt3、桌面看板和 LAN 工作面读写同一份状态；last committed revision 胜出。
- `open_card_ids` 是用户可见的稳定排列，不是最近使用（MRU）列表：只允许首次打开追加；
  激活、重连、恢复和重复打开已有 tab 只能更新 `active_card_id`，不得改变数组顺序。
- 原生窗口的“显示/隐藏”可以是当前设备本地状态，但 tab、active card、reader 属于全局工作面。
- `TAB_CLOSE` 只改本表；不触发 `StopRuntime/DeleteCard/UnbindSession`。
- 空白 Codex 在 sid 绑定前允许 UI 用 launch token 发起显式 `OpenCard`；serve 必须先把
  token 解析回稳定 Card，再修改 Workbench。不能因为兼容身份以 `new-*` 开头就丢弃重开。
- 用户显式选择的前台 Card 在服务端对该命令完成因果排序前保持 pending；更早发起的恢复
  快照不能抢回旧 tab。命令响应后应废弃这些在途旧读，并服从后续更新的权威状态；
  token→sid 交接必须由该 terminal 的既有 route/Card 映射证明，不能按 cwd 或“最新 active”猜测。

---

## 4. 面向用户的显示状态（只派生，不反写）

一个卡片最终只显示一个主状态，但主状态由上述轴按固定优先级派生：

| 优先级 | 条件 | 看板分带 | 用户文案 |
|---:|---|---|---|
| 1 | `work_state=deleted` | 不显示 | — |
| 2 | `work_state=archived` | 归档 | 已归档 |
| 3 | 当前 attempt `failed` 且未绑定可用 Session | 等你 | 启动失败 · 可重试 |
| 4 | attempt 正在进行 | AI在跑 | 正在启动 Codex（具体阶段/耗时） |
| 5 | terminal 正在为打开的卡恢复 | 保持原分带 + badge | 终端重连中 |
| 6 | `attention=needs_user` | 等你 | 等待你的输入/授权 |
| 7 | `attention=not_started` | 等你 | 已就绪 · 等你开工 |
| 8 | `attention=running` | AI在跑 | AI 正在处理 |
| 9 | `attention=done_unread` | 待查看 | 已完成一轮 · 待查看 |
| 10 | `work_state=parked` | 搁置 | 已搁置 |
| 11 | `work_state=completed` | 完成 | 已完成 |
| 12 | `conversation=bound` 且 attention 为 idle/ended/unknown | 闲置 | 可继续 |
| 13 | `conversation=broken/unbound` | 等你 | 对话不可用 · 查看详情 |

关键约束：

- 新卡在 `ready + not_started` 时属于“等你开工”，不是闲置。
- `unknown` 不得覆盖一个更新的 `running/needs_user/done_unread`。
- terminal transport 失败不改变卡的工作状态和 Agent attention，只叠加可恢复 badge。
- summary 是否生成只影响名称/概述丰富度，绝不决定卡是否可打开或落在哪个分带。

---

## 5. 生命周期与状态转换

```mermaid
stateDiagram-v2
  [*] --> Creating: CreateCard / card_id 已落盘
  Creating --> Starting: LaunchQueued
  Starting --> ReadyForInput: SessionBound + TerminalInteractive + 无首轮输入
  Starting --> Running: 有 seed prompt + UserPromptSubmit
  Starting --> LaunchFailed: 任一启动阶段失败或超时
  LaunchFailed --> Starting: RetryLaunch（新 attempt/generation）
  ReadyForInput --> Running: UserPromptSubmit
  Running --> NeedsUser: Permission/Elicitation
  NeedsUser --> Running: UserInput
  Running --> DoneUnread: Claude Stop / Codex Stop + matching task_complete
  DoneUnread --> Idle: Acknowledge
  Idle --> Running: UserPromptSubmit
  ReadyForInput --> Recovering: terminal 断连
  Running --> Recovering: terminal 断连（Agent holder 可仍在运行）
  Recovering --> ReadyForInput: adapter 重连，Agent 未开始
  Recovering --> Running: adapter 重连，Agent 仍在跑
  Recovering --> LaunchFailed: holder/Session 均不可恢复
  Idle --> Archived: ArchiveCard
  Archived --> Idle: RestoreCard
  LaunchFailed --> Deleted: DeleteCard
  Idle --> Deleted: DeleteCard
```

这张图是用户看到的合成状态。内部仍保留正交轴，避免从 `Recovering` 猜测 Agent 是否 running。

### 5.1 超时不是删除

建议默认阈值（可配置，先用于可观测，不直接杀进程）：

| 阶段 | 软超时 | 行为 |
|---|---:|---|
| worktree | 10s | 显示阶段变慢，可展开日志 |
| holder/ttyd spawn | 5s | 标记 failed，保留卡和诊断 |
| terminal 首次连接 | 15s | 进入 disconnected，可重连 |
| Agent SessionStart | 30s | 显示 waiting_session 变慢；若空白 Codex TUI 已可交互，保持可输入且不判失败 |
| Hook 后摘要 | 60s | 只显示“概述生成中”，不影响可用性 |

晚到 sid 仍可绑定，但只有当前 generation/launch token 能把它设为 current。旧 attempt 的晚到
Session 进入审计记录，不得抢占新 attempt。

### 5.4 创建 token 与真实 Session 的交接约束

Codex 会把 `STRAY_CREATED_TOKEN` 继承给它启动的 hook、worker 和其他子进程。因此 token 到
真实 sid 的捕获必须遵守 **first-write-wins**：只有第一个有效 `SessionStart` 可以完成绑定；后续
`UserPromptSubmit`、`Stop`、资源 worker 或其他继承环境变量的进程不得覆盖它。否则卡、terminal、
JSONL 和资源会分别指向不同 sid，表面表现为“新卡灰掉”“没有关联对话”或重开永久 loading。

创建 API 返回临时身份后，服务端必须在同一个临界区先持久化 `TabOpened(new-*)`，再启动 holder。
真实 `SessionStart` 到达时，terminal registry 与 durable tab state 一起从临时身份原子 rekey 到 sid。
轮询同步不得删除仍处于该交接窗口的 tab；UI 是否 connected 以 ttyd/xterm 首帧为准，不能以 iframe
的 HTML `load` 事件代替。

工作面在 `new-*` 尚未绑定 sid 时持有一个有界的前台输入 lease：服务端确认“打开 token”只证明
临时路由已排序，不能释放这个 lease。只有 token→sid 证据出现、真实 sid 的激活命令完成，或用户
显式关闭/切换，普通 active 快照才可再次接管。这个 lease 只保护当前工作面的输入目标，不成为第二份
持久化 Workbench 权威。

Codex 0.144.6 的空白 TUI 在用户发送第一句前不会创建 rollout，因此此时客观上没有 sid 可绑定。
这不是启动失败：Card/Attempt/Terminal 已存在，`conversation_phase=binding`，而终端首帧可让
`attention_phase=not_started`。第一句必须继续按唯一 launch token 路由到该 holder；rollout
出现后，主路径仍由 `SessionStart` 绑定。若 Hook 丢失，后台只允许用
`agent + 真实 cwd + launch 时间窗 + 未被占用 sid` 做唯一匹配；零个或多个候选都不得猜测。

holder、ttyd pid 和 iframe `load` 也不能证明 Agent 已能接收输入。特别是新卡第一句，发送 API
必须确认 tmux pane 中存在正确 Agent 后代进程和真实 TUI prompt surface；否则返回可重试的
`agent_starting`，由客户端有界重试。把第一句提前写进启动 shell 会得到 HTTP 200，却会静默丢失
用户输入，这是创建链路的一级数据完整性故障。

---

## 6. 完整用户流程

### 6.1 新建主卡（无初始 Prompt）

1. 用户提交创建表单。
2. 一个事务创建 `Card + LaunchAttempt + TabOpened`，立即返回 `card_id/attempt_id`。
3. 前端在 100ms 级先显示 tab 和卡片；中央区域显示逐阶段启动进度。
4. Supervisor 建 holder、ttyd，再启动 Agent。
5. ttyd 首帧和真实 Agent prompt 确认后 terminal=`interactive`，卡显示“已就绪 · 等你开工”。
6. Claude 可以在首句前由 SessionStart 绑定 sid；空白 Codex 此时保持 token 路由和
   conversation=`binding`，不是失败或闲置。
7. 用户第一句只发给当前 card 的 holder。Codex 创建 rollout 后，SessionStart 携
   `launch_token/card_id/attempt_id/generation` 绑定 sid；若 Hook 缺失则走唯一匹配降级。

如果第 4–6 步失败，卡原地变为“启动失败”，显示失败阶段、耗时、简短错误、`重试`、`复制诊断`
和 `删除卡片`。不变 id、不消失、不落闲置。

### 6.2 新建带 seed Prompt 的卡/子卡

前五步相同。Agent 接收 Prompt 后，UserPromptSubmit 把 attention 设为 running；SessionStart 迟到
也不能把 running 降回 idle。子卡额外先创建 worktree；worktree 失败只让该 attempt 失败，不留下
半张无主卡或静默复用主仓目录。

### 6.3 关闭 tab，再从看板重开

关闭：

- 只提交 `CloseTab(card_id)`；
- holder、Agent、Session 和卡片不变；
- adapter 可以保持，或由资源策略回收，但这不影响重开语义。

重开统一调用 `OpenCard(card_id)`，禁止前端自行提取 sid：

| 卡片现场 | OpenCard 行为 |
|---|---|
| attempt 仍在启动、无 sid | 重新挂到同一个 attempt/adapter，展示当前阶段 |
| sid 已绑定、holder alive | 新建/复用 adapter attach holder |
| sid 已绑定、holder dead | 在新 holder 中 resume current Session |
| attempt failed、无 sid | 打开失败详情页，允许原地 RetryLaunch |
| Session 映射 broken | 打开恢复页：重新扫描、手动关联或重启 Session |
| `runtime_policy=hibernated` | 默认只读历史；用户点“继续”提交 active 后再 resume |

“没有关联对话”只能作为只读历史卡的属性说明，不能作为用户创建卡的死路。

### 6.4 terminal 变灰/断线

1. 浏览器检测 WebSocket close，立即把 transport 标为 disconnected；tab 不消失。
2. UI 覆盖一层轻量状态：“连接断开，正在重连 1/3”；下方给阶段与耗时。
3. Supervisor 检查 holder：
   - alive：重建 ttyd adapter，再 attach；
   - exited + sid bound：resume Session；
   - exited + sid unbound：当前 attempt failed。
4. 自动恢复失败后保留 `立即重连 / 重启会话 / 复制诊断`，terminal 区域仍可操作。

不能用灰色 iframe 作为状态；也不能只凭 pid alive 永久等待。
周期巡检不得主动探测并摘除仍存活的 adapter；显式恢复中的 transport 探测必须有界重试，
且一个失败样本只能触发 adapter 级重挂，不能向上污染 holder/Session/Card 状态。

### 6.5 刷新卡片

“刷新”是显式的 `RefreshCard(card_id)`：

- 重读 Session/JSONL/summary/live；
- 对比 current Session 是否变化；
- 若用户在外部命令行继续了同一对话，可追加 Session 段并切 current；
- 保留 tab、reader、父子关系和卡名覆盖；
- 不删除、不归档、不创建第二张卡。

### 6.6 Stray 故障期间改用外部 CLI

- 从 Stray 打开的 terminal 总是注入 `STRAY_CARD_ID/STRAY_ATTEMPT_ID/STRAY_LAUNCH_TOKEN`，可精确回绑。
- tmux server 的环境寿命长于任意 Card；每次 holder 启动必须先清掉继承的 `STRAY_*` 身份，再注入
  当前 Card 坐标。若同一前台 holder 内 Codex 切换到新 rollout，serve 只接受
  `TMUX_PANE + foreground pgid + current terminal_runtime + active holder ledger` 全部一致的重绑；
  单独一个可继承的 token/Card 环境变量不足以替换已有 Session。
- 用户完全在外部启动的新 CLI Session 默认成为“自动发现卡”，不能仅凭 cwd 猜测并抢占现有卡。
- 用户在原卡点“关联最新对话”时，展示候选 Session（agent/cwd/开始时间/第一句）并显式确认。
- 若外部 CLI 是对当前 sid 的原地 resume，刷新会识别为同一 Session，无需新段。

### 6.7 服务/桌面端重启

1. Card Store 恢复所有 card/attempt/session/workbench desired state。
2. Supervisor 对 holder/pid/port 做真实探活，不信任上次的 `alive` 字符串。
3. 启动中 attempt 进入 recovering：找到对应 holder/Session 就继续，否则转 failed。
4. 工作面先恢复 tab 壳与每卡 loading，再逐个懒恢复 active terminal；不能等 terminal 全好才显示 tab。
5. Opt1/Opt3 读同一 workbench revision，不再各自恢复一份旧列表。

### 6.8 归档、完成、删除

- 挂起/完成：先提交 `work_state + runtime_policy=hibernated`，再精确停止该 Card 的
  adapter/holder；Session 历史和继续入口仍在。
- 归档：同样进入 hibernated，从默认看板隐藏，可恢复；不自动删 worktree。
- 继续/解挂/恢复：先提交 `runtime_policy=active`，之后用户打开 terminal 才按需恢复
  current Session；不能在状态命令中偷偷启动 Agent。
- 删除：二次确认后先提交 `deleting`，再从持久化实例台账枚举并停止该 Card 拥有的全部
  adapter/holder（包括已关闭 tab、已被 current 投影替换的实例）；
  只有清理成功才能提交 `deleted`、写墓碑。身份校验失败时保持可重试的 `deleting`，
  不能返回成功或留下 `deleted + terminal_runtime`。子卡可选择是否清理 worktree/分支。
- tab 上的 `×` 永远只是 CloseTab。删除只在明确菜单里出现并写“删除卡片”。

---

## 7. 单一状态源：`control-plane.sqlite`

建议使用 Python 标准库 SQLite，不是为了规模，而是为了让“创建卡 + 创建 attempt + 打开 tab”、
“绑定 sid + 更新 current + 反向索引”等跨对象变化成为一个事务。继续用多个 JSON 文件加锁无法防止
进程在两次文件写之间崩溃。

最小表：

| 表 | 关键字段 |
|---|---|
| `cards` | id, name, agent, cwd, parent_id, work_state, runtime_policy, current_session_id, current_attempt_id, generation |
| `sessions` | sid, card_id, ordinal, agent, source, transcript_path, started/ended_at |
| `launch_attempts` | id, card_id, generation, token, phase, phase_since, error_code/detail |
| `terminal_instances` | id, card_id, attempt_id, sid, holder/transport phase, pid, port, heartbeat |
| `terminal_runtime` | identity_key, route_key, current adapter_id, card/generation/session, current pid/port/revision |
| `terminal_adapter_instances` | adapter_id, identity/route, card/generation, exact pid/port, reserved/active/retiring/terminal state |
| `terminal_holder_instances` | holder_id, identity/route, card/generation/session, holder kind/namespace/name, reserved/active/terminal state |
| `attention` | card_id, sid, phase, reason, unread, updated_at |
| `workbench_state` | profile, open_card_ids, active_card_id, reader_json, revision |
| `events` | seq, card_id, attempt_id, type, payload_json, created_at |

约束：

- `sessions.sid UNIQUE`，一个物理 Session 同时只能属于一张卡。
- `launch_attempts.token UNIQUE`，Hook 优先按 token 精确绑定，不以 cwd 猜测。
- `cards.generation` 与 attempt generation 一致才允许写 current。
- SQLite WAL + busy timeout；所有写操作只能经过同一个 `card_store` 模块。
- `events` 是诊断审计，不是另一个权威源；表中的当前状态是快照真相。

仍保留为文件的内容：Agent JSONL、`cache/sessions/`、`summaries/`、归档快照和用户文档。
`dashboard.json` 降为可重建 read model，永远不能反向修改 Card Store。

### 7.1 组件边界

```mermaid
flowchart LR
  UI[Opt1 / Opt3 / LAN 同一工作面] -->|Commands| API[Card Coordinator API]
  API --> STORE[(control-plane.sqlite)]
  API --> SUP[Terminal Supervisor]
  SUP --> HOLDER[tmux holder + Agent]
  UI <-->|ttyd WebSocket| ADAPTER[Disposable ttyd adapter]
  ADAPTER --> HOLDER
  HOLDER -->|Hooks with card/attempt/token| HOOK[Hook adapter]
  HOOK --> STORE
  JSONL[Claude/Codex JSONL] --> PIPE[Extract / Summary / Assembly]
  STORE --> PIPE
  PIPE --> READ[Dashboard read model]
  READ --> UI
  STORE -->|SSE state events| UI
```

职责限制：

- Assembly 只能丰富卡名、概述、资源和进展，不能铸新 id、改 current Session 或删除卡。
- Hook 只能提交 Session/Turn 事件，不能直接操作 terminal/tab。
- Supervisor 只管理进程与连接，不判断卡是否完成/归档。
- Workbench kernel 只管理视图，不把 DOM/localStorage 当业务真相。

### 7.2 与资源智能层的边界

卡片生命周期与资源理解是两个模块。资源智能层由
[DD-049](DD-049-card-resource-intelligence.md) 定义，通过以下窄契约接入：

- DD-048 提供稳定 `card_id`、该卡的 Session 链和 `CardArchived/CardDeleted` 事件；
- DD-049 把资源归属到 `card_id`，但不能修改 Card、Session、Attempt、Terminal 或 Workbench 状态；
- Session 切段、terminal 重建、关闭 tab 都不能改变已经建立的资源归属；
- 归档只隐藏默认入口，不删除资源索引；删除卡后资源展示元数据随卡墓碑化，源文件不由 Stray 删除；
- AI enrichment 是可丢弃派生数据。它失败、超时或停用时，机械资源仍必须立即出现并可打开；
- 资源状态（文件存在性、Git 状态、MR/Issue/部署状态）来自机械 provider，不能由 AI 反写。

因此 DD-048 回答“工作及其运行时是否存在”，DD-049 回答“这张卡的资料怎样让人看懂”。

---

## 8. 命令与事件契约

### 8.1 用户命令

```text
CreateCard(spec, idempotency_key) -> card_id, attempt_id
RetryLaunch(card_id, expected_generation) -> attempt_id
OpenCard(card_id)
CloseTab(card_id)
RefreshCard(card_id)
ContinueCard(card_id)
StopRuntime(card_id)          # 明确停止，不等于 CloseTab
SetWorkState(card_id, state)
ArchiveCard(card_id)
RestoreCard(card_id)
DeleteCard(card_id, cleanup_worktree)
BindExternalSession(card_id, sid)
```

### 8.2 系统事件

```text
CardCreated
LaunchQueued / WorktreeReady / HolderStarted / TerminalStarted
TerminalConnecting / TerminalInteractive / TerminalDisconnected
AgentStarted / SessionBound
TurnStarted / TurnStopped / AttentionNeeded / AttentionAcknowledged
RuntimeExited / LaunchFailed / LaunchCancelled
TabOpened / TabActivated / TabClosed / ReaderChanged
CardArchived / CardRestored / CardDeleted
```

所有命令有 idempotency key；所有异步事件带 `card_id + attempt_id + generation`。API 重试、双击、
旧 iframe 回调和迟到 Hook 都必须安全。

---

## 9. 降级与恢复规则

| 故障 | 不允许发生 | 正确降级 |
|---|---|---|
| SessionStart Hook 丢失 | 永久 pending/自动删卡 | attempt 保持 waiting_session；第一句仍按 token 路由；rollout 出现后按 agent/真实 cwd/launch time/未占用 sid 唯一匹配，歧义则人工关联 |
| ttyd 退出 | 卡打不开/Session 被杀 | holder 保持；重建 adapter |
| ttyd 被替换但旧进程仍存活 | 只覆盖 current 后失去旧 pid 所有权，或按进程扫描误杀 | 旧 adapter 台账进入 retiring；当前 owner 以台账和 argv 精确回收 |
| holder 退出 | 灰屏无限转圈 | sid 已绑定则 resume；未绑定则 attempt failed |
| 页面刷新/切卡 | 旧请求抢回 tab/MR | Workbench request token + card generation 双重校验 |
| 服务重启 | 信任旧 pid/丢 tab | 探活 reconcile；先恢复 tab 壳，再恢复运行时 |
| summary 失败 | 卡不可打开/错误分带 | 只缺名称与概述；核心生命周期不受影响 |
| 两次快速 Retry | 两个 Session 抢同一卡 | generation 最大者为 current；旧 attempt 自动取消并只留审计 |
| 外部 CLI 同 cwd | 自动误绑现有卡 | 默认新卡；只有 launch token 或用户确认才能绑定 |
| SQLite 暂时 busy | 丢事件 | 有界重试；Hook 失败事件写原子 inbox，Coordinator 后续消费 |

后台 fallback 扫描不是第二套主流程，只在 Hook 未到时帮助定位候选；它不能无证据决定卡归属，
也不能因为空白 Codex 尚未生成 rollout 就把一个已可交互的卡标成失败。

---

## 10. 可观测与诊断体验

每张启动中/恢复中/失败卡都能展开一条本地时间线：

```text
00.00s  卡片已创建        card::...
00.08s  worktree 已准备    /workspace/...
00.21s  holder 已启动      tmux stray-card-...
00.34s  ttyd 已监听        :33361
00.52s  浏览器正在连接
06.18s  Codex 已启动
06.24s  对话已绑定          sid 019f...
06.40s  terminal 可输入
```

失败时显示：

- 失败阶段与 `error_code`（稳定机器码）；
- 人类可读的一句话；
- `重试`、`继续等待`（仅 waiting_session）、`复制诊断`、`删除卡片`；
- 最近 20 条相关事件，不展示无关服务日志或敏感凭据。

服务提供只读诊断接口：

```text
GET /api/cards/<card_id>/state
GET /api/cards/<card_id>/events?limit=20
GET /api/cards/<card_id>/diagnose
```

这样“慢在哪里”由产品直接回答，不再靠用户截图后人工翻五个文件。

---

## 11. 迁移策略与当前进度

不采用一次性大爆炸替换：

1. **Schema + shadow importer**：从 `_cards.json/created-cards.json/dashboard.json` 构建 SQLite，逐卡审计。
2. **创建链单写新 Store**：先只让 Docker 新建卡走新模型；旧卡继续兼容读。
3. **OpenCard 统一**：所有新 API 按 `card_id` 打开，旧 sid/token 入口只作有序兼容适配。
4. **Terminal Supervisor**：holder 与 adapter 拆开，加入 handshake/heartbeat/reconnect。
5. **Hook/attention 接入**：精确 token 绑定；分带改读派生 public state。
6. **Workbench 持久化迁入**：Opt1/Opt3/LAN 统一 revision。
7. **旧文件退役**：稳定验收后停止写 `created-cards.json/terminals.json/terminal-tabs.json`，保留一次备份和回滚工具。

迁移期间禁止对同一概念长期双写；每一阶段必须定义唯一 writer 和可回滚点。

### 11.1 2026-07-24 P1 验收与生产切换

以下能力先在 Docker `19876` 的 authoritative 模式实现并验收，随后切换生产 `9876`：

- `bin/_control_plane.py` 使用 Python 标准库 SQLite，启用 WAL、`busy_timeout`、事务和
  schema version，统一持久化 Card、Attempt、Session、Terminal、Attention、Workbench
  与审计事件；
- `bin/control-plane.py` 提供 import、audit、snapshot、cards、state、events 诊断命令；
- legacy importer 幂等读取旧卡、创建占位、归档、删除和工作面数据；旧 JSON 在隔离模式
  只作兼容输入或派生输出；
- 新建路径先原子提交稳定 `card_id + attempt + workbench tab`，再启动 ttyd/Agent；失败
  不会让卡片消失；
- Codex/Claude Hook 按 launch token 绑定真实 sid，generation 与事件 identity 拒绝迟到
  或重复事件；
- `OpenCard/CloseTab` 使用 workbench revision；关闭只改视图，重开保持同一 Card、
  Session 和 Terminal；
- Terminal Supervisor 已把 holder 与 adapter 分开：ttyd 退出时重挂 adapter，不 resume
  Agent；holder 退出时才 resume 同一 durable Session，并保持每张卡只有一个 driver；
- schema v6 为每次 ttyd spawn 增加持久化 adapter 台账；current 投影替换不再丢失旧进程
  的精确所有权，owner 可安全回收 retiring adapter，而 detached tmux 不会被当成孤儿；
- schema v7 为 holder 增加独立持久化台账；删除不再只遍历内存 `_TERMINALS`，而会精确
  清理该 Card 已登记的 off-tab holder 与 superseded/reserved adapter。迁移不猜测旧 holder，
  当前精确投影仅由唯一 serve owner 在恢复时登记；
- schema v8 增加独立 `runtime_policy`。旧卡迁移一律保持 active；只有显式挂起、完成、
  归档和删除命令才提交 hibernated，并按持久化 Card 所有权停止 runtime。启动收敛只处理
  已明确 hibernated 的 Card，休眠卡打开为只读历史，显式继续后才允许 terminal/input；
- ttyd 首个真实 WebSocket 帧会把 runtime 从 `connecting` 推进到 `interactive`，避免
  adapter 已可输入但持久化状态长期漂移；
- 服务重启时 reconcile 失效 ttyd 和未绑定 attempt，不把旧 pid 当成可交互终端；
- 缺失 SessionStart 时，Codex 第一条消息仍由 launch token 精确路由，随后用唯一 rollout
  证据恢复 sid；新卡输入在真实 TUI prompt 出现前返回可重试 `agent_starting`，不再静默丢首句。
- 挂起、解挂、归档、恢复和删除统一提交 SQLite `work_state`，再维护旧
  `parked.json/cache/archive` 兼容投影；尚未进入 `dashboard.json` 的新卡也可执行；
- 新卡投影先合入再附加挂起/资源覆盖，空白 Codex 卡在 SessionStart 前保留 launch token
  作为可重开的 terminal route；
- 资源读取可从稳定 Card 投影工作，不再只查 `dashboard.json`；404、超时会显示可重试
  失败态，不再永久停在“正在整理”。

隔离环境的真实 Codex 浏览器/进程链路由五个脚本固化。2026-07-24 当前实现的实测为：

```text
control-plane-e2e:
  创建 2.116s；挂载 ttyd 0.110s；SessionStart 绑定 4.668s；
  首轮完成 2.839s；关闭/重开 0.021s
control-plane-ui-e2e:
  浏览器创建空卡 0.446s；提交首句 0.330s；只绑定并完成新卡 7.734s
control-plane-recovery-e2e:
  kill ttyd 后重挂 2.616s；kill holder 后 resume 同一 sid 2.473s
control-plane-missing-hook-e2e:
  token 路由首句 0.868s；唯一 rollout 恢复 sid 0.243s；
  通过恢复 sid 继续输入 0.316s；真实回合完成 8.396s
control-plane-card-actions-e2e:
  无 Agent 启动开销；真实浏览器依次验证资源、挂起、解挂、归档、恢复与删除
```

五条链路最终均保持稳定 `card_id`，没有旧卡抢首句、重复 driver 或 stale tab；每次
control-plane audit 均无错误。耗时来自真实 Codex 启动/生成而非前端挂载，加载诊断必须继续
按 owner 阶段展示，不能合并成一句“正在恢复”。

旧 JSON 导入必须先读取 SQLite 已存在的 `sid → card_id` 所有权，再处理 dashboard/archive
投影；不得因为派生文件仍写着 `card::<sid>` 就插入第二张 Card。历史版本已产生的纯影子卡
由离线 `control-plane.py repair-card-identities` 在 cache owner lease 下显式删除：只允许
删除没有 attempt/session/terminal/attention/resource override/event/子卡/工作面引用的空壳；
发现任何依赖即停止并要求人工合并。`audit` 将此类冲突报告为
`duplicate_session_card`。

用户完成 19876 验收后，生产切换先完整备份 cache，再在副本预演 importer。正式导入得到
125 张 Card、108 个 Session、14 个 LaunchAttempt 和 5 个工作面 tab，0 冲突且 audit
通过；旧 JSON 原样保留作兼容投影与回滚输入。`cache/config.json` 持久化
`control_plane_authoritative/control_plane_required`，普通 `stray serve` 重启不会退回
shadow 模式，环境变量仍可为 Docker/CI 显式覆盖。真实 Claude E2E 因当前账号订阅/登录
不可用而明确延后；Claude adapter、Hook、状态映射和启动 argv 契约仍属于默认门禁，恢复
凭证后补跑同一真实矩阵。

### 11.2 2026-07-29 reverse import 退役

生产切到 authoritative 后，普通 serve 启动不再是 legacy migration 边界。启动只允许：

1. 由 serve owner 初始化或升级 SQLite schema；
2. 根据当前真实 holder/adapter 进程做 runtime reconcile；
3. 从 SQLite 单向生成仍被旧客户端使用的兼容投影。

启动不得读取 `created-cards.json`、`terminal-tabs.json`、`live/*.json` 等旧源并写回
SQLite；否则一次重启就可能把旧 tab、Attention 或 Session 事实覆盖到更新的事务状态。
`POST /api/control-plane/import` 已永久禁用并返回 `410`。Legacy import 只保留在显式维护
命令 `python3 bin/control-plane.py --cache <cache> import`，且必须先取得与 serve 相同的
cache owner lease；live serve 持锁时命令返回失败，不允许在线并发导入。

隔离验收先显式导入一张旧卡，再在 SQLite 中关闭其 tab，随后故意修改旧
`terminal-tabs.json` 为“仍打开”并启动真实 serve。启动前后 Workbench revision 均为 2，
open cards 均为空；HTTP import 返回 410，证明重启不再形成
`legacy JSON -> SQLite` 的反向控制边。

### 11.3 2026-07-30 Workbench 与 Reader 单写收口

Workbench 的 tab 集合、active tab、稳定顺序和每张 Card 的 Reader
`open/active/mode/ratio` 现统一存放于 SQLite `workbench_state`，共用一个 revision。
旧 SID/token HTTP 入口只把 `open/activate/close` 翻译为 Card intent；它不再读写
`terminal-tabs.json`。Reader 前端同样只发送单个带 event id 和 expected revision 的
intent，服务端在事务中合并；浏览器不能用整份 DOM/localStorage 快照覆盖其他窗口的更新。

资源 `hidden/title/pinned` 不属于 Reader 布局，schema v4 将它们存入独立的
`resource_overrides` 表。`reader_state.json` 的旧布局和 hidden 选择只可通过
`python3 bin/control-plane.py --cache <cache> import-reader` 离线、幂等导入；命令与
serve 共用 cache owner lease，已有 SQLite 选择永远优先。普通启动和运行时请求不会读取、
写回或投影 `reader_state.json` / `terminal-tabs.json`。

本批退出证据包括：两个旧文件的运行时 writer/reader 不再可达；SQLite intent 的乱序、
幂等与跨 Card 合并测试；Reader、共享终端、LAN 工作面浏览器契约；以及隔离真实 serve
重启后旧文件 fingerprint/mtime 不改变且不能复活已关闭 tab。

---

## 12. 必须通过的端到端验收矩阵

全部先在独立 Docker volume/端口使用真实 Codex 验证，再考虑 main：

| 场景 | 验收结果 |
|---|---|
| 新建空卡 | tab 立即出现；逐阶段启动；就绪后在“等你”而非“闲置” |
| 新建带 Prompt | sid 精确绑定；显示 AI在跑 → 待查看 |
| 创建后立刻关 tab，sid 尚未到 | 看板重开同一卡并继续显示/连接同 attempt |
| 启动中重启服务 | 原卡恢复或明确失败，不消失、不重复 |
| kill ttyd，保留 holder | 自动重建 adapter，Session/Agent 不受影响 |
| 工作面持续打开超过两个巡检周期 | tab、adapter 和输入连续可用；瞬时端口探测抖动不会让 tab 变灰 |
| kill holder，保留 sid | 原卡原地 resume；历史不断链 |
| 屏蔽 SessionStart Hook | fallback 找到唯一 Session 或明确要求人工关联，绝不永久 pending |
| Retry A 后立即 Retry B | A 的迟到事件不能抢 B 的 current |
| terminal 断线时切到另一卡 | A 恢复完成不能把界面抢回去 |
| tab 关闭/重开 | 仅改变视图；卡、Session、Agent 状态不变 |
| 同一工作面执行 `/clear` | Card/tab/holder/route 不变；current SID 换新、旧 Session 留历史、新上下文先 idle |
| Opt1/Opt3/LAN 切换 | 打开 tab 集合与 active card 一致，无旧 tab 复活 |
| 外部 CLI 产生新 Session | 默认自动发现为新卡；人工关联后才进入旧卡 |
| 子卡创建/worktree 失败 | 子卡保留失败状态，可重试/删除；主卡和主仓不受影响 |
| summary/assembly 停止 5 分钟 | 卡仍能创建、打开、输入和正确显示运行态 |
| 新卡尚无 dashboard transcript | 可挂起/归档/读资源；空白 Codex 刷新后仍可由 token 重开 |
| reader 返回 404/超时 | 显示明确失败与重试；不得永久“正在整理” |
| archive/restore/delete | 语义互不混淆；`×` 永远不删除 |

除 E2E 外还需模型级 property tests：任意事件乱序/重复后，`card_id` 不变、一个 sid 只属一张卡、
只有最新 generation 可成为 current、CloseTab 不改变 runtime、failed card 不会自动删除。

---

## 13. 明确不做

- 不把 Stray 变成通用 Web IDE；terminal 仍是 Agent 的交互入口。
- 不让 AI 决定生命周期、身份、绑定或恢复动作；AI 只生成名称/概述/进展。
- 不通过更频繁轮询掩盖状态分裂；SSE/探活服务于观测，不是权威状态源。
- 不把“重开”实现成无条件启动第二个 Agent；必须先 reconcile 当前 holder/Session。
- 不再为 Claude/Codex 各维护一套卡片状态机；差异只存在于 Agent adapter。

---

## 14. 评审时需要确认的产品决策

本文已经给出推荐默认值，用户评审主要确认以下体验是否符合直觉：

1. 新建无 Prompt 卡就绪后进入“等你开工”，而不是闲置。
2. 关闭 tab 永不停止 Agent；停止运行时必须是另一个明确动作。
3. 启动失败卡永久保留到用户重试或删除，不再 15 分钟自动消失。
4. completed/archived 卡默认只读，点“继续”才恢复 Agent。
5. 外部 CLI 的同 cwd Session 不自动抢占旧卡，需 launch token 或人工确认。
6. Opt1/Opt3/LAN 共用 tab 与 active card；原生窗口显隐仍是当前设备本地行为。

这些决策确认后再拆实现卡；在此之前不继续堆修复补丁。
