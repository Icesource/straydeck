<div align="center">

<img src="assets/hero.gif" alt="Straydeck：把多 Agent 会话摆成一块注意力看板，按谁在等你排序" width="840" />

### 并行编码 Agent 会话的注意力驾驶舱

[![License](https://img.shields.io/badge/license-MIT-555?style=flat)](../LICENSE)
[![Platform](https://img.shields.io/badge/macOS-555?style=flat&logo=apple)](#安装)
[![Agents](https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex-555?style=flat)](#安装)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/RcfCabvy2K)

**别让自己迷失在海量的 Agent 会话和上下文里。**<br />
Straydeck 把它们放进同一块看板，按"谁在等你"排序——每条会话都有 AI 总结。

[**安装**](#安装) &nbsp;&bull;&nbsp; [工作原理](#工作原理) &nbsp;&bull;&nbsp; [Discord](https://discord.gg/RcfCabvy2K) &nbsp;&bull;&nbsp; [Changelog](../CHANGELOG.md) &nbsp;&bull;&nbsp; [English](../README.md)

</div>

## 安装

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray && bash ~/.claude-stray/install.sh
```

然后运行 `stray serve`，打开 `http://127.0.0.1:9876/`。Straydeck 自己没有账号或云服务，但你选择的 Agent CLI 必须已经登录。除了 AI 总结/派生文案请求和你主动触发的 Provider 查询，transcript 与运行状态都留在本机。

安装脚本是纯 shell，安装期间不会运行 Agent。它把源码保存在 `~/.claude-stray/`，装上 `stray` CLI、Claude Code 的 `/stray` 命令，以及让看板保持新鲜的 hooks。默认安装最新发布的 `stable`；想显式体验开发主干可运行 `INSTALL_REF=main bash ~/.claude-stray/install.sh`。想先读一眼：[`install.sh`](../install.sh)。

> **依赖：** **macOS**、Git、Python 3.9+，以及至少一个已经安装并登录的 Agent CLI：**[Claude Code](https://claude.com/code)** 或 **[OpenAI Codex](https://github.com/openai/codex)**。**`tmux` 和 `ttyd`** 驱动卡片内嵌终端和子卡——没装的话，安装脚本会检测并询问是否安装。

第一次运行时，请保留 `stray serve` 所在终端，看板会显示首次同步进度。它扫描近 10 天符合条件的会话，少量会话通常需要 30–120 秒。如果当前 shell 还找不到 `stray`，新开一个终端，或先运行一次 `~/.claude-stray/bin/stray serve`。

完整、已核对的新用户流程（Codex-only、常驻服务、原生桌面预览、健康检查与卸载）见[新用户上手](GETTING_STARTED.zh-CN.md)。

## 它有什么不一样

- **它做分诊，不只是列清单。** 每条会话实时落进注意力分带，数据直接来自对应 Agent 的 hooks。卡在你这里等决定的那条会排到最前面，还带着要你拍板的那个问题。不用再一个个翻终端窗口。
- **进展交给 AI 记。** 每条会话结束都会在卡片上留下一份 AI 总结：进展、任务、卡点、下一步。关掉终端，下次回来上下文还在。
- **它顺手收集每个任务碰过的东西。** 一条会话产出的 MR、PR、ISSUE、CR、发布单，会自动挂到对应卡片上，还带实时状态（开着 / 已合 / 已关）——一个任务的全部足迹收在一处，不用到处找。
- **原地就能接着干。** 在卡片里直接打开对应的 Claude 或 Codex 终端——在卡片里干，还是回自己的终端干，随你。
- **一个任务拆成子卡。** 简洁高效的父子卡（Agent）协作：每张子卡各自一个 git worktree，互不踩脚，做完一键合并回来。
- **现在做不了的，先挂起。** 卡在外部限制（等评审、封网）的卡可以挂起——从「等你」请走、不抢注意力，到你设定的时间自动醒。
- **还有一只会念诗的小黑猫。** Mac 桌面端里它会跨应用常驻，气泡始终展示 AI 提示；拖动可摆位置，点猫或气泡换一句，双击猫回看板。浏览器版仍保留同款 fallback。工具也可以有点性格。

*越来越多的活交给并行的 agent 去跑，真正的瓶颈就越来越不是代码，而是注意力。*

## 它不是 orchestrator

这个问题旁边已经有两类工具，Straydeck 哪个都不是，它在两者之上。

| | **Agent View**（官方内置） | **Orchestrators**（[Superset](https://github.com/superset-sh/superset)、[Conductor](https://conductor.build)、[Crystal](https://github.com/stravu/crystal)、[Claude Squad](https://github.com/smtg-ai/claude-squad)） | **Straydeck** |
|---|---|---|---|
| 干什么 | 盯一条会话里的 agent | 拉起并运行一堆 agent | 读你已经在跑的会话 |
| 你在哪干活 | 会话里 | 它里面 | 你自己的终端，或直接在卡片里 |
| 跨所有会话 | — | 列一个按任务的清单 | 注意力分带 + AI 记忆 |
| 生态 | — | — | 收集每个任务碰过的 MR、ISSUE、CR、发布单 |

要拉起一堆 agent，用 orchestrator；要在你已经有的一堆会话里保持清醒，用 Straydeck。两者一起用也没问题。

## 工作原理

Claude Code 与 Codex 会话会先由各自 adapter 归一化，再经过一条小链路：**extract**（读新增的 transcript 字节）→ **summarize**（一次 AI 总结：进展、任务、资源、下一步）→ **classify**（机械排版成看板）→ **serve**（驾驶舱，状态由 hooks 实时驱动）。设计笔记见 [ARCHITECTURE.md](ARCHITECTURE.md)。

首次启动会把你**近 10 天**符合条件的会话总结成卡片，带实时进度条，通常一两分钟。Claude 使用便宜的 Haiku worker，Codex 使用低推理 worker；订阅用户消耗计划额度，Claude API-key 用户产生对应 API 用量。之后只总结发生变化的会话，并随着会话结束自动更新。

<details>
<summary><b>日常用法</b></summary>

日常其实只有一条命令：

```bash
stray serve
```

它打开看板，并在后台随着你结束会话自动保持新鲜——这就够了。在 Claude Code 里输入 `/stray` 也能把看板直接渲染进对话。

剩下的都是偶尔才用的：

```bash
stray serve --lan          # 让同一 wifi 下的其他设备也能访问看板
stray cost [月份]          # 成本明细
stray diagnose [SID]       # 某条会话为什么不显示
stray doctor               # 检查 serve / 桌面端 / ttyd 所有权
stray pause "原因"         # 暂停后台 AI
stray resume               # 恢复后台 AI
stray weekly-report        # 上周回顾
stray --help               # 全部参数
```
</details>

<details>
<summary><b>用手机或另一台电脑访问</b></summary>

`stray serve --lan` 会让看板在同一 wifi 下的任意设备上都能访问——你的手机、iPad、或另一台电脑。手机会得到一个适配触屏的视图（在 `/m`）；电脑上直接打开命令行打印出的 `http://<你的mac>:9876/...` 地址就是完整看板。

在上面你可以看谁在等你、回一句、或起一张子卡——不用再回到 Mac 跟前。它有 token 校验，且只在同一局域网内（绝不向公网穿透）。详见 [MULTI-DEVICE.md](MULTI-DEVICE.md)。
</details>

<details>
<summary><b>成本</b></summary>

费用**很低**。后台任务跟随当前配置的 Agent，只在发生变化的会话结束、或定时派生任务触发时运行——绝不是每敲一下都调。卡片装配是机械过程，不调用 AI。

- **Claude Pro/Max 或 Codex 账号计划：** 消耗计划里的少量额度，不会产生 Straydeck 自己的账单。
- **Claude API key 用户：** 会产生真实但很小的费用；`stray cost` 会打印本机逐项明细。

用 API key 计价时，大致是这样：

| 任务 | 何时 | API key 每次成本 |
|---|---|---|
| 单会话总结 | 该会话发生变化后 | ~$0.04 |
| 卡片装配 / classify | 总结变化后 | $0（机械过程） |
| Tips / 下一步建议 | 定时或按需 | ~$0.02–0.05 |
| 周报 | 周五中午 | $0.10–$0.50 |

没变化的会话会跳过。Claude worker 有单次调用上限；实际账本用 `stray cost` 查看。
</details>

<details>
<summary><b>手动安装 · 排错</b></summary>

```bash
# 手动安装
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # 可选:让 Claude Code 能直接回答"我这周在做什么"
```

优先使用仓库根目录的一键安装器：它会选择版本通道、安装 skill，并询问可选依赖。完整首次使用说明见[新用户上手](GETTING_STARTED.zh-CN.md)。

**可选依赖：** `ttyd` 驱动卡片里的内嵌终端（`brew install ttyd`）；`tmux` 是子卡（并行 git worktree 任务）的必需项，也让终端在页面刷新后不丢。没有它们也能浏览所有卡片。

**排错。**
- *看板是空的，或同步失败：* 打开当前配置的 Claude / Codex CLI 完成登录，然后运行 `stray refresh`。
- *某张卡没更新：* 运行 `bash bin/install.sh` 重装 hooks。
- *某条会话不显示：* `stray diagnose <sid>` 会走一遍流水线，告诉你哪一步丢了。
- *重启后终端反复断开或行为不一致：* `stray doctor` 会列出 serve、桌面端、ttyd 所有权和运行版本。
- *刷新后终端黑屏：* 装 `tmux`。

更多见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

**原生桌面预览。** 一键安装器目前安装浏览器驾驶舱，不安装签名 `.app`。全局桌宠、灵动岛和工作面可以在有 Rust 的 Mac 上从源码运行，见[新用户上手](GETTING_STARTED.zh-CN.md#6-可选原生桌面预览)和 [desktop/README.md](../desktop/README.md)。

**卸载。** 如果安装过常驻托管，先运行 `stray restart --uninstall`。然后 `bash bin/uninstall.sh` 会移除命令、skill 和 hook 条目（会先备份 settings）。仓库、缓存和 transcript 默认保留；`--purge` 才会另行确认删除。
</details>

## 许可

MIT，见 [LICENSE](../LICENSE)。架在 Claude Code 之上，与 Anthropic 无隶属关系。
