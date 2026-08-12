# DD-043:CR/MR 评论自动评审 —— 评论一到,修法已就绪

**Status**: Design 定稿(grill 收敛 2026-06-24,待实现)
**Author**: Claude (with user)
**相关**: DD-021/035(外部资源采集 + 实查)、DD-025/031(子卡 spawn + 合并闭环)、
[DD-059](DD-059-card-and-agent-lifecycle.md)（注意力/Workbench）、resource-context.py（本卡资源喂 Agent）

## Why / 价值

AI 时代代码评审又多又快:用户开一个 MR,一堆(常是 AI 的)评论涌来,**不得不修,
修完还有下一轮**。而**大多数评论与修复方法都非常明确**,用户其实只是在一条 session 里
**无意义地重复**「看到评论 → 贴给 agent → 让它确认对错 + 修 → 下一轮」。

stray 已能遍历 MR 并实查状态(DD-035),`a1 repo mr comment list/resolve` 可拉评论、标已解决。
把这段重复劳动从用户身上摘掉,正是 stray 该吃的场景:**注意力分诊 + 厚 AI**。

## 命题边界(为什么这不是"重造 agent")

DD-039 否决过「看门狗/自动续跑」(那是 agent supervisor)。本功能**不是**:它是
**事件触发的、一次性的、有界的**自动化 ——「评论到 → 分析 → 要么自动收口、要么转人确认」,
干完即停,不是续跑循环。与现有 summarize/suggest「在事件上自动跑 AI」同类。

唯一往「替你执行」挪了一格的是:**明确轮自动 push**。这一格用**结构性 git 铁律**兜住
(见护栏),且**可配置**(默认 AI 自判,用户可改回总是确认)。用户是 maintainer、是自己的仓,
这个权用户拍。

## 形态(grill 定稿)

把它理解成:**一个由 MR 新评论自动触发、挂在该 MR 外部资源上的"评审会话"**。
底层复用子卡机制(自己的 worktree + 会话 + 合并闭环),但:

- **不是子卡、不进子卡栏**:打 `kind=cr-review` 标签,子卡栏过滤掉;入口在那条 MR 资源行
  («🔧 N 条评论 · 修法待确认 →»)+ 警报走分带(见下)。
- **一次性、可恢复、静息零内存**:headless 跑完分析就退出,会话只是磁盘上一条 jsonl
  (修复方案都在里头),随时 `claude --resume` 恢复(打开才现起 tmux+ttyd,关掉回收)。
  **per-MR 单位,但内存只跟"并发"挂钩,不跟 MR 总数**(限并发 + worktree 短命)。
- **耐久跨轮**:per-MR 会话持久,round 2 的新评论 resume 上一轮那条会话(它记得自己上轮改了啥)。

## 主流程

```
轮询(复用 DD-035 resource poll)发现某 MR 有【新的、未 resolve 的】评论
  └─ 且 MR.author == 当前用户(只动自己的 MR,见 范围)
      └─ 排队(串行/小并发,复用 _merge 队列)→ spawn headless 评审会话
          (强模型,worktree 在 MR.sourceBranch)
          ① 只读分析:读 a1 repo mr diff + comment list + 分支代码,
             逐条给「明确度 / 对不对 / 要不要改 / 怎么改」
          ② 整轮判定(all-or-gate):
             ├─ 全部明确 → 自动:修 + push(铁律见下)+ a1 comment resolve
             │             + 合并回挂载卡分支 + 事后在分带补一条「已自动处理 N 条 →」
             └─ 任一条不明确 → 转人确认:把卡顶到「等你」,
                              驾驶舱展开处给紧凑提案摘要 + [确认并推送] 按钮
                              (想细看/调整才点开会话)→ 确认后同上收口
```

## 关键决议(逐条 grill 结论)

1. **分析跑在新 headless 会话,不 resume 原会话**:single-driver(不给 append-only 链接第二个
   驱动)、真异步(不污染原会话)、上下文够(要的是 diff+评论+代码,不是聊天历史)。
2. **整轮 all-or-gate**:任一条评论够不上「明确」→ 整轮转人确认。不拆条(拆条会一轮推两次、
   状态机翻倍、半套改动先上去,又乱又险)。
3. **警报走分带,不埋资源面板**:资源面板在 webterminal 右侧,埋在那里 = 还得挨个开卡才发现,
   违背「别让我盯着」。所以**卡顶到「等你」**(有疑轮)/「已自动处理」事后通知(明确轮);
   资源行只作归属 + 深入入口。
4. **驾驶舱内一键确认**:卡片展开给紧凑提案摘要 +「确认并推送」,明确的扫一眼即可收口,
   不必开终端;开会话是「想调整」的逃生舱。
5. **范围 = 全量自动,但只对 `MR.author == 你` 的 MR**:别人的 MR 哪怕挂在卡上,顶多被动提示
   「有新评论」,绝不自动动手(不是你的分支、可能没写权限)。
6. **强模型**:修复用 Sonnet 这档(可配 opus),**不用 haiku**(haiku 留给总结)。

## 护栏(自动 push 的结构性铁律)

启发式红线(数行数/敏感文件)**砍掉**,只留两条 git 层铁律 —— 风险已足够小:

1. **绝不 force-push**:worker 只 `git push`(无 `-f`/`--force-with-lease`),**只追加 commit**,
   不 amend/rebase 已推送提交。→ 任何一轮不满意都能 `git revert` 干净回滚(回滚也不需 force,自洽)。
2. **只能 push 到 MR.sourceBranch**:push 前**校验 HEAD == sourceBranch**,只推那一条 ref,
   绝不碰 target/保护分支。服务端因保护/权限拒绝 → **转人确认**,绝不改 force 重试。
3. 配套:**完整审计痕迹**(会话 + 提案记录都在,事后可追);**事后分带通知**(明确轮你没把闸,
   但一定看得到它干了啥,不满意能 revert)。

## 配置页(全局 + 可按卡覆盖)

- `评论处理 = 总是两步确认 | AI 自判(默认) | 关闭`
- `修复模型 = sonnet(默认) | opus | …`
- `总开关`(默认?——见 开放问题)
- (砍掉了阈值类红线,故无 X 行配置)

## 复用 / 新增

- **复用**:DD-035 resource poll + `_status_refresh` + a1(新增 `a1 repo mr comment list/resolve/diff`)、
  DD-025 `_spawn_subcard`(加 `kind=cr-review`,子卡栏过滤)、DD-031 `_merge`(目标=MR 源分支)、
  今日的 fork-base 修复、resource-context.py、分带/resource_events、webterminal reaper。
- **新增**:
  - `cr-review-jobs.json` 状态机(per-MR:detected/analyzing/proposed/auto-shipped/awaiting-confirm/
    fixing/done,存评论快照 + 提案 + 会话 sid + worktree)。
  - 评论检测器(diff `a1 comment list` 结果 vs 上次快照 → 新的未 resolve 评论)。
  - 评审会话种子(只读分析 + 整轮判定 + 收口指令,含 push 铁律 + auto-resolve)。
  - 分带新 kind(cr-review 待确认 / 已自动处理)+ 卡片提案摘要 UI + 确认按钮。
  - 配置页 + `/api/config` 落盘。

## 开放问题(实现期定)

- 评审会话的 worktree 与原卡 worktree 同分支冲突时的处理(临时 fork → FF 合并回,或原 worktree 已清则直接 checkout)。
- 默认总开关 on/off(个人工具倾向默认 on;若再开源需重估默认安全性)。
- "明确度"判据的 prompt 工程(什么算"值得人决策":设计/架构取舍、与 reviewer 相左、意图含糊)。
- 成本/节流:全量自动 + 强模型的花费上限与并发上限取值。
- round 检测延迟 = poll 间隔(10 min),是否够快。

## 实现切片(建议)

1. 检测 + job 状态机 + 种子(只读分析 → 写提案,先不自动 push,全部转人确认)——把"分析→提案→分带→确认"闭环跑通。
2. 自动收口(整轮判定 + push 铁律 + auto-resolve + 合并回 + 事后通知)。
3. 配置页 + per-卡覆盖 + 模型选择。
4. UI 打磨(提案摘要、资源行入口、子卡栏过滤)。
