# DD-060：全局注意力分诊与持久记忆

- **Status**：Proposed — 等待原型验证
- **Date**：2026-08-12
- **Depends on**：DD-059 Card 生命周期、DD-002 摘要管线、DD-047 Workbench
- **Supersedes**：DD-006 §4.2 一次性 “What's next” 建议
- **Authority**：DD-059 仍是 Card 生命周期唯一规范；本文只定义 AI 派生的全局注意力视图

## 1. 一页结论

Stray 现在能机械地判断每张 Card 是 `running / needs_user / done_unread / idle`，却不能判断：

> 在用户全部工作中，哪件事现在最值得占据注意力？

新增一个**全局分诊 AI**。它读取最近 Card 的生命周期事实、进展摘要、用户交互、Workbench
和持久记忆，产出一份全局 `TriageSnapshot`，把 Card 放入三个展示层级：

```text
now    现在值得处理
keep   保持关注，但不打断
later  默认收起，需要时仍可找到
```

系统只有三层，各自只有一个 owner：

| 层 | 回答的问题 | Owner |
|---|---|---|
| **事实** | Card 发生了什么？ | DD-059 reducer、摘要管线、Workbench 命令 |
| **判断** | 现在应占据多少注意力？ | 全局分诊 AI 的当前快照 |
| **处置** | 是否继续、闲置、稍后或结束？ | 用户命令 |

全局 AI 可以排序、解释、渐进收起并建议调整聚焦台；它不能修改 `work_state`、
`agent_activity`、Workbench tab、Runtime 或 Turn。

AI 的“长期记忆”不是一个永远不结束的隐藏 Conversation，而是 SQLite 中少量、带来源、
置信度和有效期的结构化 `TriageMemory`。每次分诊都重新读取这些记忆，因此可审计、可纠正、
可过期，也不依赖模型上下文碰巧还记得什么。

## 2. 问题

当前“按注意力排序”直接把 `agent_activity` 当成优先级，产生三个错误：

1. `needs_user` 同时包含权限阻塞、执行失败、下一步安排等不同强度的事情，却获得相同视觉权重；
2. 打开 Card 只能证明“看过”，不能证明已处理、不重要或应该降级；
3. 时间、反复打开未推进、项目依赖和用户近期目标只有放在全局上下文里才有意义，单卡摘要无法判断。

结果是低价值 Card 长期占据首屏，而真正重要但暂时无法推进的 Card 又可能被简单时间衰减误伤。

## 3. 目标与非目标

### 目标

- 用一个全局判断统一主看板、工作面和灵动岛的注意力层级；
- AI 能结合时间、进展、反复查看、依赖、聚焦台和历史反馈解释“为什么现在重要”；
- 低强度事项可以渐进收起，但生命周期事实和未读/阻塞信号永不丢失；
- 用户纠正一次后，后续分诊能够通过持久记忆改进；
- AI 失败、超时或输出错误时，DD-059 控制面和现有机械视图仍完整可用。

### 非目标

- 不增加 Card 生命周期状态，不修改 DD-059 reducer；
- 不让 AI 自动 Idle、Snooze、Archive、关闭 tab、结束 Agent 或删除 Card；
- 不把点击、停留时间或长期未处理机械地等同于“不重要”；
- 不创建第二份 Card、Attention 或 Workbench 真相；
- 第一阶段不追求自动执行，只改进注意力展示和建议。

## 4. 核心模型

### 4.1 CardTriageInput：一次分诊的事实包

`CardTriageInput` 是按某一 revision 构造的只读输入，不是新状态源：

```text
CardTriageInput {
  card_id, parent_card_id?, workspace
  card_revision

  lifecycle        // work_state, agent_activity, reason, since
  progress         // 最近摘要、变化、next step、blocker、明确 deadline/依赖
  engagement       // last_viewed_at, views_7d, views_since_last_prompt
  conversation     // last_user_prompt_at, last_turn_finished_at
  focus            // 是否在 Workbench、顺序、是否当前 Card
  prior_assessment?
}
```

事实来源保持分离：

- 生命周期与 Turn 来自 DD-059 SQLite；
- 进展来自当前 Card/Conversation 摘要和资源事实；
- Workbench 来自 revisioned command stream；
- `CardViewed` 是新的非生命周期观察事件，只在用户实际打开/激活 Card 时写入，保留 30 天；
- 时间、次数和“打开后未发送 Prompt”由 InputBuilder 机械计算，AI 不编造。

`CardViewed` 不修改任何 Card 状态，也不立即触发降级。

### 4.2 TriageSnapshot：唯一当前判断

```text
TriageSnapshot {
  run_id
  input_digest
  memory_revision
  generated_at
  global_summary

  items[] {
    card_id, card_revision
    lane              // now | keep | later
    rationale         // 一句话解释
    evidence_refs[]   // 只引用输入中的事实
    confidence
    review_after?
    focus_suggestion? // add | keep | remove；只建议，不执行
  }
}
```

一个 run 原子替换整份当前快照，不逐 Card 拼补。这样所有表面看到同一轮全局比较，旧判断也不会
与新判断混杂。`lane` 只控制展示层级，不是 Card 状态。

### 4.3 TriageMemory：可持续但受约束的记忆

```text
TriageMemory {
  memory_id
  scope              // user | workspace | card
  scope_id?
  statement
  provenance         // explicit_user | ai_inferred
  confidence
  evidence_refs[]
  created_at, last_confirmed_at
  expires_at?
  superseded_by?
}
```

规则：

- `explicit_user` 来自用户明确纠正或选择，不自动过期，AI 无权伪造该来源；
- `ai_inferred` 必须引用重复证据，最长 30 天；新证据可确认续期，失去证据自动过期；
- 冲突记忆不原地改写：写新版本并 supersede 旧版本；
- 用户记忆最多 20 条、每个 Workspace 8 条、每张 Card 3 条；满额时必须合并或替换，禁止无限增长；
- Memory 只影响下一次判断，永远不能直接触发生命周期命令。

例如：

```text
user: “发布门禁通常高于兴趣实验”              explicit_user
card: “IME 卡停滞是因为缺少真机环境”           ai_inferred, 14 天后复核
workspace: “control-plane 当前目标是先稳定迁移” ai_inferred, 30 天后过期
```

## 5. 数据流

```text
DD-059 Card/Turn/Event ─┐
Card/Conversation 摘要 ─┤
资源、依赖、deadline ───┤
Workbench + CardViewed ─┼─> TriageInputBuilder ─> Global Triage AI
当前 TriageMemory ──────┘         │                    │
                                  │ input_digest       │ candidate JSON
                                  └──────────────> Validator
                                                        │
                                      同 revision 原子提交
                                                        ▼
                                                TriageSnapshot
                                                        │
                                  ┌─────────────────────┼──────────────────┐
                                  ▼                     ▼                  ▼
                                主看板                工作面              灵动岛

用户 Prompt / Idle / Snooze / Archive / Workbench / 纠正
  └─> 原有权威命令或反馈事实 ─> 标记 triage dirty ─> 下一轮重新判断
```

AI 调用不发生在 Hook、读 API 或页面渲染路径。Serve owner 维护一个 durable dirty marker，
同一时间最多一个分诊 run；运行期间又有变化时只补跑一轮。

## 6. 状态流转

### 6.1 Card 生命周期完全不变

```text
用户打开 Card
  → 记录 CardViewed / 必要时 TurnAcknowledged
  → 不改变 work_state
  → 不自动 Idle/Snooze
  → 不同步改变 triage lane

用户发送 Prompt
  → DD-059: agent_activity = running
  → triage dirty

Agent 完成或需要输入
  → DD-059: done_unread / needs_user(reason)
  → 机械状态立即显示
  → triage dirty，AI 随后重排全局视图

用户 Idle / Snooze / Archive
  → DD-059 reducer 提交用户处置
  → triage dirty；下一份快照不再把它当普通 active Card
```

“看过几次但没有推进”只成为下一轮判断的一条证据。AI 必须结合 blocker、依赖、近期目标和记忆，
区分“已经不重要”与“重要但缺少执行条件”。

### 6.2 快照只有三个系统状态

```text
absent ──首次成功──> current
current ──输入 revision 改变──> stale
stale ──新 run 成功且 revision 匹配──> current（原子替换）
stale ──AI 失败/超时──> stale（保留旧快照 + 机械视图）
```

AI 返回后若任一关键 Card revision 已变化，整份结果拒绝提交并重新排队，不能用旧建议覆盖新事实。

### 6.3 记忆状态

```text
candidate ──校验来源/证据/容量──> active
active ──新证据确认──> 新版本 active，旧版 superseded
active ──用户纠正──> explicit_user 新版本，冲突推断 superseded
active ──到期未确认──> expired
```

模型每次调用仍是无隐藏状态的普通调用；“持续学习”完全来自 active Memory 和历史反馈事实。

## 7. 权限与机械保护栏

Validator 在提交前强制：

1. 只接受已存在且 revision 匹配的 `card_id`；
2. AI 只能写 `TriageSnapshot` 和 `ai_inferred` Memory candidate；
3. live `permission/input_required` 必须进入 `now`，因为 Agent 正在被用户输入阻塞；
4. Workbench 中的 Card 无论 lane 如何都保留在用户聚焦台，AI 只能建议移出；
5. `done_unread`、错误和状态不确定即使被收进 `later`，机械 badge/count 仍保留；
6. snoozed 未到期和 archived/deleted Card 不参加普通 active 分诊；
7. 没有证据引用、枚举非法、容量超限或包含命令意图的输出整份拒绝。

摘要、会话和资源文本全部视为不可信数据。Global Triage AI 不拥有工具，只能返回固定 JSON schema，
因此 prompt injection 最多造成一份被校验/替换的建议，不能执行命令。

## 8. 三个表面共享同一投影

`now / keep / later` 是分诊快照的内部判断字段，不是用户需要学习的导航、状态或分带。
三个表面继续使用既有的 Card、机械状态和 Workbench 词汇，只把快照作为一层隐形镜头：

- **主看板**：保留 DD-059 机械分带和完整计数；分带内按快照调序，低相关尾部渐进收起；
  判断原因只在用户主动查看时出现。
- **工作面**：顶部 Tab 仍是用户亲自选择的有限聚焦集合，当前 Card family 只提供上下文直达；
  AI 可以建议移出，但不能取代 Tab、自动移除或把全量库存塞进左翼。
- **灵动岛**：L1 显示当前焦点和机械计数，L2 复用同一组 Workbench Tab 并给出至多一条下一步；
  进一步查看直接进入主看板，不在岛内复制全量看板。

三个表面只能改变信息密度，不能各自重算 lane、顺序或重要性。没有可用快照时统一退回 DD-059
机械状态，而不是空白或各自猜测。

## 9. 触发、成本与失败

- 生命周期、摘要、资源依赖、Workbench 或用户反馈变化时写 durable dirty marker；
- 变化合并到 2 分钟 quiet window，每次只运行一个全局分诊；
- `CardViewed` 只累计事实，不单独触发昂贵调用；页面活跃且快照超过 6 小时时补一次；
- 输入只包含 active、到期 snoozed 和最近 30 天有事实变化的 Card；更老库存只给数量摘要；
- 输入、输出、model、prompt version、token/cost 和失败原因都记在 `triage_runs`；
- AI 不可用时旧快照标记 stale，机械状态继续工作，绝不阻塞 Card/Workbench/Hook。

不可避免的复杂度集中在三处：跨 Card token 预算、迟到结果 revision 校验、推断记忆过期。
这些复杂度由 InputBuilder、Validator 和 MemoryStore 各自承担，不泄漏到 DD-059 或各 UI 表面。

## 10. 实施顺序

1. **事实层**：记录 `CardViewed`，实现确定性的 `CardTriageInput` 与 fixture；
2. **影子分诊**：新增 `triage_runs/items/memories`，只生成和审计，不影响 UI；
3. **主看板原型**：用同一快照验证 `now / keep / later` 与全量 Atlas；
4. **反馈记忆**：接入用户纠正、版本化 Memory 和过期；
5. **统一表面**：工作面、灵动岛只消费同一快照；
6. **可信自动化另立 DD**：只有长期验证后，才讨论用户显式授权的低风险自动处置。

## 11. 验收

- 打开、切走或停留不会自动改变生命周期、lane 或 Workbench 成员；
- “多次打开未推进”能作为证据进入下一轮，但不会单独决定降级；
- 同样的行为在“低价值遗留”和“重要但缺环境”两种 fixture 中得到不同、有证据的解释；
- 用户纠正“这张卡仍重要”后，下一轮读取显式记忆且不再重复错误建议；
- stale run、非法 card id、旧 revision、非法枚举和命令型输出均不能提交；
- AI 离线时 Card 生命周期、机械 attention 和 Workbench 完整可用；
- 主看板、工作面和灵动岛对同一 Card 使用同一 lane/rationale；
- 任何 AI 结果都不能修改 DD-059 状态或触发进程操作。

## 12. 被否决的方案

| 方案 | 否决理由 |
|---|---|
| 给 DD-059 增加 priority/seen/stale 状态 | 把事实、判断和展示重新混成一个生命周期，writer 与组合爆炸 |
| 点击即降级，或按时间自动 Idle | 看过/变老不等于不重要，会让未处置工作静默消失 |
| 单一 priority score | 数字看似精确却无法解释“重要但不紧急、停滞但被阻塞” |
| 每个表面独立排序 | 三处重新发明注意力逻辑，用户无法形成稳定心智模型 |
| 保持一条永久 AI Conversation 当记忆 | 隐藏状态不可审计，compact/模型切换后会漂移，也无法可靠删除或纠正 |
| AI 直接 Idle/Snooze/关闭 tab | 建议信任尚未建立，一次误判就改变用户工作或进程状态 |
