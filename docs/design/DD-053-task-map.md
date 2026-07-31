# DD-053: 任务地图——跨卡片、跨仓库的 AI 派生交付上下文

**Status**: Accepted for production implementation; automation runner and share page remain follow-up slices
**Date**: 2026-07-31
**Depends on**: DD-048 Card/Session 树与稳定身份、DD-049 资源事实层、DD-050 模块边界
**Prototype**: `desktop/design/task-map-workbench.html`

## 1. 问题

DD-049 解决了“文件和远程对象能否被发现、打开、校验、友好命名”，但真实使用证明，
把这些候选直接铺在卡片右栏并不能形成有用的任务上下文。

### 1.1 提到过不等于属于任务

“读书学习”卡片在研究 Codex 外部贡献者案例时，Agent 在回答中列举了十余个 GitHub PR。
这些 PR 是论据、正例和反例，不是用户要推进、评审或交付的对象。当前 Collector 将
“在会话正文中出现 URL”视为卡片资源证据，最终右栏得到十余条无关 PR：

```text
会话问题：研究邀请制生效后，外部贡献者的成功案例
会话回答：列举 #17958、#7828、#8395、#12505、#19060……
当前 UI：把每个示例 PR 都作为卡片外部资源长期展示
用户事实：这些 PR 只是研究材料，之后几乎不会再打开
```

机械采集没有错：这些 URL 确实出现过。错误在于 UI 把“候选证据”直接升级成了
“当前卡片的有效资源”。

### 1.2 一张功能卡通常对应多个仓库和多个子卡

AI Coding 之后，一个功能常被拆成一张主卡和多张子卡。子卡分别在 workspace 的不同
子仓库中实现、测试、写文档并提交 MR。用户要回答的是：

- 这个功能分成哪些工作流；
- 每张子卡负责哪个仓库和交付物；
- 哪些 MR 是实现、验证、文档或发布；
- 当前整体被什么阻塞；
- 哪些资料解释了设计，哪些只是研究证据。

按 MR / Issue / Doc 类型平铺无法表达这些关系。按“当前 / 历史”分桶同样不成立：
一个数周前创建的 MR 仍可能是当前功能的关键依赖。

### 1.3 资源栏没有形成独立价值

临时找资料时，用户直接询问当前 Agent，再在 VSCode 或浏览器中打开，通常比扫描资源栏快。
Stray 不应与会话竞争检索，也不应与 IDE、代码平台竞争阅读。它不可替代的能力是跨 Agent、
跨卡片、跨仓库持续维护任务结构和交付关系。

## 2. 决策

废弃“会话候选资源直接进入外部资源栏”的产品模型，引入一份由 AI 总结层生成的
**任务地图 Task Map**。它属于现有 AI 总结层的一种 root-card assembly 输出：总结 Agent
一次接收经过机械预筛的候选和 Card 树，输出整张地图，而不是对每个 URL 分别做一次 AI 分类。

```text
权威事实
Card 树 / Repo / MR / Issue / CR / 文档 / 状态
                │
                ▼
机械候选集 Candidate Set
有来源、有 identity，可多收但不直接展示
                │
                ▼
AI Task Map Builder
选择、分组、赋予角色、建立关系、解释用途、排除噪声
                │
                ▼
结构化 TaskMap Snapshot
只引用候选 identity，不复制实时状态
                │
                ▼
可视化
资源总览 / MR 与合并 / 资料
```

任务地图是**可删除、可重建的派生理解**，不是事实源。AI 可以解释关系，不能创造 MR、
文件、负责人、状态或卡片归属。

一级主卡、交付包和子卡不是三个同级视图：

- 一级主卡是长期存在的协调容器，可以连续推进多个阶段或功能；
- 交付包是 AI 内部用于控制长跑卡资源膨胀的语义切片，不是默认暴露给用户的新对象；
- 子卡是交付包内的负责人和执行上下文，不是另一种资源分类方式；
- 跨主卡的交付组合属于驾驶舱，不塞进单张主卡的工作面。

本 DD 在接受后取代 DD-049 §9 的“外部资源右栏信息架构”。DD-049 的 Collector、
Provider、路径安全、opaque resource id、实时状态和用户资源覆盖继续保留。

## 3. 目标与非目标

### 3.1 目标

- 以一级主卡及其子卡为默认可见范围，用内部交付包收敛长跑历史；
- 把多个子卡、仓库、MR、Issue、CR、文档组织成一份功能地图；
- 区分交付物、需求约束、设计依据、验证证据、研究证据和偶然提及；
- 默认舍弃无关候选，但能说明为什么保留或排除；
- MR 状态变化无需重新调用 AI，UI 始终展示 Provider 的实时事实；
- 从主卡资源总览进入具体资源或关联子卡；
- 保留用户固定、移动、排除和重命名的最高优先级。

### 3.2 非目标

- 不构建通用书签管理器；
- 不替代 VSCode、浏览器、Git 平台的阅读和评审界面；
- 不让 AI 扫描整个 workspace 猜测所有相关文件；
- 不把底层图数据画成自由布局的“蜘蛛网”；
- 不在本 DD 中修改生产 `cockpit.html`、SQLite schema 或 9876；
- DD-050 解除功能冻结或单独接受本 DD 之前，不进入生产实现。

## 4. 核心模型

### 4.1 Task Scope 与 Delivery Package

Card 是稳定任务容器，但不是天然的单一功能。长跑主卡可能先后推进多个交付，也可能短期并行
两个目标。因此 Task Map 以一级 Card 作为事实边界，以一个 **Delivery Package（交付包）**
作为默认阅读范围：

```jsonc
{
  "root_card_id": "card::hsf-delivery",
  "root_generation": 7,
  "delivery_id": "delivery::mixed-sar",
  "delivery_title": "Mixed-SAR 双向兼容",
  "delivery_state": "active",
  "descendant_card_ids": [
    "card::hsf-core",
    "card::hsfops-mini",
    "card::mixed-sar-e2e"
  ]
}
```

Delivery Package 是 AI 派生且可由用户修正的语义切片，只引用真实 Card 和资源 identity，
不成为新的控制面实体。它可以处于 `active / completed`，并记录目标、时间边界、负责人 Card、
workstream 和资源集合。Session、terminal、tab 变化不能改变 scope。子卡落地、关闭或恢复
通过 Card 事件改变 scope revision，而不是从 DOM 或 transcript 猜测。

Delivery Package 默认只参与 Builder 准入、过程归档和抗膨胀，不以“当前交付”卡片或导航项
暴露给用户。工作面始终从一级主卡的“资源总览”进入；顺序推进时，旧包进入过程历史。只有主卡
确实并行多个功能且混合展示会影响判断时，才在资源总览内部出现功能分区或筛选，不在左栏制造
第二种卡片对象。子卡可以承担整个交付包，但地图范围仍属于一级主卡；点击子卡只是筛选或进入
执行上下文。

### 4.2 Candidate Fact

Candidate 是“值得交给总结 Agent 判断的有证据事实”，不等于默认可见项：

```jsonc
{
  "resource_id": "mr::hsfops::193",
  "identity": "https://code.example/hsfops/merge_requests/193",
  "kind": "mr",
  "source": "descendant_card_artifact",
  "evidence_card_ids": ["card::hsfops-mini"],
  "evidence_session_ids": ["019f..."],
  "repo_id": "repo::hsfops-mini",
  "provider_title": "Mini Mock 支持 Mixed-SAR",
  "fact_fingerprint": "sha256:...",
  "hard_inclusion": true
}
```

候选来源分级：

| 级别 | 来源 | 默认规则 |
|---|---|---|
| 强证据 | 子卡实际分支/MR、用户固定、显式任务输入、已归属交付物的当前阻塞 | 必须进入地图或“未归类”，AI 不得排除 |
| 中证据 | 强交付物反链的 Issue、会话明确打开/编辑的设计文档、验证报告、CR、发布单 | AI 判断角色和工作流 |
| 弱证据 | 会话正文提到的 URL/文件、研究中列举的案例 | AI 可聚合或排除 |
| 噪声 | 工具原始输出、源码样例、无法解析或不存在的对象 | 机械层直接拒绝 |

### 4.3 Resource Role

AI 不再只输出 `category/importance`，而是为候选赋予任务角色：

| role | 含义 | 默认呈现 |
|---|---|---|
| `requirement` | 需求、Issue、验收条件 | 功能地图顶部 |
| `design_basis` | 决策文档、接口约束 | 所属工作流的依据 |
| `implementation` | 实现 MR、代码变更 | 交付主行 |
| `validation` | 测试 MR、报告、验收记录 | 交付主行 |
| `release` | CR、部署、发布单 | 交付链路末端 |
| `research_evidence` | 调研案例、竞品、外部论据 | 聚合为证据组，默认折叠 |
| `incidental` | 偶然提及，与任务没有稳定关系 | 不进入默认地图 |

`research_evidence` 不应逐条占据交付总览。比如十个 Codex 外部贡献 PR 应被收敛成：

```text
研究证据 · 外部贡献者案例（10）
结论：邀请制成功案例集中在已有贡献记录且由维护者快速介入的贡献者。
```

只有当用户展开证据组时才显示具体 PR。

### 4.4 准入、过程谱系与收敛

Collector 可以持续发现事实，但“被采集”不等于“进入当前交付”。Task Map Builder 必须为每个
候选给出一种 `disposition`，并保持角色与可见性是两个独立维度：

| disposition | 含义 | 默认呈现 |
|---|---|---|
| `current_delivery` | 当前交付必需、仍需跟踪的对象 | 进入对应类型组 |
| `process_history` | 被替代、废弃或只用于解释演进过程的对象 | 按项目/职责聚合为“过程记录 N”，默认折叠 |
| `research_evidence` | 支撑一个研究结论的外部案例 | 按结论聚合，默认折叠 |
| `excluded` | 偶然出现、无法证明与交付稳定相关 | 不进入用户视图，只保留有界诊断计数 |

准入规则不是 AI 自由相关性评分：

1. 只有强证据可以直接进入 `current_delivery`；中证据必须能说明它服务的交付角色；
2. transcript 中出现的 URL、Agent 搜索结果和工具输出只是弱候选，不能仅凭语义相似被 AI
   提升为 `current_delivery`；
3. 弱候选只有获得独立证据（用户固定、显式任务引用、真实交付物反链、明确打开/编辑行为）
   后才可升级；用户明确说“用这个文件/MR”属于显式任务输入，不是普通会话提及；
4. hard inclusion 即使暂时无法归类，也进入“未归类”，不能被数量预算或 AI 排除；
5. AI 可以命名、归组、提出过程关系和解释排除原因，但不能发明资源、负责人或 Provider 关系。

长跑 Card 每次只围绕当前 `Delivery Package` 组装候选，不重放整个生命周期的 transcript。
已完成交付的资源随交付包归档；新交付只有在存在显式依赖、用户固定或真实反链时才继承旧资源。
因此主 Card 可以长期存在，而默认视图不会把历次任务累积成一个永久增长的清单。

MR 还需要维护交付内的过程谱系。只有 Provider replacement/branch 关系、子卡交付声明或用户确认
能够证明“新 MR 替代旧 MR”时，旧项才进入 `process_history`；不能因为两个 MR 来自同一仓库
就擅自折叠。默认保留：

- 当前有效 MR；
- 当前有效 MR 的必需、已合并上游；
- 用户固定的 MR。

已关闭、已废弃、被 replacement 取代的尝试，以及只用于中间验证且不再参与最终交付的 MR，
收进对应项目/职责下的“过程记录 N”。若关系证据不足，hard candidate 留在“未归类”等待确认，
不能静默消失。

## 5. TaskMap Snapshot

建议的派生文件位于：

```text
cache/task-maps/<root-card-id>.json
```

它由未来独立模块 `bin/_task_map.py` 的 `TaskMapStore` 单点写入，使用临时文件 + rename。
文件不是控制面，不允许反向创建或修改 Card、Session、MR 状态。

```jsonc
{
  "schema_version": 1,
  "root_card_id": "card::hsf-delivery",
  "root_generation": 7,
  "candidate_revision": "sha256:...",
  "prompt_version": 1,
  "generated_at": "2026-07-30T15:00:00Z",
  "model": "configured-summary-model",
  "active_delivery_ids": ["delivery::mixed-sar"],
  "delivery_packages": [
    {
      "id": "delivery::mixed-sar",
      "title": "Mixed-SAR 双向兼容",
      "state": "active",
      "summary": "在五个仓库完成序列化能力、Mock 支持和跨版本验证。",
      "card_ids": ["card::hsf-core", "card::hsfops-mini", "card::mixed-sar-e2e"],
      "workstream_ids": ["runtime"],
      "resource_ids": [
        "mr::hsf-core::2768",
        "mr::hsf-core::2771",
        "mr::hsfops::193"
      ]
    }
  ],
  "workstreams": [
    {
      "id": "runtime",
      "title": "运行时能力",
      "purpose": "定义并实现 targetHSF 的序列化边界",
      "card_ids": ["card::hsf-core"],
      "repo_ids": ["repo::hsf-core"],
      "resource_refs": [
        {
          "resource_id": "mr::hsf-core::2768",
          "role": "implementation",
          "reason": "核心 API 与运行时实现",
          "confidence": 0.98
        },
        {
          "resource_id": "doc::mixed-sar-design",
          "role": "design_basis",
          "reason": "定义参数语义和兼容范围",
          "confidence": 0.94
        }
      ]
    }
  ],
  "edges": [
    {
      "from": "mr::hsfops::193",
      "to": "mr::hsf-core::2768",
      "type": "depends_on",
      "reason": "Mock 验证依赖运行时接口先合入"
    }
  ],
  "evidence_groups": [
    {
      "id": "external-contributor-cases",
      "title": "外部贡献者案例",
      "summary": "用于支持邀请制生效后的成功模式判断。",
      "resource_ids": [
        "pr::codex::17958",
        "pr::codex::7828",
        "pr::codex::8395",
        "pr::codex::12505",
        "pr::codex::19060"
      ],
      "collapsed": true
    }
  ],
  "process_groups": [
    {
      "id": "hsfops-mini-mock-attempts",
      "title": "hsfops-mini · Mini Mock 过程记录",
      "resource_ids": ["mr::hsfops::181", "mr::hsfops::187"],
      "reason": "已由当前 MR !193 替代",
      "collapsed": true
    }
  ],
  "excluded_soft_candidates": [
    {
      "resource_id": "pr::codex::unrelated-tooling",
      "reason": "回答中顺带提到的 TUI 工具 PR，不支撑研究结论，也不是任务交付物",
      "confidence": 0.96
    }
  ]
}
```

Snapshot 不保存 `待评审 / CI 失败 / 已合并` 等实时状态。UI 以 `resource_id` 与 Provider
当前事实做 join，避免一次状态变化触发 AI 重建。`excluded_soft_candidates` 只保存有界的
排除样本和诊断理由，不复制完整弱候选库存；完整事实仍由 DD-049 的事实层拥有。

## 6. AI Task Map Builder 契约

### 6.1 输入

单次输入包含：

- root Card 的目标、摘要、next step；
- descendant Card 的名称、目标、状态、workspace/repo；
-机械候选的 provider title、kind、source、证据 Card/Session、关联仓库；
- 文档只发送 H1/H2、前 4KB 摘要或已有 enrichment，不发送无边界正文；
- 已有 TaskMap 作为 continuity hint；
- 用户 overrides；
- 明确的 hard inclusion 列表。

状态 Provider 的实时详情只作为生成时的辅助信号，不写入 Snapshot。

### 6.2 输出

Worker 只允许返回严格 JSON。服务端必须验证：

- 所有 `card_id/repo_id/resource_id` 都来自输入；
- hard inclusion 必须出现在 workstream、evidence group 或 unresolved 中；
- `incidental` 只能来自 weak candidate；
- workstream、role、edge type 使用固定枚举；
- reason 必须说明“为什么与任务有关”，不能只复述标题；
- confidence 低于阈值的关系进入 `unresolved`，不进入默认主图；
- 输出超长、引用未知 identity、环状依赖异常或 JSON 非法时整批拒绝。

### 6.3 Continuity

地图允许因新证据重新组织，但不能无故漂移：

1. workstream 优先复用已有 `id/title`；
2. 用户移动过的 resource 不再被 AI 移回；
3. 用户排除项不会因新一轮生成复活；
4. 新 Snapshot 提交前校验 `root_generation + candidate_revision`；
5. 迟到结果只能缓存为废弃尝试，不能覆盖当前 Card 树；
6. 已准入对象不会因一次模型措辞变化在 `current_delivery / excluded` 间闪烁；降级必须有
   Provider 生命周期变化、确认的 replacement/交付切换或用户 override；
7. AI 失败时继续展示最近一份有效地图，并标注“结构可能已过期”。

## 7. 用户覆盖

事实、AI 地图和用户意图继续分离：

```jsonc
{
  "root_card_id": "card::mixed-sar",
  "revision": 4,
  "resource_overrides": {
    "mr::hsfops::193": {
      "workstream_id": "mock-validation",
      "role": "validation",
      "pinned": true,
      "excluded": false
    }
  },
  "workstream_titles": {
    "mock-validation": "Mock 与跨版本验证"
  }
}
```

未来实现应由 SQLite typed command 持久化这些意图；不得从浏览器完整 Snapshot 覆盖服务端状态。

## 8. 可视化与交互

底层是图，默认 UI 不是自由图，也不是把图的所有投影同时铺开。工作面只回答三个连续问题：

1. **资源总览**：当前主卡有哪些关键资源，现在做到哪里，下一步是什么；
2. **MR / 合并**：有哪些代码交付，按什么顺序合并；
3. **资料**：哪些 Issue、文档、报告和研究证据支撑交付。

三个模式共享同一 Task Map，但同一时刻只展示一种主要表示。概览不重复完整 MR 清单；
MR 页的“合并顺序”和“按仓库”互斥；资料只露出类型、数量和一句摘要，明细默认折叠；
Inspector 默认展开并显示第一项当前卡点，用户可以手动收起。减少疲劳的关键是消除重复表示和长距离扫视，
不是把同样的信息换成更淡的 CSS。

类型仍采用固定语法：`MR / PR / Issue / CR / Deploy / Doc / Report / Link`。图标与一种
低饱和类别色只回答“它是什么”，行尾红/黄/绿只回答“状态怎样”，禁止 emoji、彩色标签墙、
渐变卡片或每行重复图标。任务角色、负责子卡和仓库是二级上下文。

### 8.1 作用域与导航

工作面直接展示当前主卡的“资源总览”，不让用户理解 `Delivery Package`：

```text
当前主卡：HSF 研发推进
范围：资源总览（主卡 + 4 张子卡）
模式：概览 | MR / 合并 | 资料
```

左栏第一项固定为“资源总览”，汇总当前主卡及其子卡的准入资源；它是视图入口，不是另一张卡，
因此使用资源地图图标而不是运行状态点。下面直接进入“子卡 · N”。“当前交付”和
“查看全部交付”都不作为本页导航项：前者是内部语义切片，后者若未来需要，属于驾驶舱级跨主卡
能力。

主卡只推进一个功能时，AI 可以在资源总览摘要中写出当前重点；主卡顺序推进多个任务时，旧资源
由 Delivery Package 进入过程历史；确实并行多个功能时，才在资源总览内部显示功能分区。整个
功能委派给一张子卡时仍属于主卡资源范围。

左侧仍称为“子卡”列表，不创造“负责人子卡”这一对象名称。点击子卡在当前模式内筛出它承担的
仓库和交付物，也可明确“进入子卡”；责任关系放在说明和 Task Map 数据里，不写进对象类型。
它不会切换到一套名为“子卡”的通用视图。

### 8.2 资源总览

默认态必须在一屏内形成稳定阅读顺序：

```text
HSF 研发推进                             2 / 5 MR 已就绪
当前重点：Mixed-SAR 双向兼容

下一步
  修复 !193 的 CI              同时推动 !2771 评审       判定规则

交付阶段
  需求 已确认 | 实现 2 项待处理 | 验证 等待两个上游 | 文档 已合并

资源概览
  MR      5 项 · 1 CI 失败 · 1 缺评审
  ISSUE   1 项 · 已确认
  DOC     1 项 · 当前版本
  REPORT  1 项 · 16 / 16 通过
```

交付阶段是直接导航：点击需求、实现、验证、文档时，分别在当前概览中展开
Issue、MR、Report、Doc，不经过阶段详情或第二层页面。

概览不默认展示完整资源行、仓库分组和合并图。点击资源类型时在原行下方展开，不立即跳走；
同一时刻只展开一个类型。MR 展开后显示当前主卡资源地图中的完整 MR 集合，每行必须回答标题、仓库、
在交付中的作用、依赖关系和实时状态；其他类型同样显示足以判断用途的摘要，而不是只有标题。
这样保留原有类型概览的位置记忆，同时把展开本身变成可用的快速核对界面。

MR 主标题使用“项目/仓库名 · 内容”，例如 `hsf-core · Runtime 实现`。平台编号降为二级元数据
`MR !2771`，不能作为标题前缀；编号适合定位和链接，不适合承担用户的第一识别线索。

类型图标使用固定的低饱和类别色，状态文字仍只使用红、黄、绿；类别色与状态色不能混用。
“下一步”是唯一高对比区域；没有可行动对象时明确显示“目前无需要处理”。

点任一具体对象后，右侧 Inspector 原位更新并回答：地图角色、保留原因、关联子卡/Session、
实时状态、关联对象，以及“打开原工具”和“进入子卡”。没有当前卡点时，默认对象退化为
当前主卡的首个未完成对象；全部完成时显示主卡资源摘要。

主子卡簇的右侧窄翼只保留一个“对象详情”入口。Inspector 下方内嵌按类型折叠的资源速览；
用户可以在右翼原地展开并选择另一个对象，选择后更新上方详情，不强制跳转完整 MR 或资料界面。
它是中央资源概览的紧凑入口，不另造“快速预览 / 对象详情”两种右翼模式。

MR 展开区提供“复制评审清单”。复制内容必须适合直接发送给评审人，至少包含：项目名与标题、
MR 编号和完整链接、一句用途、合并门槛状态、可并行层级和建议评审/合并顺序。已合并项只作为
完成事实附在末尾，不能混入待评审主体。

### 8.3 “现在需要处理”的判定

“现在需要处理”不是 AI relevance 排名，也不等于所有未完成对象。对象同时满足以下条件才进入：

1. **未终结**：Provider 状态不是 merged / closed / completed；
2. **当前任务家族可行动**：负责子卡可以修复/推进，或明确需要当前用户评审、批准、处理冲突；
3. **影响交付**：存在未闭环评论、卡点 CI 问题、缺少明确评审意见、冲突，或阻塞 Task Map 的关键路径。

可以概括为：

```text
attention = 未完成 ∩ 当前任务家族可行动
            ∩（评论未闭环 / 卡点 CI 未满足 / 缺评审意见 / 冲突 / 阻塞关键路径）
```

状态来自 Provider，Card 责任来自控制面，阻塞关系来自有来源的 Task Map edge。总结 Agent 可以解释
“为什么要处理”和提出关系候选，但不能仅凭语义相关度把对象放入该区。纯粹“等待另一个仓库”
且当前无可执行动作的对象保留在完整类型组，不进入这里。

排序固定为：失败/冲突 → 当前用户必需动作 → 阻塞深度 → 用户布局；不使用 AI 自由评分。
UI 必须提供“判定规则”入口，并在每行说明可行动者、触发状态和被阻塞对象。没有对象时明确显示
“目前无需要处理”，不能继续显示“正在整理”。

### 8.4 MR 建议合并顺序

“合并顺序”和“可合并”是两个独立判断。顺序来自依赖图；单个 MR 的基础合并门槛固定为：

```text
merge_gate_ready =
  comments_closed
  ∩ blocking_ci_satisfied
  ∩ explicit_review_evidence
```

- `comments_closed`：每条正确有效的评论已经解决；不采纳的评论必须有明确回复说明原因，
  不能仅标记为过期或静默忽略；
- `blocking_ci_satisfied`：所有卡点 CI 已通过；已知本身不可运行的 CI 只有在记录跳过原因后
  才可豁免，AI 无权自行豁免；
- `explicit_review_evidence`：存在可见的评审意见或评论。人工评审和 Code 平台 AI 自动评审
  都可以提供证据，仅有一个无评论的状态标签不够。

评论、CI 和评审证据来自代码平台 Provider 或用户明确 override；总结 Agent 只能解释，
不能凭 MR 标题推断门槛已满足。依赖尚未满足的 MR 即使自身三项门槛通过，也只能显示
“自身就绪 / 等待上游”，不能显示“可立即合并”。

MR 模式提供两种互斥表示：

- **合并顺序**：只看依赖路径和并行层级；
- **按仓库**：按负责子卡/仓库扫描每个 MR 的状态。

负责人筛选作用于这两种表示，但不会改变 Task Map。合并顺序是交付图的派生视图，不是 AI 编写的步骤：

- 只对未合并 MR 排序，已合并项退出剩余序列并作为完成事实提示；
- 仅使用带来源、已确认的 `depends_on` / `blocks` 边做拓扑排序；
- 同一拓扑层使用 `2A / 2B` 表示可并行，不强行线性化；
- CI 失败、缺评审等状态附着在节点上，但不能违反依赖关系重排；
- 无依赖 MR 放入“独立，可任意顺序”；存在环或只有未确认关系时显示“无法可靠生成”，不得猜测；
- Provider 状态或图 revision 变化后重算，用户可以用独立 override 修正边或固定顺序。

总结 Agent 可以提出依赖候选及理由；候选被事实来源或用户确认前，不参与自动合并顺序。

### 8.5 资料与研究证据

资料模式按 `Issue / CR / Deploy / Doc / Report / Link / Research Evidence` 分组。组标题、数量、
摘要和关键状态始终可见，明细默认折叠；一次只自动展开用户明确进入的组。研究中列举的十个 PR
收敛为一个证据组，不能混进 MR 交付组。用户可以搜索已进入地图的资料，但默认不展示常驻搜索框；
只有当前主卡地图的资料超过 20 项时出现搜索与类型筛选。

过程 MR 不混入当前 MR 主清单。在对应项目或职责末尾只显示“过程记录 N”，展开后才展示
被替代/废弃对象、替代关系和保留原因。主界面不再出现没有语义的“更多资料 43”；若需要排查
采集质量，只在 Inspector 的诊断区域显示“当前资源 X / 过程记录 Y / 研究证据 Z / 已排除 N”。

子卡自己的工作面不复制整张地图，只保留主卡资源摘要和“本卡负责”的交付物，并提供返回主卡
资源总览的入口。

### 8.6 打开行为

- MR / Issue / CR / Deploy：默认打开原平台；
- 文件：默认在 VSCode/系统编辑器打开；
- 需要快速核对时可以复用 Reader preview，但不把内嵌阅读器作为核心价值；
- 点击子卡进入其 terminal，不创建重复 Session 或 terminal。

### 8.7 AI 自动推进的兼容边界

MR 的评论、卡点 CI 和明确评审证据是客观门槛；“由谁、以什么权限去消除门槛”属于另一层
执行状态。Task Map 不把两者揉成一个 `status`：

```text
Resource / Provider facts
  评论未闭环 · 卡点 CI 失败 · 已有 AI 评审
                    │
                    ▼
Remediation action（未来独立模块）
  Agent 正在修复 · 等待 CI · 需要人工接管 · 已完成
```

未来自动推进可以覆盖明确评论修复、提交代码、回复不采纳理由、诊断/修复 CI 和重跑验证，但必须
以稳定 `card_id + resource_id + provider_revision` 创建 action，并记录授权策略、执行 Agent、
提交/回复证据、开始结束时间和失败原因。AI 不能因为“通常能修”就自行获得写权限，过期 action
也不能作用于新的 MR revision。最终合并是否自动化属于单独策略，不由本 DD 推断。

当前 UI 不预留空按钮或常驻“AI”标签。未来接入时只使用两个扩展位：

1. “下一步”行可把“修复 CI”原位升级为“Agent 正在修复 · 等待 CI”，仍然只占一个行动对象；
2. Inspector 在事实状态之后按需增加“自动推进”块，展示执行者、授权、最近动作、证据和人工接管。

MR 行的三项门槛、建议顺序、资源分组和复制评审清单均不需要改变。自动化成功后 Provider facts
刷新，现有 UI 自然收敛；执行日志不进入资源列表，也不制造新的资源类型。

### 8.8 只读任务评审页

任务工作面服务于执行；分享给评审人需要另一个更像简报、没有终端和卡片控制的页面。后续可以从
同一 TaskMap Snapshot + 生成时 Provider facts 生成独立、自包含的只读 HTML：

```text
任务摘要 / 当前进展 / 下一步
MR 清单 / 完整链接 / 合并门槛 / 建议顺序
Issue 与需求边界
设计文档 / 验证报告 / 发布信息
关系与过程记录（默认折叠）
生成时间 / 数据新鲜度
```

它是 Task Map 的第二个 renderer，不是第二套 Collector、Builder 或 AI 总结。页面生成时必须
使用明确 allowlist，移除绝对路径、Session id、终端地址、LAN token、用户私密会话和未选择的
研究证据；远程链接只保留可分享的 Provider URL。静态文件必须标明生成时间，不能伪装成实时状态。
本地实时预览与“导出可分享 HTML”是两个动作，导出只能由用户显式触发。

## 9. 触发、刷新与成本

地图重建只由语义结构变化触发：

- Card 树增删或 generation 变化；
- 候选集合 identity 增删；
- 文档内容指纹改变；
- 用户要求重新整理；
- 用户 override 改变结构。

以下变化只刷新事实 join，不调用 AI：

- MR 从待评审变为已合并；
- CI 状态变化；
- Issue/CR/Deploy 状态变化；
- Provider 标题或计数刷新。

同一 `root_card_id + root_generation + candidate_revision + prompt_version`
同时只允许一个 Builder。轮询不能启动 AI。失败指数退避，地图构建不得位于
`UserPromptSubmit` 同步路径。

成本上限建议：

- 当前交付的 soft candidate 每轮最多输入 60 个；hard candidate 不因这个上限丢失；
- hard candidate 超出单次 prompt 预算时按稳定 identity 分批归组，先以机械事实进入“未归类”，
  不能截断后假装完整；
- weak candidate 先按规范 identity、内容指纹和域名去重；同一研究结论下的对象先聚合 metadata；
- 没有当前交付时间、Card、repo、反链或用户固定证据的旧 weak candidate 不进入 Builder 输入；
- prompt ≤ 96KB；
- 复用现有总结 Provider 的调用、token 与失败记账，并设置每图可配置预算；
- 研究案例超过 12 项时先聚合 metadata，不发送每项正文。

## 10. 组件边界

未来实现必须建立独立模块，不向 `serve.py` 或 `cockpit.html` 增加新的横向状态责任：

| 组件 | 责任 |
|---|---|
| `bin/_task_map.py` | schema、校验、continuity、TaskMapStore |
| `bin/_task_map_candidates.py` | 从 Card 树和 DD-049 facts 形成分级候选 |
| `bin/task-map-worker.py` | AI 调用、严格 JSON 输出、成本记录 |
| `prompts/build-task-map.md` | 角色、关系、排除与连续性提示词 |
| HTTP adapter | 只转发 snapshot、facts join 和 typed commands |
| 前端 task-map controller | 纯 reducer、scope/revision token、渲染适配 |
| 后续 review-brief renderer | 从同一 sanitized read model 生成只读 HTML，不读取 transcript |
| 后续 remediation 模块 | 执行授权、action 状态和审计；不写 TaskMap Snapshot |

独立 HTML 原型阶段只新增文档和 `desktop/design/task-map-workbench.html`，不创建上述生产模块。
该文件只验证信息架构和交互方向，不是生产外壳的像素或运行契约。

## 11. 迁移

1. 保留 DD-049 Collector、Provider、Enricher 和 resource overrides；
2. 先以独立原型验证“主卡资源总览 + 三种任务模式”，不改生产；
3. 信息架构确认后停止继续美化独立外壳；在隔离端口用真实 `bin/cockpit.html`、真实工作面尺寸、
   DOM/CSS 和 Reader 打开路径接入 fixture/shadow TaskMap，作为实现前的集成原型；
4. 实现 TaskMap Builder shadow 模式，只生成文件，不影响生产 UI；
5. 用真实长跑主卡比较“当前资源栏”和“地图建议”的保留/排除结果，重点检查过程 MR 和研究案例；
6. 用户在真实 Cockpit 外壳验收后，将工作面右栏替换为地图摘要；
7. 最后移除通用“外部资源”入口；Reader preview 作为次级动作保留；
8. 删除 TaskMap 缓存可完全回退到机械事实，不影响 Card/terminal。

## 12. 风险与控制

| 风险 | 控制 |
|---|---|
| AI 错删重要 MR | hard inclusion 不可排除；未归类兜底；用户固定 |
| AI 幻觉关系 | 只引用输入 identity；固定 edge enum；严格校验 |
| 地图频繁漂移 | continuity id、用户 override、candidate revision |
| Provider 状态使地图过期 | 状态实时 join，不复制进 Snapshot |
| 研究案例仍然铺满 | `research_evidence` 聚合组默认折叠 |
| 长会话积累过程 MR | 当前交付准入 + 有证据的 MR replacement 谱系 + “过程记录 N”折叠 |
| AI 把会话提及升级成资源 | weak candidate 不得无独立证据进入 `current_delivery` |
| 长跑主卡 prompt 过大 | 按 Card 树、证据强度、metadata 聚合预算 |
| AI 失败导致空白 | 最近有效 Snapshot + 机械 fallback |
| UI 又变成高密度库存 | 默认概览只展示下一步、阶段和类型摘要；完整表示按模式互斥 |

## 13. 替代方案

### 继续优化类型分组

拒绝“只把原始候选重新按类型分组”。类型分组可以建立位置记忆，但必须位于 AI 相关性裁剪之后；
否则仍无法区分“要交付的 PR”和“研究中列举的 PR”。

### 当前 / 历史

拒绝。时间不是相关性的可靠代理，旧 MR 可能仍是当前依赖。

### 只展示 AI Top N

拒绝。无法解释遗漏，也不能保证多仓库功能的交付物完整。

### 每次询问当前 Agent

保留为临时查询方式，但它不能跨 Card 树提供持续、可验证、实时状态 join 的统一总览。

### 自由节点图

拒绝作为默认视图。底层可保留 graph schema，UI 使用稳定分层布局；必要时后续提供关系调试视图。

## 14. 原型验收

`desktop/design/task-map-workbench.html` 必须演示：

1. 左栏只展示“资源总览”和“子卡 · N”；不暴露“当前交付”或跨主卡入口；
2. 默认概览在一屏内只展示下一步、交付阶段和资源类型摘要；
3. 点击交付阶段直接展开对应资源类型，不增加中间详情层；
4. 中央资源类型在原位置展开，一次只展开一个；MR 行包含项目、用途、关系、合并门槛和状态；
5. MR 主标题以项目名开头，编号作为二级元数据；
6. MR 展开区可以复制评审对象、完整链接、简介、门槛状态和建议顺序；
7. 资源图标有稳定低饱和类别色，且不与状态色混淆；
8. 右翼只有一个对象详情入口，下方资源速览可以原地展开并更新上方对象；
9. MR 的“合并顺序 / 按仓库”互斥，子卡筛选不创造子卡视图；
10. Issue、Doc、Report 与研究证据按类型分组，明细默认折叠；
11. 十个示例 PR 收敛为一个研究证据组，不进入交付 MR；
12. 同一职责的替代/废弃 MR 收敛为“过程记录 N”，不与当前 MR 并列；
13. Inspector 默认展开首个当前卡点，并可手动收起；选择对象后原位更新“为什么保留 / 来源 / 实时状态 / 打开原工具”；
14. 点击交付模式、子卡、MR 和资料组均有明确反馈；
15. 1366×900 与 1920×1080 无横向溢出和不可达操作；
16. 控制台无错误，交互由 Playwright 覆盖。
17. 当前结构不显示空的自动化占位；未来 action 只进入“下一步”和 Inspector，不改变资源分组；

独立 HTML 通过以上条目只代表信息架构验收。进入生产实现前，还必须在隔离端口使用真实
Cockpit 外壳、宽度、样式和打开行为复验；不得以手工重画的外壳替代这一步。

## 15. 生产实现验收

进入生产实现前还需单独接受本 DD。完成实现至少证明：

- AI 返回未知 identity 时整批或非法项被拒绝；
- hard inclusion 不因 AI 结果缺失而消失；
- “读书学习”案例 PR 被聚合为研究证据或排除，不进入交付主图；
- 只有 transcript 提及、搜索结果或工具输出证据的 URL 不进入当前交付；
- 长跑 Card 切换交付后不继承无显式关系的旧资源；
- replacement 关系明确的旧 MR 只进入折叠过程记录；关系不明确的 hard MR 进入未归类而非消失；
- 用户固定的弱候选不被预算、交付切换或模型重建排除；
- 一个主卡下五个子仓 MR 能按 workstream 聚合并关联负责子卡；
- MR 状态刷新不触发 AI；
- Card generation 变化后迟到地图不能覆盖当前 scope；
- worker 阻塞或失败不影响 terminal、Card 生命周期和资源打开；
- 用户移动/固定/排除在下一轮生成后保持；
- 删除派生缓存后能从事实层完整重建。
