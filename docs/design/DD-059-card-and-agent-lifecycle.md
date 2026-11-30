# 卡片与 Agent 生命周期

- **Status**：Implemented — 2026-08-11 用户 Review 通过并完成仓库实现
- **Implementation commit**：`d88664a`
- **Date**：2026-08-11
- **Scope**：Card、Conversation、Runtime/Turn 证据、Workbench、父子卡、外部资源作用域、删除，以及 Claude Code/Codex Hook 适配
- **Authority**：本文件是上述范围的唯一规范；其他文档只能引用，不能另建状态模型

## 1. 一页结论

对用户而言，Card 是一个两层的**层级状态机**，不是两个可以任意组合的平行字段：

| 层级 | 字段 | 回答的问题 | 状态 |
|---|---|---|---|
| 工作层 | `work_state` | 这件工作还做不做？ | `active / snoozed / archived` |
| 注意力子层 | `agent_activity` | active 工作此刻需要谁关注？ | `idle / running / needs_user / done_unread` |

```text
Card
  ├── active
  │     └── agent_activity = idle / running / needs_user / done_unread
  ├── snoozed(until)   不存在 agent_activity
  └── archived         不存在 agent_activity

内部证据（不再向用户暴露第三、第四套卡片状态）
  ├── Conversation     下次 resume 哪段持久对话
  ├── Runtime          哪个精确 CLI 进程属于这张卡
  ├── Turn             Prompt 的开始、结束和结果历史
  ├── Event            Hook/进程/用户动作的审计日志
  └── Workbench        tab、左右翼和 Reader 视图
```

只有 `work_state=active` 时 `agent_activity` 才有值。`snoozed/archived` 会出现在各自页面，不参加
进行中、等你、待查看、闲置的注意力分组。

`idle` 是 active 内的正式子状态，但它不是系统根据“没进程/没 Turn/时间久”自动推断出来的。
它表示用户已经明确决定：“这件事仍可能继续，但现在无法推进、暂时不想推进或没有精力推进，
先移出注意力队列。”只有用户显式执行 Idle/移到闲置，或者经用户确认的迁移，才能进入该状态。

因此两轮对话之间、CLI 正常退出、长时间没处理和结果已查看，都不会自动变成 idle；只要工作仍
active 且用户还没有做去向决定，就应处于 `needs_user`。

刚创建且尚未说话的 Card 是 `active + needs_user(reason=first_prompt)`，因为下一步明确需要用户
给出第一条指令。手动 Continue 或 archived Restore 后，也重新进入 active 的 `needs_user`，提醒
用户决定下一步；snooze 到期只在挂起页面高亮，不改变状态。“启动中”“正在恢复”属于 `running`
的 reason；权限请求、
执行失败、进程异常退出和状态不确定属于 `needs_user` 的 reason，不再扩充主状态枚举。

七条公理：

1. `card_id` 是唯一长期身份，创建后永不改变。
2. active Card 展示 `agent_activity`；snoozed/archived Card 不拥有也不展示注意力状态。
3. `agent_activity` 由后端唯一 reducer 持久化；前端、摘要 Agent 和读取接口都不能猜或改写。
4. 只有注册过的前台 Agent **精确 driver 进程**可以驱动当前卡的 Agent 事件。
5. raw `session_id` 不是 Card 身份；只有持久 transcript/rollout 能证明 Conversation。
6. 子卡 activity 只形成 family 摘要，不能覆盖父卡自身 activity。
7. Idle 只能由用户动作产生；删除使用永久墓碑，迟到 Hook、转录、旧缓存或浏览器快照都不能
   改写用户的注意力决定或复活 Card。
8. 默认外部资源栏只属于当前 Card；整个 Card family 的聚合资源只在显式“家族交付图”中展示。

Claude Code 与 Codex 共用这两个状态机，差异只允许存在于 Agent Adapter。

## 2. 已确认的事故根因

### 2.1 最终根因

问题不是 Codex 正常更换 session id，也不是 Hook 能力不足，而是 Stray 把后台短命 Agent
错误认证成了卡片前台 driver：

```text
前台 SessionStart / Stop
  → 启动摘要、资源等后台 Agent
  → 后台 Agent 继承 STRAY_*、TMUX_PANE 和 PGID
  → 后台 Agent 也触发全局 Hook
  → 旧校验只检查同 pane + 同 PGID，误判为前台
  → 临时 SID 被当成新 Conversation，无条件覆盖 current_session_id
  → 后台 Agent 结束，把卡片写成 ended/idle
  → 真实前台后续事件被判 historical 并拒绝
```

决定性实现问题：

1. `bin/serve.py::_attention_holder_identity_resolver` 只比对 pane 与 PGID，无法区分前台 CLI
   和它的子 worker；
2. `bin/_attention.py::drain` 允许 holder-proven 的任意新 SID 调用 `bind_session`；
3. `bin/_control_plane.py::Store.bind_session` 无条件覆盖 current；
4. `CodexAgent.status_for` 把 `SessionEnd` 映射成 `ended`；
5. 多个 writer、读时修复和旧 dashboard 行又把污染扩散到 tab、左右翼和父子卡。

### 2.2 代表性证据

2026-08-10 的只读审计：

| 卡片 | 真实持久 Conversation | 错绑的短命 SID | 后果 |
|---|---|---:|---|
| 引擎与手感原型确认 | `019fdace-…7891`，有 rollout | 28 个，多数无 transcript | 真实 Hook 被判 historical |
| MR 与工作项梳理 | `019fa6d0-…7675`，有 rollout | 12 个，多数无 transcript | current 反复漂移 |
| HSFOPS 服务下线提醒 | `019fcc20-…388d` | 两个约 30 秒 worker SID | 卡片随 worker 跳变 |
| stray 长期主卡 | 多个真实内容 Conversation | 累积 20 个 alias | 临时 Turn 抢 current 后结束 |

本地证据位于：

- `cache/control-plane.sqlite.sessions`：大量 `source=resume`、`transcript_path=NULL` 的记录；
- `cache/hook-inbox/attention/rejected/`：真实 rollout Hook 因 historical 被拒绝；
- `bin/refresh-bg.sh`、`bin/_agent.py::run_worker`：后台 Agent 未清理前台身份环境；
- tmux 进程树：真实 Codex 一直在原 rollout 中继续工作。

### 2.3 三个独立放大器

- **多行投影**：历史 SID 都参与 dashboard 组装，一张 Card 生成多行并争用名称、状态和 tab。
- **父子状态覆盖**：子卡 `running` 被直接写到父卡 band，丢失父卡自身状态。
- **删除可复活**：旧 JSON、迟到 writer 和“有新活动自动解墓碑”允许已删 Card 重现。

此前补丁只修 tmux 名、tab、rekey、`/clear`、Stop 或左翼等下游症状；错误 SID 仍能进入系统，
因此每增加一条兼容路径就多一条污染传播路径。

## 3. 目标与非目标

### 3.1 目标

- 用户只需理解 `work_state` 和 `agent_activity` 两层状态。
- Card 在 clear、resume、重连、后台 worker 和服务重启后保持稳定身份。
- Claude Code/Codex 共用一个 reducer 和一套状态机。
- 每次状态改变都有精确身份、因果事件、幂等键和可重放结果。
- 进程或 Hook 异常后能从 SQLite、transcript/rollout 和进程事实确定恢复。
- 证据不足时进入 `needs_user(reason=status_uncertain)`，绝不误报 idle。

### 3.2 非目标

- 不重造 Claude Code/Codex 执行引擎，不引入第二种 Runtime backend。
- 不让 AI 摘要、资源、MR 或任务内容决定生命周期。
- 不按 cwd、标题或内容相似度自动合并 Card。
- 不在本设计通过 Review 前修改生产库或重启生产进程。

## 4. 唯一领域模型

### 4.1 Card：两个状态字段

```text
Card {
  card_id
  name, cwd
  parent_card_id?
  preferred_agent?

  work_state          // active | snoozed | archived
  snoozed_until?
  archived_at?

  agent_activity?     // 仅 active 非空：idle | running | needs_user | done_unread
  activity_reason?    // 解释细节，不扩充主状态
  activity_since?
  activity_runtime_id?
  activity_turn_id?

  current_conversation_id?
  revision
  deleted_at?         // 永久墓碑，不属于 work_state
}
```

当前 SQLite 为兼容既有终端清理器保留 `runtime_policy=active/hibernated`。它不是第三层
领域状态，也没有独立 writer：必须始终由 `work_state/deleted_at` 机械投影（active Card 为
active，snoozed/archived/deleted Card 为 hibernated），后续兼容清理完成后可以删除该列。

状态 owner：

- `work_state`：仅用户命令；时间到期不能修改；
- `agent_activity`：仅 `LifecycleReducer`；
- `name`：创建命令写入占位名；首份有效 Layer-1 标题可以通过一次
  `CardInitialNameFinalized(expected_name)` 原子命令精化，只有当前名称仍等于创建占位名时成功；
  此后仅明确的卡片编辑命令可改；`parent_card_id` 仅子卡命令可写；
- `deleted_at`：仅 Delete 命令，写入后不可清除。

旧摘要的 `sealed` 阶段成果按持久化 `origin_session` alias 归回所属 Card，
保留阶段记录和资源；不得单独投影为“历史结果”卡，或用旧成果覆盖当前状态。
看板、工作线整理与 Reader 共用此归属投影；无明确归属的旧历史记录不猜测合并。
已有 SQLite alias 的明确归属不依赖旧切换开关，配置缺省也不能再生成该 Card 的历史影子。

数据库必须有层级约束：

```text
(work_state = active AND agent_activity IS NOT NULL)
OR
(work_state IN (snoozed, archived) AND agent_activity IS NULL)
```

`activity_reason` 只解释同一主状态：

| activity | 常见 reason |
|---|---|
| `idle` | `user_deferred / migration_confirmed` |
| `running` | `launching / executing / recovering` |
| `needs_user` | `first_prompt / next_step / reactivated / permission / input_required / launch_failed / agent_exited / turn_failed / interrupted / status_uncertain` |
| `done_unread` | `completed` |

### 4.2 Conversation：可恢复的持久对话

```text
Conversation {
  conversation_id          // Stray UUID
  card_id
  agent
  canonical_upstream_id    // transcript/rollout 证明的持久 id
  transcript_path
  boundary                 // startup | clear | new | fork | import
  created_at
}
```

- raw Hook SID、ephemeral SID 和无持久文件的 worker 不是 Conversation；
- `(agent, canonical_upstream_id)` 全局唯一；
- 一个 Conversation 永远只属于一张 Card；
- `/clear` 新建 Conversation，但 Card 不变。

### 4.3 Runtime：精确进程账本，不是卡片状态机

```text
Runtime {
  runtime_id
  card_id
  conversation_id?
  generation
  agent
  driver_pid
  driver_started_at
  holder_id
  runtime_nonce
  started_at
  stopped_at?
  exit_reason?
}
```

Runtime 只证明“哪个进程有权代表这张 Card”。`stopped_at=NULL` 且精确 driver 仍存在才算 live；
这个事实不直接显示成第三套 UI 状态。进程退出永远不能创造 idle：Card 原本已被用户 Idle 时
继续保持 idle；执行中异常退出时，reducer 改成 `needs_user(reason=agent_exited)`；其他状态按
当前用户注意力决定保持或进入 needs_user。

一张 Card 最多一个未停止 Runtime。ttyd、WebSocket 和浏览器连接只是访问方式，不是 Runtime。

### 4.4 Turn：执行历史账本，不是循环状态机

```text
Turn {
  turn_id
  card_id
  conversation_id
  runtime_id
  started_at
  finished_at?
  outcome?             // completed | interrupted | failed
  acknowledged_at?
  deferred_at?         // 用户未查看或不继续处理，显式移到 idle
}
```

用户提交 Prompt 时创建 Turn；结束后只补齐 immutable outcome。Turn 不再保存
`running/waiting_user/idle` 等会与 Card activity 重复的当前状态：执行中、等用户和待查看直接由
Card 的 `agent_activity` 表达。`acknowledged_at` 表示结果确实被查看；`deferred_at` 表示用户显式
放弃当前注意力要求，二者不能互相冒充。Turn 只用于事件幂等、恢复、审计和历史展示。

### 4.5 Workbench、父子卡和删除

- Workbench 只保存 tab 顺序、active tab、左右翼、Reader 和比例，所有引用使用 `card_id`；
- 浏览器恢复与 reducer 必须保留完整的持久 tab 集合；不能按“最后 12 个”截断，否则最早的
  闲聊或 Card 会在同步时被移除并丢失当前选择。终端仍按用户选择惰性连接，连接预算不裁剪导航；
- 子卡是带 `parent_card_id` 的普通 Card；
- API 同时返回父卡自身 `agent_activity` 和 `family_attention` 计数，二者绝不互相覆盖；
- Delete 立即写 `deleted_at` 并从所有 CardView 过滤，后台 cleanup job 重试清理 Runtime/holder；
- 删除不是可恢复 work state，迟到事件只进入审计。

### 4.6 外部资源：本卡视图与家族交付图分离

一张 Card 可以直接关联零到多个 MR、文档、Issue 等外部资源；同一资源也可以被多张 Card
显式关联。资源状态不参与 Card 生命周期 reducer，也不能把 Card 自动改成 running、idle 或
done_unread。

默认右翼是当前 Card 的组成部分：

```text
Card A → Terminal A + Left Wing A + External Resources A
Card B → Terminal B + Left Wing B + External Resources B
```

- `External Resources A` 只展示明确关联到 Card A 的资源，不继承父卡、子卡或兄弟卡资源；
- Agent 明确交给用户的本地文件/生成图片也按稳定 `card_id` 归属，并聚合这张 Card 的全部
  Conversation；resume、compact 或 `/clear` 更换 raw SID 不得让既有产出从卡片消失。提取缓存可以
  继续按 Session 保存，但 raw SID 只用于证明来源和限制文件读取白名单，不能成为 UI 资源 owner；
- 主卡没有直接资源时显示空态，可提示“子卡另有 N 项资源”，但不能把它们混入本卡列表；
- 同一 MR 明确关联 Card A 和 Card B 时，可以同时出现在两张卡的右翼；
- 资源列表、当前类型、选中项、展开项和滚动位置均以 `card_id` 为 key 保存；
- 切卡必须以同一 active `card_id + workbench_revision` 原子切换中间工作面和左右翼；上一张卡的
  迟到请求只能进入缓存，不能覆盖当前右翼。

家族级聚合是另一个显式视图：

```text
Family Delivery Map(root_card_id)
  = 主卡及全部子卡的资源、MR 依赖与交付顺序
```

它只能由用户点击“查看家族交付图/交付顺序”打开，不能冒充默认外部资源栏。现有一 Card 多 MR、
每个 MR 各自的 CI/评审/评论 gate 可以继续使用；未来若要表达“Agent 此刻正在等哪些 gate”，新增
Card/Turn 级 WaitSet 引用资源与 gate 即可，不需要重做资源关联，也不能为每个 MR 扩充 Card 主状态。

## 5. 身份归属

任何 Hook 必须先完成身份归属，再允许进入 reducer；归属失败只 quarantine，不改变状态。

### 5.1 精确 driver 校验

事件必须同时满足：

1. Agent 类型与 Runtime 一致；
2. runtime id、generation 和 nonce 一致；
3. 从 Hook 进程向上找到的最近 Claude/Codex CLI 祖先精确等于
   `driver_pid + driver_started_at`；
4. holder 实例仍属于该 Runtime；
5. 上游若提供 subagent/ephemeral 标志，必须是主线程且非 ephemeral。

迁移切换时可能先为已经运行的 Driver 补建 Runtime，此时 `runtime_nonce` 只存在于控制面账本，
不可能追溯写回已启动进程的环境。后续 Hook 只有在 `generation + agent + driver_pid +
driver_started_at + holder_id` 五项全部精确等于唯一 live Runtime 时，才允许沿用该 Runtime
已经持久化的 id/nonce；任一字段不同仍按第二个 Driver 冲突隔离。nonce 是 Runtime 实例的
防重放身份，不是要求历史进程凭空重建迁移 nonce 的挑战值。

同 pane、PGID、cwd、`TMUX_PANE`、`STRAY_CARD_ID` 或 launch token 都不能单独或组合替代
exact driver 证明。

所有后台摘要、资源和子 Agent 进程启动前必须清除：

```text
STRAY_CARD_ID STRAY_ATTEMPT_ID STRAY_LAUNCH_TOKEN STRAY_GENERATION
STRAY_CREATED_TOKEN STRAY_CHAT_TOKEN STRAY_RUNTIME_ID STRAY_RUNTIME_NONCE
TMUX TMUX_PANE
```

并使用独立 process session。环境清理是止血，exact driver 校验才是安全边界。

### 5.2 Conversation 解析

Adapter 对 SessionStart/rollout 证据返回：

```text
ConversationEvidence {
  canonical_upstream_id?
  raw_session_id?
  transcript_path?
  persistent
  boundary             // resume | compact | clear | new | fork | startup | unknown
}
```

- `resume/compact`：解析到原 Conversation，不新增；
- `clear/new/fork`：exact driver 加新的持久 transcript/rollout 才能新增；
- `startup`：Card 尚无 Conversation 时允许首次绑定；否则必须证明新边界；
- 无持久证据：只记 raw event，不创建、不切换 current；
- upstream id 已属于另一张 Card：quarantine，不能自动搬家。

## 6. 唯一 LifecycleReducer

所有写入只有一条链路：

```text
Hook / supervisor / 用户命令
  → Agent Adapter
  → RuntimeIdentityGuard
  → ConversationResolver
  → DomainEvent（带幂等 event_id）
  → LifecycleReducer（单事务）
  → Card.work_state + Card.agent_activity + Runtime/Turn/Event 账本
  → CardView（UI 只渲染）
```

Reducer 更新 `agent_activity` 前必须执行 compare-and-set：事件携带的 `card_id`、Runtime
generation、`runtime_id` 和 `turn_id` 必须仍等于 Card 当前 activity 指针，且基于预期
`card_revision` 提交。旧 Runtime/旧 Turn 的迟到事件只补账本和审计，不能覆盖当前 activity。
例如旧 Turn 的迟到 Stop 或 `TurnAcknowledged` 永远不能把正在执行的新 Turn 从 running 改成
done_unread/needs_user。

### 6.1 领域事件与两层状态

| 领域事件 | work_state | agent_activity | 同事务副作用 |
|---|---|---|---|
| `CardCreated` | `active` | `needs_user` | `reason=first_prompt` |
| `CardSnoozed(until)` | `snoozed` | `NULL` | 中断 open Turn，停止 Runtime |
| `CardContinued` | `active` | `needs_user` | `reason=reactivated`，不自动启动 CLI |
| `CardArchived` | `archived` | `NULL` | 中断 open Turn，停止 Runtime |
| `CardRestored` | `active` | `needs_user` | `reason=reactivated`，不自动启动 CLI |
| `LaunchRequested`（已有待执行动作） | 不变 | `running` | `reason=launching/recovering` |
| `LaunchFailed` | 不变 | `needs_user` | `reason=launch_failed`，保留错误明细 |
| `LaunchCancelled` | 不变 | `needs_user` | `reason=next_step` |
| `RuntimeReady`（无待执行动作） | 不变 | 保持 | 只登记精确 Runtime，不创造 idle |
| `TurnStarted` | 不变 | `running` | 新建 Turn，`reason=executing` |
| `UserInputRequired` | 不变 | `needs_user` | `reason=permission/input_required` |
| `TurnResumed` | 不变 | `running` | 清除等待 reason |
| `TurnCompleted` | 不变 | `done_unread` | Turn outcome=`completed` |
| `TurnFailed` | 不变 | `needs_user` | outcome=`failed`，`reason=turn_failed` |
| `TurnInterrupted` | 不变 | `needs_user` | rollout `turn_aborted` 的确证；outcome=`interrupted`，`reason=interrupted` |
| `TurnAcknowledged` | 不变 | `needs_user` | 写 `acknowledged_at`，`reason=next_step` |
| `CardIdled` | `active` | `idle` | `reason=user_deferred`；中断 open Turn、停止 Runtime；未查看结果写 deferred_at |
| `CardReactivated` | `active` | `needs_user` | `reason=reactivated` |
| `ConversationCleared` | 不变 | `needs_user` | open Turn=`interrupted`，绑定新 Conversation，`reason=first_prompt` |
| `DriverExited`（执行中） | 不变 | `needs_user` | Turn=`interrupted`，`reason=agent_exited` |
| `DriverExited`（idle） | 不变 | `idle` | 只写 Runtime stopped_at |
| `EvidenceConflict` | 不变 | `needs_user` | `reason=status_uncertain`，保留诊断 |
| `CardDeleted` | — | — | 写永久 `deleted_at`，CardView 立即消失 |

Snooze 到期不是领域状态事件。CardView 只派生一个展示字段：

```text
snooze_due = work_state == snoozed
              AND snoozed_until IS NOT NULL
              AND now >= snoozed_until
```

`snooze_due=true` 只让挂起页面高亮并提醒用户；Card 仍为 snoozed、activity 仍为 NULL、Runtime
仍不启动。只有用户提交 `CardContinued` 才恢复 active。

`needs_user` 不只表示权限请求，也表示“必须由用户决定重试、恢复或处理异常”。具体原因由
`activity_reason` 展示，因此无需增加 error、stopped、unknown 等主状态。

当 `work_state != active` 时，除 Continue/Restore/Delete 外的 Agent 生命周期事件只进入审计，
不能重新写入 `agent_activity` 或启动 Runtime。这样 snoozed/archived Card 不会因迟到 Hook 又
出现在 active 的注意力分组中。

表中的 activity 迁移都隐含“事件仍属于当前 activity 指针”。`TurnAcknowledged` 只有在
`agent_activity=done_unread && activity_turn_id=event.turn_id` 时才把 Card 改为
`needs_user(next_step)`；否则只给对应历史 Turn 写 acknowledged_at。终止事件同理，不能结束
另一轮新 Turn。`CardIdled` 是用户命令，不是 Hook 推断；它使用 Card revision 做 compare-and-set。

工作面中的主会话/fork tab 切换与左侧 Card 点击共用“内容显示后已读”路径：已加载的终端在
切换后确认，尚未加载的终端等首帧内容就绪。两帧绘制后仍须是当前可见且未被遮挡的会话；
绘制前切走不得清除黄点。主会话确认精确 Turn，fork 确认观察到的 revision，其他会话保持未读。

### 6.2 Claude Code / Codex Hook 映射

[Codex Hooks](https://learn.chatgpt.com/docs/hooks) 与
[Claude Code Hooks](https://code.claude.com/docs/en/hooks) 只在 Adapter 内分别解释：

| 外部信号 | Claude Adapter | Codex Adapter | 领域事件 |
|---|---|---|---|
| supervisor 启动 CLI | 登记 exact Claude driver | 登记 exact Codex driver | `LaunchRequested / RuntimeReady` |
| `SessionStart(startup)` | 持久 transcript | 等持久 rollout | 首次 `ConversationBound`，不改变 activity |
| `SessionStart(resume/compact)` | 原 session | 原 rollout/thread | 继续原 Conversation，不改变 activity |
| `SessionStart(clear)` / 新 rollout | 新持久 session | 新持久 rollout | `ConversationCleared` |
| `UserPromptSubmit` | exact main driver | exact main driver | `TurnStarted` |
| `PermissionRequest` / 输入请求 | 当前 Turn | 当前 Turn | `UserInputRequired` |
| 用户响应后的活动 | 当前 Turn | 当前 Turn | `TurnResumed` |
| `Stop` | 确认未被 Stop Hook 继续 | 必须匹配 rollout `task_complete` | `TurnCompleted` |
| `StopFailure` / abort | 解析失败原因 | 由 rollout 边界确认 | `TurnFailed` 或 interrupted |
| `SessionEnd` | 只记审计 | 只记审计 | 不改变 Card 状态 |
| exact driver 退出 | supervisor 确认 | supervisor 确认 | `DriverExited` |
| 后台 worker Hook | 祖先不是当前 driver | 同左 | quarantine；状态不变 |

受控 Driver 换代（例如 CLI 升级后显式重启，或从外部 CLI 写入新历史后重新同步）只能发生在
Turn 之间。命令边界必须拒绝仍为 `running` 或仍有 open Turn 的 Card；精确 holder 停止后，
serve 必须同步提交该 holder 所属 Runtime 的 `DriverExited`，再创建 replacement holder 并
resume 同一 Conversation。周期性 reaper 只负责事故恢复，不能成为允许第二个 Driver 启动的
正常时序；“中断当前 Turn”也不能伪装成“重载会话”。

Codex 请求失败可能只写入带 `error` 的 `task_complete`，不发送 Stop Hook。
显式刷新应先核验当前 Conversation 的持久 rollout 与精确 Turn id，以 Card revision / generation
提交 `TurnFailed`（正常完成为 `TurnCompleted`，abort 为 `TurnInterrupted`），再检查是否允许
换代。不能把带错误的完成边界标成成功，也不能借用其它 Turn 的结束记录解除 running。
闲聊的输入面探测须先去除 tmux 屏幕底部空白，再检查末尾内容，避免大窗口漏掉实际输入框。

Codex 还可能在同一个 exact foreground driver 内运行无 rollout 的 system/helper thread。这类
raw SID 即使通过 holder 校验，也不能拥有当前 Card 的 Attention。若它已经是 historical alias，
Adapter 只在 canonical rollout 中找到相同 `turn_id` 的对应边界时接受：`UserPromptSubmit` 对应
`task_started`，`Stop` 对应 `task_complete/turn_aborted`。边界可能比 Hook 晚写入，因此允许一个
短暂有界确认窗；超时仍未匹配则写 `HistoricalAliasEventIgnored` 审计并消费 envelope，不进入
reducer，也不放入 rejected quarantine。这样真实 resume alias 仍可收敛，内部线程则不能把
用户 Turn 留在 running。

Codex 的 Esc 中断不保证发出 Stop Hook。内嵌终端可以把 Esc 作为精确的
`TurnInterruptRequested` 唤醒提示，但它不是状态事实：serve 只核验该 Card 当前
Runtime/Turn 对应 rollout 的 `turn_aborted`，匹配后才提交 `TurnInterrupted`。不得用
全局 transcript 轮询，也不得由按键本身结束 Turn。

2026-10-12 的回归证明：即使 rollout 已正确写入中断，ttyd 注入脚本的语法错误也会让
Esc 提示完全丢失。该脚本的测试必须执行实际生成的 JavaScript，覆盖终端延迟就绪与
Esc 原样透传；脚本修复须更新缓存版本，并在加载新页面后生效。

completion Hook 丢失时，Adapter 可以把“匹配 transcript/rollout 的完成边界”或“当前 exact holder
连续稳定返回输入面”提交为恢复证据；仍须通过 reducer。GET/read 路径不能临时改状态。

## 7. 两层层级状态机

```mermaid
stateDiagram-v2
    [*] --> active: Create

    state active {
        [*] --> needs_user: first_prompt / reactivated
        needs_user --> running: Respond / Retry / UserPrompt
        needs_user --> needs_user: Clear / New
        needs_user --> idle: ExplicitIdle
        needs_user --> done_unread: ConfirmedCompletion

        idle --> running: UserPrompt
        idle --> needs_user: Reactivate / Clear / New / PromptLaunchFailure

        running --> idle: ExplicitIdle(interrupt)
        running --> needs_user: Clear / New / Cancel / Permission / Input / Failure / DriverExit / Conflict
        running --> done_unread: ConfirmedCompletion

        done_unread --> needs_user: Viewed(next_step)
        done_unread --> idle: ExplicitIdle(defer)
        done_unread --> running: NewPrompt
        done_unread --> needs_user: Clear / New
    }

    active --> snoozed: Snooze(until)
    snoozed --> active: Continue now
    active --> archived: Complete / Archive
    snoozed --> archived: Complete / Archive
    archived --> active: Restore
```

这是一个 sum type，而不是 `3 × 4` 的笛卡尔积：

```text
CardLifecycle =
  | Active(agent_activity)
  | Snoozed(until)
  | Archived
```

### 7.1 WorkState：这件工作还做不做

- `active`：位于 active 工作区，并且必须有一个 attention 子状态；
- `snoozed`：位于挂起页面，不存在 attention；到期只高亮提醒，仍保持 snoozed；只有用户点击
  Continue 才进入 `active + needs_user`，且不自动启动 Agent；
- `archived`：位于归档页面，不存在 attention；Restore 后进入
  `active + needs_user`；
- 刚创建直接进入 `active + needs_user(reason=first_prompt)`；
- Delete 写永久 `deleted_at`，是数据墓碑，不进入可恢复 WorkState。

当前版本刻意只保留 Idle 与 Snooze 的最小差异：Idle 仍在 active 的闲置分组、没有到期时间；
Snooze 离开 active 页面进入挂起页，可以到期高亮。二者都必须用户手动恢复，不再增加自动化
语义；未来根据真实使用反馈再扩展。

### 7.2 AgentActivity：只存在于 active 内

| activity | 含义 | 是否需要用户注意 |
|---|---|---|
| `idle` | 用户明确决定暂不投入注意力；工作仍可能继续，但当前不推进 | 否 |
| `running` | Agent 正在启动、恢复或执行 | 否，等待即可 |
| `needs_user` | 等第一条指令、输入/授权，或有必须由用户处理的问题 | 是 |
| `done_unread` | 有新结果尚未查看 | 是 |

硬规则：

- `work_state=active` 当且仅当 `agent_activity` 非空；
- `work_state=snoozed/archived` 时 `agent_activity` 必须为 NULL，不能同时属于闲置；
- 只有用户显式 `CardIdled`（或用户确认的迁移）可以进入 idle；没有 Agent 事件、定时器或超时
  可以自动产生 idle；
- `UserPromptSubmit` 被接受后直到完成、失败、取消或退出边界提交前，不得显示 idle；
- `Stop`、`SessionEnd`、Hook 超时、WebSocket 断开、SID 缺失、单次 pane 采样都不能直接产生 idle；
- 证据不确定必须是 `needs_user(reason=status_uncertain)`，不能 idle 兜底；
- 后台完成必须保持 done_unread；结果真正渲染给用户后进入 needs_user(next_step)，用户也可以
  显式移到 idle 并记录 deferred_at；
- 进入 idle 会中断 open Turn、停止精确 Runtime，并屏蔽迟到 Hook 对 activity 的修改；重新激活
  后进入 needs_user，直接发送 Prompt 则进入 running；
- 进入 snoozed/archived 时清空 activity，并终止当前 Runtime/Turn；恢复 active 时重新建立
  `needs_user`，不能沿用进入前的 running/idle/done_unread；
- family activity 只做计数，绝不改变父卡自身 activity。

## 8. 命令语义

### 8.1 新建、打开和关闭

- 新建 Card：`active + needs_user(reason=first_prompt)`，立即获得稳定 card id；
- 打开 Card 只 focus Workbench，不隐式改变 attention，也不因为查看 idle Card 就自动启动 CLI；
- 显式 Reactivate/Resume：idle → `needs_user(reason=reactivated)`；第一条 Prompt 被接受后进入 running；
- 已有 live Runtime：只 focus/attach，不启动第二个 Agent；
- 用户明确继续 Agent 且没有 live Runtime：才创建新 generation，resume 当前 Conversation；
- 关闭 tab：只改 Workbench，不停止 Runtime，不改变两层状态。

### 8.2 `/clear`、`/new` 和 fork

**2026-09-28 显式纳管边界**：新增 Card 只来自 Stray 看板命令，或已有受管 Agent
调用 `stray spawn`。外部命令行会话、Hook 和历史扫描均不能成为建卡依据。已有导入卡片
继续保留；内容提取、摘要和首次同步只处理 SQLite 已登记的主会话。缺失 Hook 的恢复
仍可查找 rollout，但必须归属于已登记的启动请求，不能按 cwd 接管外部会话。

- `/clear`/`/new`：同一 Card 追加持久 Conversation，旧 Conversation 保留；
- open Turn 记为 interrupted，activity 进入 `needs_user(reason=first_prompt)`；
- driver 未替换则沿用 Runtime；确实替换进程才创建新 generation；
- Workbench tab、Card 名称和父子关系不变；

**2026-09-29 卡内 fork**：看板的「＋ fork」调用 Codex 原生 fork，继承当前所选
会话历史，共享该 Card 的工作区。主 Agent、Card 数量、family 和生命周期保持原有模型；
不提供独立 worktree 选项，不把分叉变成子卡。已有「+ 子卡」仍创建隔离工作区。

附属会话由 `fork_sessions` 保存名称、来源、真实 SID、rollout 和独立运行状态，
`fork_aliases` 保存恢复后的别名；它们不进入主 Agent 的 sessions/conversations/runtimes，
不改写主 Driver 的 activity，不参与摘要和资源收集。终端身份栏中部的会话切换组只切换终端视图；
「＋ fork」的提示说明新会话共享当前工作区，无需在身份栏重复显示。
**2026-10-15 工作面会话状态**：主会话和各 fork 标签分别显示自己的状态，运行时使用
旋转图标。卡片显示状态由后端 `_card_activity.py` 统一读取主 Driver 与未结束 fork：
`running > done_unread > needs_user > idle`，启动中的 fork 按 running 展示。
已结束或正在结束的 fork 不参与，休眠、归档和删除优先；同组子卡不参与这张卡的汇总。

`display_activity/reason/since` 是只读展示字段，`cards.agent_activity` 和 Runtime/Turn
仍只描述主 Driver。完整 Card 读模型与 SSE 共用同一投影；`activity_revision` 为主卡 revision
加所有保留 fork 的 revision（包括已结束记录），因此结束 fork 不会使版本倒退。
客户端同时检查 `card_revision` 与 `activity_revision`。主会话回执仍校验自己的 Turn，
选中某个 fork 仅确认该 fork 的结果；不能用汇总状态清除其他会话的未读状态。

全局设置选择「新建任务」的默认命令（`claude`、`codex` 或已安装的 `codex-home`）；
创建时将实际命令写入 Card。普通子卡继续继承父卡的 Agent；同 Agent 时也继承其命令。
fork 不单独选择命令，而是复制来源 Card 的命令到 fork 记录，
之后继续会话沿用各自记录的命令。旧版本创建但尚未绑定 SID 的 fork，在原 holder
确认停止后重试时对齐来源 Card 的命令；已有 SID 的 fork 不改写其历史启动器。
更改全局默认值不影响已有 Card 或已绑定 fork。
`codex-home` 自行提供 profile、模型和 provider，Stray 不叠加普通 Codex 的 provider 覆盖。
选中项持久化在 Workbench；切换或关闭工作面不停止会话。重命名仅作用于该附属会话；
用户主动结束会关闭精确进程，清理成功后从卡内列表移除且不可再继续。历史和别名保留为审计证据，
进程清理失败时保留可重试的「结束中」条目。主卡归档、休眠或删除会停止全部附属进程；恢复主卡不会
自动重启附属会话。当前只支持 Codex，标记 AI 回复仍属于主会话。

**2026-11-16 已标记回复的问题全文**：新标记在同一事务中保存原问题全文和摘要，
与回复一样归属稳定 Card 和原 Conversation；`/clear`、归档或原记录移除后仍可展开。
schema 22 的可空 `question_text` 仅由显式 serve 启动/维护迁移，旧标记保持原样。
列表只返回摘要；点击「展开完整问题」才读取全文快照。旧标记没有快照时按其
`conversation_id + source_index` 读取原问题，读取不回写数据库，不改用当前会话。
原记录不可用时保留摘要并提示原因。界面默认折叠，展开保留换行，可再次收起。

附属终端使用 `kind=fork` 的现有 adapter/holder ledger，归属稳定 Card，但不能成为其第二个
主 Runtime。Hook 必须证明当前精确 holder，不能绑定到来源或覆盖主 Conversation。
没有 SessionStart 时，仅在显式连接/刷新边界，用精确进程及唯一的
`forked_from_id + cwd + 启动时间` rollout 恢复；歧义保持未绑定，禁止仅按 cwd 认领。
Stop 仍须匹配持久 task_complete；旧 holder、旧 revision 与 helper turn 不得覆盖新状态。

**2026-10-12 继承上下文的子卡**：族面板底部提供左右两个创建按钮，右侧「＋ 继承」先选择
主卡或同组子卡，再用 Codex 原生 fork 复制所选卡当前 Conversation；两种子卡都沿用
普通子卡的独立工作区与父子关系。

| 入口 | 对话来源 | 工作区与归属 |
| --- | --- | --- |
| ＋ 子卡 | 空白对话 | 新 Card、独立 worktree |
| ＋ 继承 | 所选主卡或子卡的当前对话 | 新 Card、独立 worktree |
| ＋ fork | 当前所选主会话或附属会话 | 同一 Card、共享 worktree |

可选的多仓库工作区遵循 [DD-062](DD-062-manifest-workspaces.md)：清单快照和仓库登记
归稳定 Card 所有。子卡记录所选来源卡已提交的仓库起点，按需创建独立副本；附属
fork 共用所属卡的登记。外层 worktree 干净不能作为整个工作区的交付或安全删除证明。

继承创建由 `/api/new-session` 的 `inherit_context=true` 表达，来源只能是受管、active
Codex 来源卡当前持久 Conversation 的真实 rollout。界面将所选稳定 Card id 作为
`parent` 传给已有创建命令；服务端沿用来源卡分支与固定启动命令，组织归属仍展平到
同组主卡。服务端校验其 canonical identity，以原生
`fork <source_sid> --cd <child_worktree>` 启动，并将
`SubcardContextForkRequested` 来源事件记在新子卡上。来源不可用时返回错误，不退回
空白创建。界面先检查 `/ping.subcard_context_fork`；旧服务未声明能力时阻止请求，
避免热更新的 HTML 被旧后端静默当成空白创建。来源卡分支仍是新子卡的 Git 起点；
继承对话不会复制来源卡未提交的文件改动。

新子卡默认等待用户输入任务。Codex 可能在首次新输入前不生成 fork rollout，此时
新 Card 保持 `needs_user(first_prompt)`，首条输入按它自己的 launch token 路由；新 SID
与 Conversation 只能绑定到该子卡，继承历史不能成为主卡的新活动。首发范围为 Codex，
选择列表中的 Claude 卡展示为不可用。

### 8.3 idle、snooze、complete/archive、restore 和 delete

- Idle/移到闲置：work 保持 active，activity=`idle(reason=user_deferred)`；中断 open Turn、停止
  精确 Runtime，未查看结果写 deferred_at；
- Reactivate/重新关注：work 保持 active，activity=`needs_user(reason=reactivated)`；
- 查看 done_unread：activity=`needs_user(reason=next_step)`，由用户继续、Idle、Snooze 或 Archive，
  不能自动消失到 idle；
- `Snooze(3d)`：work=`snoozed`、activity=`NULL`，停止精确 Runtime；
- 到期：仍为 work=`snoozed`、activity=`NULL`，仅在挂起页面设置 `snooze_due=true` 高亮；
- Continue now：work=`active`、activity=`needs_user(reason=reactivated)`；
- Complete 与 Archive 收敛为一个动作：work=`archived`、activity=`NULL`；
- Restore：work=`active`、activity=`needs_user(reason=reactivated)`；
- Delete：立即写永久 tombstone 并从视图移除；cleanup 失败后台重试，不让 Card 复活；
- 所有停止动作只针对 ledger 指向的精确 driver/holder，禁止按进程名、cwd 或 SID 前缀批量 kill。

### 8.4 子卡

- spawn 必须传 `parent_card_id`，SID 只允许在 API 边界解析一次；
- `/api/subtasks`、`stray subtasks/send`、左翼与 tab family 全按 Card id 查询；
- 父卡返回 own activity 和 family counts；
- snooze/archive/delete 父卡是否级联必须由命令显式指定；
- clear、resume 和 terminal replacement 永远不改变 parent id。

**2026-11-20 子卡归档入口**：子卡右侧 × 先弹出「归档 / 删除」选择。归档复用
`/api/archive`，停止该卡 Agent 和终端，保留对话、工作目录及 `parent_id`；删除仍走
现有 `/api/subcard-close` 和显式强制确认。归档子卡退出活跃列表，恢复复用
`/api/unarchive`，回到原父卡下，不自动启动 Agent。

当前 family 底部与父卡详情提供「已归档子卡」，打开后按归档时间展示，支持名称搜索
和恢复。`/api/subtasks?parent=<card_id>&work_state=archived` 按需查询 SQLite 的直接
子卡，排除已删除记录，不受看板本周归档窗口限制；无首条对话的子卡也可恢复。
读取不扫描 Git、不改变生命周期，不向工作面热读加入历史载荷。

## 9. 持久化与单 writer

```text
cards                 // work_state + agent_activity 的当前权威投影
conversations         // 持久 Agent 对话身份
runtimes              // exact driver 启停账本
turns                 // Prompt 开始、outcome、ack 历史
events                // append-only 原始/领域事件与幂等键
conversation_aliases  // Adapter 内部索引，不参与 Card current
workbench_state       // 纯视图
card_content          // 摘要/资源，只按 card_id 装订
snapshot_revisions    // 多 WebView/SSE 单调读取水位
cleanup_jobs          // 删除后的可重试资源清理
```

对 active Card，`cards.agent_activity` 是主 Driver 的当前注意力值，也是可由 events +
Runtime/Turn 账本重建的持久投影；snoozed/archived Card 的值固定为 NULL。Runtime/Turn 不再
保存与它重复的 current status enum。工作面按 §8.2 的只读 `display_activity` 汇总卡内会话；
该投影不回写主 Driver 状态。

禁止：

- 任意 SID 无条件覆盖 current Conversation；
- JSON/cache/DOM/localStorage 回灌 SQLite；
- GET/read 根据 pane 文案修状态；
- AI 摘要改 Card 名称、work state 或 activity；
- 多个 handler 分别写卡片状态；
- 前端把父子状态或多个来源重新合成为另一套 band。

命令返回提交后的 `card_revision + snapshot_revision`；WebView 拒绝旧 revision，慢请求和多窗口
不能回滚 UI。`dashboard.json` 只允许作为兼容导出，不再是在线 API 基表。

工作集读取须区分「不可用」和「成功返回空列表」。`/api/terminal-tabs` 超时、非成功响应、
JSON 损坏或缺少 `sids` 时，恢复和同步保留当前成员，不以空列表覆盖，也不据此移除终端帧。
成功快照仍可缩减或清空工作集；成员或顺序变化必须同时刷新左侧 family 导航，不能只刷新
顶部标签，否则恢复完整快照后左侧仍会停留在残缺视图。

Attention Hook inbox 使用 `pending/` 目录 mtime 作为 serve owner 的低成本 generation 信号。
Hook writer 必须先在同级 staging 目录写完并 fsync envelope，再把完整 JSON 原子 rename 进
`pending/`；临时文件不得先修改 `pending/`。否则 owner 可能在 rename 前看到一次空 generation，
随后因目录时间戳粒度没有变化而漏掉唯一 Stop，直到长周期 deferred retry 才恢复。

实时 UI 允许把 `/api/events` 的轻量 Card activity 投影合并到较慢的 `/api/data` CardView，但
这不是第二套状态源：实时行来自同一 SQLite 快照的 `cards` 与 `fork_sessions`，携带
`card_id + card_revision + activity_revision`。
仅当身份相同且实时 revision 不小于页面中的 Card revision 时，WebView 才采用实时行；缺失或
更旧的 revision 一律拒绝。实时读取不能依赖兼容 `attention` 行已经物化，否则新建 Card 会在
两个投影的时间窗内漏掉状态事件，重新退化成等待整板轮询。

## 10. 恢复与诊断

服务启动时：

1. 读取 Card、Conversation、Runtime/Turn 和 Workbench；
2. 枚举 ledger 中的 exact holder/driver，补写 stopped_at；
3. 从 transcript/rollout 绑定或校验 Conversation，不从 cwd/SID ordinal 猜；
4. 重放未消费事件并按 event id/generation/upstream id 去重；
5. 对状态做确定性恢复：
   - snoozed/archived Card 的 activity 强制为 NULL，发现 live Runtime 视为需清理的审计错误；
   - active + `done_unread` 保持不变；
   - active + `running` 且 exact driver/Turn 仍执行则保持 running；
   - active + `running` 但 driver 消失则 needs_user(agent_exited)；
   - active + `idle` 只有存在对应 `CardIdled`/确认迁移事件且没有 live Runtime 时才保持 idle；
   - active + `idle` 却存在 live Runtime 是审计错误：停止该 Runtime，不能靠进程活动自动唤醒 Card；
   - active 且无法确定则 needs_user(status_uncertain)。

`stray doctor` 必须检查：

- 一张 Card 是否存在多个未停止 Runtime；
- Runtime driver PID/启动时间/holder 是否精确一致；
- current Conversation 是否存在持久 transcript/rollout；
- 是否存在无 transcript 的 current Conversation；
- 真实前台事件是否被当作 historical 拒绝；
- activity=running 时是否存在 open Turn 或 launching reason；
- driver 已退出但 activity 是否仍 running；
- 后台 worker 是否命中前台 identity；
- 同一 Card 是否出现 alias 爆炸或多行 CardView；
- deleted Card 是否被派生行、迟到 Hook 或 WebView 显示；
- 父卡 activity 是否被 family 聚合覆盖。

## 11. 存量迁移

迁移离线执行、持有 cache owner lease，并先备份 SQLite：

```bash
python3 bin/control-plane.py --cache cache migrate
```

该命令除了升级 SQLite 结构，还必须执行证据迁移：读取 transcript 内容校验 Agent 与物理 SID，
清除跨 Agent/缺失文件产生的伪 Conversation；对仍存活的 tmux holder，从其真实前台 CLI
进程和 `resume` 参数确定 current Conversation，并登记 exact Runtime。逻辑路由 SID 继续供
Workbench/terminal 使用，不能为了匹配物理 transcript 而重写 Card 或 tab 身份。存在所有权冲突
或 Runtime 冲突时命令必须非零退出，禁止继续切换生产。

1. 保留稳定 card id、名称、父子关系、Workbench 和资源；
2. WorkState 映射：
   - `active` → active；
   - `parked` → snoozed（无到期时间表示无限期）；
   - `completed/archived` → archived；
   - `deleting/deleted` → 永久 deleted_at；
3. 扫描真实 Claude transcript/Codex rollout，只把有持久证据的记录迁为 Conversation；
4. 无 transcript 的 worker/reconnect SID 只迁为 raw event/alias，不得成为 current；
5. 用真实 resume target/rollout 选择 current Conversation，不选 ordinal 最大；
6. 为当前精确 CLI 建 Runtime ledger，并重建 Turn history；
7. AgentActivity 映射：
   - snoozed/archived → NULL；
   - active 且从未提交 Prompt → needs_user(first_prompt)；
   - 有精确 open Turn → running；
   - 正在等权限/输入 → needs_user；
   - 有未查看完成结果 → done_unread；
   - 有用户显式 Idle 记录或经迁移确认 → idle；
   - active 且已工作过、无遗留动作但无法证明用户主动 Idle → needs_user(next_step)，不能静默隐藏；
   - 证据冲突 → needs_user(status_uncertain)；
8. 永久保留删除墓碑和全部 alias 抑制集合；
9. parent session id 必须唯一解析为 parent card id，否则进入人工清单。

Clockwork、MR、HSFOPS 与 stray 长期主卡四条事故轨迹必须成为固定 migration fixture。

## 12. 实施顺序

1. **止血**：所有 worker 清理身份环境并创建独立 process session；
2. **身份门禁**：登记 exact driver PID/启动时间/holder/generation，拒绝 PGID-only；
3. **单 reducer**：新增两层 Card 状态与 revision，禁止其他 writer；
4. **Conversation canonical 化**：raw SID、持久 upstream id 和 Stray id 分离；
5. **Runtime/Turn 账本化**：删除重叠 current status，只保留身份、边界和 outcome；
6. **Hook Adapter 收口**：Claude/Codex 事件统一映射到第 6 节领域事件；
7. **离线迁移**：清洗 alias 污染，按第 11 节重建两层状态；
8. **Workbench/family/delete 收口**：一 Card 一行、父子分离、永久墓碑、revision snapshot；
9. **资源作用域收口**：默认右翼按当前 `card_id` 投影；家族聚合仅保留为显式交付图；
10. **删除兼容写路径**：移除 JSON writer、SID rekey、read repair 和前端 band 合成。

上述仓库实现已完成；生产数据库迁移与进程切换仍遵循正常部署流程，不能由测试或读请求隐式执行。

## 13. 验收门禁

### 13.1 两层状态不变量

- Card 只能有一个 work state；active 必须且只能有一个 agent activity，snoozed/archived 必须为 NULL；
- Agent Hook 永远不能改变 work state；
- 新建、Continue 和 Restore 必须进入 active+needs_user，不能直接 idle；
- 只有显式 CardIdled 或用户确认的迁移能产生 idle；时间流逝、无 Runtime、结果已查看和任何 Hook
  都不能自动产生 idle；
- UserPrompt 被接受至 Turn 终止前 activity 不得 idle；
- evidence conflict 必须 needs_user(status_uncertain)，不能 idle；
- Stop、SessionEnd、一次 pane 采样、WebSocket 断开和 SID 缺失均不能单独产生 idle；
- 旧 Turn 的迟到 Stop、失败或 acknowledged 事件不能覆盖新 Turn 的 running/needs_user；
- 后台完成在最终输出实际显示前始终 done_unread；
- done_unread 被查看后必须进入 needs_user(next_step)，不能自动 idle；显式 Idle 才可清除注意力，
  且未查看结果必须记录 deferred_at；
- CardIdled 后必须没有 open Turn/live Runtime，迟到 Hook 不能重新激活该 Card；
- 单纯打开 idle Card 不能改变 activity 或启动 Runtime；Reactivate 或 UserPrompt 才能离开 idle；
- snooze 到期后必须仍为 snoozed+NULL，只显示 due 高亮；仅 CardContinued 可以解挂；
- Complete/Archive 后任何迟到 Hook 都不能把 work state 改回 active；
- snoozed/archived Card 的迟到 Hook 不能重建 activity 或 Runtime；
- activity=running 必须有 launching reason 或 exact open Turn；
- family running 不能覆盖父卡自身 idle。

### 13.2 身份与恢复不变量

- card id 在 clear、resume、compact、重连、重启后不变；
- 一张 Card 最多一个未停止 Runtime，一个 Conversation 最多一个 owner；
- 非 exact driver 的事件永远不能改 current Conversation 或 activity；
- raw SID 无持久 transcript/rollout 时不能创建 Conversation；
- exact driver 执行中退出后 activity 必为 needs_user(agent_exited)；
- 相同事件重放 N 次，Card、账本和 revision 结果一致；
- 10 个 alias、3 个 Conversation、任意内容行仍只有一个 CardView；
- deleted Card 经迟到 Hook、双 WebView、服务重启后仍不可见。

### 13.3 外部资源与切卡不变量

- 一张 Card 关联 0、1 或多个 MR 时，默认右翼都只展示本卡的直接关联资源；
- 主卡与两个子卡各有关联资源时，三者切换后右翼内容分别独立；
- 父卡/子卡/兄弟卡资源不会因 family 关系自动继承；
- 显式关联到多张 Card 的同一资源可以在对应 Card 中分别出现；
- Card A 的资源请求晚于切换 Card B 返回时，不能覆盖 Card B 右翼；
- 右翼的 tab、选中项、展开项与滚动位置按 `card_id` 隔离并可恢复；
- 家族交付图仍能聚合全部 family 资源，并保留 MR 依赖、CI、评审和评论 gate；
- 任意资源或 gate 状态变化不能直接修改 `work_state` 或 `agent_activity`。

### 13.4 Agent 合同矩阵

Claude Code 与 Codex 均覆盖：new、resume、clear、compact、fork、Permission、Stop、失败、CLI
退出、服务重启、holder 重连、后台 worker、subagent、completion Hook 丢失。

每个场景必须同时断言：

1. work state；
2. agent activity 与 reason；
3. current Conversation；
4. exact Runtime owner；
5. Turn outcome/ack；
6. CardView 唯一性；
7. 重放幂等性。

发布前必须通过：敌对事件序列 property test、真实 Claude/Codex PTY 测试、服务重启恢复、双
WebView revision、父子卡和删除 E2E。只测 mock Store 或浏览器快照不算完成。

## 14. 被否决的方案

| 方案 | 否决理由 |
|---|---|
| 把 idle 放进单个 Turn | Idle 是用户对整张 Card 的注意力决策，不是某轮执行结果；也可能发生在没有 Turn 时 |
| 结果已查看、无进程或超时后自动 idle | 会让仍需用户决定下一步的工作静默消失；只有显式 CardIdled 才能进入 |
| 为 starting/error/stopped/unknown 各建主状态 | 都可归入四种 activity 并用 reason 解释，扩枚举只增加分支 |
| 前端临时计算 agent activity | 多 WebView、旧快照和父子聚合会产生多套结果；必须由后端 reducer 给出 |
| Card = session id | clear、fork、Codex 首 Prompt 前无 id；外部 CLI 不能拥有工作身份 |
| Card.current = 最新 Hook SID | ephemeral worker/reconnect 会抢占，正是本次事故 |
| 同 pane + PGID 就是前台 Agent | 子进程天然继承，无法区分 worker |
| 只清理 worker 环境变量 | 可止血但不是安全边界，遗漏启动点就复发 |
| `SessionEnd = idle/ended` | 混淆客户端边界与工作/执行状态 |
| read path 根据 tmux 文案修状态 | 多真相、不可重放、刷新前后不一致 |
| 从 cwd/标题自动找 Card | 多卡同仓库时必然串卡 |
| ordinal 最大的是 current | 错误 alias 越多，错误越稳定 |

## 15. 文档治理

- 本文件已经用户 Review 并随实现改为 `Implemented`；
- 任何 Card/Conversation/Runtime/Turn/Workbench 生命周期决策只修改本文件；
- 其他 DD 只能引用本文，不能增加新的卡片状态或 writer；
- 历史证据放 Git history、fixture 或 issue，不复制第二套状态模型；
- `AGENTS.md` 和架构文档只保留摘要与本文链接，冲突时以本文为准。
- `tests/test_document_authority.py` 阻止其他现行文档重新引用已删除的生命周期 DD，
  并确保版本化的工程入口只指向本文件这一份生命周期权威。

迁移/上线边界允许首个可见事件是一个已有前台 Runtime 的 `TurnCompleted/TurnFailed`：
当精确 Runtime、Card 当前指针和 upstream Turn id 一致时，Store 必须在同一事务中补建
recovered Turn 再提交 activity；不能让 Card 指向不存在的 Turn。历史坏指针只可由
`bin/control-plane.py migrate` 根据已提交 completion event + 精确 Runtime 证据修复，
证据不全则报告 unresolved，禁止猜测。

被本文吸收并删除的旧规范：

```text
DD-013, DD-014, DD-015, DD-016, DD-018, DD-019, DD-020,
DD-027, DD-028, DD-030, DD-033, DD-036, DD-037(card naming),
DD-038, DD-046, DD-048, DD-050(legacy runtime writer audit)
```

DD-005 管后台分析启停；DD-025/031/032/034 管子卡拆分与合并工作流；DD-045 管 Agent
能力适配；DD-047 管 Workbench 布局。它们可以保留，但生命周期语义只能引用本文。
