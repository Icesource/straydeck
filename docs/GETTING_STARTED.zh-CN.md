# 新用户上手

这是一条从干净 macOS 账号到可用 Straydeck 看板的最短、已核对路径。浏览器驾驶舱是
当前正式安装路径；原生桌面壳仍是从源码运行的预览版，单独写在后面。

English version: [GETTING_STARTED.md](GETTING_STARTED.md)

## 1. 先选版本通道

安装器默认使用最新发布的 `stable` 分支，新用户建议先用它：

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

想试当前开发主干时，需要显式选择：

```bash
INSTALL_REF=main bash ~/.claude-stray/install.sh
```

`main` 功能更新，但不是发布通道。重复执行安装器是安全的：它会更新所选 ref，并刷新
Straydeck 的 hooks 和命令链接，不会叠出重复 hook。

## 2. 检查依赖

需要：

- macOS、Git、Python 3.9 或更高版本；
- 至少一个已经登录的 Agent CLI：Claude Code（`claude`）或 OpenAI Codex
  （`codex`）；
- 可选的 `ttyd` 和 `tmux`，用于内嵌终端和子卡。

先看安装器能找到什么：

```bash
python3 --version
git --version
command -v claude || command -v codex
```

只安装 Claude 时，Claude 会成为默认 Agent；只安装 Codex 时，Codex 会成为默认 Agent；
两者都有时初始默认仍是 Claude，新建任务对话框里可以逐次选择。

Codex 0.143 及以后版本会在安装后显示一次 hook 信任确认。请为 Straydeck 安装的 hook
选择 **Trust all and continue**；否则仍能读取历史卡片，但实时状态和自动更新不会运行。

如果缺 `ttyd` 或 `tmux`，安装器会在存在受支持包管理器时询问是否安装。拒绝不会影响
只读浏览看板。

## 3. 安装器会改什么

标准安装器会：

- 把源码保存在 `~/.claude-stray`；
- 把 `stray` 链接到 `~/.local/bin`，需要新开 shell 时会明确提示；
- 为本机存在的 Claude Code / Codex 安装幂等会话 hook；
- 安装 Claude Code 的 `/stray` 命令和可选 Stray skill；
- 把本机配置和缓存写到 `~/.claude-stray/cache`。

它不会启动云服务、上传完整 transcript、安装原生 Mac App，也不会偷偷加入登录项。
主要会离开本机的是通过你已有 Agent CLI 发出的 AI 总结和派生文案请求。

## 4. 第一次启动

如果安装器修改了 `PATH`，先新开一个终端，然后运行：

```bash
stray serve
```

命令会打开 `http://127.0.0.1:9876/`，并以前台方式持续运行。使用看板时保留这个
终端；按 `Ctrl-C` 停止。

空缓存首次启动时，Straydeck 会扫描近 10 天符合条件的会话并显示同步进度。少量会话
通常需要 30–120 秒。如果近 10 天没有会话，看板会诚实地保持空态；正常使用 Claude
Code 或 Codex 并结束一轮对话后就会出卡。

第一张卡出现后，日常流程是：

1. 继续在自己的终端里正常新开或恢复 Agent 会话；
2. 安装好的 hooks 会更新注意力状态并排队生成总结；
3. 想在 Straydeck 里继续时，点卡片的终端按钮；
4. 用「新建任务」启动新的 Claude / Codex 会话，用「子卡」把并行 git 工作隔离到
   独立 worktree。

`/stray` 是 Claude Code 的 slash command。Codex 用户通过网页驾驶舱和 `stray` 命令
使用。

## 5. 可选：常驻服务

只想前台、仅本机试用，继续用 `stray serve`。想让服务登录时自启、崩溃后自动拉起，
可以安装 macOS launchd 托管：

```bash
stray restart --install
stray restart --status
```

当前托管配置还会开启同一局域网内、带 token 的访问。如果不希望监听局域网，不要安装
这个托管配置；使用不带 `--lan` 的 `stray serve` 即可。

卸载 Straydeck 前先移除托管：

```bash
stray restart --uninstall
```

## 6. 可选：原生桌面预览

一键安装器目前不会安装签名 `.app` 或登录项。想体验全局桌宠、灵动岛、Opt-1 工作面
和 Opt-3 大看板的贡献者，可以在装有 Rust 工具链的 Mac 上从源码运行。

先让正常服务保持运行，再开第二个终端：

```bash
cd ~/.claude-stray
stray serve
```

```bash
cd ~/.claude-stray/desktop
./dev/run-real.sh
```

`run-real.sh` 会构建本地最新 Rust 源码，连接既有的 9876 服务，并启动一个 Overlay
和一个 Board 进程。运行期间保留这个终端。重启 `serve.py` 不等于重启桌面二进制；
原生代码变化后要重新运行 `run-real.sh`。开发与原生验收细节见
[desktop/README.md](../desktop/README.md)。

## 7. 验证与排错

先跑只读运行时审计：

```bash
stray doctor
```

健康安装不应报告 owner 错误。首次使用常见问题：

- 找不到 `stray`：新开终端，或先运行一次
  `~/.claude-stray/bin/stray serve`；
- 后台分析无法运行：打开当前配置的 Agent CLI 完成登录，再运行 `stray refresh`；
- 某条会话不显示：运行 `stray diagnose` 或 `stray diagnose <SID>`；
- 内嵌终端不可用：同时安装 `ttyd` 和 `tmux`；
- 托管服务版本旧：运行 `stray restart`，再运行 `stray doctor`。

更多决策树见 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)。

## 8. 更新或卸载

发布通道安装用下面的命令更新到最新 tag：

```bash
stray update
```

只移除 hooks、命令和 skill，同时保留源码、缓存和 Agent transcript：

```bash
stray restart --uninstall  # 仅在安装过托管时需要
bash ~/.claude-stray/bin/uninstall.sh
```

卸载脚本会另行说明具有破坏性的 `--purge`；普通卸载绝不会隐含执行它。
