# DD-058: 交付顺序——MR 合并关系与按需资源附件

**Status**: Accepted and implemented on `worktree-resource-visual-redesign`
**Date**: 2026-08-07
**Depends on**: DD-059 Card/Conversation 生命周期、DD-049 资源事实与 Reader、DD-056 Summary Agent 组织边界
**Supersedes**: DD-056 的单层资源列表投影；不恢复 DD-055 的阶段、Map Epoch、角色墙或独立 merge plan
**Rejected prototype evidence**: `desktop/design/resource-dependency-workbench.html`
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

数据层采用 **MR 合并关系 + 多对多资源附件**。中央不再画节点地图；右翼只保留一条固定宽度的
git-style 依赖轨迹，让关系可见但不挤压内容：

```text
MR 6       文档 4       Issue 2       工作项 3

│  读取路径生产切换             等待   CI  ◉  ◰
│  跨仓端到端验收               待评审 CI  ◉1 ◰1
├  跨仓 Provider 适配           CI 失败 CI  ◉1 ◰1
├  依赖地图投影                 待评审 CI  ◉1 ◰
├  设计决策与链接模型           已批准 CI  ◉  ◰
└  Snapshot 核心模型            已合并 CI  ◉  ◰

悬浮 Provider 适配    任务说明 · 依赖 · 被依赖 · 当前卡点
```

核心规则：

1. 只有 MR/PR 可以进入合并依赖关系；其他资源不能成为伪阶段或伪步骤。实现内部按“有方向且不能绕回原点”的关系计算，产品界面不暴露 DAG 等图论术语；
2. MR 之间只采用 Summary Agent 梳理出的直接依赖；后端完成端点、事实存在性与无环校验后立即生效，合并顺序由纯派生层机械推导，不存第二份合并计划；
3. Issue、Doc、Diff、CI、Report、Deploy、Link 通过 `scope` 附着到整项交付或一组 MR；
4. 同一个资源 identity 在一份 Snapshot 中只出现一次，多个 MR 只保存引用；
5. 右翼是稳定交付导航，中央是可读合并顺序；两者只在信息密度上不同，不引入另一套组织模型；
6. Provider 状态更新只改原行内的状态，不改变顺序或展开状态；结构变化才原子替换 Snapshot；
7. 中央不画依赖线，产品也不显示波次公式、不提供缩放或拖拽。右翼可将已确认的直接依赖投影为固定宽度轨迹；它不是节点画布，不改变行缩进。内部稳定 id 与平台编号不作为用户身份展示。

`Delivery` 是 Summary Agent 为当前卡梳理出的展示分区，不是新的控制面对象，也不是固定阶段。
少资源卡只有一个 Delivery 时，UI 隐藏冗余标题；并行多任务时才并列多份独立骨架。

## 3. 权威边界

| 内容 | 唯一权威 | UI 能做什么 |
|---|---|---|
| 资源是否存在、类型、仓库、状态、打开目标 | `ResourceFact` / Provider | 读取和展示 |
| 哪些资源值得呈现、属于哪项交付、附件作用域与解释 | Summary Agent | 按数组顺序投影，不二次分类 |
| MR 直接依赖与理由 | Summary Agent | 校验通过后直接参与拓扑排序 |
| Provider 明确依赖 | ResourceFact / Provider | 高于 Summary，并参与拓扑排序 |
| 用户保留、移出和关系纠错 | Resource Override | 高于下一次 Summary 整理 |
| 拓扑层、可合并状态、默认打开地址 | 纯派生 resolver | 不持久化为另一份计划 |

AI 不得发明 MR、URL、SHA、Provider 状态或资源所有权；它可以基于已有任务证据梳理直接依赖。UI 不得根据标题、仓库相同、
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
  "standalone_resource_ids": ["doc::runbook"],
  "unplaced_mr_ids": ["mr::plugin::205"]
}
```

约束：

- `mr_ids`、`attachments.resource_id` 和依赖端点必须命中同批 `ResourceFact`；
- 一个 MR 只能属于当前 Snapshot 中的一项 Delivery；共享非 MR 资源可以作用于多个 Delivery；
- `dependency_edges` 只接受 MR→MR，方向永远是 `dependent` 等待 `prerequisite`；
- Summary 输出的依赖边在端点校验后进入 confirmed 子图，不要求用户逐条确认；
- confirmed 子图必须无环；出现环时拒绝新 Snapshot，继续展示 last-good；
- `scope.kind=mrs` 的 id 必须是对应 Delivery 的子集；空子集非法；
- `standalone_resource_ids` 只允许当前候选中的非 MR 资源，用于无 MR 会话或无法自然附着到某个 MR 的少量关键资料；
- UI 只按 ResourceFact 的事实类型生成 `MR / 文档 / Issue / 工作项` 四个入口，不在每个 Tab 内自行推断阶段、归属组或优先级；同一资源 identity 仍只投影一次。

### 5.1 拓扑层与并行语义

拓扑层只从校验通过的 `state=confirmed` 直接边机械生成。图中同一层表示“当前梳理没有先后”，但只有
`dependency_coverage=confirmed` 时才可以标成“可并行”；若覆盖仍为 `partial`，文案必须是
“关系尚未完整梳理”，不能承诺安全并行。

没有边不等于并行。一个刚被发现、尚未经过 Summary 整理的 MR 先进入 `unplaced_mr_ids`，在右翼显示
低干扰“关系待整理”；新 Snapshot 成功后才原子进入骨架。系统不能按仓库、时间或编号猜测位置。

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
- 当前工作面持续查看的 Card 家族每 30 秒刷新一次 Provider；其他活跃看板 Card 每 3 分钟刷新一次；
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
  "logical_path": "docs/design/DD-058-delivery-dependency-map.md",
  "canonical_locator": {
    "branch": "main",
    "url": "https://code.example/claude-stray/blob/main/docs/design/DD-058-delivery-dependency-map.md",
    "state": "available"
  },
  "occurrences": [
    {
      "mr_id": "mr::docs::42",
      "path": "docs/design/DD-058-delivery-dependency-map.md",
      "head_sha": "81b7f0d",
      "review_url": "https://code.example/claude-stray/merge_requests/42/diffs#file-dd057",
      "immutable_url": "https://code.example/claude-stray/blob/81b7f0d/docs/design/DD-058-delivery-dependency-map.md",
      "state": "open"
    }
  ]
}
```

同一文档可有多个 MR occurrence；一个 MR 也可引用多份文档。`logical_path` 用于展示和匹配，
不承担永恒 identity；rename 由 Provider 更新 locator，`resource_id` 不变。

`Attachment.scope` 只表达一份文档与哪些 MR 相关，不证明文档实际存在于那些 MR 中。只有 Provider
基于仓库路径、评审 diff 或明确反链给出的事实才能创建 occurrence；Summary 不得把“关联多个 MR”
扩写成“存在多个文档版本”。

默认打开 resolver：

1. 从某个 MR 下点击文档：打开该 MR occurrence 的 `review_url`；
2. 从“共同依据”点击且正式版本存在：打开 `canonical_locator.url`；
3. 文档尚未合入且只有一个活跃 occurrence：打开该 `review_url`；
4. 多个活跃 occurrence 且没有正式版本：要求用户选择，不猜主版本；
5. MR 已合并：默认打开 canonical URL；若目标路径暂时不可用，退到 merge SHA 的 immutable URL；
6. MR 关闭未合入：打开最后 head SHA 的 immutable URL，并明确标注“未合入版本”。

以上 resolver 只决定内容目标，不决定展示容器。工作面内点击资源默认把目标交给 Reader，在中央区域
打开；“原页面 / 新标签”是用户显式选择。只有当前工作面没有对应 Reader 事实时，才退到外部打开。

若 Provider 暂时只能给出 MR 地址而没有文件级锚点，系统可把它保存为
`precision=mr` 的评审 occurrence：仍然提供可共享的远程审计入口，但打开时明确提示“已打开对应 MR”，
不能伪装成精确文件链接。合并后 canonical/immutable 仍不可得时，MR 审计地址是最后回退；本地 Reader
只承担内容预览，不取代可共享地址。

复制链接沿用同一语义：评审期复制 review URL，已合入复制 canonical URL；菜单额外提供“复制固定版本”
以取得 immutable URL。评审 URL 在合并后仍是审计入口，不需要被改写或追踪成 canonical URL。

Provider 负责 MR 状态、SHA、目标分支、路径和 locator generation；Summary Agent 只决定文档附着在哪些
MR/Delivery。UI 统一调用 `resolveOpenTarget(resource_id, mr_context?)`，不在 DOM 中缓存 URL 决策。

## 7. 两种密度，一套顺序

### 7.1 右翼（约 302px）

右翼只提供稳定记忆点：

- 顶层固定为 `MR / 文档 / Issue / 工作项` 四个 Tab；数量来自事实集合。“工作项”只收纳 Diff、CI、Report、Deploy、Link 等其余固定资源类型，不创造新 schema；
- MR Tab 保持所有行同一左边界。已确认的直接依赖只画在左侧 26px 固定轨道中；依赖层再深也只增加纵向长度，不增加嵌套或横向缩进；
- 轨道从交付结果向其依赖向下阅读，被依赖项在上、前置项在下；只反转拓扑层，同一并行层仍保持 Summary Agent 的稳定数组顺序；
- 每行以任务标题作为主身份，第二行显示仓库图标和可读仓库名，完整仓库坐标在悬浮提示中披露；平台编号只用于内部定位和打开，不进入默认界面；
- 行尾稳定显示一条可读状态（如“等待”“待评审”“CI 失败”“已批准”“已合并”）以及 CI、评审、评论三个紧凑信号。信号颜色与计数来自 Provider，悬浮后显示完整摘要；
- 点击 MR 主体按 Provider 默认方式打开。悬浮主体约 240ms 后在右翼左侧显示任务说明、直接依赖、被依赖对象和当前卡点；悬浮仓库或状态信号时改为精确小提示。两类浮层都不改变行高和滚动位置；
- 悬浮 MR 时只增强与它直接相连的边和节点，其余行低对比退后；离开后立即恢复，不保存另一份选择模型；
- 已合并 MR 保留原位置并整体置灰，悬浮或成为关系端点时才暂时提亮；Provider 实时更新只改原行状态，不重排行；
- 文档、Issue 和工作项 Tab 使用单层行，点击按默认 resolver 打开。UI 不在 Tab 内再做“共用/特定任务”“阶段/波次”等二次分类；
- `unplaced_mr_ids` 在 MR Tab 底部以低干扰“关系待整理”收口，不猜测位置，也不画虚构依赖；
- 约 302px 右翼中 MR 主标题不小于 12px；不依赖 hover 也能辨认任务、仓库、主要状态和三类 gate。

### 7.2 中央 Resource Workspace

中央完整展示同一份 Delivery：

- 机械拓扑层改写成从上到下的“已完成 / 现在可并行 / 完成当前任务后”；更深的依赖只写“继续完成依赖后”。它们是当前关系的派生分组，
  不是可配置阶段，也不再占用一条固定左栏；
- 同组 MR 直接写“3 项互不等待”，不靠并行连线表达；分组只使用 Cockpit 已有的标题、细分隔线和留白，不增加独立背景或批次岛；
- 每个 MR 工作行以任务标题作为身份，仓库是弱上下文；依赖用任务名称表达，平台编号默认完全隐藏；宽屏同组并排，窄屏自然折行，不压缩字号；
- 点击工作行只展开该 MR 的 gate、直接附件和打开动作；不再维护底部 Inspector 或工作台轴；
- 共享 Issue/Doc 位于顺序上方且身份只出现一次，以紧凑标签而非另一张清单展示，超过六项按需展开；
- 多任务时顺序展示多段 Delivery，不创造跨任务总图；
- 候选库存、完整 note 和关系证据不占默认工作面。

中央不是地图或项目管理器：不支持依赖线、节点、任意布局、缩放、拖拽、自由连线、阶段墙或通用 schema。右翼的固定轨迹只是同一份已确认直接依赖的低密度投影。

## 8. 失败与降级

- Snapshot 超时/校验失败：继续显示 last-good，并给出 `error · 可重试`；
- 首次无 Snapshot：只显示强证据 MR 和用户保留项，并立即异步触发 Summary；非 MR 资源在 AI 筛选前不回退为机械库存；
- Provider URL 失效：resolver 返回明确错误和可重试状态，不静默打开旧地址；
- 依赖环或端点缺失：整份结构更新被拒绝，保留旧图并在诊断抽屉列出错误；
- 文档多活跃 occurrence 无 canonical：显示选择器，不能把数组第一项当默认版本。

## 9. 实现切换

DD-058 采用一次性内部切换，不同时维护两份模型：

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
7. 1280 与 1720 宽度下，用户可在五秒内回答当前交付、可并行 MR、合并前置、关键 MR/Issue/Doc 和状态；
8. 全局页面无横向溢出，右翼无需依赖 hover 才能辨认类型与卡点；悬浮只补充完整 Provider 摘要与直接关系。

## 11. 被拒绝的方向

- **所有资源进入通用图**：关系表达完整，但视觉噪音和错误暗示不可控；
- **固定需求→设计→实现→验证→发布阶段墙**：把常见流程伪装成每项交付的事实结构；
- **每个 MR 一份完整卷宗平铺**：局部归属清楚，但共享资源重复且没有全局合并顺序；
- **只给一条 AI 生成的下一步**：无法表达并行推进，也会与实时 gate 漂移；
- **保存 merge plan / 手工序号**：与依赖 DAG 形成第二权威，状态变化后必然不一致；
- **文档只存当前 URL**：合并前后地址漂移，既无法稳定共享，也失去评审和固定版本语义。
- **可自由布局的依赖线 + 节点画布**：用户需要在二维空间中解码位置、层与状态，视觉成本不可控；
  右翼只允许固定宽度、不可操作、只表达确认直接边的 git-style 轨迹；
- **右翼波次公式 + 层级展开**：把中央关系图压缩到 302px 后仍需要用户学习一套图例，且展开后再次
  退化成 MR 清单。右翼稳定平铺 MR，详情用不改变布局的悬浮渐进披露。
