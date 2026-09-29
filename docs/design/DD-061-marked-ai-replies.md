# DD-061 卡片内标记 AI 回复

**Status**: Implemented; physical terminal snapshots replace lossy row reconstruction
**Date**: 2026-09-28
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

工作面头部始终提供标记动作，在有快照时显示「已标记」数量。候选列表复用固定区的安全 Markdown 排版，让用户选择时也能识别标题、代码和段落。固定面板与 Reader 分开，切换卡片后重新读取对应卡片的数据。

正文排版支持表格的表头、列对齐、行分隔和单元格内代码；文件引用显示名称，悬停可查看完整路径。代码围栏内的管道符保留原文。此渲染也适用于没有终端快照的旧标记，无需重新保存。选择弹窗及其遮罩属于工作面内部交互区；全局 `mousedown` 捕获监听必须排除它们，避免点击候选正文先触发原生收起命令。

**保存完整物理布局**：标记时只读一次 xterm 当前缓冲区及滚动历史，最多 1800 行、180000 个单元格。保留空白单元格、空行、表格线、重复行及粗体、斜体、下划线、暗色、反色、隐藏和删除线；同时保存列数、字体、行高、字符间距、颜色和 Unicode 宽度版本。不再按文本去重或从不同刷新时刻拼行，也不在每次终端渲染时扫描缓冲区。旧方案丢掉装饰行和空白，并混入流式输出的中间状态，是表格和段落错乱的原因。

**只裁剪回复边界**：服务端在同一缓冲区中匹配完整 transcript 回复，取最新完整匹配所在的连续行区间，保留区间内部所有行以及紧邻的表格边框。无法完整匹配时回退正文，不再以 85% 文字覆盖率声称原样还原。颜色、字形及终端参数均校验后存入已有 `terminal_render_json`，不增加 schema。旧客户端的行快照保持可读，但明确标为旧版；用户取消后重新标记可取得新快照，旧记录缺失的布局无法从正文推回。

**按保存时的终端回放**：复用当前 ttyd 的同版 xterm 构造器和 Unicode 字符宽度实现，按保存的列数、字体和主题播放 ANSI，禁用自动折行和输入。只读终端没有 WebSocket，也不向 Agent 写入字符。xterm 样式隔离在 Shadow DOM，防止 ttyd 全局 CSS 改写 cockpit，以及 cockpit 的字体平滑规则污染回放。当前 iframe 不可用时以转义后的彩色文本预览；没有完整快照时展示 Markdown 并注明原色未记录。

固定面板覆盖整个终端区域，以原列宽阅读；窗口更窄时仅横向滚动，不能重排已保存的行。长回复由面板统一纵向滚动，回复项不因 flex 收缩而裁切，也不叠加 xterm 的纵向滚动条。transcript 不可读时无法新增标记，已有快照仍可读；接口失败显示错误，不留下仅存在于浏览器内存的假标记。

## 4. 验证

Python 测试覆盖两种 Agent 的可见回复、工具输出排除、分页、幂等、颜色与终端参数校验、连续区间裁剪、表格边框和重复行保留、schema 迁移、`/clear`、归档及删除。Playwright 覆盖无终端选区时选择较早回复、提问摘要、保存及取消，并在 Chromium/WebKit 中验证正文表格、窄窗口和选择弹窗不发送原生收起命令；浏览器桥接测试不代表原生窗口验收。

`node test/testbox/marked-reply-render-e2e.js` 使用真实 ttyd、临时 PTY 和产品 cockpit，快照经过 Python 校验后回放，比较同一段中文、表格、Unicode 字符及字形的截图，并验证 1120 行回复的纵向滚动、窄窗口横向滚动以及保存后切换主题/字号。`--webkit` 可复跑 WebKit 引擎；该浏览器验收不代替原生 WKWebView 的桌面验收。
