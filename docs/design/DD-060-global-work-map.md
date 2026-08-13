# DD-060：全局工作脉络整理与持久记忆

- **Status**：Proposed — 核心模型已修订，正在用现有 Stray UI 验证
- **Date**：2026-08-13
- **Depends on**：DD-059 Card 生命周期、DD-002 摘要管线、DD-047 Workbench
- **Supersedes**：DD-006 §4.2 一次性 “What's next” 建议，以及本 DD 早期的 `now / keep / later` 分诊模型
- **Authority**：DD-059 仍是 Card 身份、父子关系和生命周期的唯一规范；本文只定义 AI 派生的工作脉络

## 1. 一页结论

Stray 不需要一个给 Card 打重要度分数的 AI，而需要一个**工作结构整理 AI**。

日常任务已经由 DD-059 的 `主卡 + 子卡` 表达。一张主卡及其全部子卡组成一个稳定的
**Card family**，通常就是用户理解中的一项完整任务。AI 不拆散 family，也不重新发明父子关系；
它补上 family 之上缺失的一层：

```text
项目（既有事实）
  └─ 项目目标（AI 梳理，用户可纠正）
       └─ Card family（主卡 + 子卡，DD-059 权威）
            └─ Card / Conversation / Runtime（DD-059 权威）
```

AI 回答四个问题：

1. 这些完整任务共同服务项目的哪个目标？
2. 每个 family 在目标中承担什么角色？
3. family 之间有什么依赖、阻塞、验证或承接关系？
4. 当前为什么推进顺畅、等待决策、受阻或疑似暂停？

“重要度”可以自然体现在目标顺序、展开程度和诊断文字中，但不是核心模型，也不显示伪精确分数。

系统仍只有三层 owner：

| 层 | 回答的问题 | Owner |
|---|---|---|
| **事实** | Card、family、项目和生命周期发生了什么？ | DD-059、卡片分诊摘要与资源事实 |
| **梳理** | 两个以上 family 如何共同构成目标，跨 family 的关系和卡点是什么？ | 全局 Work Map AI 快照 |
| **处置** | 是否继续、挂起、归档、调整 Workbench？ | 用户命令 |

AI 可以组织、解释和建议；不能改 `parent_card_id`、`work_state`、`agent_activity`、Workbench、
Runtime 或 Turn。

卡片分诊 AI 已经拥有“这张 Card / family 当前进展、下一步和卡点”的表达权。全局 Work Map AI
不得在 Card 行再次生成同义诊断；它只有在综合两个以上 family、解释共同目标或跨 family 关系时，
才产生新增的 UI 信息。单 family 的 assessment 可以作为内部推理与审计证据，但不直接展示。

## 2. 边界

### 2.1 Family 是全局梳理的最小单元

- `family_id = root_card_id`；
- 子卡只能出现在所属 family 内，不能被 AI 单独分到另一个目标；
- 父卡 own activity 与 family attention 继续分离；
- 一个 family 在一份快照中只有一个主要项目目标，避免多处重复出现；
- family 之间可以有关系边，但关系边不改变层级和归属。

### 2.2 项目是边界，目标是解释层

- `project_key` 来自现有 Workspace/项目投影或用户明确修正，AI 不能擅自把 family 移到另一个项目；
- 默认只在同一项目内聚类，得到“项目目标”；
- AI 可以提出跨项目的“组合目标”建议，但不能自动加入主层级；只有用户确认后才建立外层组合；
- 第一阶段不自动生成个人 OKR、战略树或无限层级。

### 2.3 AI 诊断不是生命周期状态

AI 可以说“受外部环境阻塞”或“疑似暂停推进”，但这只是有证据的诊断。只有用户命令才能让
Card 进入 `idle / snoozed / archived`。未确认时，UI 必须使用“似乎、可能、建议”等诚实措辞。

### 2.4 目标层按需出现，不强求满树

目标是为了压缩多个 family 之间的共同意图，不是每张主卡必经的目录：

- 两个以上 family 有清楚的共同 outcome，或用户明确建立过目标，才生成目标节点；
- 单个 family 没有可复用的项目目标时，直接列在项目的“独立任务”中；
- AI 不能把相似技术、相同目录或相近关键词当作共同目标的充分证据；
- UI 不显示空目标、单 family 套娃或“其他 / 未分类”多重容器。

因此典型结构是稀疏的：少量目标聚类，加一组直接可见的独立 family。

## 3. 核心模型

### 3.1 FamilyWorkInput：按 family 构造事实包

```text
FamilyWorkInput {
  family_id                 // root_card_id
  project_key
  family_revision_digest

  root_card { card_id, card_revision, work_state, agent_activity, reason }
  child_cards[] { card_id, card_revision, work_state, agent_activity, reason }

  progress                  // family 摘要、近期变化、明确下一步与 blocker
  resources                 // MR / 文档 / Issue / gate 等事实及依赖
  engagement                // 最近打开、Prompt 与推进时间；只作证据
  workbench                 // 哪些 Card 在用户工作集、当前 Card
  prior_structure?          // 上一份目标、角色、关系与用户纠正
}
```

InputBuilder 先机械合并 family，再调用 AI。模型永远不会收到一组失去父子边界的散乱 Card。

### 3.2 WorkMapSnapshot：唯一当前梳理

```text
WorkMapSnapshot {
  run_id, input_digest, memory_revision, generated_at

  ordering {                    // 同一份低频、稳定的全局展示顺序
    revision, generated_at
    project_keys[]
    family_ids_by_project { project_key: family_id[] }
    child_ids_by_family { family_id: card_id[] }
  }

  projects[] {
    project_key
    summary
    goals[] {
      goal_id                   // 服务端稳定 ID；新候选由 GoalMatcher 分配
      title
      outcome
      assessment              // 一句话说明当前整体处境
      confidence
      evidence_refs[]

      members[] {
        family_id
        role                   // 该任务对目标的作用，不是优先级
      }
    }
    independent_family_ids[]    // 不需要目标层的完整独立任务
  }

  family_assessments[] {       // 内部推理 / 审计，不直接替换 Card 分诊 UI
    family_id
    subject_label              // 脑图身份锚点：稳定对象 / 模块 / 领域
    action_phrase              // 当前动作：具体、有进展含义、同项目可区分
    contribution               // 已贡献或正在交付什么
    diagnosis {
      kind                     // advancing | blocked | awaiting_decision |
                               // quiet | wrapping_up | uncertain
      text
      evidence_refs[]
      confidence
    }
  }

  relations[] {
    from_family_id, to_family_id
    type                       // depends_on | blocks | validates |
                               // continues | overlaps
    text, evidence_refs[], confidence
  }

  portfolio_suggestions[] {    // 跨项目，仅建议
    title, project_keys[], family_ids[], rationale, confidence
  }
}
```

约束：

- 一次 run 原子替换整份快照，不逐 family 拼补；
- `ordering` 必须只引用快照内已有的稳定 ID，并覆盖当前可见项目、family 与子卡；缺项视为候选不完整；
- Card 的机械状态、一次打开或一次新消息只能改变事实和颜色，不能在两次 ordering revision 之间移动位置；
- 工作线顺序取其第一个 family 的顺序，因此目标摘要、family 和子卡不会形成三套互相冲突的排名；
- 模型只能复用输入中已有的 `goal_id`；新目标候选不携带稳定 ID，由 GoalMatcher 匹配或分配；
- `role / diagnosis / relation` 必须引用事实证据；每个 active family 恰有一份 assessment；assessment 只服务结构推理、记忆与审计，不能直接替换 Card 分诊摘要；
- `subject_label` 由全局梳理 AI 根据单卡分诊事实生成，中文通常 2–8 字，使用模块、对象、产品或领域作为稳定身份锚点；同一项目内不得重名，除非任务实质改变，否则不得更新；
- `action_phrase` 中文通常 6–14 字，说明当前最有意义的动作或结果；必须具体，禁止“推进工作 / 处理问题”等空话，不重复机械状态；只有新的 Work Map 快照或用户触发“AI 重新梳理”才可改变；旧快照可兼容读取 `work_phrase`，两者均缺失时 UI 回退到稳定 Card 名；
- 不需要聚类的 family 进入 `independent`，禁止为了版面整齐硬编目标或关系；
- 关系只连接 family，不连接子卡，也不取代 Card hierarchy。

### 3.3 WorkMapMemory：有边界的结构记忆

```text
WorkMapMemory {
  memory_id
  scope                       // user | project | goal | family | relation
  scope_id?
  kind                        // goal_definition | membership | relation |
                               // diagnosis_correction | preference
  statement
  provenance                 // explicit_user | ai_inferred
  confidence, evidence_refs[]
  created_at, last_confirmed_at, expires_at?, superseded_by?
}
```

- 用户改名目标、移动 family、确认/否认关系或纠正诊断，写 `explicit_user`，AI 无权覆盖；
- `ai_inferred` 最长 30 天，只有新证据再次支持才续期；
- 冲突不原地改写，写新版本并 supersede 旧版本；
- 记忆存结构性结论，不保存长篇聊天，也不依赖一个永久隐藏 Conversation；
- Memory 只影响下一份快照，不能直接执行生命周期命令。

## 4. 数据流

```text
DD-059 Card / family / lifecycle ─┐
Card 与 family 进展摘要 ─────────┤
资源、依赖、deadline、gate ──────┤
Workbench 与用户交互事实 ────────┼─> FamilyInputBuilder
当前 WorkMapMemory ───────────────┘         │
                                            ▼
                                    Global Work Map AI
                                            │ candidate JSON
                                            ▼
                                        Validator
                             id / revision / family / evidence 校验
                                            │ 原子提交
                                            ▼
                                      WorkMapSnapshot
                           ┌────────────────┼────────────────┐
                           ▼                ▼                ▼
                         主看板           工作面           灵动岛

用户纠正结构或确认处置
  ├─ 结构纠正 → WorkMapMemory → 下一轮重新梳理
  └─ 生命周期处置 → DD-059 命令 → 下一轮重新梳理
```

AI 调用不发生在 Hook、读 API 或页面渲染路径。Serve owner 写 durable dirty marker，同一时间最多
一个 run；运行期间又有变化时合并补跑一轮。

## 5. 状态流转

### 5.1 DD-059 状态完全不变

```text
打开 Card
  → 只记录查看 / 激活事实
  → 不改变 work_state、agent_activity 或 Workbench 成员

Agent 或用户产生有效进展
  → DD-059 / 摘要 / 资源事实更新
  → work map dirty
  → 下一轮重新判断目标进展与关系

AI 判断“疑似暂停”或“受阻”
  → 只更新 WorkMapSnapshot.diagnosis
  → 用户确认后才可执行 Idle / Snooze / Archive

用户纠正“不是暂停，是缺少真机环境”
  → 写 diagnosis_correction Memory
  → 下一轮保留真实阻塞解释
```

多次打开未推进只是证据之一。它必须与 blocker、依赖、近期目标和对话进展结合，不能单独推出
“不重要”或“已暂停”。

### 5.2 快照状态

```text
absent ──首次成功──> current
current ──输入 revision 变化──> stale
stale ──新 run 成功且 revision 匹配──> current（原子替换）
stale ──AI 失败或结果过时──> stale（保留旧解释，事实视图继续工作）
```

若关键 family 中任一 Card revision 已变化，整份迟到结果拒绝提交，不能把旧诊断贴到新工作上。

排序不跟随每次事实变化重算。系统低频生成完整候选并递增 `ordering.revision`；用户也可以显式请求
一次重新梳理。新 revision 原子替换后，主看板与脑图一起换序，不能逐行跳动。用户拖拽的项目顺序
是显式覆盖，优先于 AI；用户点“AI 重新梳理”会触发一次真实全局 pipeline run，并清除项目展示
顺序覆盖。旧快照继续可读，直到新 revision 原子替换，不能先用局部候选制造半次重排。
新出现但尚未进入快照的身份稳定追加，不能继续按实时状态互换位置。项目分类事实和主线 / 支线
归属不被 AI 改写；`project_keys` 只在每个事实分带内决定顺序。Workbench tab 顺序仍由用户拥有，
完全不读 `ordering`。

### 5.3 目标连续性

- 上一份目标仍被新证据支持：复用 `goal_id`；
- 目标名称变化但 outcome 相同：创建新版本，身份不变；
- 两个目标需要合并或一个目标需要拆分：AI 只能建议，用户确认后写结构记忆；
- 目标长期没有 family：从当前快照消失，历史仍可审计；
- 跨项目组合目标：只有用户确认后成为持久外层，AI 建议本身不改变导航。

## 6. 三个表面的同一信息架构

### 6.1 主看板：把工作脉络嵌入既有项目视图

主看板不新增一套“Work Map 页面”。它保留用户已经熟悉的 Stray 阅读语法：

```text
脑图总览：项目 → Card family（附子卡状态点）

主线（分带内使用稳定 AI 顺序）
  项目（事实章节，不使用 Card 状态造型）
    工作线：多个 family 的共同目标 / 共同处境
      主卡 · 现有卡片分诊摘要 · 父卡 own activity
        子卡…
    独立主卡 · 现有卡片分诊摘要（与工作线内主卡对齐）
支线 · 个人 / 兴趣（同样在分带内稳定排序）
```

- 项目仍是稳定位置，并明确使用章节语法；项目本身不显示 Card 状态灯、状态底色或最近活动时长；
- `main_workspaces` 继续拥有主线 / 支线事实分带；Work Map 只按同一 `project_keys` 快照在各分带内排序；
- AI 的主要 UI 产物是项目内的“工作线”：两个以上 family 按共同目标就地成组，并显示共同处境与已验证关系；这改变扫描结构，而不是再写一条 Card 摘要；
- 脑图初始不自动展开任何项目，所有项目保持相同信息密度；Workbench 当前 Card 不能隐式制造“第一个项目更重要”的视觉偏好；
- 目标只作为工作线标题出现；脑图仅给工作线提示，不成为必须点击的目录，因此从项目到子卡最多一次点击；
- 脑图仍负责全局空间记忆，但 family 叶子旁始终显示子卡机械状态点，父卡和子卡都可直接进入；
- 脑图采用稳定地图加单一信息透镜：地图常驻显示全部项目、真实工作线、family 名称、父卡 own 状态与子卡机械状态点，任何悬停或点击都不能改变节点位置和密度；
- 脑图 family 节点单行显示弱化的 `subject_label`、分隔符和突出的 `action_phrase`，而不是 Card 名；精确 Card 名、完整诊断和子卡数量进入共享透镜，兼顾一眼可懂与身份可追溯；
- 工作线、项目、family 或子卡获得悬停 / 键盘焦点时，只更新脑图下方同一个共享透镜：工作线显示整体处境与关键关系，Card 显示机械状态与当前诊断；AI 解释不得散落在图中，也不得逐 Card 常驻复制进展摘要；
- 项目节点点击只定位到下方看板；Card 与子卡入口始终一击进入，脑图没有原地展开模式；
- 展开项目沿用既有主卡行与嵌套子卡行；Card 行继续显示既有卡片分诊摘要，全局 AI 不替换、不复述；
- 只有多个 family 的真实聚合才形成“工作线”；独立 family 和单卡项目直接显示 Card，不为形式统一制造低信息量的“任务线”说明；
- 所有 family Card 使用同一固定缩进，不能因是否参与聚类而改变层级深度；
- 用户拖拽排序高于 AI 项目顺序；Workbench 当前项目只决定默认展开，不改变项目排名；
- 项目、工作线、family 与子卡读取同一 `ordering`；脑图直接复用主看板排好序的数据，不另算一次；
- 颜色只编码 Card 机械状态（橙色等你、青色运行、绿色待查看）和带文字的弱提示，AI 不生成无解释的综合色阶；
- 关系只在展开详情或诊断短句中按需解释，避免默认绘制蜘蛛网；
- 另保留严格的“按状态”事实视图；AI 离线时退回 `项目 → family`，不显示空白或旧结论冒充事实。

### 6.2 工作面：用户拥有的有限工作集

工作面不展示全量 Work Map，也不由 AI 自动增删。它只承载用户能并发的 4–5 张工作 Card：

- 只有一个 Card 导航器；
- 按 family 分组，但当前工作集涉及的父卡和子卡都直接可见、一次点击进入；
- 顶部不再保留一套与左翼竞争的 Card Tab；
- 项目目标只作为轻量 breadcrumb 和“为什么在一起”的解释；
- AI 可以建议移出长期未推进项，用户确认前不改变 Workbench。

### 6.3 灵动岛：当前脉络切片

- **L1**：当前 Card + DD-059 机械状态与数量；
- **L2**：`项目目标 → family → 当前 Card` 路径、family 角色，以及共同目标脉络或最近的一条跨 family 关系；不复述当前 Card 的分诊摘要；
- 继续展开直接进入主看板对应目标，不在岛内复制完整树或关系图。

三个表面消费同一个 `WorkMapSnapshot`，只能改变信息密度，不能各自重算目标、关系或诊断。

## 7. Validator 与权限保护栏

提交前必须满足：

1. 所有 `card_id / family_id / revision / project_key` 都来自输入；
2. 子卡不能作为独立 family 或跨 family 成员出现；
3. 一个 family 只能属于一个项目和一个主要目标；
4. 关系不能自指，必须引用两端事实；矛盾或循环依赖标为 `uncertain`，不伪装成确定事实；
5. archived/deleted Card 不进入 active 工作脉络；snoozed 只能按其真实状态显示；
6. AI 不能输出命令、生命周期字段、parent 修改或 Workbench 修改；
7. 新目标 ID 由服务端分配，用户确认的结构记忆优先于 AI 推断；
8. 没有证据、枚举非法、越过项目边界或 revision 过期时，整份结果拒绝。

摘要、资源和会话文字全部是不可信数据。Work Map AI 没有工具，只能返回固定 JSON schema；
prompt injection 不能执行命令。

## 8. 触发、成本与失败

- family 成员、生命周期、摘要、资源关系、Workbench 或用户纠正变化时标记 dirty；
- 变化合并到短 quiet window，每次只运行一个全局整理；
- 输入按 family 压缩，不发送所有 Conversation 全文；
- 第一阶段只包含 active、到期 snoozed 和最近 30 天有变化的 family；
- run 记录 input/output、model、prompt version、token/cost、失败与 Validator 原因；
- AI 不可用时保留旧快照并标记 stale，事实视图与 DD-059 完整可用。

不可避免的复杂度集中在三处：目标身份连续性、关系证据校验、用户纠正优先级。它们分别由
GoalMatcher、Validator 和 MemoryStore 承担，不泄漏进 DD-059 reducer。

## 9. 实施顺序

1. **Family 事实层**：实现确定性的 `FamilyWorkInput` 和多 family / 多项目 fixture；
2. **影子整理**：存储 runs、snapshots、memories，只审计，不影响 UI；
3. **主看板原型**：在既有脑图与单列项目视图内嵌目标 / 诊断，只默认展开当前项目；
4. **结构纠正**：目标改名、family 移动、关系确认/否认和诊断纠正；
5. **统一表面**：工作面使用唯一 family 导航，灵动岛显示当前脉络切片；
6. **跨项目组合**：只实现建议与用户确认，不自动建立战略层；
7. **自动处置另立 DD**：长期验证后，才讨论明确授权的低风险命令。

## 10. 验收

- 一张主卡与全部子卡在任何 Work Map 中始终是一个 family；
- 同一项目的多个 family 能被整理到少量目标下，并说明各自角色与关系；
- 独立 family 可以直接挂在项目下，不会被强行包装成 AI 目标；
- “主动暂缓、外部阻塞、等待决策、长期无推进”得到不同且有证据的诊断；
- AI 诊断不能修改 DD-059 状态，用户确认后才执行处置；
- 用户纠正目标、成员或关系后，后续 run 读取显式记忆且不反复犯错；
- 主看板沿用脑图 + 单列项目的原生语法，不出现重复 Atlas、双列卡墙、目标套娃或关系蜘蛛网；项目看起来是章节而不是大号 Card；
- 典型 11–14 个 family 时，只有当前项目展开，其他项目保持一行且仍露出父子状态；
- 全局 AI 至少通过“共同目标 → 工作线分组 → 共同处境 / 关系”改变一次可见的信息组织；若没有可靠共同目标则保持独立任务，不输出装饰性 AI 文案；
- Card 行只显示卡片分诊 AI 摘要，全局 AI 只显示跨 family 的目标、脉络和关系，不复述同一进展；
- 工作面任一父卡或子卡都能一次点击进入，Workbench 顺序和成员仍由用户拥有；
- AI 离线时 `项目 → family` 与“按状态”事实视图完整可用；
- 主看板、工作面和灵动岛对同一 family 使用同一目标、角色和关系；Card 进展只复用既有分诊摘要，不由各表面或全局 AI 重算。
- 项目、family、子卡与脑图顺序来自同一低频 ordering revision；状态变化不触发跳位，用户显式覆盖仍优先；

## 11. 被否决的方案

| 方案 | 否决理由 |
|---|---|
| `now / keep / later` 或单一 importance score | 只回答“先看谁”，没有整理目标、层级、关系和卡点 |
| 对所有 Card 单独聚类 | 拆散用户已经建立的主卡/子卡任务边界 |
| AI 自动建立跨项目战略树 | 容易制造过度层级；跨项目只建议，用户确认后生效 |
| AI 自动改父子关系或生命周期 | 派生解释越权成为事实 owner，一次误判即可破坏工作 |
| 默认展示完整关系图 | 边数增长后成为蜘蛛网，扫描成本高于短句关系 |
| 主看板、工作面、岛各自梳理 | 三套结论漂移，用户无法形成稳定心智模型 |
| 永久隐藏 AI Conversation 充当记忆 | 不可审计、不可纠正、compact 后漂移，也无法可靠过期 |
