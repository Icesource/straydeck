# DD-061 卡片内标记 AI 回复

**Status**: Implemented in feature worktree; terminal color capture ready for a new-reply acceptance pass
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
- **用户选择回复**：列表按时间从新到旧显示正文预览，并标出回复在当前 Conversation 中从最早一条起算的序号；筛选和翻页后序号保持不变。保存时由服务端按 Conversation 和源位置重新读取全文。没有可见 AI 回复时明确失败。
- **Card 拥有快照**：`marked_replies` 保存 `card_id + conversation_id + source_index`、完整正文、提问的首尾摘要和时间；来源组合唯一，重复标记幂等。新标记的提问摘要随正文保留，旧标记仅在原 Conversation 仍可读时临时补出。删除卡片的墓碑命令同事务清理快照。

`GET /api/marked-replies?card_id=…` 读取固定区；`POST /api/marked-replies/candidates` 接收卡片与选区；`POST /api/marked-replies/mark` 接收卡片、Conversation、候选位置和可选终端渲染快照；`POST /api/marked-replies/unmark` 接收卡片与标记 id。保存接口不接受客户端正文作为事实。

## 3. 展示与失败处理

工作面头部始终提供标记动作，在有快照时显示「已标记」数量。候选列表复用固定区的安全 Markdown 排版，让用户选择时也能识别标题、代码和段落。固定面板与 Reader 分开，切换卡片后重新读取对应卡片的数据。嵌入式 ttyd 的 xterm 渲染事件把近期屏幕字符、前景色、背景色及字形记录在有限的浏览器内存里；标记瞬间还主动读取一次当前缓冲区，以覆盖终端已显示但渲染事件尚未记录的最后一帧。服务端仅保留与原回复文字充分吻合的行，按来源顺序组成终端原色快照，颜色字段只接受十六进制色值，字符不可携带终端控制码。快照不代替 SQLite 中的 transcript 正文，不跨浏览器刷新回填旧回复。

阅读有原色快照时，从当前 ttyd iframe 复用同版 xterm 构造器，把快照转换成 ANSI 色彩指令，渲染为无 WebSocket、禁用输入的独立只读终端；不会向当前 Agent 写入任何字符。当前 iframe 不可用时仍能以转义后的彩色文本显示快照。旧标记、终端未连接或覆盖不完整时，使用终端配色和紧凑排版显示安全转义的 Markdown，明确提示颜色未保存；旧正文不能伪装成原色快照，也不送进 xterm 造成中文字符间距失真。

固定面板只有一层纵向滚动，宽屏阅读区可占 760px，较窄工作面以整块阅读区呈现。transcript 不可读时无法新增标记，已有快照仍可读；接口失败显示错误，不留下仅存在于浏览器内存的假标记。

## 4. 验证

Python 测试覆盖两种 Agent 的可见回复、工具输出排除、分页到最早回复、长正文、幂等、颜色验证、schema 迁移、`/clear` 后保留、归档及删除；Playwright 覆盖无终端选区时选择较早回复、采集 xterm 色值并保存到固定区。隔离 Docker 看板用于新回复的实际配色验收；未触及生产 `9876`。
