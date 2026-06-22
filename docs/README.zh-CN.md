<div align="center">

<img src="assets/hero.gif" alt="claude-stray：把 Claude Code 会话摆成一块看板，按谁在等你排序；点开卡片看总结和资源，再在内嵌终端里接回一条会话" width="840" />

### 并行 Claude Code 会话的注意力驾驶舱

[![Stars](https://img.shields.io/github/stars/Icesource/claude-stray?style=flat&logo=github&color=ff8a3d)](https://github.com/Icesource/claude-stray/stargazers)
[![License](https://img.shields.io/github/license/Icesource/claude-stray?style=flat)](../LICENSE)
[![Platform](https://img.shields.io/badge/macOS-555?style=flat&logo=apple)](#安装)
[![Requires Claude Code](https://img.shields.io/badge/requires-Claude%20Code-555?style=flat)](https://claude.com/code)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/RcfCabvy2K)

**别让自己迷失在海量的 Claude Code 会话和上下文里。**<br />
claude-stray 把它们放进同一块看板，按"谁在等你"排序——每条会话都有 AI 总结。

[**安装**](#安装) &nbsp;&bull;&nbsp; [工作原理](#工作原理) &nbsp;&bull;&nbsp; [Discord](https://discord.gg/RcfCabvy2K) &nbsp;&bull;&nbsp; [Changelog](../CHANGELOG.md) &nbsp;&bull;&nbsp; [English](../README.md)

</div>

## 安装

```bash
curl -fsSL https://raw.githubusercontent.com/Icesource/claude-stray/main/install.sh | bash
```

然后运行 `stray --serve`，打开 `http://127.0.0.1:9876/`。无需登录。除了写总结时调用 Anthropic，数据都不出你的电脑。

安装脚本是纯 shell，不经过 Claude。它会克隆到 `~/.claude-stray/`，装上 `stray` CLI、`/stray` 命令，以及让看板保持新鲜的 hooks。想先读一眼：[`install.sh`](../install.sh)。

> **依赖：** **macOS**，以及安装并登录好的 **[Claude Code](https://claude.com/code) CLI**（Pro/Max 订阅就行，不用单独的 API key）。还要 Python 3.9+（macOS 自带）。**`tmux` 和 `ttyd`** 驱动卡片内嵌终端和子卡——没装的话，安装脚本会检测到并问你要不要顺手帮你装上。

## 它有什么不一样

- **它做分诊，不只是列清单。** 每条会话实时落进注意力分带，数据直接来自 Claude Code 的 hooks。卡在你这里等决定的那条会排到最前面，还带着要你拍板的那个问题。不用再一个个翻终端窗口。
- **进展交给 AI 记。** 每条会话结束都会在卡片上留下一份 AI 总结：进展、任务、卡点、下一步。关掉终端，下次回来上下文还在。
- **它顺手收集每个任务碰过的东西。** 一条会话产出的 MR、PR、ISSUE、CR、发布单，会自动挂到对应卡片上，还带实时状态（开着 / 已合 / 已关）——一个任务的全部足迹收在一处，不用到处找。
- **原地就能接着干。** 用 `claude --resume` 在卡片里直接打开这条会话的终端——在卡片里干，还是回自己的终端干，随你。
- **一个任务拆成子卡。** 简洁高效的父子卡（Agent）协作：每张子卡各自一个 git worktree，互不踩脚，做完一键合并回来。
- **现在做不了的，先挂起。** 卡在外部限制（等评审、封网）的卡可以挂起——从「等你」请走、不抢注意力，到你设定的时间自动醒。
- **还有一只会念诗的小黑猫。** 驾驶舱角落蹲着一只走动的像素猫，气泡里轮播 AI 提示，偶尔来一句诗。工具也可以有点性格。

*越来越多的活交给并行的 agent 去跑，真正的瓶颈就越来越不是代码，而是注意力。*

## 它不是 orchestrator

这个问题旁边已经有两类工具，claude-stray 哪个都不是，它在两者之上。

| | **Agent View**（官方内置） | **Orchestrators**（[Superset](https://github.com/superset-sh/superset)、[Conductor](https://conductor.build)、[Crystal](https://github.com/stravu/crystal)、[Claude Squad](https://github.com/smtg-ai/claude-squad)） | **claude-stray** |
|---|---|---|---|
| 干什么 | 盯一条会话里的 agent | 拉起并运行一堆 agent | 读你已经在跑的会话 |
| 你在哪干活 | 会话里 | 它里面 | 你自己的终端，或直接在卡片里 |
| 跨所有会话 | — | 列一个按任务的清单 | 注意力分带 + AI 记忆 |
| 生态 | — | — | 收集每个任务碰过的 MR、ISSUE、CR、发布单 |

要拉起一堆 agent，用 orchestrator；要在你已经有的一堆会话里保持清醒，用 claude-stray。两者一起用也没问题。

## 工作原理

Claude Code 写到 `~/.claude/projects/` 的会话，会过一条小链路：**extract**（读新增的字节）→ **summarize**（一次 AI 总结：进展、任务、资源、下一步）→ **classify**（排版成看板）→ **serve**（驾驶舱，状态由 hooks 实时驱动）。设计笔记见 [ARCHITECTURE.md](ARCHITECTURE.md)。

首次启动会把你**近 10 天**的会话总结成卡片，带实时进度条，大概一两分钟。Pro/Max 计划下用的是你订阅里的 Haiku 额度（不另计费）；用 API key 的话几条会话大约 **$0.3 到 $0.5**。之后它会随着你结束会话自动更新。

<details>
<summary><b>日常用法</b></summary>

日常其实只有一条命令：

```bash
stray --serve
```

它打开看板，并在后台随着你结束会话自动保持新鲜——这就够了。在 Claude Code 里输入 `/stray` 也能把看板直接渲染进对话。

剩下的都是偶尔才用的：

```bash
stray --serve --lan        # 让同一 wifi 下的其他设备也能访问看板
stray --cost [月份]        # 成本明细
stray --diagnose [SID]     # 某条会话为什么不显示
stray --pause "原因"       # 暂停 / 恢复后台 AI
stray --weekly-report      # 上周回顾
stray --help               # 全部参数
```
</details>

<details>
<summary><b>用手机或另一台电脑访问</b></summary>

`stray --serve --lan` 会让看板在同一 wifi 下的任意设备上都能访问——你的手机、iPad、或另一台电脑。手机会得到一个适配触屏的视图（在 `/m`）；电脑上直接打开命令行打印出的 `http://<你的mac>:9876/...` 地址就是完整看板。

在上面你可以看谁在等你、回一句、或起一张子卡——不用再回到 Mac 跟前。它有 token 校验，且只在同一局域网内（绝不向公网穿透）。详见 [MULTI-DEVICE.md](MULTI-DEVICE.md)。
</details>

<details>
<summary><b>成本</b></summary>

费用**很低**。一切都用便宜的 **Haiku-4.5** 模型，而且只在会话结束、或定时任务触发时才跑——绝不是每敲一下都调。

- **Pro/Max 计划：** 只是用掉你订阅里一点点 Haiku 额度——不另计费，基本不用考虑。
- **API key 用户：** 是真金白银，但很小。`stray --cost` 会实时打印逐项的费率明细，让你清清楚楚看到花了多少、把控成本。

用 API key 计价时，大致是这样：

| 任务 | 何时 | API key 每次成本 |
|---|---|---|
| 单会话总结 | 每条会话结束 | ~$0.04 |
| 跨会话分类 | 活跃时约每天 5 次 | ~$0.17 |
| 下一句建议 | 你问某张卡时 | ~$0.02 |
| 周报 | 周五中午 | $0.10–$0.50 |

分类有冷却，没变化的会话会跳过，每次调用都在每日预算上限之内。
</details>

<details>
<summary><b>手动安装 · 排错</b></summary>

```bash
# 手动安装
git clone https://github.com/Icesource/claude-stray.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # 可选:让 Claude Code 能直接回答"我这周在做什么"
```

**可选依赖：** `ttyd` 驱动卡片里的内嵌终端（`brew install ttyd`）；`tmux` 是子卡（并行 git worktree 任务）的必需项，也让终端在页面刷新后不丢。没有它们也能浏览所有卡片。

**排错。**
- *看板是空的，或同步失败：* 多半是 `claude` 没登录（试试 `claude -p hi`），然后 `stray --refresh`。
- *某张卡没更新：* 运行 `bash bin/install.sh` 重装 hooks。
- *某条会话不显示：* `stray --diagnose <sid>` 会走一遍流水线，告诉你哪一步丢了。
- *刷新后终端黑屏：* 装 `tmux`。

更多见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

**卸载。** `bash bin/uninstall.sh` 会移除命令、CLI、skill 和 hook 条目（会先备份你的 settings）。你的仓库、缓存、transcript 都保留。加 `--purge` 连这些一起清（会先问你）。
</details>

## 许可

MIT，见 [LICENSE](../LICENSE)。架在 Claude Code 之上，与 Anthropic 无隶属关系。
