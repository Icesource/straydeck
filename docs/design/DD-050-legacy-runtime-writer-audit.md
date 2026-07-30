# DD-050 P1：旧运行时 writer 审计

- **状态**：Audited；退役批次 1–4 已完成
- **日期**：2026-07-29（2026-07-30 更新批次 4）
- **范围**：`cache/` 中 Card、Session、Terminal、Workbench、Resource 与
  `dashboard.json` 的运行时 JSON/SQLite 写入路径
- **父决策**：[DD-050](DD-050-technical-debt-convergence.md)

本文是退役清单，不改变 DD-048/DD-049 的数据模型。结论基于当前源码 writer 与 reader，
不是按文件名推断。

## 1. 结论

以下是 2026-07-29 审计时的基线事实。生产虽已切到 SQLite authoritative，旧 JSON
当时还没有降为单向兼容投影：

1. `serve()` 每次启动仍经 `bin/serve.py::_control_shadow_import` 调用
   `bin/_control_plane.py::import_legacy`，把旧 JSON 反向写回 SQLite；POST
   `/api/control-plane/import` 也可触发同一路径。
2. park/archive/delete 等 HTTP 命令仍先改旧 JSON、再调用
   `Handler::_control_work_state`；`bin/_subcard_api.py` 的 close/teardown 只写旧
   tombstone，完全绕过 SQLite。
3. `terminals.json`、`live/<sid>.json`、`reader_state.json` 仍分别是 Terminal
   运行注册表、UI Attention、Reader 布局的实际读源；SQLite 目前只是部分镜像。
4. `dashboard.json` 虽定义为派生视图，生命周期 handler 和 `retranslate.py` 仍直接改它。

所以当前最危险的边不是“JSON 文件尚存在”，而是
`JSON writer -> startup importer -> SQLite` 的反向控制边，以及同一命令的非原子双写。

### 1.1 2026-07-29 退役进度

最小批次 1 已落地：

- `serve()` 启动只做 schema initialize/migrate 与 live runtime reconcile，不再调用
  `import_legacy`；
- live HTTP import 已禁用并固定返回 410；
- `bin/control-plane.py import` 仍保留为显式离线迁移入口，但必须取得 cache owner lease，
  live serve 持锁时拒绝执行；
- 隔离真实 serve 验证旧 `terminal-tabs.json` 的新 fingerprint 不会改变较新的 SQLite
  Workbench revision 或重新打开已关闭 Card。

因此下文第 6 节的 reverse-import P0 风险是审计时事实，现已关闭。旧 JSON 文件仍保留，
不代表它们继续拥有反向写权。

### 1.2 2026-07-30 退役进度

最小批次 2 已落地：

- delete/park/unpark/archive/restore 统一先经 `Store.set_work_state` 提交权威状态，再生成
  `parked.json`、archive payload、删除 tombstone 和即时 dashboard 兼容投影；
- 命令支持 generation 校验和 event id 幂等。权威 Card 不存在、generation 过期或 SQLite
  写失败时，旧文件保持不变；若 SQLite 已提交而投影失败，响应明确返回
  `committed=true,retryable=true`；
- 普通删除和子卡 close/teardown 均遵循
  `非 deleted → deleting → destructive cleanup → deleted → projection`。清理失败停在
  可重试的 `deleting`，不会伪装成已删除；
- `_handle_save` 不再接受 `deleted/archived/archived_data` 批量覆盖，Card 生命周期只能
  通过独立命令进入控制面；
- 删除 tombstone 使用同一 cache lock 和原子写，不再由子卡路径无锁覆盖。

这些旧文件仍服务尚未迁完的 assembler/read model，故本批只收回命令写权，没有提前删除
兼容投影。下一批进入 Attention 单一写入路径。

### 1.3 2026-07-30 退役进度

最小批次 3–4 已落地：

- Attention 已收口为 version-neutral inbox → cache owner serve → SQLite 单写，
  `live/<sid>.json` 仅保留离线迁移角色；
- Workbench tab 与 Reader 布局统一进入 `workbench_state` 的 revisioned intent 流；
- `resource_overrides` 独立承载资源 hide/title/pin，避免把用户选择混入机械事实；
- `terminal-tabs.json` 与 `reader_state.json` 已无普通运行时 reader/writer。两者只允许
  由显式离线 import/import-reader 在 cache owner lease 下读取，已有 SQLite 状态优先。

## 2. 角色标记

| 标记 | 含义 |
|---|---|
| A | 当前权威状态或实际运行注册表 |
| P | 从权威状态生成、允许重建的兼容/展示投影 |
| M | 仅在显式迁移窗口读取的迁移输入 |
| D | 可丢弃、可重算的派生缓存 |
| O | 独立领域的自有状态，不应强塞入 DD-048 |

## 3. Card / Session / Terminal / Workbench 盘点

| 源 | 概念 | 当前 writer（文件/函数证据） | 当前 reader（文件/函数证据） | 当前角色 | 能否退役；前置条件 |
|---|---|---|---|---|---|
| `control-plane.sqlite` | Card、launch attempt、Session、Terminal observation、Attention、Workbench revision | `bin/_control_plane.py::Store`；`bin/serve.py::_control_*`；Attention 仅由 serve drain 调用 `Store.record_attention` | `bin/serve.py::_control_store` 及 control-plane API；`bin/_subcard_api.py` 经 `S._control_store`；`_attention.read_statuses` 只读 | **A**，但尚非所有领域的唯一权威 | 不退役；按下面批次继续收 Workbench/Terminal/registry |
| `created-cards.json` | launch token、待绑定 Card、父子关系、worktree；也承载跨版本 SessionStart 事实 | `bin/_created.py::{register,capture_sid,bind_pending_by_cwd,annotate,remove,remove_by_sid}`；调用方包括 `serve.py`、`_subcard_api.py`、`live-state.py` | `_assemble.py::assemble_main`、`serve.py` 的 pending/bind/recovery/open 路径、`_subcard_api.py`、`subcard-context.py`、`_milestone.py`、`summarize.py`、`_control_plane.py::import_legacy` | **A+M**；不是普通投影 | 暂不能。先提供版本中立、窄字段、可确认消费的 SessionStart inbox；父子/Card/worktree reader 改读 SQLite；显式迁移完成 |
| `cards.json` | 旧稳定 Card↔Session identity registry | 定义在 `bin/_cards.py::{new_card,bind_session,remove_card}`；当前运行时检索到的主要写调用为 `serve.py::_handle_delete -> remove_card` | `_assemble.py::assemble_main -> _cards.reverse_index`；`_control_plane.py::import_legacy` | **M**，外加 assembler 的旧索引输入 | 可以最先退役。先让 assembler 从 SQLite 取 sid→Card，停止 authoritative 启动导入，再移除 delete 清理写 |
| `terminals.json` | live terminal adapter/holder 的端口、PID、route、phase 注册表 | `serve.py::_save_terminals`；spawn、rekey、WebSocket 首帧、reattach、close、reaper、startup 都会调用 | `serve.py::_load_terminals`、`_open_terminal`、`_proxy_term`、`_handle_terminals_list`、`_reap_dead_terminals`；`_control_plane.py::import_legacy` | **A**；`terminal_instances` 只是 observation mirror | 暂不能。Supervisor 必须以 SQLite/可重建进程观察为唯一注册表，并在破坏性动作前校验 owner lease、generation 与进程身份 |
| `terminal-tabs.json` | 旧的终端视图、active tab、tab 顺序 | **无运行时 writer** | 仅 `bin/_control_plane.py::import_legacy` 显式离线迁移读取 | **M** | **已退役运行时读写**；兼容 HTTP 只投影 SQLite Workbench，旧文件不得重新成为 fallback/projection |
| `live/<sid>.json` | 旧 Hook Session live/attention snapshot | **无运行时 writer**；2026-07-30 起 `live-state.py` 只写 `hook-inbox/attention` | 仅 `bin/_control_plane.py::import_legacy` 在显式离线迁移时读取 | **M** | **已退役运行时读写**；历史文件可留作离线恢复证据，不得重新接回 UI |
| `hook-inbox/attention/pending/*.json` | 版本中立 Agent Attention 事实 | `bin/live-state.py -> _attention.enqueue` 原子写 | cache owner `serve.py::_drain_attention_inbox -> _attention.drain`，成功后确认删除；异常进入 rejected | 跨 release 的窄字段 inbox，不是状态权威 | 保留；只承载 v1 event envelope，不得扩成第二份 Card 快照 |
| `session_locations.json` | SID→cwd/agent/location 的 Hook fallback | `bin/record-location.py::record_payload` | `serve.py` 的 resume/data 定位路径 | **O**，没有导入 SQLite | 不与控制面竞争；若退役，先让 Session location 查询完全来自 SQLite，并保留旧 Hook 兼容窗口 |
| `chat.json` | 非 Card chat 会话目录 | `bin/_chat.py::{write_session,bind_pending,bind_pending_token,write_marker}` | `serve.py`、`_assemble.py`、`summarize.py` | **O** | 不纳入本轮退役；先决定 chat 是否进入 Card 模型 |
| `dashboard.json` | transcript/classification 的 Card 内容展示 read model | 正常 writer 为 `_assemble.py::assemble_main -> classify.atomic_write_json`；另有 `serve.py::{_remove_from_dashboard,_handle_unarchive}`、`retranslate.py::_write_dash` | `serve.py` data/reader/card lookup；`render.py`、`_reader.py`、`subcard-context.py`、`summarize.py`、`classify.py`；`_control_plane.py::import_legacy` | 应为 **P**，当前仍含生命周期写入口和 **M** | 文件可保留，控制写必须退役。生命周期 overlay 改读 SQLite；只允许 assemble/presentation writer；authoritative 启动不再反向导入 |

SQLite 内部也不是一个无差别 writer。当前表级 owner 如下，便于退役时确认旧 JSON 已不再
进入相同字段：

| SQLite 表 | 当前 writer | 当前 reader / 用途 |
|---|---|---|
| `cards` | `Store::{create_card,retry_launch,bind_session,set_work_state}`；`import_legacy` | `Store::{cards,public_state,card,resolve_card_id,snapshot,audit}`；serve/subcard API |
| `sessions` | `Store::bind_session`；`import_legacy` | Card public state、SID resolver、recovery/diagnostics |
| `launch_attempts` | `Store::{create_card,retry_launch,advance_attempt}`；`import_legacy` | launch/open/recovery 与 public state |
| `terminal_instances` | `Store::{upsert_terminal,reconcile_runtime}`；`import_legacy`；调用方 `serve.py::_control_terminal_observed` | control state/diagnostics；尚未取代 `_TERMINALS` |
| `attention` | `Store::record_attention`；运行时仅 serve inbox drain/真实 terminal observation 调用；`import_legacy` 仅离线维护 | control state/diagnostics、`/api/live`、SSE、desktop feed、subcard context |
| `workbench_state` | `Store::{apply_workbench,apply_system_tab,apply_reader_intent,replace_workbench,set_work_state}`；显式离线 importer | control workbench API、terminal tab compatibility projection、Reader state |
| `resource_overrides` | `Store::set_resource_override`；`import_reader_state` 仅离线迁移 | Reader resource filtering 与后续 rename/pin presentation |
| `events` | 仅 `Store::_event` 随上述事务追加 | `Store::events`、audit/diagnostics |
| `legacy_imports` | `import_legacy` / `import_reader_state` 记录 fingerprint/result；入口仅为持 owner lease 的 `bin/control-plane.py import` / `import-reader` | importer 幂等门闩、audit |

### 3.1 Reader Workbench 分叉已关闭

生产 handler 与前端现分别使用 `Store.apply_reader_intent` 和单 intent HTTP adapter。
`open/active/mode/ratio` 属于全局 Workbench revision；`hidden/title/pinned` 属于
`resource_overrides` 的逐资源 revision。`bin/_reader.py::Registry` 只负责事实采集和
内容读取，不再持久化用户状态。

`reader_state.json` 已降为 **M**。显式 `control-plane.py import-reader` 幂等导入旧布局
与 hidden 选择，跳过未知 Card，且已有 SQLite 布局/override 优先；运行时无读写路径。

## 4. 生命周期与用户覆盖

| 源 | 概念 | writer / reader 证据 | 当前角色 | 能否退役；前置条件 |
|---|---|---|---|---|
| `parked.json` | `parked[]` 的 wake_at/note/sessions；`dimmed[]` 的手工降级 | writer：SQLite-first `serve.py::{_handle_park,_handle_unpark}` 的兼容投影及 `_handle_dim`；reader：`serve.py::{_load_parked,_attach_parked,_attach_dimmed}` | `work_state` 已归 SQLite **A**；wake/note/dim 仍是旧读源 | 暂不能。SQLite 还需拥有 wake/note/dim override，read model 改读 SQLite |
| `archive/<workspace>/<card>.json` | 归档恢复 payload 与 assembly 抑制标记 | writer/delete：SQLite-first `serve.py::{_handle_archive,_handle_unarchive}`；reader：archive API、`_assemble.py` | **P+A(payload)**；不再决定 `work_state` | 暂不能。归档列表/恢复内容需可从 SQLite 与可重建内容提供 |
| `deleted_ids.json` | 防止旧 assembler 复活 Card 的删除 tombstone | writer：SQLite-first `serve.py::_project_deleted_tombstone`，调用方为普通删除和子卡 close/teardown；reader：`classify.py::load_deleted_ids`、`_assemble.py` | **P** 兼容 guard；`cards.work_state=deleted` 是 **A** | assembly 以 SQLite `deleted` 过滤后可停止 writer |
| `user_overrides.json` | task toggle、deleted task、hidden artifact、anchor override | writer：`serve.py::{_handle_save,_handle_set_anchor}`；消费后清理 writer：`classify.py::apply_user_overrides_inplace`；reader/consumer 同函数及 override loaders | **O**，DD-049 用户覆盖 | 不应因 DD-048 退役；可单独演进为 typed overrides |

另有一个确定的迁移缺陷：`parked.json` 的生产结构是
`{"parked":[{"id":...}], "dimmed":[...]}`，但
`bin/_control_plane.py::import_legacy` 使用 `set(parked_doc.keys())` 作为 Card id 集合。
它得到的是 `parked`/`dimmed` 两个顶层键，不能把真实 parked Card 导入
`cards.work_state`。这进一步说明 importer 不能继续作为每次 authoritative 启动的协调器。

## 5. Resource 与内容派生状态

当前没有一个可与 SQLite 竞争的 `resources.json`。机械候选由
`bin/_reader.py::Registry.collect` 从 Session 元数据、文件系统、Git 和
`dashboard.json` artifact 动态收集；`Registry._items` 只是进程内安全 locator map。

| 源 | 概念 | writer / reader 证据 | 角色与处置 |
|---|---|---|---|
| `sessions/<sid>.json` | extract 后的 Session 内容、文件、artifact 元数据 | writer：`extract.py::{save_session,process_file,process_codex_file}`；reader：`summarize.py`、`_assemble.py`、`serve.py`、`_reader.py` | **D/O**：内容流水线输入，不是 live Session authority；保留 |
| `resource-status.json` | 外部 provider 的 verified status | writer：`serve.py::{_resource_status_sweep,_save_resource_status}`；reader：status overlay、`resource-context.py` | **O**：DD-049 provider fact；保留，未来可模块化 |
| `resource-events.json` | provider 变化事件和用户 ack | writer：`serve.py::{_resource_status_sweep,_save_resource_events,_handle_resource_ack}`；reader：`_load_resource_events`、resource overlay/feed | **O**：事件/ack；保留 |
| `resource-enrichment.json` | AI label、摘要、分组缓存 | `bin/_resource_enrichment.py::ResourceEnricher::{_load,_save_locked,_run_batch,overlay_and_schedule}` | **D**：可丢弃重算，不能反写机械事实 |
| `reader_state.json` | 旧 Reader 布局与 hidden resource | **无运行时 writer**；仅 `import_reader_state` 显式离线读取 | **M**；布局与 override 已分别迁入 SQLite，不得重新接回运行时 |
| `resource-notify/<sid>.json` | 通知 cadence/dedupe | `resource-context.py::context_for_payload` | **D/O**：不与 Card 写权竞争；保留 |

## 6. 仍会漂移的路径（按风险）

1. **P0（已关闭）：authoritative 仍可反向导入旧 JSON。**
   审计时 serve 启动无条件调用 `serve.py::_control_shadow_import`，POST
   `/api/control-plane/import` 也暴露同一入口。该路径会逐个导入 `live/*.json` 的
   Attention、更新 `cards.current_session_id`，并在 fingerprint 变化时重写
   tabs/revision。批次 1 已删除启动调用并禁用 HTTP 写入口；该段保留为退役原因。
2. **P0（已关闭）：生命周期命令不是 SQLite-first，也不原子。**
   审计时 `_handle_delete/_park/_unpark/_archive/_unarchive` 先改变旧文件再提交
   `cards.work_state`，且 `_handle_save` 可绕过命令批量覆盖生命周期。批次 2 已统一为
   generation/idempotency 感知的 SQLite-first 命令；旧投影失败会显式报告已提交状态。
3. **P0（已关闭）：子卡 close/teardown 绕过 SQLite。**
   审计时 close/teardown 直接清 registry、worktree、dashboard 和 tombstone。批次 2
   已统一为 `deleting → cleanup → deleted → projection`，并将 tombstone 纳入锁和原子写。
4. **P1（已关闭）：Attention 双写且旧读源主导 UI。**
   Hook 现只写原子 v1 inbox；serve 绑定 Session 后以自身 schema 单点提交 SQLite。
   `/api/live`、SSE、desktop feed 与 subcard context 均读 SQLite，逐 SID JSON 不再写。
   schema v3 以 `observed_at` 拒绝迟到事件、以 `phase_since` 保持稳定计时；打开卡片和
   时间流逝均不会自动确认 `done_unread/needs_user`。
5. **P1（已关闭）：Terminal 有两个注册表。**
   `terminal_runtime` 现为持久化 authority，`_TERMINALS` 只是当前 cache owner 的进程内
   投影；普通启动、proxy、重连和 reaper 均不再读取或写入 `terminals.json`。破坏性动作
   在边界重新校验 owner lease、revision/generation、PID、port 与 route。
6. **P1（已关闭）：Reader Workbench 双槽。**
   Reader 布局和 tab 现共享 SQLite revisioned intent；resource override 独立持久化，
   两个旧 JSON 均无运行时读写。
7. **P2：派生 dashboard 被命令直接修改。**
   archive/unarchive/delete/retranslate 与 assembler 都可写同一 read model；下一次
   assemble 可覆盖命令补丁，反过来 importer 又可把展示快照写入 SQLite。

## 7. 最小退役批次

每批只消灭一个写权环，按以下顺序实施：

1. **切断 reverse import。** authoritative serve 启动只做 schema
   validate/reconcile；authoritative 模式禁用 HTTP import，把 `import_legacy` 只留在显式
   maintenance CLI。单独保留窄字段、append/ack 的版本中立 SessionStart inbox，不能继续
   把全部旧文件当 inbox。
2. **补齐 SQLite-first lifecycle（已完成）。** delete/park/unpark/archive/restore 以及 subcard
   close/teardown 先以 generation/idempotency 提交 `work_state`，成功后单向生成兼容
   tombstone；禁止 `_handle_save` 批量修改 Card 生命周期。
3. **收 Attention（已完成）。** Hook 只投递 version-neutral event，serve 单点写
   SQLite；`/api/live`、SSE、desktop feed、subcard context 已改读 SQLite，并停止
   `live/<sid>.json` writer。退出证据包括 schema v2→v3、Hook/serve 跨版本、事件去重/
   乱序、hot-set、SSE/desktop feed 与隔离真实生命周期回归。
4. **收 Workbench（已完成）。** Reader 与 terminal tab intent 全部走
   `Store.apply_workbench` 和 revision；迁移 hidden override；随后停止
   `reader_state.json`、`terminal-tabs.json` writer。
5. **收 Terminal Supervisor（已完成）。** SQLite/进程重建成为注册表，破坏性 reaper
   校验 owner lease、generation、PID ancestry/route；`terminals.json` 已停止普通运行时
   读写，仅保留显式离线导入角色。
6. **收 launch/Card registry。** assembler、parent/worktree、open/recovery reader
   改读 SQLite；SessionStart inbox 验证跨版本后，停止 `cards.json` 与
   `created-cards.json` 的普通运行时 writer。
7. **收生命周期投影。** SQLite 补齐 park wake/note、dim、archive restore 所需字段；
   assembly/UI 全部读权威状态后，停止 parked/deleted/archive writer。
   `dashboard.json` 最终只保留 assemble/presentation 单一 writer。

每批的退出证据都应是“旧 writer 不再可达 + reader 已切换 + isolated recovery
回归通过”，不是“JSON 文件为空”或“生产暂时没有漂移”。

### 7.1 Terminal Supervisor 收口协议

Terminal 收口不把所有信息继续塞进 `terminal_instances`。两张表承担不同职责：

- `terminal_instances` 是 Card 侧可审计的逻辑终端生命周期；它仍然只属于 Card，
  记录 generation、holder/transport phase 和事件投影。
- `terminal_runtime` 是当前 cache owner 的实时路由表；它可以描述 Card terminal
  或非 Card 的常驻闲聊，保存 `identity_key`、不可变 `route_key`、holder 类型和名称、
  Agent、PID、port、spawn time、交互标记以及递增 `revision`。

`_TERMINALS` 仅是持有 owner lease 的 `serve.py` 对 `terminal_runtime` 的进程内缓存。
启动恢复必须先读 SQLite，再用真实进程表和 tmux holder 校验；普通启动不得读取
`terminals.json`。旧文件只允许由持有同一 cache owner lease 的显式离线维护命令导入。

一次 adapter/holder 的破坏性操作必须在发出信号前重新校验：

1. 当前进程仍持有该 cache 的 owner lease；
2. SQLite 中的 runtime row 与缓存的 identity、route、revision、PID 和 port 一致；
3. Card terminal 的 generation 仍等于 `cards.generation`；
4. 真实 PID 的 argv 是 ttyd，且精确包含该 `-b /term/<route>` 与 `-p <port>`。

任一条件不成立都拒绝 kill，并从持久化事实刷新缓存；“PID 仍存在”本身不构成授权。
未知 route 的 ttyd 也不得由 orphan sweep 猜测归属。新 adapter 先在 SQLite 预留
runtime revision，再 spawn 并回填 PID/port；崩溃恢复由预留 row 和真实进程共同收敛。

本批退出证据分两层，不能把组件测试冒充真实进程验收：

- **代码检查点**：源码中不存在 `terminals.json` 的普通运行时 writer/reader；proxy、
  列表、注入、重连和 reaper 均从同一 SQLite runtime projection 恢复；stale
  revision、stale Card generation、PID 重用和 route/port 不匹配均不能触发 kill。
- **切换前验收**：Card、Codex 首次绑定、闲聊、holder-only 重挂和 serve restart
  必须在隔离真实环境通过；生产切换再使用离线幂等导入和备份，并确认重启后旧
  `terminals.json` 的 hash/mtime 不变化。完成这层之前不得宣称本批已可切生产。

2026-07-30 的隔离验收已由 `control-plane-recovery-e2e.js` 覆盖并通过：真实 Codex
Card 首次绑定、ttyd-only 重挂、holder 丢失后的 durable resume、serve-only 重启
原链收养，以及永久无 Card 的常驻 Codex 闲聊（首条消息经 launch token、随后绑定
sid、ttyd 重挂、serve 重启复用）均保持单 driver，最终 SQLite audit clean。生产离线
导入与运行态观察结果记录在 7.5；隔离验收与生产证据仍不可混称。

### 7.4 生产切换与回滚清单

这不是普通 `stray restart`。旧 serve 仍以 `terminals.json` 为 authority 时，直接启动
schema v5 会先迁移数据库、却没有机会在 owner lease 释放后执行显式 runtime import。
切换必须是一个有备份、可审计的短暂停机窗口：

1. **只读基线**：保存 `stray doctor --json`、`/ping`、当前 Git/桌面二进制 identity，
   以及 `terminals.json`/`chat.json` 的 sha256、mtime、条目数。确认生产 cache 只有
   一个 serve owner；遗留预览 serve 与未知 ttyd 单独列出，不把它们猜成生产 registry。
2. **停旧 owner，不杀 holder**：`launchctl bootout
   "gui/$(id -u)/com.claude-stray.serve"`，等待 9876 释放和 owner lease 可获取。
   `serve.py` 的正常 SIGTERM 只关闭 HTTP/scheduler，不应杀 detached ttyd/tmux/Agent。
3. **离线备份**：在没有 SQLite writer 后 checkpoint WAL，备份
   `control-plane.sqlite`、`terminals.json`、`chat.json`、`config.json` 和旧 release
   identity。回滚必须同时恢复旧代码与旧 schema 数据库，不能让 schema v4 代码读取
   已升级的 v5 文件。
4. **显式维护**：依次运行
   `python3 bin/control-plane.py --cache cache migrate` 和
   `python3 bin/control-plane.py --cache cache import-terminals`；随后运行 `audit` 和
   `snapshot`。import 必须只接纳已有稳定 Card 或精确 chat sid/token，所有 unknown
   identity 留在 `skipped_identities`，不得按 cwd 猜测。
5. **启动当前 release**：用 `stray restart --install` 恢复 launchd 托管。`/ping`
   必须同时满足磁盘 source digest、schema v5 和 audit green；桌面 Overlay/Board 仍各
   只有一个 role owner。
6. **运行态验收**：打开导入的 Card 与闲聊，确认原 holder 被复用、没有第二个 Agent
   driver；再运行 `stray doctor --json`。未知 ttyd 只报告，不由新 reaper 自动删除。
7. **冻结旧 writer**：重启后及至少两个 90 秒 reaper 周期后，再次检查
   `terminals.json` 的 sha256/mtime 与基线完全相同，并检查无重复 holder、无周期性
   reconnect。满足前述条件后才可称生产切换完成。

回滚触发条件包括：audit 非 green、导入数与可解释的旧 registry 不符、已有 Card/闲聊
无法复用、出现重复 driver、旧 JSON 被新 serve 改写。回滚时先 bootout 新 serve，恢复
完整的旧 release 与离线备份的 schema v4 数据库，再恢复旧 launchd；不能只切代码或只
还原数据库。所有新建 v5 状态在回滚窗口内视为不可保留，因此切换期间暂停新建 Card。

2026-07-30 的只读生产基线显示：9876 仍加载 schema v4/旧 source digest，
`terminals.json` 有 7 个条目，而进程表还有多条未注册 ttyd；另有一个遗留 19879
预览 serve。它们说明生产尚未满足上述切换前提，也说明不能把“隔离 E2E 已通过”直接
等同于“生产已经运行新 authority”。

### 7.5 2026-07-30 生产切换结果与连接所有权事故

生产切换已在短暂停机窗口完成：

- 基线和完整回滚材料保存在
  `~/Library/Application Support/stray/backups/terminal-cutover-20260730-165054`；
- schema v5 迁移与显式 terminal import 成功，导入 7 条、跳过 0 条，SQLite audit
  green；
- 9876 已由持久 LaunchAgent 单 owner 运行当前 authority，Overlay/Board 各一个；
- 两个以上 90 秒 reaper 周期后，旧 `terminals.json` 的 sha256 仍为
  `455b1cccb931ee1d1f0f6ebe1247c719e4cc872a9cb5017c56b2d4f97f486055`，
  mtime 仍为 `1785401188`，证明旧 writer 未重新出现；
- 切换前遗留、未注册的 ttyd 只由 doctor 报告，新 reaper 没有猜测归属或删除它们。

切换暴露了两个必须保留的流程约束。第一，`launchctl submit` 创建的
`com.claude-stray.*-session` 也可带 KeepAlive；离线维护前不能只 bootout 持久 plist，
必须枚举并卸载同 namespace 的 persistent/session owner，否则它会在迁移窗口抢先启动
新 serve。第二，Python `sqlite3.Connection` 自带的 `with` 只管理事务，不会关闭文件
描述符。控制面读路径曾使用 `with store.connect()`，使长驻 serve 每次 `/api/data`、
`/api/live` 和状态查询都泄漏数据库/WAL fd，最终触发 `Too many open files`、
HTTP reset 和桌面白屏。

连接所有权现由两个窄入口表达：读操作使用 `Store.connection()`，写操作使用
`Store.transaction()`，二者都在 `finally` 显式关闭。回归测试跟踪重复热读创建的每个
connection 并断言全部关闭；生产短负载连续执行 30 组 `/api/data` + `/api/live` 后，
serve 总 fd 保持在约 60–67，SQLite 仅保留正常 WAL 所需的 3 个 fd。今后的切换验收
必须同时包含 API 可用性、source/schema/audit identity 和 fd 平台观测；一次成功
`/ping` 不能证明长驻资源生命周期正确。

## 8. 其余运行时 JSON/JSONL 的完整性边界

以下是源码中其余持久化 JSON/JSONL writer。它们仍需各自生命周期，但没有证据表明会
反写 DD-048 的 Card/Session/Terminal/Workbench 字段；不能夹带进 P1 writer 收尾。

| 源 | 概念 | writer / reader 证据 | 角色 |
|---|---|---|---|
| `config.json` | 安装配置、语言、Agent、Terminal 主题、Happy 开关、control-plane cutover | writer：`install.sh`、`serve.py::{_set_happy_config,_set_lang_config,_set_default_agent_config,_set_term_theme_config}`；reader：`serve.py::_control_config_flag`、extract/render/summarize/derived | **O** 配置权威 |
| `state.json` | transcript extractor 的文件 offset/checkpoint | `extract.py::{load_state,save_state,process_file}` | **O** pipeline checkpoint |
| `merge-jobs.json` | 子卡落地串行队列 | `bin/_merge.py::{load,_dump,add_job,update_job,remove_job}`；`_subcard_api.py` 和 `serve.py::_merge_autoland_loop` | **O** merge coordinator |
| `milestones/<sid>.json` | 卡内里程碑契约 | `bin/_milestone.py::{load_milestone,save_milestone}`；`serve.py::_attach_milestones` | **O** 用户契约 |
| `happy_registry.json` | SID→Happy session 映射及注册结果 | `serve.py::{_load_happy_registry,_record_happy_registry,_happy_register_pass}` | **O** 外部 adapter registry |
| `sync_status.json` | 首次/窗口同步健康状态 | `serve.py::{_write_sync_status,_read_sync_status,_start_window_sync}` | **D** UI 诊断 |
| `retranslate_status.json` | 重翻译任务进度 | `retranslate.py::write_status`；`serve.py::_retranslate_status` | **D** UI 诊断 |
| `update_state.json` | 版本检查节流与结果 | `bin/_updates.py::{read_state,write_state,check}`；serve update API/worker | **D** 更新检查缓存 |
| `runtime-serve.json` | 长驻 serve 的 build/source identity | writer：`bin/_runtime_identity.py::persist`，调用点 `serve.py::serve`；当前源码没有直接 reader，同一 identity 另由 `/ping` 暴露并被 `bin/_deploy.py` 校验 | **O** 运行拓扑证据 |
| `.refresh-disabled.reason` | pipeline pause 原因（内容为 JSON） | `bin/_lifecycle.py::{status,pause,resume}` | **O** pipeline 控制；不等同 Card lifecycle |
| `subcard-notify/<sid>.json` | 父卡提示去重 | `subcard-context.py::context_for_payload` | **D** Hook cadence |
| `derived/*/latest.json`、`derived/*/.last_run.json` | tips/next steps/wellness/report 结果及调度门闩 | `bin/derived/_shared.py::{atomic_write_json,write_last_run}` 与各 feature `_main`；serve derived API | **D** 可重算展示 |
| `cost_log.jsonl` | Agent 使用/花费追加日志 | `bin/_cost_log.py::log_cost`、`derived/_shared.py::log_cost`；`cost.py`、`diagnose.py`、alarm | **O** append-only telemetry |

另外，`cache/summaries/*.md`、上传文件、HTML 和 owner lock 不是 JSON/SQLite，故不列为
本表的数据源；它们也没有进入 `import_legacy`。
