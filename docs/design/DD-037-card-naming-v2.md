# DD-037: 卡片命名 v2 —— 锚点(冻结) + 副标题(随焦点) + pin

**Status**: Design 定稿 2026-06-15(grill 收敛,待实现)
**Author**: Claude (with user)
**Predecessors / 部分取代**: DD-036(名字直通 Layer-1 title,Rule 15 回喂防抖)
**相关**: DD-033(卡名下沉 Layer-1)、DD-030(占位名阶梯)、DD-029(id 与 name 解耦)

## Why

名字是用户在驾驶舱区分卡片的核心信息源。DD-036 定了「名字 = 每轮 Layer-1
`title`,靠 Rule 15 prior 回喂防抖」。这对**有单一使命的子卡**够用,但对**长期
主卡**(无单一使命、跨多主题)有固有副作用:Layer-1 每轮把卡名重命名成最新主题,
**记忆点丢失**。

真实案例:本主卡(claude-stray 主开发会话,sid `4d1cd841…`)长期叫「claude-stray
xxx」,某轮被 Layer-1 改成「并发减负与多端迭代」,用户隔阵子回来认不出。

DD-036 当年**否决了「冻结」**,理由是子卡会改派(standby 卡被 re-task)、first
title ≠ final mission。本设计用**双层模型**化解这两条理由 —— 这是 DD-036 的进化,
不是推翻 Rule 15 的防抖。

## 模型:锚点 + 副标题(一视同仁,不分主/子卡)

每张卡两层:

| 层 | 含义 | 来源 | 稳定性 |
|---|---|---|---|
| **锚点 anchor** | 记忆点 | 第一份真 Layer-1 `title` | **冻结**,只有用户 pin 能改 |
| **副标题 subtitle** | 当前焦点 | 现成 `progress`(当前状态)首句 | 始终自由刷新,**不另算** |

**为什么双层能化解 DD-036 的否决理由**:锚点冻得不完美没关系,因为副标题兜住
「当前真相」。HSFOps 案例:锚点停在「HSF 工作区概览」(首 title),卡被改派去提
ISSUE,锚点不动 → 但副标题显示「提交 ISSUE · 已完成」→ 用户照样认得。所以
first≠final、改派,都由副标题补偿;锚点只需「足够认得」,不需「永远精确」。pin 是
逃生口。

### 锚点生命周期(在 `_assemble.build_card` 计算)

```
用户 pin?            → 用 pin 文本;frozen + pinned,AI 永不动
prior 已 frozen?     → 逐字节 carry(锁死)
未 frozen + 有 title → ★冻结★  anchor = title[:60],frozen = True
未 frozen + 无 title → 临时名「新卡·仓库名」,frozen = False(可被首个 title 精化一次)
```

- 冻结时机 = **卡拿到第一份真正的 Layer-1 title 时**。在那之前是临时名
  「新卡·<ws_name>」(沿用 DD-030 阶梯的兜底:created slug / ws 名),可被首个真
  title 精化一次。
- 冻结后,Layer-1 title **不再驱动卡名**;副标题(progress)接管当前真相。
- Rule 15 防抖仍保留:它现在只在**冻结前**对临时名→首 title 的精化起作用;冻结后
  锚点锁死,天然无漂移。**这正是 DD-036 的进化** —— 把 Rule 15 的「软防抖」升级
  成「软防抖(冻结前) + 硬锚点(冻结后)」。

### pin 机制

用户能手动 pin 一个锚点 → AI 永不再动。

- 持久化:沿用现有 `cache/user_overrides.json` 的 carry-forward 列表模式(和
  `hidden_artifacts` 一样,classify 每轮保留、不消费)。新增字段:
  ```json
  "pinned_anchors": [{"id": "card::<sid>", "anchor": "claude-stray 驾驶舱"}]
  ```
- 装配器(`_assemble.build_card` / `compute_anchor`)读 pins → 覆盖 anchor,标
  `anchor_frozen = True` 且 `anchor_pinned = True`。
- API:`POST /api/pin-anchor {id, anchor}`(写入 overrides);`POST
  /api/unpin-anchor {id}` 解钉(回落到 frozen-from-title)。沿用 `/api/save` 同款
  `cache_lock("overrides")`。
- **首个验收用例**:pin 本主卡(sid `4d1cd841-dfa2-4382-93b7-c0f52666122c`)→
  锚点固定为「claude-stray 驾驶舱」,副标题继续随当前章节走。

## 字段方案(最小改动 + 防并行子卡合并冲突)

复用现有 `name` 字段承载**锚点**(语义从「live title」变为「frozen anchor」):
这样所有现存 `r.name` 引用自动显示稳定锚点,改动面最小。新增一个 `subtitle`。

卡 init dict 新增/变更(`_assemble.build_card`):

| 字段 | 含义 | 备注 |
|---|---|---|
| `name` | = 锚点 anchor | 语义变更:冻结值,非 live title |
| `anchor_frozen` | bool | 类比 `level_set_at`;True 后 carry 锁死 |
| `anchor_pinned` | bool | 仅 pin 时 True;UI 显示 📌 |
| `subtitle` | progress 首句 | 派生,不入 Layer-1 成本 |

老卡兼容:无 `anchor_frozen` 的存量卡,首次 assemble 时若有 title 即冻结当前
name(等价于「已经叫这个名了就锁住」),零扰动;无 title 走临时名阶梯(同 DD-036)。

## 展示(grill 选定)

### 左侧会话族侧栏(`renderTermSide`)—— 所有卡两行

```
●claude-stray 驾驶舱 📌
  并发减负与多端迭代…
○ retire-dualwrite
  正在退役双写表…
○ attention-unload
  summarize 注意力卸载…
```
- 主行 = 锚点(`ts-name`,加 📌 当 `anchor_pinned`)。
- 第二行 = 副标题(新 `ts-sub`,弱化、小字、单行截断);hover/tooltip 看全。
- 主卡 header(`tside-h`)同样两行。

### 右侧外部资源面板(`renderTermRes` / `resChip`)—— 两行卡片 + 状态常驻

```
外部资源 · 4          ⟳实查
┃ MR  鉴权超时改可配置
┃     !1234 · 待评审 · 2h
┃ CR  预发域名评估单
┃     CR-5678 · 已通过 ✓
```
- 第一行 = 类型徽标 + 标题。
- 第二行 = 元信息**常驻**(ref_id · 状态 · 时效),不再藏在 `rc-sub` 的 hover 里。
- 字号上调,行距加宽。代码位置区(`loc`)同款两行或维持单行复制态(实现时定)。

### pin 入口 —— 收进卡的 ⌄ 详情/菜单

- 不在侧栏/主板锚点旁放常驻 📌(避免拥挤)。
- pin 操作放主板卡的 ⌄ 展开详情面板里:一个「📌 钉住锚点(可改名)」按钮 → 小框
  编辑锚点文本并 pin;已 pin 显示「📌 已钉:xxx · 解钉」。
- 已 pin 的卡在侧栏/主板锚点后显示 📌 标记(只读提示,非入口)。

## 不变量兼容

| 不变量 | 关系 |
|---|---|
| id 稳定(DD-029) | 锚点/pin 永不碰 `card::<sid>`;回归断言。 |
| sealed 冻结 | 不涉及:sealed 卡 carry 逐字节。 |
| 老卡零扰动 | 有 title → 首轮冻结当前 name;无 title → 临时名阶梯。 |
| 生命周期(DD-025/034) | 零改动。 |
| overrides carry-forward | `pinned_anchors` 同 `hidden_artifacts`,classify 不消费。 |

## 实现切片(小步,commit 前 `git pull --rebase`)

并行子卡重叠提醒:retire-dualwrite 动 `classify/_assemble`、attention-unload 动
`summarize/cockpit`、multi-device 动 `cockpit/serve` —— 每片单独 commit。

1. **装配器**:`_assemble.compute_anchor()`(替 `card_name` 的 title 直通)+
   `build_card` 写 `name`/`anchor_frozen`/`anchor_pinned`/`subtitle`;读
   `pinned_anchors`。回归 `test_card_naming.py`:冻结/carry/pin/临时名精化/老卡。
2. **overrides**:`classify.apply_user_overrides_inplace` carry `pinned_anchors`;
   `serve.py` `/api/pin-anchor` + `/api/unpin-anchor`。
3. **侧栏两行**:`renderTermSide` item / `tside-h` 加 `ts-sub` + 📌;CSS。
4. **资源面板两行**:`resChip` 两行 + 状态常驻;`.reschip` CSS。
5. **pin 入口**:主板卡 ⌄ 详情面板按钮 + 前端 fetch。
6. **验收**:pin 主卡 `4d1cd841…` → 锚点「claude-stray 驾驶舱」,副标题随章节。

## 验收

- 本主卡 pin 后,锚点固定「claude-stray 驾驶舱」不再被 Layer-1 改名;副标题继续
  显示当前章节。
- 一张子卡首 title 冻结后改派,锚点不动、副标题如实反映新使命(HSFOps 形态)。
- 侧栏所有卡两行清晰;右侧资源两行、状态常驻可读。

## 文件路径

`docs/design/DD-037-card-naming-v2.md`
