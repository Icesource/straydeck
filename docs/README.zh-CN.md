<div align="center">

<img src="assets/hero.gif" alt="Straydeck" width="840" />

# Straydeck

**Claude Code 与 Codex 会话的本机注意力驾驶舱。**

[English](../README.md) · [新用户上手](GETTING_STARTED.zh-CN.md) · [Discord](https://discord.gg/RcfCabvy2K)

</div>

Straydeck 会收集你 Mac 上已经在运行的 Agent 会话，把它们整理成卡片，并把正在等你处理
的任务排到前面。每张卡会保留进展、相关资料和终端，方便同时管理和恢复多条编码会话。

## 安装

需要 macOS、Git、Python 3.9+、Rust，以及已经登录的 `claude` 或 `codex` CLI。

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

## 使用

```bash
stray desktop
```

它会构建当前 checkout 并启动最新桌面二进制。修改或更新源码后，退出 Straydeck，再运行
同一条命令即可生效。

## 主要功能

- 按“谁在等你”整理 Claude Code 与 Codex 会话。
- 总结任务进展，收集文件、commit、MR 和 Issue 等相关资料。
- 在卡片内打开对应终端，原地继续会话。
- 用独立 git worktree 拆分子卡，完成后再合并回来。
- 提供 Mac 全局工作面、大看板、灵动岛和桌宠。

`tmux` 和 `ttyd` 是可选依赖，但卡片内终端和子卡需要它们。首次启动、局域网模式、排障
和卸载说明见[新用户上手](GETTING_STARTED.zh-CN.md)。

## 许可

MIT，见 [LICENSE](../LICENSE)。本项目与 Anthropic、OpenAI 无隶属关系。
