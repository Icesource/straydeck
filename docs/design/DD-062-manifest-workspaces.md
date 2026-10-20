# DD-062：清单工作区与仓库面板

**状态：Accepted — 2026-10-20 用户确认方案并要求实现。**

**实现：已在功能分支完成，未部署。** 工作区专项验收通过；整仓及真实 Agent
验收的剩余失败见第 5 节，不能据此宣称全仓检查通过。

## 1. 工作区目录与实际副本

`hsf-workspace` 承载上下文，产品代码位于被忽略的子仓库。原有 Git
徽章和删除检查只观察外层仓库，因此不能代表整张卡片的代码状态。
本期增加清单驱动的按需准备和工作区视图，交付操作与自动回收后置。

```mermaid
flowchart LR
    M["项目 .workspace.yaml"] -->|首次接入| S["SQLite 不变清单快照"]
    S --> P["主卡：仓库登记"]
    S --> C["子卡：仓库登记"]
    P -->|记录已提交起点| C
    C -->|repo ensure| G["子卡目录内的独立 Git 副本"]
    G -->|只读 Git 检查| U["真实工作面／看板内的工作区面板"]
    U -->|同一准备命令| C
```

清单描述可用仓库，不表示全部已下载。无清单的新卡继续走原流程；
有清单时格式错误必须显式报告。快照在创建／接入时保存，子卡继承，
不监听文件变动，也不自动迁移现有目录。

## 2. 准备与继承

- **身份**：SQLite 的 `card_id` 拥有工作区绑定和仓库登记。主卡、子卡
  各有独立副本；卡内辅助 fork 共享同一卡片。会话 SID 只用于解析 Card。
- **起点**：建子卡时记录来源卡已启用仓库的 HEAD；实际目录延迟准备。
  后来引入的仓库在首次准备时读取来源卡当时的 HEAD。来源卡不存在或尚未拥有
  该仓库时，必须给出远端分支。`--base` 只用于无来源情况，不覆盖已记录起点。
  未提交改动不会复制；起点提交失效时失败，不悄悄换到更新版本。
- **副本**：外层仍使用既有 worktree。新子源码仓拥有自己的 Git 对象、
  索引和引用，origin 指向清单远端。导入来源卡的本地提交不能伪装为
  origin 已推送的提交。不会留下对来源目录的 objects alternates 依赖。
- **目录**：仓库路径由清单计算，校验越界、符号链接、重叠、parent、
  Git 根目录、remote 和跨卡共用目录。嵌套仓先准备 parent 并确认忽略规则；
  components 只展示源码入口。显式组按依赖次序准备；历史仓需显式选择。
- **旧卡**：用户接入清单后核验并登记各卡标准目录已有仓库，保持分支和
  工作区改动。错误目录显示诊断，不搬动、不覆盖。接入时的 HEAD 是观察
  基线，不声称是历史 fork 起点。
- **失败**：准备操作按 Card 串行且持有文件锁，SQLite 记录 preparing、
  ready 或 error。重试检查已记录的路径与身份；已有用户目录不作为失败
  回滚对象。耗时 Git 操作不占用 SQLite 写事务。

目录约束由准备命令执行，不是针对任意 Agent shell 命令的沙箱。手动创建的
未登记仓库不会被视为已管理副本；删除检查发现它时要求先核验。

## 3. 命令与读取契约

CLI 和 UI 共用 serve owner 的命令。CLI 使用 `stray workspace show/attach`
和 `stray repo ensure <id> [--base <branch>]`；支持显式组与各仓分支参数。
没有受管理 Card 身份时要求 `--card`，不根据 cwd 猜 Card。
准备请求同步等待，成功返回登记为 ready 的当前工作区视图；错误返回明确原因。
组内按顺序准备，失败保留前面成功的仓库，用户重试时跳过已核验的成功项。

| HTTP 接口 | 契约 |
|---|---|
| GET `/api/workspace?card=…` | 清单、同组卡、逐仓登记、缓存的 Git 状态 |
| GET `/api/workspace/diff?card=…&repo=…&path=…&staged=…` | 已登记仓库内某文件的只读 diff |
| POST `/api/workspace/attach` | `{card, manifest?}`；首次接入同组现有卡 |
| POST `/api/workspace/ensure` | `{card, repo? , group?, bases?, allow_archived?}`；幂等准备 |

读取可见卡片时按需刷新 Git 缓存；不在 Hook、全看板热读或 SSE 中扫描仓库。
Git 读取禁用 optional locks，失败显示 unknown，不能降级为 clean。
远端比较只代表当前本地已知的 remote refs，读取不自动 fetch。
新状态由独立模块拥有；serve、CLI、cockpit 只做路由和入口集成。

## 4. 面板与生命周期

工作面顶部的“工作区”标签与主会话／fork 并列，切换中间内容：左侧目录树，
右侧仓库事实、启用操作、文件列表和 diff。面板内可查看同组主／子卡的副本。
左侧不显示“几仓”入口，现有子卡数量保持原样。复用真实产品字体、颜色与窗口
宿主；工作区不是弹窗，也不是新的 Conversation 或 Workbench Card tab。
终端连接失败不阻碍工作区读取。切换视图保留 iframe 与当前会话，禁止隐藏会话
抢焦点或确认未展示的结果；切换 Card 后拒绝旧工作区请求的迟到结果。
无效、空、准备中和失败均有终态与恢复入口。

外层仓库显示为“工作区文档”。多仓库卡不使用外层 Git 的“已合并”徽章，
也不能通过旧整卡合并／落地入口绕过仓库选择。
删除前检查整个待删除目录的 Git 仓库：未提交／未跟踪文件、stash、仅存在
于该副本的提交均阻止默认清理。检查失败或目录所有权改变不可被 force 绕过。
完整 clone 中另一条本地分支仍在删除范围内，不能当作外部备份。
外部保存证据按本地已知的远端引用、或删除范围外来源仓库的引用核对。
已查明的数据丢失风险沿用明确确认；未知状态不可强制跳过。
清理只作用于明确待删除的外层工作目录及其中已核验的仓库；不会删除来源卡。

## 5. 验收

以本地临时 remote 验证独立副本、快照继承、晚引入、失败重试、嵌套和组、
旧卡保留改动、跨卡路径冲突及清理保护。HTTP 测试与浏览器测试共用接口契约。
面板在真实 cockpit 宿主内验证笔记本与宽屏、卡片切换、启用和 diff，
并对创建和删除边界执行隔离 real-Agent 测试。生产服务不用于测试。

2026-10-20 首版实现的验证结果：

| 范围 | 结果 |
|---|---|
| 工作区、HTTP、子卡及 Codex 创建专项 | 74 项通过 |
| 全部浏览器契约 | 176 项通过，含工作区 3 项 |
| Node / Rust | 15 / 29 项通过 |
| `workspace-e2e.js` | 隔离服务实际建主子卡、独立副本、UI 启用、diff、删除保护、CLI 通过；检查 1440 / 1920 布局 |
| Codex UI / recovery E2E | 两组通过 |
| Codex lifecycle / missing-hook E2E | 未通过：`/clear` 被 CLI 拒绝（任务仍在进行）；缺失 Hook 的恢复完成等待超时 |

顶部“工作区”标签调整后，工作区专项 6 项及会话／工作脉络／卡片层级／笔记本
布局 99 项浏览器契约通过，覆盖保留 iframe、后台焦点、已读确认和迟到请求。
另在隔离服务复用已有主／子卡，实际读取仓库及 diff，检查 1440 / 1920 的完整
工作面；无页面脚本错误。本次 UI 调整没有重跑后端与真实 Agent 生命周期矩阵。

`bin/check` 的 Python 阶段为 1001 通过、4 失败。其中新 Git 探测暴露的
`Popen` 测试替身已修复并包含在上述专项重测；另三项在未改动的
`f80e3eabc70ff24f112223c14f373518b16e7b7d` 上复现：
`test_retired_lifecycle_specs_are_named_only_by_the_authority`、
`test_resumed_subcard_merge_targets_current_card_holder`、
`test_wal_control_plane_is_readable_without_existing_sidecars`。
后续 Node、浏览器和 Rust 阶段独立执行通过；未修改这三个既有失败。
浏览器检查不代表 macOS 真机焦点／输入法验收，也没有切换生产服务。

运行工作区端到端用例前先启动隔离 testbox，随后执行：

```bash
STRAY_TESTBOX_URL=http://127.0.0.1:19878 node test/testbox/workspace-e2e.js
```

SQLite 从版本 19 升到 20，只新增工作区表；由 serve 启动迁移。
旧卡不会自动接入；新卡仅在发现清单时绑定。生产切换仍需按既有部署流程核对
运行身份和备份，不能把功能分支的代码直接覆盖到正在使用的 Hook checkout。

规范源：[HSF 清单 MR](https://code.alibaba-inc.com/middleware-container/hsf-workspace/codereview/30585200)。
