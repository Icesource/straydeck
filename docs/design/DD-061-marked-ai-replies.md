# DD-061 卡片内标记 AI 回复

**Status**: Implemented in feature worktree; isolated ttyd selection accepted
**Date**: 2026-09-23
**Depends on**: DD-059 的稳定 Card/Conversation 身份与 SQLite 控制面

## 1. 问题与决策

代码走读时，AI 给出的整体阅读流程会被后续提问推出终端视野。现有 `/api/transcript` 只提供 Claude 最近消息，正文至多 2000 字；Reader 管理文件和链接，卡片级「稍后看」管理注意力。这些入口都不能持久引用一次完整的 AI 回复。

用户在终端选中文字后，Stray 提供「标记选中回复」，并在该卡工作面展示完整回复。标记属于稳定 `card_id`，跨后续提问、`/clear`、终端重建及归档保留，直到用户取消或删除卡片。

```text
ttyd 选区 → 当前卡的 Conversation transcript → 回复候选
          → 用户选择或唯一匹配 → SQLite 正文快照 → 卡片固定区
```

## 2. 回复身份与写入边界

- **终端选区是定位提示**：ttyd 只传选中文字；父工作面校验消息来自当前终端 iframe。选区不直接成为保存正文。
- **服务端重新取证**：候选与保存均从 SQLite 绑定的当前 Conversation transcript 读取。Claude 以真实 user/assistant 文本分组并排除 tool result；Codex 复用可见消息适配，排除 `response_item` 的工具及注入内容。
- **歧义由用户消除**：规范化选区唯一命中时直接保存；零命中或多命中时显示近期回复候选。没有可见 AI 回复时明确失败。
- **Card 拥有快照**：`marked_replies` 保存 `card_id + conversation_id + source_index`、完整正文和时间；来源组合唯一，重复标记幂等。快照使旧 transcript 不可读时仍可查看。删除卡片的墓碑命令同事务清理快照。

`GET /api/marked-replies?card_id=…` 读取固定区；`POST /api/marked-replies/candidates` 接收卡片与选区；`POST /api/marked-replies/mark` 接收卡片、Conversation 和候选位置；`POST /api/marked-replies/unmark` 接收卡片与标记 id。保存接口不接受客户端正文作为事实。

## 3. 展示与失败处理

工作面头部在有选区时显示标记动作，在有快照时显示「已标记」数量。固定面板与 Reader 分开，切换卡片后重新读取对应卡片的数据。transcript 不可读时无法新增标记，已有快照仍可读；接口失败显示错误，不留下仅存在于浏览器内存的假标记。

## 4. 验证

Python 测试覆盖两种 Agent 的可见回复、工具输出排除、长正文、幂等、`/clear` 后保留、归档及删除；Playwright 覆盖终端选区到固定区的交互。另在临时目录和随机端口启动真实 ttyd，用 xterm 选区验证 `postMessage` 桥接；未触及生产 `9876`。
