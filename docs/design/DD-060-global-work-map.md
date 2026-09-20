# DD-060：全局工作脉络整理与持久记忆

- **Status**：Accepted — 主看板与工作面原型已确认；2026-09-20 确认灵动岛只显示当前工作集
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

卡片分诊 AI 已经拥有“这张 Card 当前进展、下一步和卡点”的表达权，并额外给出一个可选的
`scan_line`：只把最新进展压成列表可扫的一句话，不替代完整 `progress`。全局 Work Map AI 只有在
综合 family、解释共同目标或跨 family 关系时才产生新的诊断；它为 family 生成的
`subject_label + action_phrase` 可以同时投影到脑图与项目视图主卡行，不能再生成第二份同义长摘要。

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
- 共同 outcome 应表达稳定的产品方向、能力域或持续交付对象，而不是“评审 / 开发 / 测试 / 发版 / 排查”
  这样的当前阶段；只要 family 对同一稳定方向有可解释的不同作用，不要求它们必须有直接依赖边；
- family 的稳定工作对象和代码 / 产品归属高于某一轮微小步骤；一次 CI 修复、等门禁、补文档或从评审进入开发
  只更新当前阶段，不改变其工作线；
- 工作线的首要产品价值是压缩项目长列表。成熟项目出现 6 个以上 active family 时，AI 应比较全部 family 的
  稳定方向；若超过一半仍为独立项，需重新检查是否把共同方向误收窄成共同交付物或直接依赖，但不能为凑数硬编目标；
- “已完成 / 已交付 / 待用户”是处境，不是共同目标。历史交付证据可以补充一条工作线，但不能仅因状态相同就把语义不相关的 family 聚在一起；
- DD-019 `sealed` 历史交付在 Work Map 输入中显式标为 `historical_delivery`，不得回退成 active，也不得成为
  当前工作线 member。历史交付继续留在 Card / 资源详情中，但不能创建、命名或拆分工作线；
- UI 不显示空目标或单 family 套娃。项目内存在真实工作线时，未归入工作线的 family 统一收在一个
  “其他 · 独立工作”分组中；没有真实工作线时则直接显示 family，避免多层空分类。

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
  run_id, input_digest, topology_digest, memory_revision, generated_at

  ordering {                    // 同一份低频、稳定的全局展示顺序
    revision, generated_at
    project_keys[]
    family_ids_by_project { project_key: family_id[] }
    child_ids_by_family { family_id: card_id[] }
  }

  projects[] {
    project_key
    tier                        // AI 建议 main | side；不是用户命令
    display_name                // AI 可读名；不改变 project_key 归属
    summary
    goals[] {
      goal_id                   // 服务端稳定 ID；新候选由 GoalMatcher 分配
      title
      outcome
      assessment              // 一句话说明当前整体处境

      members[] {
        family_id
        role                   // 该任务对目标的作用，不是优先级
      }
    }
    independent_family_ids[]    // 不需要目标层的完整独立任务
  }

  family_assessments[] {       // 结构推理；短语可投影，诊断不替换 Card 事实
    family_id
    intent                     // 较慢变化的工作意图；用于稳定方向判断
    subject_label              // 脑图身份锚点：稳定对象 / 模块 / 领域
    action_phrase              // 当前动作：具体、有进展含义、同项目可区分
    phase                      // exploration | review | development | testing |
                               // release | diagnosis | maintenance | wrapping_up |
                               // uncertain
    contribution               // 已贡献或正在交付什么
    diagnosis {
      kind                     // advancing | blocked | awaiting_decision |
                               // quiet | wrapping_up | uncertain
      text
      confidence
    }
  }

  relations[] {
    from_family_id, to_family_id
    type                       // depends_on | blocks | validates |
                               // continues | overlaps
    text, confidence
  }

  portfolio_suggestions[]       // 第一阶段固定为空；跨项目组合留待后续
}
```

约束：

- 一次 run 原子替换整份快照，不逐 family 拼补；
- `ordering` 必须只引用快照内已有的稳定 ID，并覆盖当前可见项目、family 与子卡；模型漏项、重复项或跨项目引用先在事实边界内机械归一化（过滤非法引用，按上一快照与输入顺序补齐），归一化后的候选仍须完整校验；
- `display_name` 只改善目录型 `project_key` 的阅读表达，不参与身份、归属或命令路由；
- Card 的机械状态、一次打开或一次新消息只能改变事实和颜色，不能在两次 ordering revision 之间移动位置；
- 工作线顺序取其第一个 family 的顺序，因此目标摘要、family 和子卡不会形成三套互相冲突的排名；
- 模型只能复用输入中已有的 `goal_id`；新目标候选不携带稳定 ID，由 GoalMatcher 匹配或分配；
- `role / diagnosis / relation` 必须引用事实证据；每个 active family 恰有一份 assessment；只有 `subject_label / action_phrase` 可作为扫描短语复用，完整 `diagnosis` 不能替换 Card 分诊事实；
- `subject_label` 由全局梳理 AI 根据单卡分诊事实生成，中文通常 2–8 字，使用模块、对象、产品或领域作为稳定身份锚点；同一项目内不得重名，除非任务实质改变，否则不得更新；
- `intent` 来自 Card 的稳定名称 / 摘要事实，与最新 `progress / next_step` 分开输入。工作线归属优先读取
  `name + intent + resources / code ownership`；进展事实主要用于判断 phase、当前动作与处境；
- `action_phrase` 中文通常 6–14 字，说明当前最有意义的动作或结果；必须具体，禁止“推进工作 / 处理问题”等空话，不重复机械状态；只有新的 Work Map 快照且实质检查点发生变化时才可改变；旧快照可兼容读取 `work_phrase`，两者均缺失时 UI 回退到稳定 Card 名；
- `phase` 是 family 当前内容阶段，不拥有 Card 生命周期，也不参与稳定工作线身份；评审进入开发、开发进入测试时
  只更新 phase。外部等待仍保留真实内容阶段，例如等待测试环境恢复仍是 `testing`；
- 不需要聚类的 family 进入 `independent`，禁止为了版面整齐硬编目标或关系；
- 关系只连接 family，不连接子卡，也不取代 Card hierarchy。

### 3.3 WorklineLayout：一份可直接整理的结构

工作线本质上是 Card family 的归组，不再维护“AI 建议 + 人工覆盖 + 已固定”三层可见模型。页面第一次有
编辑命令时，把最后一份校验成功的 `WorkMapSnapshot` 作为基线，在同一 SQLite 事务中写入一份简单结构：

```text
WorklineLayout {
  revision
  projects {
    project_key {
      groups[] { goal_id, title, outcome, family_ids[], naming_state?, naming_token? }
      independent_family_ids[]
    }
  }
}
```

- 一个 family 在一个项目中恰好出现一次；工作线、线内 family 与独立 family 都有稳定顺序；
- 一张 Card 单独出现时不自动套工作线。AI 只有发现两个以上 family 服务同一稳定能力域时才建立组；
- Card 拖到另一张 Card 的正中区域：除“当前工作线恰好已由这两张可见 Card 组成”这一无效操作外，从原位置
  各取这两张 Card 建立一个新的平面组。有效落点在目标卡下方撑开独立投放槽并明确显示
  “松开：两张卡单独组成新工作线”；Card 间缝隙是唯一的
  线内排序落点，禁止用 Card 正中同时承担排序语义，禁止嵌套组；
- Card 拖到工作线标题区才表示加入该组，拖到“独立工作”退出组；组内插入线调整 Card 顺序；从工作线标题
  拖起、落到工作线之间的插入线调整组顺序。卡片正中、Card 间缝隙和工作线标题必须保持三种清晰、互不重叠的语义；拖到缝隙时应临时撑开
  相邻 Card 显示插入位置，拖到 Card 正中时则显示“组成新工作线”的配对反馈；
- 工作线排序命令以相邻可见工作线的稳定 id 为锚点，不能只传可见数字下标；没有活跃成员但仍保留在 SQLite
  中的历史工作线不得干扰当前可见工作线的排序；
- 工作线标题可直接改名。标题表达稳定能力域，评审、开发、测试、发版只属于当前阶段；
- 两张 Card 成立新组时，结构命令先原子提交 `新工作线 + AI 命名中`，不等待全局 Work Map。随后一个只读取该组
  family 事实的低成本命名任务异步提交标题；它通过同一 revisioned command stream 更新，且只有创建时的
  `naming_token` 仍匹配才可落盘。用户先行改名会清除 token，迟到的 AI 结果不得覆盖；命名失败保留新组和
  手动改名入口，不能回滚用户刚完成的归组；
- 用户命令后的结构就是当前结构，不显示“人工固定”，AI 刷新不能重排既有成员或覆盖改名；
- 每个项目提供显式“重新分组”命令。它让 AI 忽略该项目既有工作线记忆，重新判断全部成员、名称和顺序，但保留
  其他项目记忆。旧布局必须保留到新快照完整校验并提交成功；AI 失败或输入过期时不得清空现有布局。成功后再
  通过同一 revisioned command stream 删除该项目的人工布局，使 UI 原子切换到新 AI 结构；
- 新 family 先作为独立项出现。后续 AI 可以建议加入既有组或与其他独立 family 成组，但不能静默洗牌已有结构；
- 组只剩一个 active family 时继续显示以保持记忆点；没有 active member 时 UI 隐藏，SQLite 仍保留其身份和名称；
- 每次命令带 expected revision，写 SQLite 和 `WorklineLayoutChanged` 事件；WebView DOM、localStorage、
  `config.json` 与 `work-map.json` 都不是编辑后的结构 owner。
- 异步命名可能在连续两次拖拽之间推进同一 revision。WebView 收到 `stale_revision` 后可读取响应中的最新结构，
  对引用稳定 project / group / family id 的同一事件做有界重放；服务端仍需重新校验目标存在性。一次可安全收敛的
  后台竞争不提示保存失败，连续竞争或目标失效才交还用户处理；

这份结构只拥有归组、标题和顺序，不拥有 Card 生命周期、项目归属、AI 阶段或进展摘要。

## 4. 数据流

```text
DD-059 Card / family / lifecycle ─┐
Card 与 family 进展摘要 ─────────┤
资源、依赖、deadline、gate ──────┤
Workbench 与用户交互事实 ────────┼─> FamilyInputBuilder
上一份成功 WorkMapSnapshot ───────┘         │
                                            ▼
                                    Global Work Map AI
                                            │ candidate JSON
                                            ▼
                                        Validator
                             id / revision / family / evidence 校验
                                            │ 原子提交
                                            ▼
                                      WorkMapSnapshot
                               ┌────────────┴────────────┐
                               ▼                         ▼
                             主看板                    工作面

                         灵动岛：本阶段不消费该快照

Card / 对话产生实质活动 ───────────> 五分钟冷却后的新一轮候选
上一份成功 WorkMapSnapshot ───────> 稳定顺序、目标与短语记忆点
用户生命周期处置 → DD-059 命令 ───> 只改变事实；自动梳理随后读取新事实
```

AI 调用不发生在 Hook、读 API 或页面渲染路径。serve 只观察经过机械聚合后的 Card 事实摘要：
input digest 发生变化即表示有实质活动，Workbench 切换和页面读取不计入 digest。活动期间最多每五分钟
启动一次 run，同一时间最多一个；完全没有事实变化时不调用 AI。运行期间事实再次变化则整份候选
作废并保留上一快照，后续冷却周期自动补跑。普通同版本运行把上一份成功快照作为
`previous_snapshot` 输入，抑制没有结构依据的顺序和关键词变化；提示词版本升级与下述一次性质量重试
会暂时移除旧结构锚点，让模型有机会修正已知的组织错误。

一个候选可以身份完整却没有产生足够的组织价值。对于拥有 6 个以上 active family 的成熟项目，如果超过
一半 family 仍留在独立工作，或者工作线名称同时堆叠多个阶段词、不能形成稳定能力记忆点，服务端允许一次
有界的质量重试：重试只移除该轮无用的旧结构锚点并要求模型重新比较稳定事实，不机械造组，也不无限重试；
Codex 的这一次修复调用可使用更强模型，普通后台梳理仍使用低成本模型。第二份仍判断保守时按其结果接受。
一个此前没有工作线的项目首次得到有效工作线时可以立即展示，因为此时不存在需要保护的旧工作线空间记忆。

项目顺序先表达长期职责和真实交付影响，再比较同类项目的阻塞、决策与实质推进。临时问答、消费咨询、
占位会话或偶发兴趣不能只凭最近活跃、Card 数量或一次打开压过持续工程工作；最近活动仍只用于同等处境
下破平。AI 同时建议项目属于 `main` 或 `side`；用户跨区拖拽形成显式覆盖，覆盖优先于后续 AI 建议。
区内拖拽只覆盖该区顺序。“恢复 AI 判断”清除全部项目布局覆盖。覆盖与顺序写入 SQLite 的 revisioned
Workbench command stream；`config.json.main_workspaces` 与 WebView `localStorage` 退出普通运行时权威。

## 5. 状态流转

### 5.1 DD-059 状态完全不变

```text
打开 Card
  → 只记录查看 / 激活事实
  → 不改变 work_state、agent_activity 或 Workbench 成员

Agent 或用户产生有效进展
  → DD-059 / 摘要 / 资源事实更新
  → 标记 Work Map 输入已变化
  → 五分钟冷却后自动生成并原子替换完整快照

AI 判断“疑似暂停”或“受阻”
  → 只更新 WorkMapSnapshot.diagnosis
  → 用户确认后才可执行 Idle / Snooze / Archive

未来若加入用户结构纠正
  → 另行实现显式 WorkMapMemory 命令
  → 第一阶段没有隐藏的可写记忆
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

排序不跟随每次事实变化即时重算。系统以五分钟为冷却时间低频生成完整候选并递增
`ordering.revision`；新 revision 原子替换后，主看板与脑图一起换序，不能逐行跳动。用户拖拽的
项目顺序仍是显式覆盖，优先于 AI。旧快照继续可读，直到新 revision 原子替换，不能先用局部候选
制造半次重排。新出现但尚未进入快照的身份不等待 AI：新子卡按真实父子关系追加到 family 末尾，
新主卡追加到所属项目末尾，新项目追加到 AI 建议或用户覆盖的主线 / 支线分带末尾；脑图与下方看板复用
同一机械追加顺序。下一份完整快照才可重新排序，期间不能按实时状态互换位置。没有用户覆盖时，AI 的
`tier + project_keys` 决定分类和顺序；存在覆盖时只在未覆盖处消费 AI 建议。Workbench tab 顺序仍由用户拥有，
完全不读 `ordering`。

### 5.3 目标连续性

- 上一份目标仍被新证据支持：复用 `goal_id`；
- 目标名称变化但 outcome 相同：创建新版本，身份不变；
- 两个目标需要合并或一个目标需要拆分：AI 只能建议，用户确认后写结构记忆；
- 目标长期没有 family：从当前快照消失，历史仍可审计；
- 跨项目组合目标：只有用户确认后成为持久外层，AI 建议本身不改变导航。

## 6. 本阶段的表面边界

### 6.1 主看板：把工作脉络嵌入既有项目视图

主看板不新增一套“Work Map 页面”。它保留用户已经熟悉的 Stray 阅读语法：

```text
脑图总览：项目 → Card family（附子卡状态点）

主线（分带内使用稳定 AI 顺序）
  项目（事实章节，不使用 Card 状态造型）
    工作线：多个 family 的共同目标 / 共同处境
      主卡 · action_phrase 扫描短语 · 父卡 own activity
        子卡…
    独立主卡 · action_phrase 扫描短语（与工作线内主卡对齐）
支线 · 个人 / 兴趣（同样在分带内稳定排序）
```

- 项目仍是稳定位置，并明确使用章节语法；项目本身不显示 Card 状态灯、状态底色或最近活动时长；
- Work Map 默认建议主线 / 支线；用户拖拽覆盖优先，空分区仍显示可投放区域；
- 用户项目布局与 Workbench/Reader 一样走 revisioned SQLite 命令；页面快照和 `localStorage` 不拥有它；
- AI 的主要 UI 产物是项目内的“工作线”：两个以上 family 按共同目标就地成组，并显示共同处境与已验证关系；这改变扫描结构，而不是再写一条 Card 摘要；
- 脑图初始不自动展开任何项目，所有项目保持相同信息密度；Workbench 当前 Card 不能隐式制造“第一个项目更重要”的视觉偏好；
- 目标只作为工作线标题出现；脑图仅给工作线提示，不成为必须点击的目录，因此从项目到子卡最多一次点击；
- 脑图仍负责全局空间记忆，但 family 叶子旁始终显示子卡机械状态点，父卡和子卡都可直接进入；
- 脑图是稳定地图：常驻显示全部项目、真实工作线、双字段 family 短语、父卡 own 状态与子卡机械状态点，任何悬停或点击都不能改变节点位置和密度；
- family 节点单行显示弱化的 `subject_label`、分隔符和突出的 `action_phrase`，而不是 Card 名；精确 Card 名保留在 tooltip 和下方 Card 行，不再增加共享信息透镜；
- 项目节点点击只定位到下方看板；Card 与子卡入口始终一击进入，脑图没有原地展开模式；
- 展开项目沿用既有主卡行与嵌套子卡行。扫描文案只有三级：脑图显示 `subject_label｜action_phrase`；项目主卡行在真实 Card 名旁复用 `action_phrase`，子卡行优先显示单卡分诊 `scan_line`；展开态与 tooltip 保留完整 `progress / next_step / diagnosis`；
- 项目主卡行以弱标签显示 `phase`；phase 可以随评审、开发、测试和发版进展更新，但不能成为工作线分组依据，也不能触发 Card 换位；
- `scan_line` 只压缩最新实质进展，不能根据 Stop、一次 Turn 完成或机械 `status` 猜测“任务已经完成”；缺少证据时省略，由 UI 回退到有界的进展首句；
- 只有多个 family 的真实聚合才形成“工作线”；当同项目已有工作线时，其余 family 进入一个弱化的
  “其他 · 独立工作”分组，单卡项目或完全没有工作线的项目仍直接显示 Card，不为形式统一制造低信息量的“任务线”说明；
- 所有 family Card 使用同一固定缩进，不能因是否参与聚类而改变层级深度；
- 用户拖拽排序高于 AI 项目顺序；Workbench 当前项目只决定默认展开，不改变项目排名；
- 项目、工作线、family 与子卡读取同一 `ordering`；脑图直接复用主看板排好序的数据，不另算一次；
- 两个视图使用同一套低压状态语言：绿色表示已经返回、可在方便时继续的 `needs_user`，黄色表示尚未查看的
  `done_unread`，青色表示正在运行；只有正在运行使用持续动画，待续与新结果不铺整行状态底色，也不脉冲催促；
- “按状态”与“工作脉络”必须复用同一个 family Card 内容组件：两者都优先展示同一条
  `action_phrase / scan_line / progress`，生命周期只作为图标和弱标签；按状态视图只改变分带与顺序，不能用
  “待你决定下一步 / 处理中 / 有新结果”覆盖 Card 的实质摘要；
- 关系只在展开详情或诊断短句中按需解释，避免默认绘制蜘蛛网；
- 另保留严格的“按状态”事实视图；AI 离线时退回 `项目 → family`，不显示空白或旧结论冒充事实。

### 6.2 工作面：用户拥有的有限工作集

工作面不展示全量 Work Map，也不由 AI 自动增删。它只承载用户能并发的 4–5 张工作 Card：

- 只有一个 Card 导航器；
- 按 family 分组，但当前工作集涉及的父卡和子卡都直接可见、一次点击进入；
- 顶部不再保留一套与左翼竞争的 Card Tab；
- 项目目标只作为轻量 breadcrumb 和“为什么在一起”的解释；
- AI 可以建议移出长期未推进项，用户确认前不改变 Workbench。

### 6.3 灵动岛：当前工作集（2026-09-20 用户决策）

全量看板会让灵动岛过长，因此 L1–L3 只显示工作面左翼已有的闲聊与 Card family。
`POST /api/terminal-tabs {}` → 共用 `workset.js` 投影 → 左翼 / 灵动岛：family 按持久标签首次出现
排序，已打开子卡按同一标签顺序排列，其余子卡按稳定 id 排列。family 内所有子卡直接可见；
状态更新只改变各自图标，不能换位或覆盖父卡自身状态。当前项按稳定 Card / typed chat 身份标记。

灵动岛读取现有 Card、live 和 Workbench 投影；终端、dashboard 事件及展开动作触发刷新，
小型工作集读取以 5 秒兜底，完整数据仍以 30 秒兜底。空工作集显示空态，读取失败显示可重试错误，
不退回全量看板。闲聊保留独立会话身份，不计入 Card 数量；菜单栏继续由原生全局 Card feed 统计。
本次不接入 Work Map 的目标或关系。浏览器验收直接比较同一数据下的真实左翼和灵动岛，
覆盖成员、顺序、当前项、状态更新、移出至空集及失败恢复；旧分带与闲置折叠测试由这些工作集契约替代。

## 7. Validator 与权限保护栏

提交前必须满足：

1. 所有 `card_id / family_id / revision / project_key` 都来自输入；
2. 子卡不能作为独立 family 或跨 family 成员出现；
3. 一个 family 只能属于一个项目和一个主要目标；
4. 关系不能自指，必须引用两端事实；矛盾或循环依赖标为 `uncertain`，不伪装成确定事实；
5. archived/deleted Card 不进入 active 工作脉络；snoozed 只能按其真实状态显示；
6. AI 不能输出命令、生命周期字段、parent 修改或 Workbench 修改；
7. 新目标 ID 由服务端分配，用户确认的结构记忆优先于 AI 推断；
8. 模型无权决定的覆盖问题（漏项目、漏 family、漏子卡顺序、重复或跨项目成员）由服务端按输入事实机械归一化；归一化后仍没有有效语义、身份 / 父子 / 项目归属无法闭合，或 topology digest 过期时，整份结果拒绝。运行期间只有进展或状态事实变化时，允许先落下经验证的派生快照，并由下一个冷却周期继续收敛；否则持续活跃的 Stray 将永远无法产生第一份快照。

摘要、资源和会话文字全部是不可信数据。Work Map AI 没有工具，只能返回固定 JSON schema；
prompt injection 不能执行命令。

## 8. 触发、成本与失败

- serve 观察 Card 事实 digest；有实质活动时最多每五分钟自动整理一次，无活动不运行；同一时间只运行一个整理，变化期间旧快照继续可读；
- 输入按 family 压缩，不发送所有 Conversation 全文；
- 输入包含全部非归档、未删除的 Card family；页面读取、展开和 Workbench 切换不会产生 AI 成本；
- 快照记录 input digest / prompt version / revision，统一成本账本记录模型、token 与 cost；失败写有界状态并保留上一份成功快照；
- AI 不可用时保留旧快照并标记 stale，事实视图与 DD-059 完整可用。

第一阶段不可避免的复杂度只有目标身份连续性和候选完整性校验：前者由上一快照匹配，后者先由
Normalizer 在权威身份边界内补齐，再由 Validator 整份校验。自动调度只保留一个内存 dirty digest 与五分钟冷却，不增加队列、Conversation
或新数据库；显式 MemoryStore 和自动处置在出现真实需求前不实现。

## 9. 实施顺序

1. **Family 事实层**：确定性构造 `FamilyWorkInput`，包含稳定 ID、revision、摘要、资源事实与 Workbench 证据；
2. **低频整理闭环**：活动 digest + 五分钟冷却 → 无工具 AI → 身份归一化 → 完整性 Validator → 原子写 `cache/work-map.json`；状态只写有界的 `cache/work-map-status.json`；
3. **已确认表面**：`GET /api/data` 输出同一快照，主看板与工作面按各自密度投影；灵动岛暂不消费；
4. **失败与新鲜度**：结果非法、AI 失败或 topology digest 已变化时拒绝提交，继续显示上一份成功快照；仅内容 digest 变化不阻塞首次落盘，后续低频收敛；
5. **未来能力另行落地**：结构纠正、跨项目组合确认和自动处置只有出现真实需求后再扩展。

## 10. 验收

- 一张主卡与全部子卡在任何 Work Map 中始终是一个 family；
- 同一项目的多个 family 能被整理到少量目标下，并说明各自角色与关系；
- 独立 family 可以直接挂在项目下，不会被强行包装成 AI 目标；
- “主动暂缓、外部阻塞、等待决策、长期无推进”得到不同且有证据的诊断；
- AI 诊断不能修改 DD-059 状态，用户确认后才执行处置；
- 相同事实重新梳理时沿用上一份快照的目标身份与 `subject_label`，不会无故改名或抖动；
- 普通进展只更新 family 的 phase 与扫描短语；同一工作线标题保持稳定，结构迁移只有连续两轮 AI 候选一致才生效；
- 主看板沿用脑图 + 单列项目的原生语法，不出现重复 Atlas、双列卡墙、目标套娃或关系蜘蛛网；项目看起来是章节而不是大号 Card；
- 典型 11–14 个 family 时，只有当前项目展开，其他项目保持一行且仍露出父子状态；
- 全局 AI 至少通过“共同目标 → 工作线分组 → 共同处境 / 关系”改变一次可见的信息组织；若没有可靠共同目标则保持独立任务，不输出装饰性 AI 文案；
- 项目主卡行与脑图复用同一 `action_phrase`，子卡行使用单卡 `scan_line`；任何主行都不再塞完整进展段落，完整事实可从 tooltip 或展开态读取；
- 工作面任一父卡或子卡都能一次点击进入，Workbench 顺序和成员仍由用户拥有；
- AI 离线时 `项目 → family` 与“按状态”事实视图完整可用；
- 主看板与工作面对同一 family 使用同一目标、角色和关系；Card 完整进展仍只来自单卡分诊，表面只能选择 `scan_line / action_phrase / progress` 的披露密度，不能各自重算；
- 按状态与工作脉络中的同一 family Card 使用同一条扫描正文；切换视图只改变组织方式，不改变或覆盖正文；
- 灵动岛按 §6.3 与左翼共享当前工作集，不展示 Work Map 目标或关系；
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
