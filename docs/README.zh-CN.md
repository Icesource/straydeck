# claude-stray

**并行 Claude Code 会话的注意力驾驶舱。**
十个 agent 同时在跑,哪个正等你拍板?AI Coding 多任务并行的时代,别让你的活、和你的注意力,走丢(stray)。

![claude-stray —— 把 Claude Code 会话摆成分诊看板,点开卡片看详情和资源,再在内嵌终端里 resume 一条会话](assets/hero.gif)

claude-stray 读取你**本来就在跑**的 Claude Code 会话,摆成一块实时看板,按注意力排序 —— **等你 → 跑着 → 闲置 → 完成**。AI 给每条会话维护一份持续更新的总结,顺手收集它产出的 MR / ISSUE,还能让你在内嵌终端里直接接回任意一条会话。一眼,就知道该看哪。

```bash
curl -fsSL https://raw.githubusercontent.com/Icesource/claude-stray/main/install.sh | bash
```

之后 `stray --serve` → `http://127.0.0.1:9876/`。无需登录。除了生成总结时调 Anthropic,数据不出你的机器。

[English](../README.md) · [架构](ARCHITECTURE.md) · [Roadmap](ROADMAP.md) · [Changelog](../CHANGELOG.md)

## 凭什么不一样

- **是分诊,不是待办列表。** 每条会话实时落进注意力分带(直接吃 Claude Code 的 hooks)。卡在**你这儿**等决定的那条会浮到最上面,还带着具体的问题。你不用再翻"刚才那条是哪个窗口来着"。
- **每条会话都有记忆。** 每张卡带一份活的 AI 总结 —— 进展、任务、卡点、下一步 —— 外加它碰过的每个 MR / PR / ISSUE。关掉终端,上下文不蒸发。
- **原地接着干。** 在卡片里直接开这条会话的终端(`claude --resume`,不弹新窗口)。或者把一个任务**拆成并行子卡** —— 各自独立 git worktree —— 干完一键合并回来。

## 它不是 orchestrator

这问题旁边已经有两类东西,claude-stray 哪个都不是 —— 它在它们**之上**。

| | **Agent View**(官方内置) | **Orchestrators**（[Superset](https://github.com/superset-sh/superset)、[Conductor](https://conductor.build)、[Crystal](https://github.com/stravu/crystal)、[Claude Squad](https://github.com/smtg-ai/claude-squad)） | **claude-stray** |
|---|---|---|---|
| 干什么 | 盯**单条**会话里的 agent | **拉起并运行**一堆 agent | **读**你已经在跑的会话 |
| 你在哪干活 | 会话里 | 它里面 | 你自己的终端,照旧 |
| 跨所有会话 | — | 按任务列个清单 | **注意力分带 + AI 记忆** |
| 生态 | — | — | **自动采集 MR / ISSUE / CR / 发布单** |

要*拉起* agent 大军,用 orchestrator;要在你**已经**有的一堆会话里保持头脑清醒,用 claude-stray —— 两者并存无碍。

<details>
<summary><b>安装 & 首次运行</b></summary>

安装脚本是纯 shell,不经过 Claude。它克隆到 `~/.claude-stray/`,装上 `/stray` 斜杠命令、`stray` CLI,以及让看板保持新鲜的 hooks。想先读一眼:[`install.sh`](../install.sh)。

```bash
# 手动 / 完全透明
git clone https://github.com/Icesource/claude-stray.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # 可选:让 Claude Code 直接答"我这周在做什么"
```

**依赖：** Python 3.9+、登录好的 `claude` CLI(Pro/Max 订阅即可,不用单独 API key)、macOS 或 Linux(Windows 走 WSL)。
**可选：** `ttyd` 装内嵌终端(`brew install ttyd`)、`tmux` 让终端刷新后不丢。没有它们也能浏览所有卡片。

**首次启动**会跑一次后台同步(约 1–2 分钟,用一点 Haiku —— 几条会话大概 **$0.3–0.5**,历史很多会更高)。还没有会话?看板会先放一组示例卡,让你看清它长什么样。之后全自动:每结束一条会话,对应卡片就更新。
</details>

<details>
<summary><b>日常用法</b></summary>

```bash
stray --serve              # 看板(最常用)
stray --serve --lan        # 同 wifi 下手机也能看 → /m
stray --backfill           # 总结全部历史,不只近 48h
stray --cost [月份]        # 成本明细
stray --diagnose [SID]     # "为什么会话 X 不显示?"
stray --pause "原因"       # 暂停 / 恢复后台 AI
stray --weekly-report      # 上周回顾
stray --help               # 全部参数
```

在 Claude Code 里 `/stray` 把看板渲染进对话。看板右上角 ⟳ 是日常的"立即刷新"。

**手机上：** `stray --serve --lan` 在 `/m` 开一个移动分诊视图 —— 在同 wifi 的手机/iPad 上瞄一眼谁在等你、回一句、或起一张子卡。Token 校验、仅限同局域网(绝不穿透)。详见 [MULTI-DEVICE.md](MULTI-DEVICE.md)。
</details>

<details>
<summary><b>成本</b></summary>

天生懒 —— 只在会话结束或定时 tick 时才调 API。Haiku-4.5 上的典型成本:

| 任务 | 何时 | 每次成本 |
|---|---|---|
| 单会话总结 | 每条会话结束 | ~$0.04 |
| 跨会话分类 | 活跃时约 5 次/天 | ~$0.17 |
| 下一句建议 | 你问某张卡时 | ~$0.02 |
| 周报 | 周五中午 | $0.10–$0.50 |

护栏:分类有冷却、没变的会话跳过、每次调用都在每日预算上限内。`stray --cost` 实时看。
</details>

<details>
<summary><b>工作原理 · 排错 · 卸载</b></summary>

**流水线。** Claude Code 写到 `~/.claude/projects/` 的会话,过一条懒加载链:**extract**(读新增字节)→ **summarize**(一次 AI 总结 → 进展/任务/资源/下一步)→ **classify**(排版成看板)→ **serve**(驾驶舱 + 经 hooks 的实时状态)。设计笔记见 [ARCHITECTURE.md](ARCHITECTURE.md)。

**排错。**
- *看板空 / 同步失败* —— 多半是 `claude` 没登录(`claude -p hi`),然后 `stray --refresh`。
- *某张卡没更新* —— `bash bin/install.sh` 安全重装 hooks。
- *会话不显示* —— `stray --diagnose <sid>` 走一遍流水线,告诉你哪步丢的。
- *刷新后终端黑屏* —— `brew install tmux`。

更多见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

**卸载。** `bash bin/uninstall.sh` 移除命令、CLI、skill 和 hook 条目(settings 先备份);你的仓库、缓存、transcript 都留着。`--purge` 连这些一起清(y/N 二次确认)。
</details>

## 许可

MIT —— 见 [LICENSE](../LICENSE)。架在 Claude Code 之上,与 Anthropic 无隶属关系。
