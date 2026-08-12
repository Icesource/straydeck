---
name: stray-subcard
description: >
  One-shot delegation: spin the CURRENT conversation's small task off into a
  single stray sub-card (own worktree + session + card), seeded with enough
  context to run independently — freeing this main session immediately.
  Activate on /stray-subcard <task>, or phrases like "拆个子卡去修这个,别占
  主卡" / "这个小问题开张子卡去搞" / "delegate this to a sub-card". The
  EXPLICIT invocation with a task IS the user's confirmation — spawn at once,
  no extra confirm round (unlike stray-subcards, which drafts a multi-item
  split and waits for approval). Do NOT use the built-in Task tool / background
  agents as a substitute — those are invisible to the stray dashboard.
---

# stray-subcard — 把当前对话里的一件事,一次性委派给一张子卡

## 核心差异(vs `stray-subcards`)

| | stray-subcard(本 skill) | stray-subcards |
|---|---|---|
| 场景 | 对话中冒出的**单件**活,主卡不想久占 | 梳理出 **N 件**独立事项,fan out 并行 |
| 确认 | **spawn 即确认**(用户带任务调用 = 同意派出去) | 先列切法,等用户点头才 spawn |
| 产出 | 1 张子卡,立刻回到主线 | N 张子卡 |

⚠️ **「spawn 即确认」只针对「派不派」这一步**;子卡**自己**该不该写码,默认是
**设计先行、等用户在子卡终端确认后再实现**(见下「工作姿态」)。别把「调用即确认」
误解成「让子卡立刻哗哗哗写代码」—— 那是两件事。

## 工作流

1. **写种子任务(这是本 skill 的全部价值)** —— 子卡看不到本对话,种子必须自包含:
   - 一两句背景:这是什么系统/仓库,问题出现在哪;
   - 问题陈述:症状原话、报错原文(有就带上)、复现方式;
   - 指路:相关文件路径、函数名、相关的近期提交/设计文档;
   - 已知信息:本对话里已经排查到/排除了什么(别让子卡重走弯路);
   - 验收标准:什么算修好(测试绿、行为 X);
   - **工作姿态(默认设计先行,除非 trivial 机械改)**:种子里**必须**写明 ——
     「先出**极简**设计稿(≤1 屏:方案要点 + 你推荐哪个 + 取舍),在你自己的终端里
     向用户呈现并**等用户确认后再写码**;不要一上来就哗哗哗实现」。**例外**:纯
     机械的小修(改个判据、删段死代码)可直接做,种子里注明「这是 trivial,直接修」。
   - **减负要求(重要,2026-06-12 用户原则:并发高了人会累)**:种子里写明 ——
     「设计稿要**让用户 5 秒能拍板**:别铺长文,给『问题 / 选项 A·B / 我推荐 X 因为…』;
     只在**真正有歧义或不可逆**的岔路才停下来问,其余自己往前走,**不要用『我要不要
     继续?』这类 checkpoint 反复打断用户**」。
   - 收尾要求:**把工作 commit 掉**(未提交的改动无法走合并闭环),如适用跑全套测试。
2. **spawn 一张**(Bash 工具,在工作所属 repo 目录下):
   `stray spawn "<种子任务>" --name <短slug>`
   (它用 `$CLAUDE_CODE_SESSION_ID` 当父卡;一次调用只开一张。)
   如果用户明确说这张卡负责独立推进已有 MR/源分支,使用
   `--branch-owner <源分支> [--remote origin]`;不要仅凭 MR 号或任务文字猜分支。
3. **报告并退出**:告诉用户卡名 + 已开跑,然后**立刻回到主线话题**。不轮询、
   不跟进 —— 用户从驾驶舱(http://127.0.0.1:9876/)看进展、按需 `stray subtasks` 拉摘要。
4. 默认子卡干完后在驾驶舱合并/落地。`--branch-owner` 子卡则自行把 HEAD
   push 到获准的精确远端分支,不再走合回主卡流程。

## 规则

- args 为空 → 问一句「要委派哪件事?」,不要猜。
- 一次调用 = 一张卡。用户一句话里有多件事 → 建议改用 /stray-subcards 拆分流程。
- 种子里**不要**塞整段对话原文 —— 提炼成上面的结构化要点(子卡上下文宝贵)。
- spawn 失败(serve 没起 / 不在 git 仓库 / 无 tmux)→ 把错误和修复提示带给用户。
- 绝不用内置 Task 工具 / `claude agents` 代替 —— 那些对 stray 不可见,不是子卡。
