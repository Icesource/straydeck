# 新用户上手

这是一条从干净 macOS 账号到可用 Straydeck 桌面端的最短路径。`stray desktop` 是正式
入口：它每次先构建当前 checkout，再直接运行最新桌面二进制。Overlay 提供全局桌宠、
灵动岛和 Opt-1 工作面，它拉起的 Board 进程提供 Opt-3 大看板；浏览器模式只用于局域网
访问、兼容和排障。

English version: [GETTING_STARTED.md](GETTING_STARTED.md)

## 1. 安装前准备

桌面端直接从 checkout 构建并运行，需要：

- macOS、Git、Python 3.9+；
- Rust 工具链（`cargo`），用于启动前构建桌面端；
- 至少一个已经登录的 Agent CLI：Claude Code（`claude`）或 OpenAI Codex
  （`codex`）；
- 可选的 `ttyd` 和 `tmux`，用于卡片内嵌终端和子卡。

```bash
python3 --version
git --version
cargo --version
command -v claude || command -v codex
```

缺 Rust 时从 [rustup.rs](https://rustup.rs/) 安装。只安装 Claude 时默认 Agent 是
Claude；只安装 Codex 时默认是 Codex；两者都有时可在新建任务时逐次选择，首次使用会
同时读取两边的本地历史。重新安装会保留用户显式关闭 Codex 历史摄取的选择。

Codex 0.143 及以后版本会在安装后显示一次 hook 信任确认。请为 Straydeck 安装的 hook
选择 **Trust all and continue**，否则历史卡片仍可读取，但实时状态和自动更新不会运行。

## 2. 一键安装

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

安装器默认跟随 `main`，会：

- 把源码保存在 `~/.claude-stray`；
- 安装幂等的 Claude Code / Codex 会话 hooks、`stray` 命令、Claude Code 的
  `/stray` 命令和可选 skill；
- 保留可直接修改的完整源码；桌面端不复制到 `~/Applications`，也不会在安装时冻结一份
  二进制。
- 检测已安装的 Agent CLI，让 Codex-only 账号无需等待 Claude 目录出现即可整理 Codex
  历史。

安装期间不会运行 Agent，也不会上传 transcript。主要会离开本机的是安装后通过你已有
Agent CLI 发出的 AI 总结和派生文案请求，以及你主动触发的 Provider 查询。

## 3. 第一次使用

安装完成后运行：

```bash
stray desktop
```

这条命令会执行 `desktop/dev/run-real.sh`：先用 `cargo build` 校验当前 Rust 源码，再
运行刚构建的 debug 二进制。第一次源码构建可能需要几分钟，请保持这个终端开启。若
9876 已有 Stray 服务，它只连接并校验该服务；若没有，
Overlay 会托管一个当前源码的 `serve.py` 子进程。Board 始终只连接，不会起第二份服务。
关闭大看板窗口只会隐藏窗口；从菜单栏退出或 ⌘Q 才会退出桌面端。

空缓存首次启动会独立扫描已安装的 Claude Code 与 Codex 历史源，选择近 10 天最新的
20 条合格会话；只要有 1 次真实用户发言即可成卡。大看板会标出每条会话来自哪个 Agent、
显示真实进度，并可能在其余会话仍在总结时先显示第一张卡；不会生成演示卡。桌面就绪后，
少量会话通常需要 30–120 秒。如果近 10 天没有会话，空态会保持到你完成一轮 Claude
Code 或 Codex 对话。

第一张卡出现后：

1. 继续在自己的终端里正常新开或恢复 Agent 会话；
2. hooks 会更新注意力状态并排队生成总结；
3. 按 Opt-1 打开工作面，点卡片终端即可原地继续；
4. 按 Opt-3 打开大看板；用“新建任务”启动 Claude / Codex，用“子卡”把并行 git 工作
   隔离到独立 worktree。

## 4. 更新、重启和健康检查

源码更新后执行完整重启：

```bash
cd ~/.claude-stray
git pull --ff-only origin main
stray restart
```

无需重新安装 App。`stray restart` 会先隔离验证当前 serve、构建当前 checkout 的桌面
二进制，再替换唯一 serve owner、Overlay 和 Board。正在工作的 Agent、tmux holder、ttyd
adapter 以及 SQLite 中的 Card/Workbench 状态都不会重启或清空；新 serve 会按持久化所有权
重新收养现有终端链。

运行只读审计：

```bash
stray doctor
```

健康生产拓扑应只有一个 Overlay、一个由它拉起的 Board 和一个 serve owner。常见问题：

- 找不到 `stray`：新开终端，或运行 `~/.claude-stray/bin/stray desktop`；
- `cargo` 缺失或构建失败：先安装 Rust，或按命令输出修复编译错误；
- 后台分析失败：打开当前 Agent CLI 完成登录，再在大看板点击“重试首次同步”；
  `stray refresh` 仍可作为命令行兜底；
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

它只在同一局域网提供带 token 的访问，不做公网穿透。用完按 `Ctrl-C` 停止，再运行
`stray desktop`。

## 6. 卸载

先从菜单栏退出 Straydeck，再运行：

```bash
bash ~/.claude-stray/bin/uninstall.sh
```

普通卸载会移除 hooks、命令和 skill，保留源码、缓存和 Agent transcript；若检测到旧版
曾安装的 App，也会一并清理。卸载脚本会另行说明具有破坏性的 `--purge`；普通卸载绝不
会隐含执行它。
