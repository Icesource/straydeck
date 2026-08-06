# 新用户上手

这是一条从干净 macOS 账号到可用 Straydeck 桌面端的最短路径。原生桌面端是正式入口：
Overlay 进程托管唯一的本机 `serve.py`，并提供全局桌宠、灵动岛、Opt-1 工作面；它拉起
的 Board 进程提供 Opt-3 大看板。浏览器模式只用于局域网访问、兼容和排障。

English version: [GETTING_STARTED.md](GETTING_STARTED.md)

## 1. 安装前准备

当前公开仓库还没有预编译、签名的 `.app` Release，因此安装器会在本机从源码构建一次。
需要：

- macOS、Git、Python 3.9+；
- Rust 工具链（`cargo`）和 Node.js 20+（`npm`），用于构建桌面端；
- 至少一个已经登录的 Agent CLI：Claude Code（`claude`）或 OpenAI Codex
  （`codex`）；
- 可选的 `ttyd` 和 `tmux`，用于卡片内嵌终端和子卡。

```bash
python3 --version
git --version
cargo --version
npm --version
command -v claude || command -v codex
```

缺 Rust 时从 [rustup.rs](https://rustup.rs/) 安装；缺 Node.js 时安装 Node.js 20 或
更高版本。只安装 Claude 时默认 Agent 是 Claude；只安装 Codex 时默认是 Codex；两者
都有时可在新建任务时逐次选择。

Codex 0.143 及以后版本会在安装后显示一次 hook 信任确认。请为 Straydeck 安装的 hook
选择 **Trust all and continue**，否则历史卡片仍可读取，但实时状态和自动更新不会运行。

## 2. 一键安装并启动桌面端

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

安装器默认跟随 `main`，会：

- 把源码保存在 `~/.claude-stray`；
- 安装幂等的 Claude Code / Codex 会话 hooks、`stray` 命令、Claude Code 的
  `/stray` 命令和可选 skill；
- 构建并安装 `~/Applications/Straydeck.app`；
- 把源码路径记录进 App bundle，让从 Finder 启动时也能定位本机服务；
- 迁移并停用旧的独立 `serve.py` launchd owner，然后直接启动桌面端。

安装期间不会运行 Agent，也不会上传 transcript。主要会离开本机的是安装后通过你已有
Agent CLI 发出的 AI 总结和派生文案请求，以及你主动触发的 Provider 查询。

如果只想安装 CLI / 浏览器兼容模式，可显式运行：

```bash
NO_DESKTOP=1 bash ~/.claude-stray/install.sh
```

## 3. 第一次使用

安装完成后 Straydeck 已经启动，以后从“应用程序”打开 **Straydeck** 即可，也可以运行：

```bash
stray desktop
```

不要再额外运行 `stray serve`：桌面 Overlay 会托管唯一的 loopback 服务，Board 只连接
它，不会再起第二份。关闭大看板窗口只会隐藏窗口；从菜单栏退出或 ⌘Q 才会退出桌面端并
收回它托管的服务。

空缓存首次启动会扫描近 10 天符合条件的会话并显示同步进度，少量会话通常需要
30–120 秒。如果近 10 天没有会话，空态会保持到你完成一轮 Claude Code 或 Codex 对话。

第一张卡出现后：

1. 继续在自己的终端里正常新开或恢复 Agent 会话；
2. hooks 会更新注意力状态并排队生成总结；
3. 按 Opt-1 打开工作面，点卡片终端即可原地继续；
4. 按 Opt-3 打开大看板；用“新建任务”启动 Claude / Codex，用“子卡”把并行 git 工作
   隔离到独立 worktree。

## 4. 更新、重建和健康检查

源码更新后，重建并替换本机 App：

```bash
cd ~/.claude-stray
git pull --ff-only origin main
stray desktop install
```

`stray desktop install` 会构建、安装并启动当前 checkout 对应的桌面二进制。仅重启
`serve.py` 不能让 Rust / AppKit 改动生效。

运行只读审计：

```bash
stray doctor
```

健康生产拓扑应只有一个 Overlay、一个由它拉起的 Board 和一个 serve owner。常见问题：

- 找不到 `stray`：新开终端，或运行 `~/.claude-stray/bin/stray desktop`；
- 桌面端缺失或版本旧：运行 `stray desktop install`；
- 后台分析失败：打开当前 Agent CLI 完成登录，再运行 `stray refresh`；
- 某条会话不显示：运行 `stray diagnose` 或 `stray diagnose <SID>`；
- 内嵌终端不可用：同时安装 `ttyd` 和 `tmux`；
- owner 数量异常：先运行 `stray doctor`，不要靠反复启动多个 `serve.py` 猜测。

更多决策树见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。原生开发和隔离验收见
[desktop/README.md](../desktop/README.md)。

## 5. 浏览器 / 局域网兼容模式

`stray serve` 仍保留给无桌面环境和排障；正常 Mac 日常使用不需要它。要临时从同一
Wi-Fi 的手机或另一台电脑访问，应先退出桌面端，避免两个 owner 争用同一 cache，再运行：

```bash
stray serve --lan
```

它只在同一局域网提供带 token 的访问，不做公网穿透。用完按 `Ctrl-C` 停止，再重新打开
Straydeck.app。

## 6. 卸载

先从菜单栏退出 Straydeck，再运行：

```bash
bash ~/.claude-stray/bin/uninstall.sh
```

普通卸载会移除 App、hooks、命令和 skill，保留源码、缓存和 Agent transcript。卸载脚本
会另行说明具有破坏性的 `--purge`；普通卸载绝不会隐含执行它。
