# 设计文档

非琐碎改动在代码落地**之前**先写一份编号 DD 放这里。何时写见
[../CONTRIBUTING.md](../CONTRIBUTING.md#设计文档dd-nnn)。

英文原版：[../../design/README.md](../../design/README.md)

## 索引

| ID | 标题 | 状态 |
|---|---|---|
| [DD-001](DD-001-two-pass-classification.md) | 两段式分类：用每 session AI 摘要替代硬压缩 | Superseded by DD-002 |
| [DD-002](DD-002-ai-pipeline-redesign.md) | AI Pipeline 重设计（三层 + 冷热 + dirty tracking + coalesce） | 已实施（P14）|
| [DD-003](DD-003-card-detail-and-artifacts.md) | 卡片详情 modal：artifact 提取（CR/issue/branch）+ 卡点追踪 | 已实施（P15）|
| [DD-004](../../design/DD-004-circuit-breaker-and-alarm.md) | 成本熔断器 + 异常告警（日预算、速率监控、面板 banner） | **Proposed** |
| [DD-005](../../design/DD-005-lifecycle.md) | 生命周期 / opt-in 运行模式（pause/resume、serve-only） | **Proposed** |
| [DD-006](../../design/DD-006-card-derived-ai-features.md) | 基于卡片的 AI 派生功能（周报、下一步建议、tips、暖心提醒） | **Proposed** |
| [DD-007](../../design/DD-007-agent-auto-runner.md) | 卡片驱动的 AI 代理自动推进 | **Idea-stage，需要 POC** |
| [DD-008](../../design/DD-008-task-aggregation-and-archive.md) | Task 聚合、按 slug 去重、cap + 归档 | 被 DD-011 取代 |
| [DD-009](../../design/DD-009-task-ownership-and-completion.md) | Task 绑定 session 所有权 + 语义去重 + AI 辅助完成态推断 | 被 DD-011 取代 |
| [DD-010](../../design/DD-010-tasks-additive-only.md) | Task 是 AI-additive-only / 用户才能删除(2026-05-18 数据丢失事故后) | 被 DD-011 取代 |
| [DD-011](../../design/DD-011-task-model-final.md) | Task 模型最终版：三态 status(pending/done/cancelled)、删除归档目录、AI 可以基于证据取消任务 | Accepted |
| [DD-012](../../design/DD-012-task-wording-stability.md) | Task 措辞稳定性(prompt 约束 id/title 复用) | Accepted |
| [DD-013](../../design/DD-013-status-is-not-frozen.md) | Initiative 状态是机械派生的,不是粘滞 flag | Accepted |
| [DD-014](../../design/DD-014-three-tier-work-items.md) | 三层工作项(thread / card / chip)+ hero 布局 | Accepted(V1)· Deferred(V2)· 主方向被 DD-015 取代 |
| [DD-015](DD-015-attention-cockpit.md) | 注意力驾驶舱:实时会话遥测 + 可交互 web 终端 | **Proposed —— 最高优先级** |
| [DD-016](../../design/DD-016-identity-model.md) | 稳定的 initiative 身份:session_id 原子 + 持久化成员集合;AI 做标注 | **Proposed —— 设计阶段**(DD-015 Stage 1 之后) |
| [DD-017](../../design/DD-017-cr-watcher.md) | CR/MR 监视器:定时轮询评审状态→任务、新评论自动交给 AI 分诊 | **Proposed —— idea 阶段**(DD-007 的理想首个 POC) |
| [DD-018](../../design/DD-018-session-interaction-model.md) | 会话交互模型:伴随式(观察/注入/跳转)vs 托管式(驾驶舱原生终端) | **Accepted**(伴随)· **Proposed**(托管,长期) |
| [DD-048](../../design/DD-048-card-runtime-lifecycle.md) | 卡片运行时生命周期和用户流程 | **已实施，2026-07-24 切入生产** |
| [DD-049](../../design/DD-049-card-resource-intelligence.md) | 卡片资源收集与异步 AI 呈现 | **已实施** |
| [DD-050](../../design/DD-050-technical-debt-convergence.md) | 技术债收敛与功能冻结 | **Accepted，进行中** |
| [DD-051](../../design/DD-051-macos-dual-desktop-hosts.md) | macOS 大看板与 Overlay 双进程激活域 | **隔离实现完成，真机验收待完成** |
| [DD-052](../../design/DD-052-workbench-performance.md) | 工作面终端性能预算与刷新策略 | **Accepted** |
| [DD-053](../../design/DD-053-portable-export-and-remote-source.md) | 可移植 `.straypack` 导入导出与远程数据源 | **已实施** |
| [DD-054](../../design/DD-054-mobile-attention-inbox.md) | 移动端 `/m` 单手注意力收件箱 | **已实施** |
| [DD-055](../../design/DD-055-task-map.md) | 跨卡片、跨仓库交付上下文的 AI Task Map | **Accepted，生产实现中** |
| [DD-056](../../design/DD-056-context-snapshot.md) | Summary Agent 的当前资源 ContextSnapshot | **Proposed** |
| [DD-057](../../design/DD-057-day-zero-onboarding.md) | Day-zero 安装、近期会话同步与第一张卡引导 | **已实施** |
| [DD-058](../../design/DD-058-delivery-dependency-map.md) | 以 MR 合并主线组织交付依赖与资源附件 | **功能分支已实现** |

## 模板

复制以下骨架到 `DD-NNN-<slug>.md` 填充：

```markdown
# DD-NNN: <标题>

**Status**: Proposed | Accepted | Implemented | Rejected | Superseded by DD-MMM
**Author**: <名字>
**Date**: YYYY-MM-DD

## 问题

今天哪里不对。用具体证据：一个失败案例、一个指标、一句用户原话。
不要写"要是 X 就好了"。

## 目标 / 非目标

成功的样子。bullet 列表。明确什么不做。

## 方案

实际设计。欢迎用图（纯文本 ASCII 框）。逐组件描述。指明具体文件路径、
函数名、schema 字段。

## 按组件列改动

表格或列表，每个被动到的文件配一行总结。让 review 可行。

## 迁移

如果改了 schema 或不变量，已有装置怎么从旧到新。

## 成本 / 风险

token 成本、延迟、失败模式。诚实写明可能出什么问题。

## 拒绝的方案

考虑过但拒绝的，每个写明为什么。未来的自己会感谢现在的自己。
```

## 约定

- **编号单调**。拒绝的 DD 不要回收编号
- **状态向前推进**。DD 落地后改 Status 为 `Implemented`，加一行
  `commit: <sha>`。不要删除
- **被拒绝的 DD 留着**。它是"为什么我们没做 X"的机构记忆
- **长度是 smell**。比实现还长的 DD 通常想多了。目标 ≤ 500 行
