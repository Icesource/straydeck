# DD-061 卡片内标记 AI 回复

**Status**: Implemented in feature worktree; reply picker accepted in isolated testbox
**Date**: 2026-09-23
**Depends on**: DD-059 的稳定 Card/Conversation 身份与 SQLite 控制面

## 1. 问题与决策

代码走读时，AI 给出的整体阅读流程会被后续提问推出终端视野。现有 `/api/transcript` 只提供 Claude 最近消息，正文至多 2000 字；Reader 管理文件和链接，卡片级「稍后看」管理注意力。这些入口都不能持久引用一次完整的 AI 回复。

用户在卡片工作面点击「标记 AI 回复」，从当前会话的回复列表里选择一条；较早回复可继续翻页。终端里的 Codex TUI 会接管鼠标，选区还可能触发 ttyd 自动复制，因此标记动作不依赖终端选字。标记属于稳定 `card_id`，跨后续提问、`/clear`、终端重建及归档保留，直到用户取消或删除卡片。

```text
当前卡的 Conversation transcript → 分页回复候选
          → 用户选择 → SQLite 正文快照 → 卡片固定区
```

## 2. 回复身份与写入边界

- **无需终端选字**：标记按钮直接列出当前 Conversation 的 AI 回复，按新到旧分页，用户可翻到开头的阅读流程。
- **服务端重新取证**：候选与保存均从 SQLite 绑定的当前 Conversation transcript 读取。Claude 以真实 user/assistant 文本分组并排除 tool result；Codex 复用可见消息适配，排除 `response_item` 的工具及注入内容。
- **用户选择回复**：列表显示正文预览，保存时由服务端按 Conversation 和源位置重新读取全文。没有可见 AI 回复时明确失败。
- **Card 拥有快照**：`marked_replies` 保存 `card_id + conversation_id + source_index`、完整正文和时间；来源组合唯一，重复标记幂等。快照使旧 transcript 不可读时仍可查看。删除卡片的墓碑命令同事务清理快照。

`GET /api/marked-replies?card_id=…` 读取固定区；`POST /api/marked-replies/candidates` 接收卡片与选区；`POST /api/marked-replies/mark` 接收卡片、Conversation 和候选位置；`POST /api/marked-replies/unmark` 接收卡片与标记 id。保存接口不接受客户端正文作为事实。

## 3. 展示与失败处理

工作面头部始终提供标记动作，在有快照时显示「已标记」数量。固定面板与 Reader 分开，切换卡片后重新读取对应卡片的数据。回复按安全转义后的 Markdown 段落、标题、列表和代码块排版，并用工作面的颜色 token 区分标题、强调、行内代码和代码语法；原始 transcript 不含终端 ANSI 着色，固定区按文本语义重新上色。面板只有一层纵向滚动，宽屏阅读区可占 760px，较窄工作面以整块阅读区呈现。transcript 不可读时无法新增标记，已有快照仍可读；接口失败显示错误，不留下仅存在于浏览器内存的假标记。

## 4. 验证

Python 测试覆盖两种 Agent 的可见回复、工具输出排除、分页到最早回复、长正文、幂等、`/clear` 后保留、归档及删除；Playwright 覆盖无终端选区时选择较早回复并保存到固定区。隔离 Docker 看板使用一条复制的真实 Codex 会话验收；未触及生产 `9876`。
