# DD-049 卡片资源采集与 AI 友好化

**Status**: Implemented and accepted for `main` after isolated validation on port 19876.
**Date**: 2026-07-19
**Depends on**: DD-059 的稳定 `card_id` / Conversation 链；不依赖 DD-059 的 schema 迁移完成

## 1. 问题

工作面已经能打开 Markdown、HTML、文本、图片、PDF、Git diff 和远程资源，但右栏的本地资料仍是
文件系统视角：

```text
DD-059-card-and-agent-lifecycle.md
claude-stray-state-kernel · docs/design/...
```

用户必须先理解文件名和目录才能判断它是什么。远程 MR 已经拥有 AI 生成的语义标题，本地资料却被
Layer-1 `artifacts` 规则明确排除，形成两套体验。

同时不能简单把整个仓库交给 AI：大型工作区可能包含数万个文件；AI 慢、可能失败，也不能决定
文件是否存在、MR 是否合并或资源归属哪张卡。

## 2. 决策

资源采用三层模型：

```text
机械候选事实 ResourceCandidate
          ↓ 立即可用
AI 派生展示 ResourcePresentation
          ↓ 可覆盖
用户展示偏好 ResourceOverride
```

核心原则：

1. **先采集、后理解**：候选资源立即出现，绝不等待 AI。
2. **事实与文案分离**：identity/path/status/hash 是事实；标题/摘要/类别/重要性是展示。
3. **同卡批量理解**：AI 一次分析同一张卡的新资源，才能判断主设计、辅助资料及相互关系。
4. **按内容指纹增量**：`identity + fingerprint + prompt_version` 不变就不再次调用 AI。
5. **AI 只能派生**：失败时保留机械标题和原始阅读能力，不能影响卡片或 terminal。
6. **用户覆盖最高**：用户改名、置顶、隐藏不会被下一次 AI 刷新覆盖。

## 3. 模块边界

| 模块 | 权威内容 | 禁止内容 |
|---|---|---|
| DD-059 Card Runtime | Card/Conversation/Runtime/Turn/Terminal/Workbench | 不读取文档内容，不生成资源标题 |
| Resource Collector | identity、路径、URL、类型、来源证据、fingerprint | 不决定语义重要性 |
| Resource Enricher | display title、summary、category、importance、confidence | 不修改路径、状态、归属 |
| Resource Provider | Git/MR/Issue/部署的实时状态 | 不写 AI 文案 |
| UI | 合并事实、AI 展示和用户覆盖 | 不从 DOM 反推资源事实 |

DD-049 只消费 DD-059 提供的 `card_id` 和 Conversation 链。关闭 tab、切换 Conversation、重建 terminal
不改变资源 identity；归档保留索引，删除卡只删除派生展示数据，不删除用户文件。

## 4. 数据模型

### 4.1 机械候选

```jsonc
{
  "identity": "file:/abs/worktree/docs/design/DD-059.md",
  "card_id": "card::...",
  "type": "file",
  "kind": "markdown",
  "raw_title": "DD-059-card-and-agent-lifecycle.md",
  "locator": "state-kernel · docs/design/DD-059.md",
  "source": "session_edit",
  "evidence_session_ids": ["019f..."],
  "fingerprint": "sha256:size+mtime+content-prefix",
  "fact_status": "exists"
}
```

远程资源和 diff 使用同一 envelope，但 fingerprint 分别来自规范化 URL/状态版本和 Git diff
内容签名。浏览器继续只拿 opaque resource id，不拿绝对路径。

### 4.2 AI 展示

```jsonc
{
  "identity": "file:/abs/.../DD-059.md",
  "fingerprint": "...",
  "prompt_version": 1,
  "display_title": "卡片运行时状态模型与生命周期",
  "summary": "统一卡片、Session、terminal 与工作面状态，解决新卡灰屏和无法恢复。",
  "category": "design",
  "importance": "primary",
  "confidence": 0.96,
  "state": "ready",
  "generated_at": "...",
  "model": "gpt-5.4-mini"
}
```

允许类别：

| category | UI 文案 | 示例 |
|---|---|---|
| `design` | 设计文档 | DD、架构方案、决策记录 |
| `guide` | 操作手册 | troubleshooting、runbook、README |
| `research` | 调研与分析 | 排查结论、性能报告 |
| `prototype` | 交互原型 | HTML demo、mockup |
| `result` | 验证结果 | 测试报告、日志摘要、截图 |
| `review` | 评审与工作项 | MR、PR、Issue |
| `delivery` | 发布与交付 | CR、部署单、发布结果 |
| `change` | 代码变更 | 聚合 Git diff |
| `reference` | 参考资料 | 其他仍值得保留的资源 |

`importance`: `primary | supporting | reference`。AI 不允许返回 `hidden`；隐藏必须是用户行为。

### 4.3 用户覆盖

```jsonc
{
  "identity": "file:/abs/.../DD-059.md",
  "title": "卡片生命周期总设计",
  "pinned": true,
  "hidden": false
}
```

最终展示优先级为：用户标题 > AI 标题 > 文档内标题 > 文件名。

2026-07-30 起该覆盖由 SQLite schema v4 的 `resource_overrides` 以
`card_id + resource_id` 为键持久化，并拥有自己的 revision。Reader 的
`open/active/mode/ratio` 仍属于 DD-059 Workbench revision；两者不可混成一份浏览器
快照。旧 `reader_state.json.hidden` 仅由 cache owner 保护的显式
`control-plane.py import-reader` 离线迁移，运行时不再读取或写回该文件。

## 5. 候选采集

“全部采集”指全部**有卡片证据的候选资源**，不是扫描整个仓库：

- Session 明确编辑、创建、打开、读取或提及的资料型文件；
- 同 Git common-dir 的 sibling worktree 中由该 Session 明确触碰的文件；
- 每个当前工作区/嵌套仓库一个聚合 diff；
- 非主干卡片分支相对 main/master 新增的提交时间线；
- Session/Layer-1 发现的 URL、MR、Issue、CR、部署和外部文档；
- 用户手工附加、置顶的资源。

代码平台的 `/ci/jobs?...pipelineRunId=...` 链接按实际 run 归为 `ci`，按主机、仓库和 run
去重；同域名不代表同类型。共享 URL 校正规则在组装和读取时纠正历史 AI 的 `mr/other` 误标，
CI 结果只可作为 DD-058 验证附件或独立资源，不能进入 MR 合并关系。

普通源码和测试文件留在聚合 diff，不逐行塞进右栏。候选池可以保存 40 项；默认右栏由排序器展示
关键项，其余进入“更多资料”，不再在采集时静默截断到 8 项。

Codex 的 `apply_patch` 只能证明“编辑过”，不能覆盖“读取了已有资料”的场景。提取器还必须从
用户与 Agent 的对话正文中保留明确的本地文件路径为 `mentioned_files`；reader 再负责确认文件
真实存在且位于卡片工作区/同仓 worktree 内。工具原始输出不参与这一步，避免一次 `find` 或源码
样例把右栏污染成文件墙。这样重复执行体验或只审阅旧文档时，资料仍会独立出现，不会只剩 Git diff。

## 6. 无 AI 的即时友好化

在异步 AI 返回前先做确定性标题提取：

1. Markdown：第一个非空 `# H1`；
2. HTML：`<title>`，其次第一个 `<h1>`；
3. PDF/图片：已有 metadata 或文件名；
4. diff：仓库名 + “工作区变更”；
5. 分支提交：仓库名 + “分支提交”；
6. 远程资源：已有 artifact title，否则类型 + ref id。

这使 `DD-059-card-and-agent-lifecycle.md` 首帧即可显示“DD-059: 卡片运行时状态模型、生命周期与用户流程”，
AI 只负责把它进一步压缩成适合 280px 右栏的标题与一句摘要。

## 7. 异步 enrichment

### 7.1 触发

`GET /api/reader/resources` 只做以下同步工作：

1. 收集机械候选；
2. 合并已有 enrichment；
3. 对 missing/stale 项提交去重后的后台批次；
4. 立即返回。

同一 `card_id + candidate_set_fingerprint` 同时只允许一个任务。轮询不能重复启动 AI。

### 7.2 输入预算

- Markdown/text：标题、前 12KB、一级/二级标题；
- HTML：`title/h1` 与去脚本后的前 12KB 文本，不执行页面；
- diff：仓库、文件列表、增删统计和前 12KB patch；
- 分支提交：分支、基线、提交主题、作者与时间，不读取主干全量历史；
- 远程资源：现有标题、类型、状态、repo/ref；不抓取登录后的远程正文；
- 单批最多 12 个资源、总 prompt ≤ 96KB。

### 7.3 输出契约

Worker 只能返回严格 JSON：

```json
{"resources":[{"identity":"...","display_title":"...","summary":"...","category":"design","importance":"primary","confidence":0.96}]}
```

服务端校验 identity 必须来自输入；title ≤ 36 字，summary ≤ 90 字，枚举必须合法。非法项丢弃，
不得创造资源、URL、状态或路径。

资源理解属于全局派生任务，使用当前配置的默认后台 Agent 的廉价 worker。这样从 Claude 迁移到 Codex 后，
旧 Claude 卡仍能继续生成资源文案；切换默认 Agent 后，新批次自动跟随。缓存记录实际模型，Claude 与
Codex 必须遵守同一 JSON 契约。

## 8. 缓存与失败

第一阶段使用 `cache/resource-enrichment.json` 原子持久化；DD-059 SQLite 落地后迁入派生表。

状态：`pending | ready | error`。

- 新 fingerprint 到来时继续展示旧 presentation，并标记“更新理解中”；
- 首次没有缓存时展示文档标题/文件名，并显示轻量“理解中”；
- 失败记录 `retry_after`，指数退避，最大一天；用户可手工重试；
- 缓存是可删除的派生数据，删掉后机械资源仍完整可用；
- 写入使用临时文件 + rename，多个请求线程不直接写同一 JSON。

## 9. 右栏信息架构（2026-07-28 修订）

真实长跑卡片验证表明，原方案把对象类型、行动状态、AI 重要性和文件类别放在同一导航层，
虽然信息更“智能”，却破坏了用户对 MR / Issue / CR 固定位置的记忆；“更多资料”还把外部对象、
本地文件和代码变更重新混成一个库存。因此撤销“待你处理 / 关键资料 / 参考资料 / 更多资料”作为
一级信息架构的决定。

新规则：

1. **外部对象按稳定类型分组**：MR、PR、Issue、CR、Deploy、Doc、Link。资源状态变化不改变
   所属分组，也不因为完成而移动到全局“已完成”区。
2. **外部对象全部直出**：不再按总数截取前 4 项，也不进入全局“更多资料”。组内保留 Collector
   返回的稳定顺序，但使用“未结束在前、已结束沉底”的两个无标题排序桶；同桶内顺序不变。
   AI `importance/category` 不参与分组、排序或默认显隐。
3. **一行只回答“是什么、现在怎样”**：左侧为友好标题，右侧为完整状态词。类型已由组标题表达，
   不再重复 IS/LK/DC 等缩写；摘要、路径和来源保留在 tooltip 与中央阅读器，不占默认扫描面。
4. **本地资料独立折叠**：所有 `file` 候选进入“本地资料 · N”，默认收起。数量超过 20 时，
   展开态提供标题、原文件名、路径与摘要的本地搜索；轮询更新不得重置展开状态和搜索词。
5. **代码域独立**：聚合 diff 与非主干分支提交进入“代码变更”，分支、worktree、仓库进入
   “代码位置”；二者都不参与外部对象类型分组，也不塞入本地资料。

默认态优先提供外部对象的完整地图，同时让长跑卡片积累的几十项本地文件保持可达而不制造首屏压力。
少资源卡片遵循同一结构，不额外出现空分组、搜索框或“更多资料”。

多文件变更在右栏仍只占一行，点击后中央阅读器先展示文件索引，再展示完整 patch，点文件可跳到
对应 diff。提交时间线只在卡片位于非 main/master 分支且确实领先基线时出现；它用于理解
子卡/worktree 的阶段性成果，不提供无边界的仓库 `git log` 浏览器。

### 9.1 与 DD-058 Delivery Map 的展示分工

DD-049 的类型分组是机械事实层的即时首帧和失败降级，不再是长跑卡片的最终信息架构。存在一份
有效 DD-058 Delivery Map Projection 时，普通卡片右翼与中央资源工作区都投影同一份
`Delivery + MR dependency + attachment scope`；类型、状态、URL、文件内容和隐藏覆盖仍由
DD-049 Reader/Provider 负责。

- Delivery Map 只能组织和解释已采集资源，不能创造资源、状态、所有权或依赖确认；
- 只有已确认的 MR 依赖参与合并层计算；没有证据的 MR 并列或进入“待归位”；
- Delivery Map 尚未生成、读取失败或当前卡没有准入资源时，立即退回本节的稳定类型分组；
- 点击 MR/附件仍由 Reader/Provider 的打开 resolver 决定，不复制 URL 判断；
- 卡片切换后，旧卡的异步 Delivery Map 结果不得覆盖新卡右翼。

LAN 下的本地 HTML/图片/PDF preview 必须在自身 URL 携带当前 `k` token，不能只依赖页面首次加载
种下的 cookie；这既覆盖浏览器清理/限制 cookie 的情况，也避免 iframe 单独导航时退回 401。

## 10. 成本和安全

- 按内容 hash 缓存，按卡批处理，避免 per-file 调用；
- 使用 cheap worker，默认单批预算 Claude `$0.20`，Codex 使用计划额度；
- 不把二进制、凭据文件、`.env`、SSH key、浏览器 cookie 或超过预算的正文送入模型；
- 本地路径只传给本机 CLI worker，不返回浏览器；
- AI 结果永远不参与 ACL、文件读取边界和远程状态判断。

## 11. 实现切片

1. 机械标题 + candidate fingerprint，不调用 AI；
2. `ResourceEnricher` 缓存、队列、严格 JSON 校验；
3. `/api/reader/resources` 非阻塞 overlay 与去重调度；
4. UI 语义标题、摘要、类别和 pending/ready 稳定刷新；
5. 按卡批量 AI、失败退避、成本日志；
6. 用户 rename/pin/hide（后续切片，不阻塞第一版）。

## 12. 验收

- 新 Markdown 在第一次资源请求立即出现，标题优先使用 H1；
- AI worker 阻塞 60 秒时 API 仍在 500ms 内返回，文件仍可打开；
- AI 返回后 4 秒自动刷新为语义标题、摘要和类别；
- 同一 fingerprint 连续轮询 20 次只启动一个 AI 任务；
- 文件内容变化只让该资源 stale，不让 reader tab 消失；
- AI 返回不存在的 identity、虚构状态或超长标题时被拒绝；
- worker 失败/CLI 缺失时保持机械降级，不影响 DD-059 生命周期；
- 同一卡多个资料能稳定分成关键资料/参考资料/代码变更；
- 切卡后旧 enrichment 完成不会把 UI 抢回旧卡；
- Codex 与 Claude worker 都通过契约测试，真实 Docker 用 Codex 完成一次 enrichment。

## 13. 隔离验收记录（2026-07-19）

- Python 全量回归：385 passed；
- Cockpit 浏览器回归：37 passed；
- 19876 Docker 使用独立 cache/history/workspace，未触碰 9876；
- 实际 Markdown 首帧从 H1 显示“卡片资源 AI 友好化验收”；
- 实际 Codex 后台返回“卡片资源 AI 化验收说明”、一句摘要、`guide / primary`；
- 浏览器自动验证关键资料分组、语义标题/摘要/类别，以及中央 Markdown 阅读器均正常。
- 真实新建链路完成 `new-*` → Codex `SessionStart` sid → terminal/tab 原子 rekey，关闭后可从看板恢复；
- 真实 Codex 创建 Markdown 与 HTML 后，AI 中文标题只作为展示字段，reader 始终用不可变
  `locator/raw_title` 定位文件，避免把中文标题误当路径导致 404；
- 使用局域网 token URL 完成可见浏览器 E2E：Markdown 标题渲染、HTML 交互原型内嵌、无页面错误。
