# Stray Card / Session architecture diagrams

这组图用来解释 Stray 当前的稳定 Card、逻辑 Session、物理 transcript、终端运行实例与
Workbench 视图之间的边界，并记录 2026-08-10 多张长期 Codex 卡同时失效的回归链路。

- [Card / Session 关联模型（HTML）](card-session-identity-model.html)
- [Card / Session 关联模型（PNG）](card-session-identity-model.png)
- [Card 运行状态模型（HTML）](card-runtime-state-model.html)
- [Card 运行状态模型（PNG）](card-runtime-state-model.png)

HTML 是可维护源文件，PNG 是 1800 × 1120 的评审快照。两张图以 `96348fc` 的实现为基线，
事实来源包括 `AGENTS.md`、DD-045、DD-046、DD-048、`bin/_agent.py`、
`bin/_control_plane.py`、`bin/_attention.py` 与 `bin/serve.py`。

## 这次为什么是三张卡一起挂

多次 resume 形成多个 Session alias 是既有数据形态，并不是 8 月 10 日才出现。共同触发来自
同一天的两次共享逻辑变更：

1. `166a798` 把所有历史 Session alias 都接入了 Card 生命周期投影，但没有先把同一 Card 的
   多条 transcript-derived 行合并，导致多条行同时伪装成 current Card；
2. `d8ea73a` 引入 `/clear` 的严格 transcript 边界时信任了 Codex reconnect 上报的
   `source=startup`，又没有在终端恢复路径中区分逻辑 `route_sid` 与实际 `resume_sid`。

三张长期 Codex 卡都已经积累 Session alias，刷新后同时经过相同的全局 read-model 与 terminal
resolver，所以一起暴露为错名、重复 tab、左翼缺失或终端灰屏。`96348fc` 通过按稳定 Card
canonicalize 派生行、保留稳定名称、规范化 reconnect rollover，并拆开逻辑路由 SID 与物理
恢复 SID 收口这条链路。

## 核心不变量

- `card_id` 稳定；`current_session_id` 只是指向 Session 链当前节点的指针。
- `/clear` 创建 fresh Session，但不更换 Card、Workbench tab、holder 或 terminal route。
- Codex 的逻辑 Session alias 可能继续引用旧 rollout；`route_sid` 与 `resume_sid` 可以不同。
- CloseTab 只关闭视图；ttyd 断开只替换 adapter；只有 holder 退出才允许从 transcript 恢复 Agent。
- `dashboard.json` 与 AI 标题是可重建派生内容，不能反向覆盖 Card 身份。
