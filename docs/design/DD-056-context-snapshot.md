# DD-056: Context Snapshot——由总结 Agent 维护的当前资源上下文

**Status**: Proposed for prototype acceptance
**Date**: 2026-08-05
**Depends on**: DD-059 Card/Conversation 生命周期、DD-049 资源事实层与 Reader
**Supersedes**: DD-055 的 Task Map 产品模型、Map Epoch、阶段/角色/disposition/merge plan 展示模型
**Prototype**: `desktop/design/context-snapshot-resource-workbench.html`

## 1. 问题

资源 Collector 已经能够发现 MR、Issue、部署、链接、本地文件和代码变更，Provider 也能提供实时状态；
真正没有解决的是“哪些资源现在值得用户记住，以及它们属于哪件工作”。

此前把这个问题继续拆成 Task Map、Map Epoch、资源角色、阶段、placement、disposition、关系图和
合并计划。模型表达力越来越强，但用户仍然难以阅读右翼：

- 一个约 300px 的入口同时承担库存、待办、阶段、依赖图、状态中心、Reader 和项目总览；
- 资源少的卡被迫套用复杂结构，资源多的卡又只能截断或折叠；
- MR、Issue 和文档的稳定身份曾被隐藏，后来恢复身份又回到按类型平铺；
- AI 分类、机械事实、实时状态和 UI 排序互相影响，状态变化会制造位置跳动；
- 为解释越来越多例外而增加的字段和视图，已经比核心用户问题更复杂。

根本原因不是“缺一种更聪明的排序”，而是把四件事混在一起：

1. **发现**：这个对象是否真实存在；
2. **理解**：为什么它与当前任务有关；
3. **组织**：用户此刻应该如何阅读它；
4. **行动**：如何打开、预览或处理它。

## 2. 决策

保留 DD-049 的 `ResourceFact`、Provider、Reader、安全边界和用户覆盖；废弃复杂 Task Map 作为
产品模型。引入唯一的 AI 派生展示模型 **ContextSnapshot**：

```text
Collector / Provider                  Summary Agent
真实对象、路径、类型、实时状态          选择、分组、解释当前意义
          │                                  │
          └──────────────┬───────────────────┘
                         ▼
                 ContextSnapshot
               只引用 resource_id
                         │
              ┌──────────┴──────────┐
              ▼                     ▼
       右翼：轻量当前上下文     Resource Workspace：展开解释
```

权威边界固定如下：

- `ResourceFact` 是存在性、目标地址、类型和实时状态的唯一权威；
- `ContextSnapshot` 是“展示什么、如何按任务线组织”的唯一权威；
- 用户的强制保留/移出约束高于 Summary Agent；
- Reader 只负责预览内容，不参与资源准入和组织；
- UI 不再自行按类型、阶段、重要性或状态二次重排 Snapshot。

## 3. 目标与非目标

### 3.1 目标

- 少资源卡无需学习复杂模型，多任务主卡仍能按工作线获得全局视角；
- 右翼成为当前工作上下文入口，而不是完整资源库存；
- 同一份 Snapshot 同时驱动右翼和中央 Resource Workspace；
- 实时状态变化不调用 AI、不改变结构、不打断用户位置记忆；
- 资源进入和退出有明确原因，用户可以保留、移出或重新整理；
- AI 失败时保持上一版可用，所有加载都有有界终态。

### 3.2 非目标

- 不构建通用知识图谱、项目管理器或书签系统；
- 不要求每张卡都具有阶段、依赖链或多条任务线；
- 不把所有候选资源塞进右翼；
- 不让 AI 发明资源、状态、URL、路径、负责人或远端关系；
- 不在第一版提供拖拽排序、手工分组、手工编辑关系或标题；
- 不新增独立的 MR 模式、资料模式、关系模式或完成区。

## 4. 数据模型

### 4.1 ContextSnapshot

Schema 只允许一层任务线，不支持递归组、阶段树或嵌套图：

```jsonc
{
  "schema_version": 1,
  "root_card_id": "card::stray-main",
  "revision": 18,
  "generated_at": "2026-08-05T10:30:00+08:00",
  "based_on": {
    "card_revision": 72,
    "candidate_revision": 104,
    "previous_snapshot_revision": 17
  },
  "summary": "当前主要在收敛资源工作台，并保持窗口与生命周期回归稳定。",
  "groups": [
    {
      "key": "resource-workbench",
      "title": "资源工作台",
      "summary": "确定资源准入、友好展示与生产迁移。",
      "resources": [
        {
          "resource_id": "mr::stray::1001",
          "note": "当前实现 MR，仍需完成评审和生产验收。"
        }
      ]
    }
  ],
  "relations": [
    {
      "from": "mr::stray::1001",
      "to": "doc::stray::dd-056",
      "type": "implements",
      "reason": "MR 实现该设计决策。"
    }
  ]
}
```

结构约束：

- `groups` 的含义严格限定为当前工作线/议题，禁止按资源类型、生命周期或完成状态分组；
- 一个资源在 Snapshot 中最多出现一次；数组顺序就是展示顺序；
- 单任务卡仍可输出一个 group，UI 会隐藏冗余组标题并直接显示资源；
- 正常产品不设资源条数截断；Validator 只设置 50 项的异常保护上限；
- `resource_id` 必须命中候选 `ResourceFact`，未知 identity 整份拒绝；
- 每项必须有 `note`，但右翼不默认显示长说明；
- `key` 在上一版仍存在时应复用，避免仅因措辞变化造成折叠状态丢失。

### 4.2 关系

关系永久限定为五种：

| type | 含义 |
|---|---|
| `depends_on` | `from` 依赖 `to` |
| `implements` | `from` 实现 `to` |
| `validates` | `from` 验证 `to` |
| `documents` | `from` 解释或记录 `to` |
| `replaces` | `from` 替代 `to` |

不存在通用 `related_to`，也不存 `blocks` 这种可由反向读取导出的关系。关系必须有证据和简短
`reason`；不确定时保持同组并列。`depends_on` 必须无环，MR 合并顺序只能从 MR 之间已经确认的
`depends_on` 图导出，不维护第二份 merge plan。

### 4.3 用户约束

用户覆盖与 Snapshot 分开存储：

```json
{
  "include": ["mr::stray::1001"],
  "exclude": ["link::example"]
}
```

- “保留在右翼”写入 `include`；“移出右翼”写入 `exclude`；
- 两者不得重叠，Validator 保证 included 一定出现、excluded 一定不出现；
- Agent 可以阅读约束但不能修改或覆盖它；
- 第一版不提供更多手工结构编辑能力。

## 5. Summary Agent 输入与准入规则

### 5.1 两速输入

日常整理使用有界增量输入：

- 当前卡目标、最新总结和下一步；
- 子卡及其状态摘要；
- 上一版 ContextSnapshot；
- 新增或发生变化的 ResourceFacts；
- 当前仍活跃的 MR、Issue、部署等对象；
- 用户 include/exclude 约束；
- 老资源的压缩索引。

手动“重新整理”才允许分页读取完整候选集。普通刷新不重放完整 transcript，也不把长期卡积累的
全部资源正文重新送入模型。

### 5.2 纳入门槛

资源至少满足一项才可进入 Snapshot：

1. 直接影响当前下一步或形成阻塞；
2. 是仍在推进、评审、验证或发布中的交付物；
3. 是当前方案依赖的设计文档、约束或事实依据；
4. 是仍需观察结果的关键证据；
5. 被用户明确保留。

默认排除偶然提到的链接、临时搜索结果、工具输出、中间产物、重复/被替代资源，以及完成后不再
影响判断的对象。Agent 无法写出“为什么现在仍值得关注”的 `note` 时不得纳入。

## 6. 更新与一致性

### 6.1 两速更新

- Provider 的 CI、评审、评论、发布等事实近实时原位更新；
- 状态变化不重排、不换组、不调用 Summary Agent；
- 候选集合发生结构变化后，在会话总结完成时触发一次增量整理；
- 用户可以手动“重新整理”，系统不进行周期性 AI 重算；
- Snapshot 成功后原子替换，并记录 `新增 N · 移出 M` 的结构差异。

### 6.2 完成资源

不设专门“已完成”分组：

- Provider 先在原位置更新完成状态；
- 当前 Snapshot 内不立即移动、隐藏或重排；
- 下一次 Summary 若认为仍是依赖、关键结果或用户保留项，则继续原位保留；
- 若已经结清且不再帮助当前判断，新 Snapshot 可以不再引用；
- 完整候选库存仍然保留事实，可从 Resource Workspace 找回。

### 6.3 有界加载状态

- 已有 Snapshot 刷新时继续展示旧内容，仅显示轻量“整理中”；
- 生成成功后原子替换，不先清空右翼；
- 失败时保留上一版并进入 `error`，显示“整理失败 · 可重试”；
- 首次没有 Snapshot 时显示“尚未整理 · 立即整理”；
- 每次整理必须终结为 `ready | empty | error`，禁止永久 pending。

## 7. 交互

### 7.1 右翼

右翼只回答“当前有哪些值得记住的工作资源”：

- 组标题与一行组摘要；单组时可隐藏这两项；
- 每个资源只显示类型、短标题、当前目标状态和可选的一条短关系提示；
- Snapshot 内所有资源都可见，不再由 UI 截取 Top N；
- 多任务线按稳定 `key` 折叠，资源状态变化不改变展开状态；
- 不展示完整 note、来源、仓库、路径、多个 gate 或长摘要。

单击资源执行默认动作：

- MR、PR、Issue、CR、Deploy、普通链接由系统默认浏览器打开；
- Markdown、HTML、PDF、图片和源码由系统默认应用或已配置编辑器打开；
- 工作区 diff 在 Stray 中央 Reader 打开；
- Card/Subcard 切换到对应卡片；
- 无法安全解析的目标显示明确错误，不静默跳转。

尾部菜单只提供“预览 / 保留在右翼 / 移出右翼”。Reader 是显式预览，不是主点击路径。

### 7.2 Resource Workspace

中央工作区是同一 Snapshot 的展开视图：

- 展示 summary、所有任务线、resource note、关系理由、实时状态细节和本次结构差异；
- 已确认的 MR `depends_on` 可在原位置展开为简洁依赖链，不新增图模式；
- “全部候选”是机械库存抽屉，只用于搜索、恢复和诊断；
- 不再并列“概览 / MR / 资料 / 关系 / 任务线”等多套顶层模式。

## 8. 组件边界

第一版实现应保持以下模块边界：

| 模块 | 责任 |
|---|---|
| `ResourceCollector` / Provider | 事实、状态、打开目标与候选 revision |
| `ContextSnapshotStore` | Snapshot 版本、原子写入和 last-good 读取 |
| `ContextSnapshotBuilder` | 有界输入、Summary Agent 调用、严格校验 |
| `ResourceOverrides` | 用户 include/exclude |
| `ContextSnapshotRenderer` | 同一模型的 compact/expanded 两种纯渲染 |
| Reader/Open Target | 预览或默认打开，不参与组织 |

不得把新状态继续横向塞进 `bin/serve.py`、`bin/cockpit.html` 或 localStorage。生产实现应先用
characterization tests 锁定现有 DD-049 事实能力，再以一条兼容读取路径替换 DD-055 Projection。

## 9. 迁移

- `ResourceFact`、AI 友好标题、Reader tab、Provider 状态和用户 hide/rename 等现有数据继续使用；
- DD-055 Task Map 是可重建派生数据，不迁移其 epoch、phase、role、placement 或 merge plan；
- 第一次生成 ContextSnapshot 前，现有用户仍可通过“全部候选”访问机械事实；
- 上线采用独立 cache/端口验证，不修改生产 `9876`；验收后再切换读取路径；
- 回滚只需恢复旧 Projection renderer，不回滚事实层或 SQLite 控制面。

## 10. 验收

必须使用同一套组件验证四类场景：

1. 单任务、2—4 个资源：没有冗余分组和空导航；
2. 单任务、15—30 个资源：全部可达、可滚动，状态更新不跳位；
3. 多任务线：折叠状态稳定，资源只出现一次，跨组关系可解释；
4. 动态进入/退出：旧 Snapshot 在整理中仍可用，成功后显示 delta，完成项不会瞬间消失。

还需验证：未知 resource id、include/exclude 冲突、depends_on 环、AI 超时、首次 empty、Provider 状态
更新、默认打开失败、切卡时旧异步结果不得覆盖新卡，以及长跑卡 50 项保护上限。

## 11. 被拒绝的方向

- **类型分组作为主架构**：身份清楚，但无法解释一个任务里的因果与工作上下文；
- **阶段/Map Epoch**：强迫所有卡经历统一过程，长期主卡和并行工作需要大量例外；
- **自由关系图**：表达力强但扫描成本高，未知关系容易被排版诱导成伪依赖；
- **当前关注 Top N**：行动直接但丢失全局，数量阈值无法兼容资源少与资源多；
- **UI 自适应智能分组**：在 Summary Agent 之外引入第二个组织权威，状态和顺序再次漂移；
- **所有候选直接展示**：采集事实被错误升级为用户当前上下文，长跑卡必然膨胀。
