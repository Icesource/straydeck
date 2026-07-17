# DD-047 工作面状态内核

**Status**: Implementing on `feature/workbench-state-kernel`; isolated acceptance only, do not merge before user approval.

## Problem

工作面当前由 DOM、`localStorage`、服务端快照、终端 iframe 和 Tauri 子 WebView
共同驱动。它们分别维护“当前 tab / 当前卡 / reader / loading”，异步返回又直接修改
全局 DOM，因此旧请求可以在用户切卡后重新显示旧 tab 或旧 MR。

## Decision

引入一个不依赖 DOM 的 `WorkbenchStateKernel`，作为以下状态的唯一客户端事实源：

- 打开的一级卡片 tab 与当前激活 sid；
- 每个 sid 的 terminal phase；
- 每张卡自己的 reader tabs、active resource、mode 与 ratio；
- 所有能改变可见工作面的异步操作 token；
- 同一持久化流的顺序队列。

UI 只通过事件修改状态。异步操作在开始时取得 `{scope, owner, sequence,
requestId}`，结束时只有 token 仍为 current 才能提交。原生资源命令继续把单调递增的
`requestId` 传给 Rust，形成 JS + native 两层防护。

## Events

`TAB_OPEN / TAB_ACTIVATE / TAB_CLOSE / TABS_REPLACE`、`TERMINAL_PHASE`、
`READER_RESTORE / READER_OPEN / READER_CLOSE / READER_MODE / READER_RATIO`。

不新增第二套视觉实现；Opt1、看板工作面与 LAN 继续使用同一个 `cockpit.html`。

## Isolation and acceptance

- 开发使用独立 git worktree 和 feature branch；
- Docker 只装入 mock server、假卡片、假 terminal 和假资源；
- 容器不挂载真实 cache、`~/.codex`、`~/.claude`、tmux socket 或项目目录；
- 映射到独立 LAN 端口，用户可在 Windows 浏览器验收；
- Tauri child WebView 的 request-id 行为由 Playwright mock + Rust 单测验证；
- 用户确认前不 merge `main`、不重启 9876 或正式桌面端。
