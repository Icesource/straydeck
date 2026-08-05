# DD-057: 交付依赖地图——MR 合并骨架与资源附件

**Status**: Accepted and implemented on `worktree-resource-visual-redesign`
**Date**: 2026-08-05
**Depends on**: DD-048 Card/Session 生命周期、DD-049 资源事实与 Reader、DD-056 Summary Agent 组织边界
**Supersedes**: DD-056 的单层资源列表投影；不恢复 DD-055 的阶段、Map Epoch、角色墙或独立 merge plan
**Prototype**: `desktop/design/resource-dependency-workbench.html`
**Implementation**: `bin/_resource_candidates.py`, `bin/_delivery_map.py`,
`bin/_delivery_map_pipeline.py`, `bin/delivery-map-ui.js`, `/api/delivery-map*`

## 1. 问题

前两轮原型分别证明了两件事：

1. 以 MR 为局部锚点的“关系卷宗”比类型库存更容易识别，但看不出跨仓库 MR 的合并先后，
   共享文档也容易被拆成多份局部副本；
2. 把整张卡的卷宗平铺到中央只扩大了库存，没有形成用户所说的“地图”。

一项真实交付可能同时包含：

- 多个仓库里的多个 MR，其中一些有硬合并依赖，另一些可以并行；
- 一个 Issue/需求被多个 MR 共同实现；
- 一份设计文档支撑多个 MR，或同一 MR 包含多份文档；
- CI、验证报告、部署和工作区变更只属于某个 MR 或一小段交付；
- 新 MR 动态进入、旧 MR 被替代、文档从评审版本变成目标分支正式版本。

如果把所有对象都画成节点和线，界面会退化成知识图谱或流程编辑器；如果完全不表达关系，
资源一多又会退化成清单。本决策只保留用户真正需要的结构：**MR 合并顺序，以及其他资源对这条
合并骨架的归属。**

## 2. 决策

采用 **MR 合并骨架 + 多对多资源附件**：

```text
共同依据：Issue #184 · DD-057
                    │ 适用于整项交付

Wave 1              Wave 2                         Wave 3
core !193 ───────┬─ desktop !197 ───────────────┐
                 └─ docs !42 ───────────────────┼─ e2e !88
     [diff/CI]          [report] [doc occurrence]│    [deploy]
```

核心规则：

1. 只有 MR/PR 可以进入合并依赖关系；其他资源不能成为伪阶段或伪步骤。实现内部按“有方向且不能绕回原点”的关系计算，产品界面不暴露 DAG 等图论术语；
2. MR 之间只保存带证据、已确认的直接依赖，拓扑层级由 UI 机械推导，不存第二份合并计划；
3. Issue、Doc、Diff、CI、Report、Deploy、Link 通过 `scope` 附着到整项交付或一组 MR；
4. 同一个资源 identity 在一份 Snapshot 中只出现一次，多个 MR 只保存引用；
5. 右翼是同一模型的紧凑投影，中央是完整投影，不引入互相竞争的“概览/关系/资料”模型；
6. Provider 状态更新只改节点内部状态，不改变层级、位置或展开状态；结构变化才原子替换 Snapshot。

`Delivery` 是 Summary Agent 为当前卡梳理出的展示分区，不是新的控制面对象，也不是固定阶段。
少资源卡只有一个 Delivery 时，UI 隐藏冗余标题；并行多任务时才并列多份独立骨架。

## 3. 权威边界

| 内容 | 唯一权威 | UI 能做什么 |
|---|---|---|
| 资源是否存在、类型、仓库、状态、打开目标 | `ResourceFact` / Provider | 读取和展示 |
| 哪些资源值得呈现、属于哪项交付、附件作用域与解释 | Summary Agent | 按数组顺序投影，不二次分类 |
| MR 依赖候选与理由 | Summary Agent | 显示“待确认”，不参与排序 |
| MR 依赖确认 | Provider 的明确关系或用户确认 | 校验后参与拓扑排序 |
| 用户保留、移出和确认关系 | Resource Override | 高于下一次 Summary 整理 |
| 拓扑层、可合并状态、默认打开地址 | 纯派生 resolver | 不持久化为另一份计划 |

AI 不得发明 MR、URL、SHA、Provider 状态、依赖确认或资源所有权。UI 也不得根据标题、仓库相同、
创建时间或常见研发流程自行补边。

## 4. 固定资源语法

右翼和中央只接受以下八类资源；类别色表达身份，红黄绿只表达状态。

| 类型 | 进入条件与来源 | 默认打开 |
|---|---|---|
| `MR` | Provider 解析的实际 MR/PR，且被 Summary 纳入交付 | 原代码平台 MR |
| `ISSUE` | Provider 反链、显式任务输入或用户保留的需求/缺陷/任务 | 原工作项平台 |
| `DOC` | 实际编辑/打开的资料文档，或 MR/Issue 的明确反链 | 由文档定位 resolver 决定 |
| `DIFF` | 当前仓库/worktree 的聚合未提交变更 | Stray Diff Reader |
| `CI` | 需要独立查看的流水线或构建 run | 原流水线平台 |
| `REPORT` | 测试、视觉、性能或验收产物 | 本地/结构化内容进 Reader，远程报告开原平台 |
| `DEPLOY` | CR、部署单、环境或发布实例 | 原发布/部署平台 |
| `LINK` | 被明确保留的强外部参考 | 系统默认浏览器 |

以下内容不单列资源：仓库元数据、单个 commit、MR 自带的 CI 摘要、review/comment gate、普通源码、
日志片段、搜索结果和偶然提及。它们分别作为 MR fact、聚合 Diff 的内容或机械候选保留。

## 5. Snapshot 模型

```jsonc
{
  "schema_version": 1,
  "root_card_id": "card::stray-main",
  "revision": 27,
  "summary": "收敛跨四仓库的资源工作台，并完成端到端验证。",
  "deliveries": [
    {
      "id": "delivery::resource-workbench",
      "title": "资源工作台",
      "summary": "核心模型、桌面投影与 E2E 并行推进。",
      "mr_ids": ["mr::core::193", "mr::desktop::197", "mr::docs::42", "mr::e2e::88"],
      "dependency_coverage": "confirmed",
      "dependency_edges": [
        {
          "dependent": "mr::desktop::197",
          "prerequisite": "mr::core::193",
          "state": "confirmed",
          "reason": "desktop 投影读取 core 提供的新 Snapshot",
          "evidence_resource_ids": ["issue::184"]
        },
        {
          "dependent": "mr::e2e::88",
          "prerequisite": "mr::desktop::197",
          "state": "confirmed",
          "reason": "E2E 需要最终桌面投影",
          "evidence_resource_ids": ["doc::dd-057"]
        }
      ],
      "attachments": [
        {
          "resource_id": "doc::dd-057",
          "role": "design_basis",
          "scope": {"kind": "mrs", "mr_ids": ["mr::core::193", "mr::desktop::197", "mr::docs::42"]},
          "note": "三份实现 MR 共享同一设计约束"
        },
        {
          "resource_id": "issue::184",
          "role": "requirement",
          "scope": {"kind": "delivery"},
          "note": "整项交付的验收边界"
        }
      ]
    }
  ],
  "unplaced_mr_ids": ["mr::plugin::205"]
}
```

约束：

- `mr_ids`、`attachments.resource_id` 和依赖端点必须命中同批 `ResourceFact`；
- 一个 MR 只能属于当前 Snapshot 中的一项 Delivery；共享非 MR 资源可以作用于多个 Delivery；
- `dependency_edges` 只接受 MR→MR，方向永远是 `dependent` 等待 `prerequisite`；
- `state=proposed` 的边可显示理由但绝不参与拓扑层；
- confirmed 子图必须无环；出现环时拒绝新 Snapshot，继续展示 last-good；
- `scope.kind=mrs` 的 id 必须是对应 Delivery 的子集；空子集非法；
- UI 不把 Attachment 数组转成类型分组，只在共同依据、选中 MR 或低密度图标条中投影一次。

### 5.1 拓扑层与并行语义

拓扑层只从 `state=confirmed` 的边机械生成。图中同一层表示“确认关系中没有先后”，但只有
`dependency_coverage=confirmed` 时才可以标成“可并行”；若覆盖仍为 `partial`，文案必须是
“尚无确认顺序”，不能承诺安全并行。

没有边不等于并行。一个刚被发现、尚未经过 Summary 整理的 MR 先进入 `unplaced_mr_ids`，在右翼显示
低干扰“待归位”；新 Snapshot 成功后才原子进入骨架。系统不能按仓库、时间或编号猜测位置。

### 5.2 合并门槛与当前工作面

单个 MR 的自身门槛保持为：

```text
own_gate_ready = comments_closed
                 ∩ blocking_ci_satisfied
                 ∩ explicit_review_evidence

mergeable_now = own_gate_ready
                ∩ every confirmed prerequisite is merged
```

用户可能同时推进多个并行 MR，因此产品不输出一条伪串行“下一步”。右翼和中央显示的是**当前工作面**：
每个尚未合并 MR 自己正在等待的 gate，以及所有 `mergeable_now` 或可独立推进的并行对象。

### 5.3 稳定性与动态更新

- CI、评论、评审、部署等 Provider 状态只在原位置更新；
- 已合并 MR 在本次 Delivery 结束前保留在原拓扑层并压缩显示，不突然消失；
- 新结构由 revision 原子替换，旧图在整理中继续可用；
- 被新 MR 替代时，旧 MR 保留 `replaced_by` 谱系和最后状态，依赖必须重新确认，不自动继承；
- 完成资源只有在下一次 Summary 判断不再帮助当前理解时才移出，并显示结构 delta 和恢复入口。

## 6. 文档：稳定身份与三个远程定位

文档不能只存一个会随 MR 状态变化的 URL。`DocumentResource` 保留稳定 identity，远程地址是
Provider 维护的可变定位集合：

```jsonc
{
  "resource_id": "doc::dd-057",
  "repo_id": "repo::claude-stray",
  "logical_path": "docs/design/DD-057-delivery-dependency-map.md",
  "canonical_locator": {
    "branch": "main",
    "url": "https://code.example/claude-stray/blob/main/docs/design/DD-057-delivery-dependency-map.md",
    "state": "available"
  },
  "occurrences": [
    {
      "mr_id": "mr::docs::42",
      "path": "docs/design/DD-057-delivery-dependency-map.md",
      "head_sha": "81b7f0d",
      "review_url": "https://code.example/claude-stray/merge_requests/42/diffs#file-dd057",
      "immutable_url": "https://code.example/claude-stray/blob/81b7f0d/docs/design/DD-057-delivery-dependency-map.md",
      "state": "open"
    }
  ]
}
```

同一文档可有多个 MR occurrence；一个 MR 也可引用多份文档。`logical_path` 用于展示和匹配，
不承担永恒 identity；rename 由 Provider 更新 locator，`resource_id` 不变。

默认打开 resolver：

1. 从某个 MR 下点击文档：打开该 MR occurrence 的 `review_url`；
2. 从“共同依据”点击且正式版本存在：打开 `canonical_locator.url`；
3. 文档尚未合入且只有一个活跃 occurrence：打开该 `review_url`；
4. 多个活跃 occurrence 且没有正式版本：要求用户选择，不猜主版本；
5. MR 已合并：默认打开 canonical URL；若目标路径暂时不可用，退到 merge SHA 的 immutable URL；
6. MR 关闭未合入：打开最后 head SHA 的 immutable URL，并明确标注“未合入版本”。

若 Provider 暂时只能给出 MR 地址而没有文件级锚点，系统可把它保存为
`precision=mr` 的评审 occurrence：仍然提供可共享的远程审计入口，但打开时明确提示“已打开对应 MR”，
不能伪装成精确文件链接。合并后 canonical/immutable 仍不可得时，MR 审计地址是最后回退；本地 Reader
只承担内容预览，不取代可共享地址。

复制链接沿用同一语义：评审期复制 review URL，已合入复制 canonical URL；菜单额外提供“复制固定版本”
以取得 immutable URL。评审 URL 在合并后仍是审计入口，不需要被改写或追踪成 canonical URL。

Provider 负责 MR 状态、SHA、目标分支、路径和 locator generation；Summary Agent 只决定文档附着在哪些
MR/Delivery。UI 统一调用 `resolveOpenTarget(resource_id, mr_context?)`，不在 DOM 中缓存 URL 决策。

## 7. 两种投影，一套模型

### 7.1 右翼（约 302px）

右翼只提供稳定记忆点：

- 每项 Delivery 只有一条可点击的紧凑合并式，例如 `① core → ② 3 并行 → ③ e2e`；
- 合并式可在每一层末尾显示与 MR 一一对应的健康点；健康点只聚合 Provider 已确认的整体状态，不能
  替代 MR 行或推断依赖；
- 一次只展开一个合并层；展开层只显示 MR 类型、仓库/标题和实时状态，不重复完整 MR 清单；
- 显式选择的合并层保持稳定，Provider 状态更新、完成态变化都不能自动切换展开层；
- MR 静止态允许增加 CI、评审、评论三枚固定 Gate 信号；它们必须来自 Provider/ResourceFact，缺失时显示
  未知，不能由 UI 猜测通过率或待处理数量。Provider 提供 `4/5 已处理` 一类精确摘要时 UI 原样呈现；
  只有状态而没有计数时就只显示状态；
- 鼠标悬停或键盘聚焦临时浮出 Gate 文本、确认上游和归属资源数量；点击 Gate 信号可固定同一摘要，
  全右翼最多固定一项。临时层不改变列表位置，固定层只做局部展开；
- 关键 Issue/Doc 只出现一次，使用固定类型色的紧凑入口，不复制到每个 MR；
- `待归位` 独立收口，不混入某个拓扑层；
- 依赖线、MR 附件、路径、gate、预览和尾部操作全部由中央承载；右翼提供“在中央展开完整地图”；
- 默认上限为三块、约八行；普通单线长跑的静止态在 800px 高度内不依赖滚动，正文字号不小于 11px。

### 7.2 中央 Resource Workspace

中央完整展示同一份 Delivery：

- 按机械拓扑层从左到右排 MR；只画 confirmed MR 依赖线；
- 同层并列，明确表达并行工作而不是一条“下一步”；
- 默认节点使用单行分支胶囊，只承载 MR 身份与实时状态；编号、gate、资源数量与附件名称只在选中
  Inspector 展开，禁止把每个地图节点画成一张迷你详情卡；
- 共享附件位于骨架上方且只出现一次；选中 MR 后在下方展开它的 gate、直接依赖和附件；
- 多任务时显示多份相互独立的小骨架，不创造跨任务总图；
- 候选库存、完整 note 和关系证据放在按需抽屉，不占默认地图。

这不是可拖拽节点编辑器：不支持任意布局、缩放画布、自由连线、阶段墙或通用 schema。

## 8. 失败与降级

- Snapshot 超时/校验失败：继续显示 last-good，并给出 `error · 可重试`；
- 首次无 Snapshot：右翼显示真实 ResourceFacts 的有界机械入口，不伪造关系；
- Provider URL 失效：resolver 返回明确错误和可重试状态，不静默打开旧地址；
- 依赖环或端点缺失：整份结构更新被拒绝，保留旧图并在诊断抽屉列出错误；
- 文档多活跃 occurrence 无 canonical：显示选择器，不能把数组第一项当默认版本。

## 9. 实现切换

DD-057 采用一次性内部切换，不同时维护两份模型：

- 删除 DD-055 的 `_task_map.py`、`build-task-map.md` 与 `/api/task-map*`；
- 机械候选逻辑进入 `_resource_candidates.py`，不得携带阶段、Epoch、依赖或布局判断；
- 家族触发、服务端命名和浏览器全局对象统一为 Delivery Map；不保留旧环境变量或静态脚本别名；
- `test_task_map.py` / `test_task_map_http.py` 的模型与接口契约由
  `test_delivery_map.py` / `test_delivery_map_http.py` 替代；可复用的候选边界由
  `test_resource_candidates.py` 独立覆盖；浏览器契约迁移为 `delivery-map.spec.js`。

历史 DD 和失败原型继续保留作设计证据，但不进入运行时。

## 10. 验收

同一组件必须覆盖：

1. 少资源：一项 Delivery、1—2 个 MR，无冗余导航；
2. 单线长跑：跨四仓库、6 个 MR、15—30 个附件，默认视图仍只呈现骨架和选中上下文；
3. 多任务：至少两份独立 Delivery，各自存在并行层；
4. 动态进入：新 MR 先待归位，再随新 revision 原子进入拓扑，结构 delta 可见；
5. Provider 更新：CI/评审变化后所有 MR 的屏幕顺序不变；
6. 文档生命周期：评审 URL → canonical URL 的默认目标变化不改变文档 identity 和位置；
7. 1280 与 1720 宽度下，用户可在五秒内回答当前交付、并行面、合并依赖、关键 MR/Issue/Doc 和状态；
8. 全局页面无横向溢出，右翼无需依赖 hover 才能辨认类型与卡点。

## 11. 被拒绝的方向

- **所有资源进入通用图**：关系表达完整，但视觉噪音和错误暗示不可控；
- **固定需求→设计→实现→验证→发布阶段墙**：把常见流程伪装成每项交付的事实结构；
- **每个 MR 一份完整卷宗平铺**：局部归属清楚，但共享资源重复且没有全局合并顺序；
- **只给一条 AI 生成的下一步**：无法表达并行推进，也会与实时 gate 漂移；
- **保存 merge plan / 手工序号**：与依赖 DAG 形成第二权威，状态变化后必然不一致；
- **文档只存当前 URL**：合并前后地址漂移，既无法稳定共享，也失去评审和固定版本语义。
