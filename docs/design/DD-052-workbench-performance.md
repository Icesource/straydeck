# DD-052：工作面终端性能预算与刷新策略

- 状态：Accepted
- 日期：2026-07-30
- 范围：`bin/serve.py`、`bin/cockpit.html`、嵌入式 ttyd
- 不在范围：DD-051 的 macOS 双进程、窗口层级、激活与 IME 策略

## 1. 背景

Stray 工作面承载真实 Agent TUI、多个持久标签、资源栏和看板读模型。功能稳定后，
用户仍能感到它不如原生终端流畅。性能优化必须先区分四种成本：

1. xterm 渲染大量终端文本；
2. 后台标签仍在绘制和接收输出；
3. 看板全量快照的拉取、解析和派生；
4. 资源智能层的定时刷新。

不能用隐藏功能、牺牲复制能力或改动原生窗口策略来掩盖这些成本。

## 2. 2026-07-30 基线

生产只读测量：

- `/api/data` 约 523 KiB，单次约 185–352 ms；
- `/api/reader/resources` 在 53 项资源的长跑卡片上，冷读约 2.0 s，热读约 40 ms；
- `/api/terminals` 与 `/api/terminal-tabs` 为毫秒级，不是主要瓶颈；
- 工作面和看板此前都每 15 秒拉取一次完整 `/api/data`；
- 资源栏无论是否仍有 AI 处理中资源，都每 4 秒刷新一次；
- ttyd 强制使用 DOM renderer。

隔离的真实 ttyd + Playwright 实验向终端写入 4000 行文本：

| renderer | 写入到稳定呈现 | xterm 选区 | 剪贴板 |
| --- | ---: | --- | --- |
| DOM | 28.8 ms | 正确 | 正确 |
| Canvas | 19.7 ms | 正确 | 正确 |

Canvas 在该合成负载下约快 32%，而 `term.getSelection()` 与现有剪贴板桥接不依赖
DOM 文本节点，因此复制契约可以保留。

## 3. 决策

### 3.1 ttyd renderer 由统一入口选择

- 所有终端创建路径统一通过 `_ttyd_terminal_options()`；
- 默认 renderer 为 `dom`；最初基于一次非持久化实验采用过 Canvas，后由 3.13
  的同场景基准纠正；
- 保留 `STRAY_TTYD_RENDERER=canvas|webgl` 作为诊断和兼容对照；
- 不允许不同创建路径各自硬编码 renderer。

复制依旧由 xterm 选区和 Stray 的 Clipboard API 桥接完成。测试必须验证“选区文本与
写入剪贴板的文本一致”，不能以 DOM 节点是否存在判断能否复制。

### 3.2 根据视图角色调整完整快照频率

- Opt-3 看板保持 15 秒兜底快照；
- Opt-1/Opt-2 工作面改为 60 秒兜底快照；
- SSE、用户命令、页面重新可见和显式刷新仍负责及时更新；
- 使用完成后再安排下一次 `setTimeout`，避免慢请求和固定 `setInterval` 重叠。

完整快照是恢复兜底，不是实时消息总线。工作面正在交互时不应每 15 秒重复解析半
兆字节数据。

### 3.3 资源刷新自适应

- 存在 `pending` / `updating` 的 AI enrich 状态时，每 4 秒刷新；
- 所有资源进入终态后，降为每 30 秒兜底；
- 卡片切换或资源即时变化仍可主动读取，不等待定时器；
- 请求必须维持 DD-049 的 `ready`、`empty` 或显式错误终态。

资源变化必须穿透各层缓存：工作面收到当前 Card 的新 `artifacts` 后立即读取 Reader 和
Delivery 投影，子卡的进度文案未变化也一样；服务端 Reader 只有在 artifacts 内容一致时
才可复用 30 秒快照。旧请求尚未完成时合并后续读取，完成后检查输入是否变化，再读取最新
投影，迟到结果不能覆盖新资源。输入未变时保留原有缓存、请求去重和轮询间隔。

对应回归在冻结时钟下验证：一项旧 MR 已展示后，新到的四项 MR 随 Card 数据更新出现；
分别覆盖 Reader、Delivery 旧请求仍在进行的情况，不以等待缓存超时作为成功条件。

### 3.4 历史决策：暂不做隐藏 iframe 淘汰

后台 ttyd iframe 可能是下一阶段的最大收益点，但它涉及会话重连、终端尺寸、输入
焦点和标签恢复。先落地低风险的 renderer 与刷新降载，再用真实长跑会话复测 CPU、
输入延迟和切卡时间。没有新证据前不引入 iframe LRU、冻结或销毁策略。

### 3.5 普通快照不携带完整归档历史

- `/api/data` 只携带当前本地 ISO 周内、仍会出现在普通看板归档带的显式归档卡；
- 完整归档历史继续由 `/api/archive-weeks` 在进入归档视图时按需读取；
- 归档兼容文件按目录修订缓存，普通快照不得每次重新读取全部历史 JSON；
- 缓存只是派生读模型，归档/恢复命令和 SQLite 卡片状态仍是权威事实。

生产基线中 96 张归档卡占 `/api/data` 约 273 KB（267 KiB），而当前周实际只有
4 张、约 19 KB（18.6 KiB）。按服务端实际 JSON 编码复算，该拆分不会改变看板或
归档视图语义，却能把当时的完整快照从 539,067 bytes 降到 274,186 bytes
（减少 49.1%），并消除每次请求重复解析 96 个归档文件的成本。

### 3.6 工作面快照只传任务计数

- cockpit 显式请求 `/api/data?view=workbench`；
- 该投影把每张卡的 `tasks` 明细替换为 `tasks_total` 与
  `tasks_pending`，保留看板和卡片展开实际消费的语义；
- 默认 `/api/data` 契约不变，原生 feed、维护脚本和旧客户端不会被静默裁字段；
- 任务明细仍属于 `dashboard.json`/机械组装读模型，不能因传输投影而被反写或丢失。

生产基线中活跃卡片的任务明细约占 120 KB。与 3.5 的归档拆分叠加后，同一份
539,067-byte 样本的工作面投影为 138,690 bytes，合计减少 74.3%。该字段不应在
每次工作面兜底快照中重复传输和解析。

### 3.7 兼容收件箱不得逐卡重建生命周期

`created-cards.json` 是滚动升级期间的兼容收件箱，不是每次快照都需要重新消费的
控制面。稳态读取遵循：

- 一次读取 SQLite 的小型 Card 投影，已绑定同一 `current_session_id` 的条目直接
  跳过，不再逐卡调用包含 attempts、terminals 和 events 的 `public_state()`；
- 提取阶段已写入 `cache/sessions/<sid>.json` 的 `source_file` 是 transcript 存在的
  首选证据，不再优先递归扫描 Codex rollout 树；
- 只缓存仍存在的正向路径，并在使用时重新检查文件；缺失状态绝不缓存，因为新卡可能
  随后才产生第一份 transcript；
- 当前实现的快路径读取 `bind_session` 写入的 `current_session_id`；DD-059 已明确它不能再
  作为“已经开工”的权威事实。迁移后快路径必须一次读取 current Conversation/Runtime，且
  transcript 后来移动也不能把既有 Card 重铸成待开工占位卡；
- 未绑定卡、旧版元数据和 schema 不匹配仍回落到原兼容路径，性能快路径不得削弱
  DD-059 的绑定校验。

在同一份隔离生产快照上，五次稳态 `_handle_data` 的 cProfile 均值由约 458 ms
降到约 194 ms；每次请求的 SQLite connection 由约 108 次降到 6 次，已绑定卡的
递归 transcript 扫描归零。剩余热点转为归档目录签名、成本告警和资源事件读模型，
后续应分别按所属边界优化，不能再把状态逻辑堆进兼容循环。

### 3.8 成本账本按文件修订聚合

`cost_log.jsonl` 是 append-only 账本。快照展示需要当天总量和最近窗口，但不应在
每个 `/api/data` 请求中重新解析全部历史行：

- 以账本路径、mtime 和 size 组成文件修订；
- 每个 UTC 日、每个文件修订只解析一次，缓存当天聚合、按时间排序的 epoch 和成本
  前缀和；
- 每次快照仍重新读取阈值并计算移动窗口 cutoff，缓存不冻结告警语义；
- 文件追加会立刻改变修订并重建索引，跨 UTC 日也会强制重建。

当前生产账本约 3 MB、11,014 行；优化前隔离剖面每次快照解析约 11,000 个 JSON
对象，约占 46 ms。缓存命中后这部分不再出现在稳态热点中，同一隔离快照的五次均值
进一步降到约 135 ms。

### 3.9 摘要修订缓存与单请求归档快照

活跃会话的 Layer-1 summary 可能比 `dashboard.json` 新，此时实时 overlay 必须读取
summary 内容，但同一文件修订不应在每个兜底快照中重复解析：

- 以 summary 绝对路径、mtime_ns 和 size 标识文件修订；
- 缓存仅保存展示所需的五个字段，文件修订变化后立即重读；
- 文件 stat 与 dashboard mtime 闸门仍每次执行，因此新 summary 不会被旧缓存遮蔽；
- 归档目录签名在一个 `/api/data` 响应内只计算一次，同一份 archive records/sids
  同时供占位卡去重与当前周归档投影使用；
- Card 规范化结束后统一执行一次 parent/stable-id repair，覆盖原卡和新占位卡，不再
  在 merge 前后重复做 realpath 扫描。

生产摘要样本中，50 份 summary 的首次解析约 19.2 ms，同一修订再次读取约
0.03 ms。当前归档树签名单次约 0.2 ms；单请求快照消除了第二次重复遍历。收益主要
体现在对话刚更新、Layer-2 尚未重组的高频交互窗口，而不是安静看板的稳态。

### 3.10 历史基线：不淘汰后台 iframe；显式重建 ttyd 显示层

生产拓扑中 7 个已连接 ttyd iframe 的 6 秒 CDP 对照测量显示：

| 场景 | renderer CPU | GPU CPU |
| --- | ---: | ---: |
| 7 个 iframe，1 个可见 | 1.52 s | 1.23 s |
| 只保留当前 iframe | 1.83 s | 1.21 s |

隐藏 iframe 不是当时的主要渲染成本，销毁它们反而会扩大标签恢复、终端尺寸、焦点和
重连风险。因此 3.4 的决策升级为明确约束：没有新的反证前，不实现 iframe LRU 或
后台标签淘汰。

该结论后来由 3.14 的新生产证据重新打开，并曾短暂落成固定三帧 LRU；但该实验把后台
ttyd 与资源请求同时屏蔽，无法隔离 iframe 的实际收益，且四卡工作集会产生确定性的循环
重连。这里保留全部测量与试错证据；现行约束是“标签全部持久、冷启动只连 active、用户
显式打开过的显示层持续保温”，不得再恢复隐藏的数量或时间淘汰。

同一次诊断还确认，已经启动的 ttyd/xterm 实例不能通过修改
`term.options.rendererType` 原地切换实际 renderer。生产中的旧 DOM adapter 必须等
正常重建后才能采用 Canvas。为此提供一个有界的显式恢复动作：

- 只停止当前 `sid` 的 ttyd adapter，不关闭工作面 tab；
- 只在权威观测确认 holder/tmux 仍存活时允许执行；
- 复用原 holder 身份创建新 adapter，不 resume Session、不启动第二个 Agent；
- 浏览器只在服务端成功发布新 URL 后替换当前 iframe；
- 用户需确认本地滚动缓冲会重新加载；失败必须进入显式可重试错误，不能停在加载中。

该动作是显示层自愈与 renderer 升级，不是 Card/Session 生命周期命令。若 holder 已
退出，必须拒绝并引导使用普通重开或“重新载入会话”。

### 3.11 高频成功请求不写入默认请求日志

生产 `serve.err.log` 曾增长到约 51 MB。抽取其中最近 20 MB 后，主要内容不是故障，
而是工作面稳态请求：

- `/api/data` 4,893 次；
- `/api/live` 4,185 次；
- `/api/terminal-tabs` 4,127 次；
- `/api/terminals` 4,126 次；
- `/api/reader/resources` 976 次。

这些接口的成功响应属于已有刷新契约，不应持续制造磁盘 I/O。默认请求日志因此静默
上述路由的 2xx/3xx 响应，但保留所有 4xx/5xx、用户命令和其他低频请求。临时诊断可
通过 `STRAY_HTTP_LOG=verbose` 恢复完整请求日志。

LAN 凭证可能出现在 `?k=` 等查询参数中。无论响应状态和日志模式如何，请求日志都
必须先脱敏 `k`、`token`、`access_token` 与 `api_key`，不得把凭证写进持久日志。

### 3.12 Attention 收件箱与热读模型解耦

生产诊断发现，Attention 收件箱中有 748 份当日 hook envelope，其中约 705 份来自
尚未绑定 Stray Card 的普通 Codex CLI 会话。旧实现让每个 `/api/live`/SSE 快照先
按文件名顺序消费前 256 份；这些合法但暂时无法归属的 envelope 会保留 24 小时，因而
同一批文件每秒被重新解析、查询 SQLite，并遮住排在后面的已绑定事件。

这不是 SQLite 本身慢，而是读路径错误承担了命令所有权。决策如下：

- hook 仍只负责写入版本中立、可重放的 durable envelope；
- 唯一长驻的 serve owner 在独立后台循环中消费 inbox，UI 热读只查询 SQLite；
- 进程内记住暂时无法归属的文件，目录修订变化时立即处理新文件，并每 5 分钟有界
  重试 deferred 集合；
- 一个 drain pass 跳过已知 deferred 文件并处理多个有上限的 batch，避免外部会话
  饿死后到达的已绑定 Card 事件；
- envelope 本身不被改写或提前删除，重启后仍能重新归属；事件 idempotency 继续由
  SQLite `events.event_id` 保证。

`UserPromptSubmit` 的同步 hook 已经能在约几十毫秒内写入 envelope；用户看到的数秒
延迟来自后续 500ms owner tick、1s live cache 和 1s SSE tick 的串联，而不是 hook 本身。
serve owner 因此以 100ms 为 inbox 检查上限；一旦 applied attention 改变 Session，立即
失效 live cache 并通过条件事件唤醒所有 SSE client。终端、git 与 dashboard 兼容信号仍
保留 1s fallback。UI 读路径依然只读 SQLite，不能为了“更实时”自行 drain inbox。

生产数据副本上，旧 `_attention.drain` 每次热读约 340–397 ms。首次消费 748 份
envelope 仍需约 1.43 s，但此成本只在 owner 启动/定期重试发生；同一目录修订的后续
drain 约 0.1 ms，`_ui_live_snapshot` 稳态由约 381–570 ms 降到约 41–44 ms。

同一诊断还发现 terminal-tabs 为 12 张打开卡逐个调用 `public_state()`，仅为取得
Session id/Attempt token，却连带加载 attempts、terminals、attention 和 events。
Store 因此提供一次查询的最小 workbench terminal projection：生产数据副本中位数
由 41.1 ms 降到 1.27 ms，且当前 Session 必须优先于当前 Attempt token。

`74b82b2` 部署到生产 `9876` 后做了两轮只读验收：

- 45 秒、每秒串行请求 live/terminal-tabs/workbench 的负载下，serve CPU 中位数
  1.1%、P95 7.4%；`/api/live` 中位数 6.1 ms、P95 10.7 ms；
- 随后连续 330 秒、每秒请求一次 `/api/live`，跨过 deferred retry 周期，serve CPU
  中位数 1.9%、P95 10.2%、P99 13.2%。只有 2 个离散样本超过 20%，没有连续高占用；
  `/api/live` 中位数 6.1 ms、P95 13.4 ms、最大 63.1 ms，0 次超过 100 ms；
- 工作面浏览器契约 41 项全部通过，覆盖刷新退避、资源自适应、SSE、冷/热 terminal
  恢复、零闪烁切卡和 adapter 重建。

同一负载下 workbench 完整投影中位数约 44 ms、响应约 126 KB。它已经是 60 秒一次
的恢复兜底且不在 terminal WebSocket 输入链路上；继续为这 44 ms 引入跨文件缓存与
失效协议，会增加比收益更大的状态复杂度，因此本轮明确停止在此处。只有新的用户可感知
证据或性能预算回归，才重新打开该边界。

### 3.13 renderer 必须用同场景基准决策

3.1 最初采用 Canvas 的依据来自一次没有保留脚本的 4000 行实验。后续在生产工作面
迁移一张真实长跑终端后，桌面壳与 WebKit 进程 CPU 中位数没有下降；但迁移前后画面
状态不完全一致，仍不足以单独推翻决策。这暴露出的真正问题是：仓库里没有能复跑、
能保证输入完全相同的 renderer 基准。

`test/perf/ttyd-renderer-benchmark.js` 因此成为 renderer 决策的证据入口：

- 每次运行在临时 cache 中生成与生产一致的 patched ttyd index；
- DOM 和 Canvas 分别启动一次性的 ttyd/PTTY，但都运行同一个确定性 fixture；
- 固定 viewport、字体、4000 行字节流和输入轮次；
- 每轮交错 DOM/Canvas 顺序，并丢弃预热轮，避免把冷启动或固定顺序当成收益；
- 通过 xterm buffer 判断输出完成，不使用 Canvas 下必然为空的 DOM 文本；
- 同时记录首个可用终端帧、term ready、首个 render、FCP、回车到响应、批量输出进入
  buffer、批量输出到后续 paint，以及 Chromium 的 Task/Script/Layout 指标；
- 支持 Chromium 与 Playwright WebKit。后者比 Chromium 更接近 macOS WebKit 行为，
  但仍不能替代真实 WKWebView/macOS 验收。

复跑命令：

```bash
node test/perf/ttyd-renderer-benchmark.js \
  --browsers=chromium,webkit \
  --iterations=5 --warmups=1 --lines=4000 --input-rounds=4 \
  --output=/tmp/stray-ttyd-renderers.json
```

2026-07-31 在 Apple Silicon 上分别做 1 轮预热、5 轮记录后的中位数如下（单位
ms，越低越好）：

| engine / renderer | 首个可用帧 | 4000 行到 paint | 输入响应 | browser task | layout |
| --- | ---: | ---: | ---: | ---: | ---: |
| Chromium / DOM | 148.8 | 73.7 | 24.3 | 45.3 | 7.0 |
| Chromium / Canvas | 142.0 | 180.2 | 23.6 | 161.8 | 0.5 |
| WebKit / DOM | 120.0 | 85.0 | 21.0 | — | — |
| WebKit / Canvas | 120.0 | 94.0 | 34.0 | — | — |

Canvas 的首屏在 WebKit 中略快且布局成本更低，但持续字节流进入 xterm 后的脚本/绘制
成本抵消了这一点：4000 行到可见 paint 在 WebKit 中慢约 11%，在 Chromium 中慢约
145%，输入响应没有稳定收益。这与生产单卡观察方向一致。因此默认 renderer 恢复为
DOM；Canvas 只保留为显式诊断选项。已有 adapter 不做静默批量重建，继续遵循 3.10
的确认边界。

### 3.14 marker、Git 与终端驻留按所有权降载

2026-08-17 的生产只读诊断提供了 3.4/3.10 当时缺少的新证据：工作面同时驻留 10 个
ttyd iframe，每个页面约 735 KiB；基线采样出现 13 个 50–93 ms 长任务，而屏蔽后台
ttyd/资源请求后只剩 3 个长任务、JS heap 由约 37.7 MiB 降至 16.5 MiB。同时 hook
流水线在约 6 分钟内运行 16 次，Codex rollout 总量已达约 23 GiB，旧 Codex Layer 0
会在每次追加后重读当前完整 rollout。`/api/live` 的 running 卡刷新又在 10 秒内制造
8 次没有投影变化的 `git-status` SSE，前端每次都重拉完整工作面快照。

这些不是一个“大轮询间隔”问题，而是三个对象被错误等同：

- marker 是“这些 Conversation 有新字节”的因果事实，不是“扫描全部历史”的命令；
- Git observation 是 Card 代码位置的派生投影，不是 live 状态读接口的副作用；
- Workbench tab 是持久导航身份，ttyd iframe 只是可重建的显示客户端。

现行决策：

1. `pipeline-trigger.sh` 把同一 burst 的 SID marker 合成一次 `pipeline-run.sh`，以重复
   `--sid` 参数传递精确集合；Layer 0 只定位这些 transcript，Layer 1 只处理这些
   Session，Layer 2 每批最多触发一次。`--all-dirty` 仍是显式维护命令。Layer 0 另以
   一个跨进程 file lock 保护共享 byte-offset 表，因此首装/手动维护与 hook burst 即使
   同时到达也不会重叠提取或互相覆盖 state。
2. Claude transcript 继续按 byte offset 增量读取；Codex 为每个 rollout 持久化有界
   accumulator 与 byte offset，保留去重边界、计数、最近消息、文件和资源投影。版本
   升级或文件收缩只触发该 rollout 的一次重建，不允许每轮重读多 GiB 历史。
3. `/api/live`、SSE snapshot 等读路径不调度 Git。hook、Card 命令、显式 active
   workbench 才能请求精确 SID/仓库刷新；刷新时间戳可推进，但只有 code-location 或
   merge-status 投影实际变化时才增加 `git-status` 事件序号。
4. Workbench 永久保留全部 revisioned tab 身份、顺序和 active。冷启动只连接 active
   iframe，避免把持久导航意图误当成一次性预热全部 ttyd 的命令；用户显式打开一张卡后，
   该 iframe、WebSocket、xterm 缓冲、滚动位置与输入上下文在当前工作面生命周期内持续
   保温，直到用户关闭 tab、权威 adapter 消失或工作面退出。
   `data-pending` iframe 只是恢复占位，闲聊和 Card 的打开路径都必须先绑定返回的终端
   URL 才能复用；验收必须检查实际挂载，不能只检查打开 API 成功。
5. 不按数量或时间自动淘汰用户已经打开的 iframe。固定三帧 LRU 会在四卡工作集上形成
   确定性的循环抖动，让每次切卡都重新加载 ttyd 页面、WebSocket 和 tmux 首帧。此前
   37.7 MiB → 16.5 MiB 与长任务 13 → 3 的观测同时屏蔽了后台 ttyd 和资源请求，不能
   单独证明 iframe 是全部收益来源；而更早的七帧/单帧同场景 CPU、GPU 对照没有显示
   稳定收益。因而资源压力只能通过后续独立证据和显式释放动作处理，不能用隐藏淘汰
   破坏用户已经建立的终端显示上下文。

### 3.15 标记回复的长会话读取

2026-11-13 的慢点击来自回复读取：一个约 1.29 GB 的 Codex rollout 含大量压缩上下文，
旧实现每次打开候选列表、翻页和保存都解析整份 JSONL。界面在读取期间没有反馈，
重复点击还会发起并行读取。回复仍以权威 Conversation 的 transcript 为准，读取改为：

- 按有界字节块跳过已确认属于非 `event_msg` 的顶层记录，不分配、解码大型压缩上下文或
  tool response；不认识的字段顺序回退到原 JSON 解析，保留原始行号和完整历史分页。
- 在读取模块中复用未变化的结果，最多保留 8 个会话、每个约 200 万字符的内容预算。
  文件身份、大小或修改时间变化即重新读取；读取过程中变化的结果不缓存。
  超出缓存预算仍可完整读取，不截断回复，也不增加后台预读、监听或持久化状态。
- 点击立即显示「正在读取…」，合并重复点击，15 秒超时后可重试。切换或关闭工作面
  使旧请求失效，不让旧结果弹出选择框或占用新卡的按钮。

同一份只读快照对照：151 条回复的内容、问题和源行号摘要一致；独立 Python 进程的
首次读取由 1.90 秒降到 0.25 秒，峰值 RSS 由 1331 MiB 降到 16 MiB；未变化时再次
读取约 0.1 ms。这是读取模块测量，不代表原生桌面端到端耗时。

### 3.16 后台终端保温，但暂停绘制

2026-11-30 用户报告工作面打字与上下滚动间歇卡顿。生产只读采样中，Stray WebContent
持续占用约 46–68% CPU，两次栈采样都集中在 iframe 布局、文字宽度计算和字体排版。
这定位了显示线程热点，但不能单凭进程采样把所有历史卡顿归于某个 iframe。

隔离真实 ttyd 的对照复现了一条具体故障链：`.termframe.off` 原先只设
`visibility:hidden`，xterm 的 IntersectionObserver 仍判断它与视口相交，因此后台
输出持续触发绘制，与前台输入和滚动共享 WebView 线程。

修复在原有 `.off` 样式中把隐藏 iframe 平移出视口，保持宽高、连接、xterm 实例和
滚动缓冲。xterm 自己暂停不可见终端的绘制，后台字节仍正常解析；切回时恢复绘制。
不销毁 iframe、不切 `display:none`、不调用 xterm 私有渲染接口，也不改变原生焦点
与输入法逻辑。主会话、fork 与闲聊使用同一显示规则。

可复跑入口：`node test/perf/ttyd-background-rendering.js`。WebKit 和 Chromium 各按
“修复／旧样式／修复”运行，7 个后台 PTY 发送完全相同的定时中文输出，计时由 Python
拥有，避免浏览器后台 timer 降频使对照输入不一致。使用产品实际 CSS，并验证隐藏时
无 render 回调、缓冲继续接收、切回后补画、尺寸／滚动位置／未发送草稿保留，以及
前台逐键回显和滚轮响应。数值只作同场景性能证据，不设易受机器负载影响的时间门禁；
浏览器验证也不等于生产 WKWebView 的长期卡顿已经全部消失。

本机最终独立运行中，WebKit 的逐键回显 p95 为旧样式 164.6 ms、修复后两轮均
33.9 ms；6 次滚轮响应最大值由 188.4 ms 降至 67.0 ms。7 个后台终端的 render
回调合计由 932 次降至 0，输出和恢复断言均通过。Chromium 的输入／滚动耗时没有
明显改善，但后台 render 同样停止；收益不能推广成所有浏览器都存在同样的延迟。
相关 95 项浏览器回归通过；Workspace 测试挂载的假终端同步登记到模拟 live registry，
避免延迟恢复读按“服务端没有终端”的矛盾夹具移除它们。

## 4. 性能预算

工作面支持 `Ctrl+Tab` 在最近两张卡的终端之间切换，以及
`⌘+Option+→` / `⌘+Option+←` 按持久标签顺序循环切下一张 / 上一张，与 Mac Chrome 一致。
最近访问记录只在当前 WebView 内按稳定 Card 身份保存，不改写标签顺序；关闭的卡
不参与切换。父页面和当前终端 iframe 共用捕获阶段处理，拼音组合输入、普通编辑框、
后台 iframe 和隐藏工作面不消费这些快捷键。切换复用原有显式打开入口及热终端，
不新增轮询、全局系统快捷键或独立的生命周期命令。

- ttyd renderer 配置必须由一个 helper 统一拥有，默认值变更必须附同场景可复跑基准；
- 工作面稳态完整快照频率不得高于每 60 秒一次；
- 已完成资源的稳态轮询不得高于每 30 秒一次；
- 普通 `/api/data` 不得重新携带归档视图才能消费的完整历史；
- 工作面快照不得携带 UI 不读取的任务明细；
- 已绑定的兼容收件箱不得逐卡调用 `public_state()` 或递归扫描 transcript 树；
- append-only 账本不得在文件未变化时重复全量解析；
- 同一 summary 文件修订不得在每次 fallback 快照中重复解析；
- 一个 API 响应不得为同一归档修订重复遍历目录树；
- Workbench 必须保留全部持久 tab，冷启动只连接 active；用户显式连接过的 iframe
  在当前工作面生命周期内必须保持驻留，不得按数量或时间自动淘汰；
- 显式释放终端显示层只能回收显示客户端，不得关闭 tab、停止 adapter/holder 或改变
  Card、Session、Runtime、Turn 生命周期；
- ttyd 显示层重建不得关闭 tab、kill holder、resume Session 或启动第二个 Agent；
- 高频成功轮询不得默认写入持久请求日志，任何请求日志不得包含查询串凭证；
- `/api/live`、SSE 和其他 UI 读路径不得消费 hook inbox 或重试 deferred envelope；
- 已应用的 Attention 事件必须主动失效 live cache 并唤醒 SSE，不得再叠加等待完整的
  cache TTL 与 SSE fallback 周期；
- deferred hook facts 不得阻塞同一 inbox 中较新的、可归属 Card 的事实；
- terminal-tabs 热投影不得逐卡调用 `public_state()`；
- SSE 回调不得触发无边界并发刷新；
- hook SID marker 必须按 burst 合批并定向提取，不得把普通 marker 扩大成全历史扫描；
- Codex append-only rollout 在版本不变且未收缩时必须从持久 byte offset 继续；
- `/api/live` 和 SSE 读路径不得调度 Git；未变化 Git 投影不得发 `git-status` 事件；
- 性能修复不得修改 DD-051 的窗口激活域或 IME responder；
- 生产 `9876` 不是性能测试夹具，浏览器和 ttyd 验证使用隔离端口。

## 5. 验证

最小验证矩阵：

1. Python：renderer 默认值、环境回退与非法值降级；
2. 浏览器：看板/工作面快照周期与 pending/ready 资源周期；
3. 隔离真实 ttyd：DOM/Canvas 接收相同输出，且用 xterm buffer 验证；
4. Python：adapter 重建要求 live holder，且只替换 ttyd；
5. 浏览器：adapter URL 替换后 `sid`、活动标签和持久标签顺序不变；
6. 组件回归：共享标签、资源阅读器和终端切换。
7. Python：多个 SID marker 合成一次定向 pipeline，Codex 追加只读取新 records；
8. 浏览器：四个持久 tab 冷启动只连接 active；依次显式打开四张后四个 iframe 均驻留，
   循环切换与权威集合 reconciliation 不替换 iframe、不显示加载遮罩；
9. Python：live snapshot 不调度 Git，未变化的定向刷新不增加事件序号。

默认门禁的 transcript fixture 必须来自临时目录或仓库内合成数据，不得遍历用户
`~/.codex/sessions`。真实用户历史随时间可增长到数十 GiB，既不确定也不隔离；把它放进
默认单测会让门禁本身制造与本 DD 要消除的全历史扫描，并使后续限时测试产生假红。

真实 ttyd 验收读取 `window.term.buffer.active`，而不是
`document.body.innerText`。Canvas renderer 不把终端行镜像成 DOM 文本，DOM 为空
不能证明输出缺失。

只有改动触及进程、凭证、生命周期或原生窗口边界时，才升级到 Docker/真实 Agent
或 macOS 原生验收。
