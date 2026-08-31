# DD-050: 技术债收敛与功能冻结

**Status**: Accepted — in progress
**Date**: 2026-07-22
**Baseline**: current `main` (do not infer architecture from `v0.11.0`)
**Depends on**: DD-044, DD-059, DD-049

## 1. 决策

暂停产品功能迭代，先恢复可持续修改 Stray 的能力。冻结期间只允许正确性修复、DD-059
状态迁移、既有职责模块化、测试/诊断/文档和安全工作。根目录 `AGENTS.md` 是跨 Agent
的执行记忆，`docs/TESTING.md` 是测试事实源，`bin/check` 是统一仓库门禁。

冻结不是重写项目。采用“先建护栏、再收状态、后拆模块”的渐进路线，每一阶段都保持
`main` 可运行、旧数据可读、可回退。

## 2. 为什么现在必须冻结

近期故障表面分散在新卡灰屏、会话恢复慢、tab 复活、资源跨卡跳出、暗幕无法收起和全屏
中文输入法，底层却反复指向同一组结构性问题：

1. 卡片、Session、terminal、工作面和资源异步请求使用不同的隐式身份与时序；
2. 多份 JSON、内存表、localStorage、DOM 与 Tauri 生命周期都承担过部分权威状态；
3. `bin/serve.py` 和 `bin/cockpit.html` 聚合了过多横向职责，局部修复容易产生跨层副作用；
4. 浏览器契约测试曾被误当成原生 AppKit/IME 的证明；
5. 没有统一测试入口和 CI，局部绿色容易被误报为全链路绿色；
6. README、ARCHITECTURE、设计索引和本地记忆对当前实现存在漂移。

这使新增功能的边际成本不断上升：代码本身不一定复杂，但每次改变都需要猜测多个状态源和
窗口生命周期。继续叠功能会放大债务。

## 3. 当前架构判断

值得保留的基础：

- JSONL 提取、AI 派生总结、机械装配的分层方向正确；
- Agent 适配、工作面状态内核、资源 Collector/Enricher、Tauri 原生窗口层已有清晰雏形；
- 大量回归测试记录了真实故障，不应因文件大或数量多被机械清理；
- DD-059 已给出 Card/Conversation/Runtime/Turn/Terminal/Workbench 的唯一目标模型。

主要债务：

- `serve.py` 同时承担 HTTP、terminal supervisor、工作面状态、资源、LAN 与调度；
- `cockpit.html` 同时承担样式、看板、终端、reader、Tauri bridge 和异步协调；
- 当前控制面仍散落在 cards/created-cards/dashboard/terminals/tabs/reader/live 等文件；
- 原生窗口配置、显示、激活曾经耦合，隐藏全屏 scrim 被错误 order 到屏幕上，造成焦点和
  IME 假象；
- 测试层很多，但缺少“每层能证明什么”的边界和单一门禁。

结论：产品架构方向可救且值得继续，不需要换框架或整体重写；必须先统一控制面与事件契约，
再围绕天然边界抽取模块。

## 4. 收敛顺序

### P0：可信基线

- 修复现有红灯，不通过删除高价值测试换绿；
- 建立 `bin/check`，记录测试分层和原生验收边界；
- 建立 `AGENTS.md`，写入状态、窗口、IME、测试和变更硬约束；
- 校准设计索引与当前 `main`，后续所有债务变更必须关联本 DD 或下游 DD。

完成条件：全量门禁绿色，任一 Agent 能用一个命令复现。

### P1：控制面单一事实源（DD-059）

- 实现 `control-plane.sqlite` schema 与只读 importer；
- 对旧 JSON 做 shadow read/write 和不变量比对，先不切 UI；
- 统一 `OpenCard(card_id)`、Attempt 与 Terminal Supervisor 命令；
- 引入 revision/generation/intent，拒绝迟到的 terminal/resource/tab 回调；
- 验证既有卡片、子卡、Claude/Codex 历史和资源索引兼容迁移。

完成条件：旧文件只作兼容输入或派生输出，不再与控制面竞争写权。

**2026-07-24 进度**：P1 的 SQLite schema/importer、稳定 Card 创建、Session Hook 绑定、
Terminal 观测、Attention、revision Workbench 和诊断 API 已在隔离 `19876` authoritative
模式实现；Terminal Supervisor 已区分 holder/adapter 并通过 kill ttyd 重挂、kill holder
恢复同一 Session 的真实测试；真实 Codex create/bind/complete/close/reopen、浏览器首句隔离和
缺失 SessionStart 唯一恢复链路均通过。Card 挂起/归档/恢复与 Reader 已改为解析稳定 Card
并提交 SQLite `work_state`，补充了无 dashboard transcript 的真实浏览器动作验收，避免
“接口成功但 UI/主状态未变”和资源永久“正在整理”。生产已在 19876 用户验收后完成
audited importer 与 authoritative cutover；切换目标是把旧源限定为兼容投影/回滚输入。
真实 Claude E2E 因账号订阅不可用延后，adapter/Hook 契约继续作为默认门禁。2026-07-29
的 writer 审计结论已吸收到 DD-059：旧源仍存在启动反向导入、生命周期旧源优先和实际读源
等未收口路径。逐文件清单会随实现漂移，不再单独充当规范；实施 DD-059 时必须重新枚举全部
writer/reader，并以其单一 reducer、禁止写路径和迁移顺序验收。旧 JSON writer 的最终退役
仍属于 P1 收尾；本阶段尚未整体关闭。

**2026-07-30 P1 writer 收尾进度**：前四批已完成。第一批退役 reverse import：普通
serve 启动只
初始化/迁移 schema 并 reconcile 当前进程，不再读取旧 JSON 写回 SQLite；运行时 HTTP
import 返回 410。显式 `bin/control-plane.py import` 取得 cache owner lease 后才可执行，
因此不能和 live serve 并发修改权威库。第二批收回 Card 生命周期命令写权：
delete/park/unpark/archive/restore 与 subcard close/teardown 均先提交 SQLite，并携带
generation/idempotency；删除遵循 `deleting → cleanup → deleted`，兼容 tombstone 和
dashboard 只在权威提交后投影；`_handle_save` 已禁止批量改写 Card 生命周期。旧 JSON
仍为未迁 reader 生成兼容投影，不再决定 `work_state`。第三批收回 Attention：
Hook 只向原子、版本中立的 v1 inbox 投递事实，不再打开 SQLite 或写 `live/<sid>.json`；
cache owner serve 绑定 Session 后以自身 schema 单点提交。schema v3 区分
`phase_since` 与 `observed_at`，拒绝迟到事件且不重置同阶段计时；`/api/live`、SSE、
desktop feed 和 subcard context 全部切为 SQLite read projection。下一批进入
Reader/terminal Workbench revision 收口。第四批现已收口 Workbench：
`terminal-tabs.json` 与 `reader_state.json` 的运行时 reader/writer 全部删除；
tab 与 Reader 布局共享 revisioned SQLite intent 流，资源 hide/rename/pin 使用独立的
typed override。两个旧文件只保留显式离线导入，已有 SQLite 状态优先且维护命令必须取得
cache owner lease。下一批进入 Terminal Supervisor 注册表收口。

**2026-07-31 Terminal Supervisor 注册表进度**：schema v6 的 ttyd adapter 台账之后，
schema v7 增加独立 holder 台账。`terminal_runtime` 只保留 current route 投影；holder 的
`kind + namespace + name + Card/generation` 所有权在 tab 关闭或 current 投影消失后仍保留。
删除命令从两个实例台账枚举全部已登记进程，不能再因实例不在内存 `_TERMINALS` 中而漏清。
v7 迁移不从进程扫描推断历史 holder，仅由唯一 serve owner 恢复精确 current 行时登记，
避免“为清孤儿而发明所有权”。

**2026-07-28 补充**：生产暴露了 checkout、长驻 serve/desktop 与短命 Hook 的 release
并不原子。新 Hook 曾热迁移旧服务正在使用的 SQLite，导致终端 WebSocket 被附带的控制面
异常截断；另有 Codex SessionStart 只进入兼容 registry、未绑定 SQLite，随后被误判为
`terminal_holder_exited`。P1 收尾因此增加以下硬条件：普通 Hook 禁止 schema migration；
serve 启动/显式维护是唯一 migration owner；关键 SessionStart 事件可经版本中立 inbox
重放；transport 先转发、状态观察失败不得影响连接；migration/import 必须能收敛已捕获
SID 与误失败 attempt；生产切换必须核对 serve/desktop/Hook build identity。

### P2：按责任抽取热点

后端优先抽取：

1. Card/Attempt store；
2. Terminal Supervisor；
3. Workbench command/event API；
4. Resource API/provider；
5. HTTP route adapter。

前端优先抽取：

1. workbench reducer/store；
2. terminal adapter；
3. reader controller；
4. board rendering；
5. Tauri bridge。

每次只抽一个责任，先用 characterization test 固定行为。禁止以“技术债”为名引入框架迁移。

完成条件：`serve.py`/`cockpit.html` 不再是新增领域的默认落点，核心状态转换可在无 DOM/无
HTTP 环境测试。

**2026-08-31 进度**：DD-060 工作线的归组投影、结构 HTML、三种卡片投放语义、
工作线排序以及 revision 冲突重放已从 `cockpit.html` 抽取至
`workline-ui.js`，并用无 DOM 模块测试固定。`cockpit.html` 仍负责项目组装、
通用 Card row 渲染和宿主副作用，没有引入新的前端状态权威。

### P3：可观测、性能与原生验收

- 所有长加载展示阶段、耗时、owner、card id、generation 与最后错误；
- `stray doctor` 以只读方式枚举每个 live serve/desktop/ttyd 的 PID、父进程、
  端口、缓存目录、owner lock、启动时间和运行版本，并对比磁盘 release、SQLite
  audit、terminal registry 与近期破坏性事件；不同端口不再被误认为天然隔离；
- Agent hook 热路径以一次 stdin/一次解释器为硬约束；慢于 500ms 留证，
  SessionStart/Stop 后台流水线单实例合并，避免并发 extract 反向拖慢前台；
- 对 create/open/reopen/restart/resource race 建立真实隔离验收矩阵；
- 固化 macOS Opt-1/full-screen/外部点击/中文 IME 验收，记录实际二进制版本；
- 只在有测量证据时优化轮询、扫描和缓存。

**2026-07-29 进度**：在第二个旧 serve 共享生产 cache、用陈旧 registry 周期性
杀死主实例 ttyd 的事故后，serve 增加每 cache 唯一的进程级 owner lease；
`stray doctor` 将此前散落在 `ps`、`lsof`、`/ping`、lock 文件、terminal registry
和 SQLite events 中的证据合并为一个只读拓扑报告，并能明确标出重复 cache owner、
错误锁持有者、运行版本漂移、桌面 role 重复和未登记 ttyd。隔离 E2E 仍证明代码契约，
该报告负责核对生产是否实际运行在同一拓扑。

### P4：文档校准与解除冻结

- 更新 README/ARCHITECTURE/ROADMAP，使 Claude/Codex、桌面工作面和新控制面与代码一致；
- 归并重复 DD 编号的索引歧义，但保留历史文档；
- 对照 `AGENTS.md` 的退出条件验收，并单独决策恢复哪项产品迭代。

## 5. 测试审计决策

首轮审计不按行数、文件年龄或运行时间删除测试。两个同名 `test_serial_queue` 分别覆盖纯队列
和真实 merge 流程，不是重复。已发现的五个 Happy 红灯来自过时测试桩；reader 聚焦红灯来自
等待了旧回调。这些用例保护真实契约，应修正 fixture/等待条件。

后续按 `docs/TESTING.md` 执行：

- 相同或更强层级有等价覆盖，才允许删除/合并；
- 大文件先按责任拆分，不减少场景；
- 固定 sleep、只判断“曾有回调”、镜像实现的断言需要重写；
- 原生 IME/NSPanel 不得用 Playwright mock 冒充验收；
- 慢 E2E 若移出默认门禁，必须有确定性契约测试和明确的替代运行计划。

## 6. 风险与控制

| 风险 | 控制 |
|---|---|
| 债务治理演变成长期重写 | 每阶段可独立落地；禁止框架迁移；保持兼容读 |
| 状态迁移损坏历史卡 | shadow 比对、备份、幂等 importer、旧源只读回退 |
| 为追求全绿弱化测试 | 删除需要等价覆盖证据；失败先分类产品/fixture/环境 |
| 浏览器绿色掩盖原生错误 | 单列 macOS 真实验收，记录 build identity |
| 冻结期无限延长 | 用 `AGENTS.md` 六项退出条件验收，不以“感觉干净”结束 |

## 7. 非目标

- 不在本轮加入新的产品能力或视觉版本；
- 不整体迁移 React/Electron/其他后端框架；
- 不一次性删除所有 JSON 或强制迁移用户数据；
- 不用测试数量、覆盖率百分比或文件长度替代风险判断。
