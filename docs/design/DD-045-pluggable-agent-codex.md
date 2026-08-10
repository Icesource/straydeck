# DD-045: 可替换的底层 Agent —— 接入 codex-cli 的可行性与分期方案

**Status**: Phase 0 + Phase 1 + Phase 2 implemented (2026-07-13) on branch
worktree-task-37521a — see "交付状态" below. Wiring that must be click-tested by
the user (codex interactive launch, real ~/.codex hook install) is deliberately
deferred and flagged, not done unattended.
**Author**: Claude (sub-card, with user)
**Date**: 2026-07-09
**Predecessors**: DD-016(session_id 是稳定原子)、DD-030(创建即公民 / sid 预铸)、
DD-033(Layer-2 机械装配)、DD-035(Provider 适配器范式)、DD-015/DD-020(注意力分诊)

> 本 DD **只做分析与设计**,不含任何实现。所有「本机实测」结论取自 `~/.codex/`
> 遗留产物(codex `0.91.0`,29 个会话);所有「官方语义」结论取自 developers.openai.com
> 与 openai/codex issues,均标注来源与置信度。

> **2026-08-04 更新**：新 Codex rollout 已提供结构化
> `event_msg.image_generation_end.saved_path`。Stray 将成功事件映射到
> `sent_files`，因此生成图片可复用 DD-040 的终端下沿预览条；`TaskCreate` 和
> `recap` 仍无对应信号。

> **2026-08-07 更新（DD-057）**：Codex 已是一等首用历史源。新安装检测到
> Codex CLI 时，未配置的 `codex_ingest` 默认开启；已有显式 `false` 仍保持关闭。
> Claude 与 Codex 历史独立枚举，首次同步按近 10 天、最新 20 条、至少 1 次真实
> 用户发言的统一门槛生成卡片。下文“默认关”仅记录 Phase 2 当时的迁移策略。

> **2026-08-10 契约更正（覆盖下文 0.143 时代的事件枚举结论）**：当前官方
> [Codex Hooks](https://developers.openai.com/codex/hooks) 已包含 `SessionEnd`，
> 但它描述 session/client 关闭（无客户端时还有延迟），不是单轮 turn 完成权威；`Stop`
> 也可在同一 turn 继续前出现。当前官方
> [App Server](https://developers.openai.com/codex/app-server) 提供
> `thread/status/changed`、`turn/started`、`turn/completed` 等结构化运行态，但只对该
> app-server 自己加载/驱动的 thread 权威。Stray 目前让用户直接操作 ttyd 内的 TUI，
> 因此另起 app-server 不能旁路查询这张卡；迁移过去等价于让 Stray 成为 Agent 前端，
> 仍需独立 DD。当前实现把 Hook 当因果证据、rollout 当恢复证据，以同一卡唯一 live
> holder/process + 稳定 TUI prompt 为即时运行态最高证据；`SessionEnd` 仅补充结束事件。
> 当前 [Claude Code Hooks](https://code.claude.com/docs/en/hooks) 同样把
> `SessionStart(source=clear)` 与 `SessionEnd` 定义为会话边界，不能替代 live driver
> 对“此刻是否仍在生成”的观测。下文“Codex 没有 SessionEnd”的文字保留为历史 Spike 记录，
> 不再代表当前版本契约。

---

## 交付状态(2026-07-13,一晚自主实现)

12 commits,303 tests green(基线 225 → +78)。生产代码 +~1600 行(含新模块 + 测试)。

| 块 | 交付 | commit | 验证 |
|---|---|---|---|
| **Phase 0** | `bin/_agent.py` 接缝 + ClaudeAgent;live-state/extract/serve 接线 | 0aa6eef…6e376bc | 纯重构零行为变更;去静默兜底改硬依赖(用户要求) |
| **DD-046** | `bin/_cards.py` 卡身份注册表(card id ⊥ sid);_assemble 反向索引 | 7cb8bb2…42826d1 | 向后兼容(空注册表 = 今天);删卡清 _cards |
| **P1 S1** | CodexAgent 七方法 + which-gated 注册表 + 默认 agent 配置 | fa73737 | 源码+Spike 实证锁进测试 |
| **P1 S2** | `launch_inner` 启动命令构造器 + 卡 agent 字段 | dcc8740 | claude 逐字节 drop-in;codex 命令形状正确 |
| **P1 S3** | live-state `--agent` 分派 + codex hook 追加不覆盖安装计划 | 4ce42b7 | 幂等 merge;codex PermissionRequest→needs_you 端到端 |
| **Phase 2** | `bin/_codex_extract.py` rollout 摄取(默认关) | 5b5b017 | 31 真实 rollout 全解析;apply_patch 抽 edited_files |

### ⚠️ 明确遗留(需用户在场点验,未在夜跑里盲做)

1. **codex 交互式启动**:serve 终端子系统按 sid 键控(holder=`stray-<sid[:8]>`、
   `_TERMINALS[sid]`),而 codex 启动无 sid → 需把终端键控从 sid 改成 card_id。
   这是对**日常 claude 终端**的深度改造,不能离线盲改。`launch_inner` 已就绪,drop-in 即可。
2. **真实 `~/.codex` hook 安装**:`install.sh` 接线 + hook trust,需真跑 codex 确认。
   `merge_codex_hooks` 逻辑+测试已就绪,未碰用户真实 `~/.codex`。
3. **codex 摄取开关**:`STRAY_CODEX_INGEST` 默认关。打开会让 codex 历史涌进看板,
   需用户看着开。
4. ~~`busy_pane_marker` UNVERIFIED~~ **[已验证 2026-07-14]**:真跑 codex 0.144.3 TUI,
   生成中 footer = `◦ Working (5s • esc to interrupt)`,空闲无此文案 —— 与 Claude **完全相同**,
   同一个 pane 探测器(`_holder_generating`)对两个 agent 通用,无需 per-agent。
5. **端到端模型验证**:DeepRouter 已按用户要求删除、转官方,但官方 auth 待
   `codex login`。故"codex 卡显示真实 AI 内容"这一步等用户登录后验。

---

## 0 — Problem

stray 深度绑死的不是 `claude` 这个二进制名,而是 **Claude Code 的四类具体产物**:
CLI flag 面、转录 jsonl 布局、hook 事件契约、TUI 屏幕文案。「模块化」如果只是把
`"claude"` 换成变量,换上 codex 会在四个不同的地方各碎一次。

本 DD 回答三件事:
1. 这四层耦合**到底有多深**(实测清点,纠正此前的估算);
2. codex 的三个未知(会话存储/hook/headless)**核实结论**;
3. 分期方案是否成立,以及**先做 Phase 0 还是先验 codex**。

---

## 1 — 耦合全景图(实测清点)

先纠正一个数:此前估算「~45 处 flag 散落」。实测是 **~12 处进程拉起 + 4 处 headless
契约 + 5 处 `which` 预检**,且**已有天然收拢点**。耦合比想象的浅,但**藏在别处**。

```
                    ┌───────────────────────────────────────────┐
                    │            stray 内核(平台无关)          │
                    │  卡 = session_id · 分带 · 装配 · 看板     │
                    └───────────────────────────────────────────┘
                       ▲            ▲             ▲          ▲
            ①启动/驱动 │   ②转录摄取 │   ③AI打工   │  ④live状态│
                       │            │             │          │
   ┌───────────────────┴──┐ ┌───────┴──────┐ ┌────┴─────┐ ┌──┴──────────────┐
   │ _claude_launch()     │ │ extract.py   │ │summarize │ │ live-hook.sh    │
   │ serve.py:935-941     │ │ ~/.claude/   │ │retranslate│ │ live-state.py   │
   │ ⚑ 已是唯一切换点     │ │ projects/    │ │ 4处 -p    │ │ status_for()    │
   │   (Happy 桥在用)     │ │ <cwd>/<sid>  │ │ ⚑可完全  │ │ :72-96          │
   │                      │ │   .jsonl     │ │   解耦   │ │ ⚑ 契约同构      │
   └──────────────────────┘ └──────────────┘ └──────────┘ └─────────────────┘
                                   ▲                              ▲
                            ┌──────┴───────────────────────────────┐
                            │  ⑤ 隐藏的第五层耦合(此前没盘出)     │
                            │  _holder_generating() serve.py:440-479│
                            │  capture-pane 抓 "esc to interrupt"   │
                            │  ← Claude TUI 的**屏幕文案**          │
                            │  _last_turn_epoch() serve.py:393-433  │
                            │  ← isSidechain / isMeta 字段          │
                            └───────────────────────────────────────┘
```

### ① 启动/驱动层
- **收拢点已存在**:`_claude_launch()`(`serve.py:935-941`)返回 `"happy"|"claude"`,
  Happy 桥就是从这里切的 —— 证明「换 launcher」这条路走得通。
- 交互式拉起 ~8 处:`serve.py:3201/3281-3285/3370/3375/817`、
  `_subcard_api.py:285-292/324-325/663-664`。
  flag 面:`--resume <sid>` · `--session-id <sid>` · `--dangerously-skip-permissions`
  · `--append-system-prompt <ident>` · 位置参数 prompt。
- headless 4 处**契约完全一致**(`summarize.py:556-564`、`retranslate.py:117-124`、
  `serve.py:1921-1925`、`serve.py:4021-4029`):
  `claude --no-session-persistence -p --model <M> --output-format json
   --max-budget-usd <cap> --disallowedTools "..."`,解析 `json["result"]`。
- `shutil.which("claude")` 预检 5 处 —— 与 `_status_refresh.py` 的 provider 自禁用同构。

### ② 转录摄取层
- 定位:`~/.claude/projects/*/<sid>.jsonl`,**glob 兜底不解析 encoded-cwd**
  (`extract.py:299` `glob("*/*.jsonl")`;按 sid 找用 `glob(f"*/{sid}.jsonl")`,
  见 `serve.py:385/1144/1212/1614/1810`)。**session_id ≡ 文件名 stem**(`extract.py:257`)。
- **重要更正**:`extract.py` **并不遍历 `uuid`/`parentUuid` 父链** —— 它顺序
  `apply_record`(`extract.py:156-240`),父链耦合是被高估的。真正的 Claude 特有依赖是:
  | 依赖 | 位置 | 喂给卡的什么 |
  |---|---|---|
  | `tool_use` block(`name`/`input`) | `extract.py:83-97` | `tools_used` |
  | `Write/Edit/NotebookEdit` 的 `input.file_path` | 同上 | **`edited_files`** |
  | `TaskCreate/TaskUpdate` | 同上 | `task_events` |
  | `SendUserFile` | 同上 | `sent_files`(喂 `/api/artifact` 白名单) |
  | `toolUseResult` 存在 → 判定「伪 user 消息」 | `extract.py:172` | `user_message_count` 准确性 |
  | `type=system && subtype=away_summary` | `extract.py:236-240` | `recap` |
  | `isSidechain` / `isMeta` 排除 | `serve.py:393-433` | live 的真实轮次时间戳 |
- 其它读 `~/.claude/` 的点:`~/.claude.json`(folder-trust 探测 `_subcard_api.py:77`、
  登录态 `serve.py:4137`)、`~/.claude/settings.json`(hook 注册)、`~/.claude/CLAUDE.md`、
  `~/.claude/skills|commands`。

### ③ AI 打工层
`summarize.py`(prompt=`prompts/summarize-session.md`)、`retranslate.py`、
`_claude_suggest`、consolidate-tasks。**`--no-session-persistence` 是防自递归的核心**
(`extract.py:117-125` 记载:2026-05-14 因缺它烧掉 $51)。
`_assemble.py` 已无 AI(DD-033),`classify.py` 仅剩解析工具函数。

### ④ live 状态 / hooks 层
- 注册权威点 `install.sh:191-242`(写 `~/.claude/settings.json`):
  `refresh-bg.sh` ← Stop、SessionStart;`live-hook.sh` ← UserPromptSubmit、Notification、SessionEnd。
- 状态机 `status_for()`(`live-state.py:72-96`),**五事件 → 四状态**:

  | Claude hook 事件 | stray 状态 |
  |---|---|
  | `UserPromptSubmit` | `running` |
  | `Stop` | `done_unread` |
  | `SessionStart` | `idle`(不降级 needs_you/done_unread) |
  | `SessionEnd` | `ended` |
  | `Notification` + `notification_type ∈ {permission_prompt, elicitation_dialog}` | **`needs_you`** |

- 消费者唯一:`live_snapshot()`(`serve.py:485-570`),外加 **pane 真相覆盖**与
  transcript-mtime 覆盖 —— 见下面第 ⑤ 层。

### ⑤ 隐藏的第五层耦合(此前 4 层没有盘到,Phase 1 会当场撞上)
`_holder_generating()`(`serve.py:440-479`)**用 `tmux capture-pane` 在屏幕上找
Claude TUI 的 footer 文案 `esc to interrupt`** 来判断「AI 是否真在生成」。
`live_snapshot()` 用它把 quiet 的 `running` 改判成 `needs_you`(`_inferred=pane-waiting`)
—— 这是 stray 注意力分诊准确度的关键补丁,而它**耦合的是 Claude TUI 的像素级文案**。
codex TUI 的 footer 文案不同,这个探测器必须 per-agent 化。**这是 Phase 1 的隐藏工作量。**

而且它**不是可有可无的兜底**。`serve.py:446-448` 的注释记录了一条实测事实:

> *"not every 'blocked on you' moment fires a Notification (verified 2026-06-12 —
> 17-min waits with NO needs_you event), so the hook signal is incomplete"*

即 **Claude 自己的 `Notification` hook 就已经是不完备的信号源**,`needs_you` 的真相
最终来自屏幕。推论很重要:**即便 codex 的 `PermissionRequest` 事件存在且好用,
Phase 3 也仍然需要一个 codex 版的 pane 探测器** —— hook 只是 needs_you 的下界,
不是全集。任何「codex 有 PermissionRequest,所以 ④ 白送」的乐观估计都是错的。

#### [实测 2026-07-09] 探测器有效,但触发门槛漏掉一整类卡(**与 codex 无关的现存 bug**)

对 `tmux -L stray` 上 8 个真实 holder 跑 `capture-pane`,footer 恰好分三类:

| footer 末行 | 含义 | 数量 |
|---|---|---|
| `esc to interrupt` | 正在生成 | 2 |
| **`Enter to confirm · Esc to cancel`** | **正卡在确认框等用户** | **3** |
| `⏵⏵ bypass permissions on (shift+tab to cycle)` | 空闲提示符 | 3 |

文案匹配**仍然有效**。但那 3 个「等你确认」的会话,live 记录是:

```
26339cac  status=idle  event=SessionStart  age=52min
52c74edc  status=idle  event=SessionStart  age=175min
b0fe630b  status=idle  event=SessionStart  age=32min
```

而 `_holder_generating()` **只在 `status == "running"` 时被调用**(`serve.py:587`)。
这些卡从 `SessionStart` 之后再没收到任何 hook(用户还没提交过 prompt,claude 直接
弹了确认框),status 停在 `idle` → **探测器不跑 → 看板显示「闲置」,而它们已经等了
半小时到三小时**。

这是 `needs_you` 分带的一个**现存漏判类**:*启动期卡在对话框、且从未 running 过*的会话。
与 codex 无关,但 Phase 3 抽 `busy_pane_marker()` 时应顺手把触发门槛从
「仅 running」放宽到「running ∪ 长时间 idle 且有 holder」。

`_inferred` 的线上分布(`/api/live`,426 条快照)也印证 hook 信号之弱:
`running-stale: 265`(running 记录超时降级),`pane-waiting: 0`。

---

## 2 — codex 三未知:核实结论

> **2026-07-09 更新**:已装 `codex 0.143.0`(原生二进制,`~/.local/bin/codex`),
> 且 **源码已 clone 到 `~/Code/sandbox/codex`**(openai/codex,`--depth 1`)。
> 下文标注:**[源码]**=读 `codex-rs/` 源码确认(最高置信度);**[实测]**=在 0.143.0 上跑出来的;
> **[遗留]**=0.91.0 会话产物;**[文档]**=官方文档。
>
> ⚠️ **方法论教训**:`grep` 二进制字符串**不能**当作枚举证据——`SessionEnd` 就是这样被误判为
> 「存在」的(实为无关字段 `flush_transcript_tail_on_session_end`)。**以源码枚举为准。**

### 未知 1:会话存储与 resume —— ✅ 可行,但 **id 不可预铸**(命门)

**实证(本机)**:
- 路径 `~/.codex/sessions/YYYY/MM/DD/rollout-<ISO8601>-<uuidv7>.jsonl`
  —— **按日期三级分层,不按 cwd 分层**。29 个文件全部符合。
- 每行 `{"timestamp","type","payload"}`,`type` 四类(实测计数,全 29 个会话):

  | type | 说明 |
  |---|---|
  | `session_meta` | 每文件首行 1 条 |
  | `turn_context` | 每轮的 cwd/model/approval_policy/sandbox_policy |
  | `response_item` | OpenAI Responses item:`function_call`×152 / `function_call_output`×152 / `reasoning`×151 / `message`(user 98, developer 31, assistant 2) / `custom_tool_call`×13 |
  | `event_msg` | UI 事件:`token_count`×376 / `agent_reasoning`×174 / `user_message`×27 / `turn_aborted`×9 / `agent_message`×2 |

- `session_meta.payload` 真实字段:
  `id`(uuidv7)、`timestamp`、`cwd`、`originator`(`codex_cli_rs`)、`cli_version`、
  `source`(`cli`)、`model_provider`、`base_instructions`、
  **`git: {commit_hash, branch, repository_url}`**。
- **无 `uuid`/`parentUuid` 父链**;工具调用↔输出靠 `call_id` 配对。扁平追加日志。
- 用户/助手文本**双写**:`event_msg.user_message.message` / `event_msg.agent_message.message`
  (干净),以及 `response_item.message[role].content[].text`(含 developer 注入噪声)。

**官方(文档)**:
- resume:`codex resume <SESSION_ID>` / `resume --last` / `--all`;headless
  `codex exec resume <id>`;实验入口 `-c experimental_resume="<abs path>"`。
- **`codex fork <id>`** 存在(分叉出新 thread);是否新 id + 拷贝历史 —— *未确证*。
- ❌ **没有 `--session-id`,不能预铸 id**。对标 Claude 的 feature request
  [#13242](https://github.com/openai/codex/issues/13242) / [#15271](https://github.com/openai/codex/issues/15271) / [#17782](https://github.com/openai/codex/issues/17782) **均 OPEN 未实现**。
  也无 env var 暴露当前 sid([#8923](https://github.com/openai/codex/issues/8923) OPEN)。
- 拿 id 的正解:`codex exec --json` 首个事件 `{"type":"thread.started","thread_id":"…"}`;
  交互式则只能靠 **SessionStart hook 的 `.session_id` 回填**。
- 官方明说 **transcript 格式不是稳定接口**。文件名 ≠ 权威 id,权威 id 在 `session_meta.payload.id`。

### 未知 2:hook 体系 —— ✅ **存在,且与 Claude 近乎同构**(此前预判的「最大卡点」被证伪)

**实证(本机 `~/.codex/hooks.json` + `config.toml`)**:
- `[features] hooks = true` 开关;配置形态与 Claude `settings.json` 的
  `matcher` + `hooks[{type:"command",command,timeout}]` **结构一致**。
- 本机配了 6 个事件:`SessionStart`(matcher `startup|resume`)、`UserPromptSubmit`、
  `Stop`、`PreToolUse`、`PostToolUse`、`PostToolUseFailure`。
- hook stdin = JSON。从本机 hook 脚本反推的**实际被消费字段**:
  `.session_id` · `.hook_event_name` · `.source` · `.prompt` · `.tool_name` ·
  `.tool_input.{command,file_path,path,content}` · `.tool_response`。
- `SessionStart` / `UserPromptSubmit` 的 **非空 stdout 会作为 additionalContext 注入模型**
  (本机脚本注释明确记载)—— 与 Claude 同语义,`subcard-context.py` / `resource-context.py`
  的注入机制可原样成立。

**官方(文档 0.13x)** —— 事件集比本机配置更全:
`SessionStart` · `UserPromptSubmit` · `Stop` · `PreToolUse` · `PostToolUse` ·
**`PermissionRequest`(审批弹窗前)** · `PreCompact`/`PostCompact` · `SubagentStart`/`SubagentStop`。
公共 payload:`session_id` · `transcript_path` · `cwd` · `hook_event_name` · `model` ·
`turn_id` · `permission_mode`。

**⚠️ 自我纠正**:本机只配了 6 个事件 ≠ codex 只支持 6 个。据官方文档,
**`PermissionRequest` 即 `needs_you` 的对应物**。因此:

| stray 状态 | Claude 事件 | codex 对应 | 判定 |
|---|---|---|---|
| `running` | UserPromptSubmit | `UserPromptSubmit` | ✅ 直接 |
| `done_unread` | Stop | `Stop` | ✅ 直接 |
| `idle` | SessionStart | `SessionStart`(source=startup/resume) | ✅ 直接 |
| **`needs_you`** | Notification(permission_prompt/elicitation_dialog) | **`PermissionRequest`** | ✅ **[源码]** 存在,payload 含 `tool_name`/`tool_input` |
| `ended` | SessionEnd | **无对应** | ❌ **[源码]** codex 没有 `SessionEnd`,也没有 `Notification` |

**[源码权威] `HookEventName` 枚举**(`codex-rs/protocol/src/protocol.rs:1483-1493`)**恰好 10 个**:
`PreToolUse` `PermissionRequest` `PostToolUse` `PreCompact` `PostCompact`
`SessionStart` `UserPromptSubmit` `SubagentStart` `SubagentStop` `Stop`。

> **⚠️ 更正记录**:本 DD 的 commit `cb6d155` 曾声称「实测 `SessionEnd` 存在」——那是**假阳性**:
> 当时用 `grep` 扫二进制字符串,命中的其实是无关字段 `flush_transcript_tail_on_session_end`。
> **grep 二进制 ≠ 读枚举。** 源码到手后纠正:`SessionEnd` 与 `Notification` **都不存在**。

于是 stray 五事件的真实映射是 **4 有 1 无**:`running`/`done_unread`/`idle`/`needs_you` 均有对应,
只有 **`ended` 无事件可用**。

#### [实测] `ended` 的缺失几乎无害 —— stray 早就不依赖 SessionEnd 了

线上 `cache/live/`(4141 条记录)与 `cache/dashboard.json`(31 张卡)对照:

| 事实 | 数值 |
|---|---|
| `ended` 在 `serve.py` 的**唯一**用途 | `if status == "ended" and age > 3600: continue`(`serve.py:566`)—— 一个**过期墓碑**,不是分带信号 |
| 磁盘上 `status=running` 的记录 | 268 条,其中**只有 2 条属于卡**,266 条是进程早已消失的**僵尸** |
| 这 266 个僵尸收到过 `SessionEnd` 吗 | **没有** —— 它们靠 `running-stale` 超时兜底降级为 `idle` |
| 真正属于卡的 20 条 live 记录 | `ended: 6, idle: 6, done_unread: 5, running: 3` |

**即 Claude 的 `SessionEnd` 本身就不可靠**(进程被 kill / headless 短命会话都不触发),
stray 早已存在超时兜底路径。codex 缺 `SessionEnd`,只是让**所有**会话走这条既有兜底,
而不是新增一条失败路径。**`ended` 从「唯一真缺」降级为「几乎无害」。**

**额外收获**:`Stop` 的 payload 带 `last_assistant_message`(`hooks/src/schema.rs:561-574`),
比 Claude 的 `Stop` 更富 —— `done_unread` 的卡可以直接显示 AI 最后说了什么,不必读转录。

**⚠️ [实测] 新约束:hook trust。** 0.143.0 有 `--dangerously-bypass-hook-trust`
——「Run enabled hooks without requiring persisted hook trust」。即 codex 对 hook 来源
有**持久化信任**机制,stray 写进 `~/.codex/config.toml` 的 hook **首次需要被信任**才会跑。
这是 `install.sh` 的新前置步骤,且与记忆中「trust 对话框挡未信任 repo 的 spawn」是同类坑。

- 兜底通道 `notify = ["prog", ...]`(config.toml):**只有一个事件 `agent-turn-complete`**,
  payload 含 `type/turn-id/thread-id/cwd/input-messages/last-assistant-message`。
  拿不到「会话开始」,不足以驱动四带,只能做 `done_unread` 兜底。
- **深度集成的官方路子**:`codex app-server`(JSON-RPC 2.0,`thread/start`、`turn/start`、
  `turn/interrupt`、`thread/resume`;通知流 `turn/started`、`turn/completed`、`item/*`)。
  这条路能把 ①+④ 一次解决,但架构改动远大于 hook 复用。**本 DD 不选它**(见 §6)。
- ⚠️ 坑:[#17532](https://github.com/openai/codex/issues/17532) —— **仓库级 `.codex/config.toml` 里的 hooks 在交互式会话不触发**。
  stray 必须把 hook 写**全局** `~/.codex/config.toml`(或 `~/.codex/hooks.json`)。

### 未知 3:headless —— ✅ 完备,甚至比 Claude 更好

`codex exec "<task>"`(别名 `codex e`):
- `--json` → JSONL 事件流(`thread.started` / `turn.started` / `item.started|completed` /
  `turn.completed` 带 `usage` token 统计)。
- `--output-last-message <path>` / `-o` → 只要最终消息。
- **`--output-schema <path>`** → 强制最终响应符合 JSON Schema(比 Claude 的
  `--output-format json` + 自行解析更强)。
- **`--ephemeral`** → **不落 rollout**,即 `--no-session-persistence` 的等价物 ✅
  (防自递归的核心能力**存在**)。
- `--sandbox {read-only|workspace-write|danger-full-access}`(`--full-auto` 已废弃);
  `-m/--model`;`--skip-git-repo-check`;`--ignore-user-config`。
- headless 会话默认落同一 `sessions/` 目录且可 resume(除非 `--ephemeral`)。

**其它关键差异**:
- ⚠️ 没有 `--append-system-prompt` **这个 flag**,但**能力存在**:
  `-c developer_instructions='…'`(详见 §2.5「注入系统提示」)。
  [#11117](https://github.com/openai/codex/issues/11117) 要的是 flag,不是能力。
  ~~`experimental_instructions_file`~~ **[源码] 不存在**(全仓无此 key;等价物是
  `model_instructions_file`,且为**替换**语义)。
- `--dangerously-skip-permissions` 的等价物 = **`--dangerously-bypass-approvals-and-sandbox`**
  ([实测] 顶层与 `exec` 均有此 flag)。

---

## 2.5 — Spike 实测结果(2026-07-09,codex 0.143.0 原生二进制)

在**隔离的 `CODEX_HOME`** 里挂探针 hook 真跑了一次 `codex exec --json`。模型调用因
DeepRouter 中转 `503 No available channel` 失败,但**会话生命周期全部走完**,证据充分。

### 🔑 最重要的发现:codex 的 hook payload 是 Claude 的**超集**,字段名逐个对上

```jsonc
// SessionStart(实测原文字段)
{ "session_id": "019f45be-…", "transcript_path": "/…/rollout-….jsonl",
  "cwd": "/…/probe-wd", "hook_event_name": "SessionStart",
  "model": "gpt-5.2-codex", "permission_mode": "bypassPermissions", "source": "startup" }
// UserPromptSubmit 另加: "turn_id", "prompt"
```

- `session_id` / `hook_event_name` / `cwd` —— **正是 `live-state.py:108/74/145` 读的三个字段,同名同义。**
- `permission_mode` 的值都叫 `"bypassPermissions"` —— 与 Claude 措辞一致,**codex 明显有意兼容 CC 的 hook 契约**。
- **`transcript_path` 直接给出 rollout 路径** —— 比 Claude 那边还好:`serve.py` 的
  transcript-mtime override(`serve.py:534-568`)**不再需要 glob 扫目录**。

**推论:④ live 层从「最大卡点」变成「最便宜的一层」。** 本 DD 初稿的判断彻底反转。

### Spike 四问的答案

| # | 问题 | 实测结论 |
|---|---|---|
| 1 | 有无 `--session-id`? | ❌ **没有**(顶层 + exec 均无)。命门确认 |
| 2 | SessionStart 能否拿到 sid?窗口多久? | ✅ **能**。且 hook 在**任何模型调用之前**触发,`thread.started` 是 `--json` 流的第 1 条事件 → **回填窗口≈进程启动瞬间(毫秒级)**,§3 的幽灵卡风险远低于预估 |
| 3 | 有无 `PermissionRequest`? | ✅ 有(`SessionEnd` 亦有);`codex features list` 显示 **`hooks` = stable, 默认 true** |
| 4 | TUI busy 文案? | ⏳ 二进制含 `to interrupt` / `Working` / `Thinking`,但需真跑 TUI 确认 footer 渲染(本次模型不通,未能验) |

### 逐 flag Gap 表(stray 实际用到的 → codex）

| 层 | stray 依赖 | codex 对应 | 判定 |
|---|---|---|---|
| ① | `--resume <sid>` | `codex resume <id>` | ✅ |
| ① | **`--session-id <sid>`(预铸)** | **无** | 🔴 **硬伤** → 延迟绑定(§3) |
| ① | `--dangerously-skip-permissions` | `--dangerously-bypass-approvals-and-sandbox` | ✅ |
| ① | **`--append-system-prompt`** | **`-c developer_instructions='…'`** | ✅ **[源码+实测]** 等价物存在(见下) |
| ① | `--fork-session` | `codex fork` | ✅ |
| ① | (cwd 靠 tmux) | `-C/--cd` | ✅ 更好 |
| ③ | `-p`(print 模式) | `codex exec` | ⚠️ **陷阱:codex 的 `-p` 是 `--profile`** |
| ③ | `--output-format json` | `--json` / `-o` / `--output-schema` | ✅ 更强 |
| ③ | `--no-session-persistence` | `--ephemeral` | ✅ **(真护栏,必须保住)** |
| ③ | `--model` | `-m` | ✅ |
| ③ | ~~`--max-budget-usd`~~ | 无 | 🟢 **不阻塞**,见 §2.6 |
| ③ | **`--disallowedTools`** | **无 flag** | 🟡 用 `-s read-only` 近似,不等价 |
| ② | `~/.claude/projects/*/<sid>.jsonl` | `sessions/YYYY/MM/DD/rollout-<ts>-<sid>.jsonl` | 🟡 但 **hook 给 `transcript_path`,不必扫目录** |
| ② | `tool_use.input.file_path` → `edited_files` | `apply_patch` 的 patch 文本 | 🟢 **[源码]** 4 个前缀正则即可,见 §2.7 |
| ② | `TaskCreate` / `SendUserFile` | `TaskCreate` 无对应；生成图片有 `image_generation_end.saved_path` | 🟡 任务事件退化为空；生成图片可进入 `sent_files` |
| ② | `isSidechain` / `isMeta` 排除 | 无(扁平日志) | ✅ 更简单 |
| ④ | `session_id` / `hook_event_name` / `cwd` | **同名同义** | ✅ **零成本** |
| ④ | `Notification(permission_prompt)` | `PermissionRequest` | ✅ |
| ④ | `SessionEnd` → `ended` | **无对应事件** | 🔴 **唯一真缺**,靠进程消失推断 |
| ④ | — | **hook trust**(`--dangerously-bypass-hook-trust`) | 🟡 新前置 |

### 注入系统提示:有等价物(源码 + 实测双证)

codex 有**四条**指令通道(`codex-rs/core/src/config/mod.rs:3606-3619`):

| 通道 | 最终角色 | 语义 | 怎么设 |
|---|---|---|---|
| `instructions` / `model_instructions_file` | system | **替换**内置 | `-c instructions=…` |
| **`developer_instructions`** | **developer** | **追加(独立消息)** | **`-c developer_instructions='…'`** |
| `AGENTS.md` | **user** | 追加/逐级合并 | 写文件 |
| `collaboration_mode.settings.developer_instructions` | developer | 追加 | ❌ **不可用**(见下) |

- **`-c developer_instructions='…'` 就是 `--append-system-prompt` 的等价物**。key 定义在
  `codex-rs/config/src/config_toml.rs:223`,注入点 `core/src/session/mod.rs:3264-3269`。
  **实测**:注入的 marker 出现在 rollout 的 `response_item / message / role=developer`。
- 曾试的 `-c collaboration_mode.settings.developer_instructions=` **无效**,三重原因(源码):
  `collaboration_mode` 不是合法 TOML key;启动时被硬编码 `developer_instructions: None`
  (`session/mod.rs:628-635`);顶层 `developer_instructions` 走的是另一条独立通道。
- **`AGENTS.md` 进的是 user 角色**(`core/src/context/user_instructions.rs:10`),
  不是 system —— 用它注入子卡身份,语义弱于 developer 通道。**推荐用 `-c developer_instructions=`。**
- 无 CLI flag([#11117](https://github.com/openai/codex/issues/11117) 要的是 flag,不是能力)。

### 2.6 — 预算 flag 缺失:不阻塞(重新评估)

`--max-budget-usd` 是 **per-call 上限**(`summarize.py:554` 注释原文:*"a per-call hard ceiling"*),
分别为 0.50/0.50/0.30/0.20。而 stray 唯一发生过的成本事故(`extract.py:117-125`)是
**1642 次 × $0.03 ≈ $51 的「次数跑飞」** —— 每次都远低于上限,**该 flag 一次都没触发过**。
它防的是单次跑飞,防不住次数跑飞。`_cost_alarm.py` 本就是事后统计(halt *"reported but NOT auto-engaged"*)。

**结论**:codex 无预算 flag 不构成阻塞。但换 agent 时**必须保住真正的两道网**:
① 自递归 marker(`AUTOMATION_PROMPT_MARKERS`,纯 stray 侧,与 agent 无关);
② `--ephemeral`(= `--no-session-persistence`)。**别把它们和预算一起砍掉。**
codex 的 `--json` 流在 `turn.completed` 里给 `usage` token 统计,事后记账仍可做。

### 2.7 — `apply_patch`:解析成本很低(此前高估)

`apply_patch` 是 freeform 工具(lark 语法),arguments **就是 patch 原文**
(`core/src/tools/handlers/apply_patch_spec.rs:9-27`)。文件路径的提取语法极简
(`apply-patch/src/parser.rs:37-45`),只需匹配三个前缀 + 一个重命名前缀:

```
*** Add File: <path>        *** Update File: <path>
*** Delete File: <path>     *** Move to: <newpath>     # 跟在 Update 后 = 重命名
```

**成本 = 4 行正则,不是「extract 层最贵的一块」**(初稿高估)。

⚠️ 但要注意:`apply_patch` **不是唯一写文件通道** —— codex 也能用 shell(`sed`/`cat >`)写文件,
且 `shell.rs:140-144` 会 `intercept_apply_patch` 识别 heredoc 形式的调用。
**不过 Claude 那边同样存在这个盲区**(`Bash` 工具写的文件,`extract.py:196` 也抓不到),
所以 codex 在这点上**不比 Claude 差**。

### ⚠️ 实测到的 schema 演进

0.91.0 → 0.143.0 的 rollout **已经变了**:`session_meta` 新增 `session_id`(与 `id` 并存)、
`thread_source`、`history_mode`、`context_window`;行类型新增 **`world_state`**。
官方「transcript 格式不是稳定接口」不是空话。

> **决定(2026-07-09,用户):暂不做版本探测,先把 0.143 支持好。**
> `CodexTranscript` 按 0.143 的 schema 直写,只做**基本的防御性解析**(未知
> `type` 忽略、缺字段给默认值),不引入多版本分支。`session_meta.cli_version`
> 仅记录、不分派。等真的遇到破坏性变更再谈兼容层 —— 提前做等于为想象中的版本付费。

---

## 3 — 身份:codex 会话 id 如何纳入

> **⚠️ 本节已被 [DD-046](DD-046-card-identity-session-decoupling.md) 取代(2026-07-09,用户设计主张)。**
> 下文的「pending id + 回填改名」方案保留作记录,但**不采纳**——它保留了
> placeholder→real 的改名交接(DD-027 的 bug 引擎)。
> DD-046 的做法更彻底:**卡 id = `card::<uuid4>`,出生即定、永不改变**,agent 会话
> 以有序 `sessions[]` 链绑定上去。于是「codex 不能预铸 sid」这条硬伤**从根上消失**——
> 卡 id 本就与 agent 无关。**DD-046 是本 DD Phase 0 的前置。**

stray 的公理:**卡 id = `card::<session_id>`**(`_assemble.py:251`),session_id 是稳定原子(DD-016)。
好消息:**消费端从不校验 sid 格式**,全程当不透明字符串(仅 glob 文件名 + dict key);
唯一假定 uuid 的是**铸造端**(`str(uuid.uuid4())` → `--session-id`,`serve.py:3261/3346`、
`_subcard_api.py:247`)。

而 codex **不能预铸 sid** —— 这直接冲击 DD-030「创建即公民」(卡在会话产生前就存在)。

**方案:agent 命名空间 + 延迟绑定。**

```
卡 id:  card::<agent>:<agent_session_id>       # 例 card::codex:019bf97d-…
        card::<sid>                             # claude 保持原样(零迁移,见 §5)
```

- 建卡时先铸一个 **stray 本地 id**(`pending::codex:<uuid4>`),卡立即出现在看板(DD-030 不破);
- 启动 codex 时把该 pending id 通过环境变量(如 `STRAY_PENDING_CARD`)传给 holder;
- **`SessionStart` hook 拿到真实 `.session_id` 后回填**,把 `pending::…` 改写成
  `card::codex:<real_sid>`(复用 `_migrate_card_ids.py` 的既有改名机制);
- 窗口期(启动 → 首个 SessionStart hook 落盘)卡处于 `starting` 态,不参与分带。

**风险**:回填失败 = 幽灵卡(记忆 `project_card_lifecycle_fixes` 的老伤:卡消失/重复)。
必须有墓碑与超时清理。这是 Phase 1 最需要设计评审的一块,**不是「加个 flag」**。

---

## 4 — 分阶段可行性判断

| 阶段 | 内容 | 可行性 | 主要风险 |
|---|---|---|---|
| **Phase 0** | 抽 `bin/_agent.py`:`Agent` 接口 + `ClaudeAgent`,把启动/路径/flag/状态映射收进去。**纯重构,零行为变更** | ✅ **成立** | 低。唯一真风险:**接口形状被 claude 的能力集带偏**(见 §7) |
| **Phase 1** | `CodexAgent` 启动/驱动(`which codex` 启停) | ⚠️ **中等**(硬伤已被 DD-046 移除) | ① ~~sid 不可预铸~~ → **DD-046 解耦身份后不再是问题**;仅剩「sid 未回填」的 TTL 墓碑<br>② 无 `--append-system-prompt` → 子卡身份注入(`_subcard_api.py:285-292`)须改走 AGENTS.md,与 DD-039 常驻授权机制冲突需重设计<br>③ **`_holder_generating()` 的 `esc to interrupt` 文案探测失效**(第 ⑤ 层)<br>④ folder-trust 探测(`~/.claude.json`)无 codex 对应物 |
| **Phase 2** | `CodexTranscript` 适配 extract | ⚠️ **中等** | ① 定位:日期分层 → 按 cwd 找会话必须**读每个文件首行** `session_meta.cwd`,O(N) → 需建索引<br>② **`edited_files` 是真成本点**:Claude 有结构化 `Write.input.file_path`;codex 走 `apply_patch` 工具的 `arguments`(patch 文本)→ **必须解析 patch** 才能取文件名<br>③ `task_events`(TaskCreate/Update)仍为 CC 独有；新 Codex 的 `image_generation_end.saved_path` 已可映射为 `sent_files`<br>④ ~~版本探测~~ **不做**(用户决定:先支持 0.143,仅基本防御性解析) |
| **Phase 3** | codex live 状态 | ✅ **比预期好得多**(但非白送) | ① [源码] 四带有对应(含 `PermissionRequest`);**`ended` 无事件但几乎无害**(§2.5 实测:Claude 的 SessionEnd 本就不可靠,已有超时兜底);需版本下限 ≥0.143<br>② **[实测] hook trust**:hook 首次需被信任才跑,`install.sh` 要处理<br>③ #17532:hook 必须装全局,仓库级不触发<br>④ payload 字段名随版本变(官方称 hooks 仍在演进)<br>⑤ **hook 是 needs_you 的下界而非全集**(见第 ⑤ 层的 2026-06-12 实测),仍须写 codex 版 pane 探测器 |

**摄取层的好消息**(降低 Phase 2 估算):`extract.py` 不依赖父链;而 codex 的
`event_msg.user_message` / `event_msg.agent_message` 是比 Claude 的 block 树**更干净**的
文本通道。`turn_context.cwd` 和 `session_meta.git.{branch,repository_url}` 甚至比
Claude 的 encoded-cwd **更适合** stray 的 worktree 归属判断。

**③ AI 打工层的结论:不必动。** 总结器 ≠ 被驱动的 agent。四处 headless 契约可**永远用
claude**;仅当机器上没有 `claude` 时才需要 codex fallback(`codex exec --ephemeral
--output-schema`,能力齐备)。建议 Phase 0 把它抽成独立的 `Summarizer` 接口,与 `Agent`
接口**解耦**,不要合并成一个 God 接口。

---

## 5 — Changes by component(设计意图,非实现)

| 文件 | 变更 |
|---|---|
| `bin/_agent.py`(新) | `Agent` 抽象 + `ClaudeAgent` + 注册表 `default_agents()`,照 `_status_refresh.py:8-24` 的 provider 范式:`match/plan/parse` + `which` 自禁用 + 平台无关引擎 |
| `bin/serve.py:935-941` | `_claude_launch()` → `agent_for(card).launch_argv(...)` |
| `bin/serve.py:440-479` | `_holder_generating()` 的 footer 文案 → `agent.busy_pane_marker()` |
| `bin/serve.py:393-433` | `_last_turn_epoch()` → `agent.transcript.last_turn_epoch()` |
| `bin/extract.py` | `PROJECTS_DIR` glob → `agent.transcript.iter_sessions()`;`apply_record` → per-agent 记录映射 |
| `bin/live-state.py:72-96` | `status_for()` → `agent.status_for(payload)`;`LIVE_DIR` 记录增加 `agent` 字段 |
| `bin/install.sh:191-242` | hook 注册 → 按 `which` 分别写 `~/.claude/settings.json` 与 `~/.codex/config.toml`(**全局,规避 #17532**) |
| `bin/_subcard_api.py:285-292` | `--append-system-prompt` → `agent.inject_identity()`(claude=flag / codex=写 worktree `AGENTS.md`) |
| `bin/_assemble.py:251` | 卡 id → `card::<agent>:<sid>`(见 §3、§6 迁移) |

接口草案(**签名而已,不是实现**):

```python
class Agent:                       # bin/_agent.py
    name: str                      # "claude" | "codex"
    cli: str                       # which() 探测的二进制名
    def available(self) -> bool: ...
    # ① 启动/驱动
    def mint_session_id(self) -> str | None:   # claude→uuid4;codex→None(不可预铸)
    def launch_argv(self, *, sid, resume, prompt, skip_perms) -> list[str]: ...
    def inject_identity(self, worktree: Path, text: str) -> None: ...
    def busy_pane_marker(self) -> str: ...     # ⑤ TUI footer 文案
    # ② 转录
    transcript: Transcript
    # ④ live
    def status_for(self, payload: dict) -> tuple[str | None, str | None]: ...
    def hook_install_plan(self) -> list[HookSpec]: ...
```

`mint_session_id() -> str | None` 这个**返回 None 的可能性**,就是 codex 事实倒逼进
接口的形状。这正是「先验 codex」的价值所在(§7)。

---

## 6 — Migration / Cost / Alternatives

**迁移**:现存卡全部是 claude。为零迁移,`card::<sid>` 保留为 claude 的隐式命名空间,
仅新 agent 带前缀(`card::codex:<sid>`)。若日后要统一,复用 `_migrate_card_ids.py`。

**成本**:Phase 0 纯重构(无 AI、无外部依赖);Phase 1-3 的成本集中在 §4 表中的
四个硬伤,**其中 Phase 1 的 sid 延迟绑定与 Phase 2 的 patch 解析是两个真正的新代码块**。

**Alternatives considered**:
1. **`codex app-server`(JSON-RPC)驱动** —— 官方嵌入路子,能一次解决 ①+④,且拿 id 干净
   (`thread/start` 直接回 id,无需回填；当前版本还提供 thread/turn 状态事件)。**本 DD 不选理由**:
   stray 的交互模型是「人在 ttyd 里
   直接摸 TUI」,app-server 意味着 stray 自己变成前端、重造终端 UI —— 违反宪法
   (不重造 agent supervisor,见记忆 DD-039)。**但值得记一笔:若将来要做无终端的纯看板
   驱动,这是唯一正路。**
2. **只换二进制名** —— 已证伪:会在 ②④⑤ 三处各碎一次。
3. **`notify` 兜底代替 hooks** —— 只有 `agent-turn-complete`,拿不到会话开始,四带塌成两带。
4. **codex 也接管 ③ AI 打工** —— 无必要;`--ephemeral`+`--output-schema` 有能力,但徒增
   成本口径(`_cost_log.py`/`_cost_alarm.py` 全是 claude 口径)与自递归风险面。

---

## 7 — 结论与建议:先做 Phase 0,还是先验 codex?

**建议:先做一个半天的只读 Spike,再做 Phase 0。不要直接开 Phase 0。**

理由是一条具体的、可证伪的技术论断,而非风格偏好:

> Phase 0 的产物是**接口**。接口的形状由「最不像 claude 的那个 agent」决定。
> 如果按 claude 的能力集抽象,几乎必然写出 `mint_session_id() -> str`(总能预铸)、
> `launch_argv(..., append_system_prompt=...)`(总能注入)、`status_for()` 覆盖五事件
> (总有 SessionEnd)。而 codex **这三条全不成立**。那样抽出来的 `_agent.py` 会在
> Phase 1 被推倒重抽 —— 「零风险的纯重构」于是变成两次重构。

Spike 的**唯一目的是锁死接口形状**,只需回答 4 个 yes/no(全部只读、不碰 stray 代码)。
**2026-07-09 已装 0.143.0,当场验掉 2 问:**

| # | 问题 | 结论 |
|---|---|---|
| 1 | 有无 `--session-id`(能否预铸 id)? | ✅ **已验:没有**。顶层与 `exec` 均无 → 延迟绑定方案(§3)是**必须**,不是备选。`--ephemeral`/`--json`/`--output-schema`/`-o`/`resume`/`fork` 全部确证存在 |
| 3 | 有无 `PermissionRequest` 事件? | ✅ **已验:有**(源码枚举确认)→ `needs_you` 不死,**codex 不会退化成「弱卡」**。但 `SessionEnd` **确认不存在**(`ended` 缺) |
| 2 | `SessionStart` hook 能否拿到 `.session_id`?**回填窗口多久?** | ✅ **已验:能**,且 hook 早于任何模型调用 → 窗口≈毫秒级(详见 §2.5) |
| 4 | `capture-pane` 抓 codex TUI「正在生成」的稳定文案是什么? | ⏳ **仍待验**(需真跑 TUI;只影响第 ⑤ 层工作量,**不影响接口形状**) |

Q3 的肯定答复移除了本 DD 最大的**存亡性**风险:此前若无审批事件,codex 只能做「弱卡」
(无 `needs_you` 分带),那就该重新评估整件事是否值得做——因为 stray 的差异化**就是注意力
分诊**,一个不能分诊的 agent 接进来,卡是卡,但不是 stray 的卡。**现在这条路是通的。**

Q2 的肯定答复把 §3 的幽灵卡风险从「设计难点」降为「工程细节」。

**结论更新(2026-07-09):Spike 的三个影响接口形状的问题(Q1/Q2/Q3)已全部有答案,
接口形状已锁死。** Q4 只影响 Phase 1/3 的工作量,可边做边验。
Phase 0 接口的两条硬约束来自实测:

- `mint_session_id() -> str | None` —— codex 返回 `None`(不可预铸),sid 由 SessionStart 回填;
- `inject_identity(worktree, text)` —— claude 用 flag,codex 写 `AGENTS.md`,**不能假定有 flag**。

**但 Phase 0 之前还有一步:[DD-046](DD-046-card-identity-session-decoupling.md)。**
把卡 id 与会话 id 解耦(`card::<uuid4>` + 有序 `sessions[]` 链)之后,
「codex 不能预铸 sid」这条硬伤从根上消失,`None` 分支才有落脚点。
**推荐顺序:DD-046 → Phase 0 → Phase 1 → Phase 3(live)→ Phase 2(extract)。**

**阶段顺序也随实测更新**:④ 因 payload 同名同义(§2.5)已成**最便宜**的一层,
而 ② 因 patch 解析 + schema 演进成为**最贵**的一层。故推荐:
**Phase 0 → Phase 1 → Phase 3(live)→ Phase 2(extract)**,与初稿一致但理由更硬。
另需为 ③ 的 `--max-budget-usd` 缺失单独设计成本护栏(见 §2.5 Gap 表),
否则 codex 接手 headless 打工时,DD-004 的熔断只剩事后告警、没有事前上限。

**Phase 0 本身的价值独立成立**(它让 Happy 桥、未来任何 agent、以及 ⑤ 的文案耦合都收口),
所以推荐顺序:**Spike(半天,只读) → Phase 0(纯重构) → Phase 1 → Phase 3 → Phase 2**。

注意末两阶顺序与原提案相反:**Phase 3(live)应先于 Phase 2(extract)**。因为
hook 契约同构、改动小、且直接产出用户可见价值(codex 卡能进四带);而 extract 适配
要啃 patch 解析与索引,收益只是卡面更丰满。**先让 codex 的卡「活」起来,再让它「丰满」。**

---

## 附:证据清单

- 本机实证:`~/.codex/sessions/2026/01/26/rollout-2026-01-26T16-48-25-019bf97d-…jsonl`(29 个会话);
  `~/.codex/hooks.json`;`~/.codex/config.toml`(`[features] hooks = true`);
  `@openai/codex@0.91.0`(vendor 二进制已被清空,故未能跑 `--help`)。
- 官方文档:[Hooks](https://developers.openai.com/codex/hooks)、
  [Non-interactive](https://developers.openai.com/codex/noninteractive)、
  [CLI reference](https://developers.openai.com/codex/cli/reference)、
  [Config reference](https://developers.openai.com/codex/config-reference)、
  [App Server](https://developers.openai.com/codex/app-server)
- Issues:[#13242](https://github.com/openai/codex/issues/13242)(`--session-id` 未实现)、
  [#11117](https://github.com/openai/codex/issues/11117)(`--append-system-prompt` 未实现)、
  [#17532](https://github.com/openai/codex/issues/17532)(仓库级 hooks 不触发)、
  [#4433](https://github.com/openai/codex/issues/4433)(`experimental_instructions_file` 是替换非追加)、
  [#4005](https://github.com/openai/codex/issues/4005)(notify payload)
