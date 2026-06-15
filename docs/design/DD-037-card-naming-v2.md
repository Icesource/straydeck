# DD-037: 卡片命名 v2 —— 主标题(冻结·按使命) + 副标题(随焦点) + 刷新主标题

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

## 模型:主标题 + 副标题(一视同仁,不分主/子卡)

每张卡两层(代号 anchor / subtitle;UI 用「主标题 / 副标题」,不用「锚点 / pin」这类黑话):

| 层 | 含义 | 来源 | 稳定性 |
|---|---|---|---|
| **主标题**(anchor,存 `name`) | 记忆点 | 第一份真 Layer-1 `title`(初心/使命) | **冻结**,AI 不再自动改;用户「↻ 刷新主标题」才换 |
| **副标题**(subtitle) | 当前焦点 | **live Layer-1 `title`**(当前这轮总结的题目) | 始终自由刷新,**不另算** |

**为什么副标题 = live title,而不是 progress 首句(grill 决议 B)**:DD-036 让 live
title「漂到最新主题」——这对**卡名**是病,但对**副标题**恰恰是想要的(副标题本就该是
当前焦点)。主标题吸收稳定性需求,title 的漂移就从 bug 变 feature:主标题 = title
的「第一帧冻结」,副标题 = title 的「当前帧」。语义对称、零空转(复用 Rule 15 那套
「命名使命」机器去稳副标题)、且和进度时间线(`renderTermTimeline` 用 progress 句子做
节点)不撞。

**为什么双层能化解 DD-036 否决冻结的理由**:主标题冻得不完美没关系,副标题兜住
「当前真相」。HSFOps 案例:主标题停在「HSF 工作区概览」(首 title),卡被改派去提
ISSUE,主标题不动 → 副标题显示「提交 emp_id ISSUE」→ 用户照样认得。first≠final、
改派,都由副标题补偿。

### 主标题生命周期(`_assemble.compute_auto_anchor` + `build_card`)

AI 自动轨(`anchor_auto`,独立于用户覆盖):
```
prior 已 frozen?     → 逐字节 carry `anchor_auto`(锁死)
未 frozen + 有 title → ★冻结★  anchor_auto = title[:60](初心),frozen = True
未 frozen + 无 title → 临时名(可精化):prior auto → 目标首句 → created slug / ws 名
```
显示值 `name`:有用户覆盖 → 用覆盖值;否则 = `anchor_auto`。

- 冻结时机 = **卡拿到第一份真正的 Layer-1 title 时** —— 那时 Rule 15 的「命名使命,
  不命名阶段」+ 子卡 `delegated_task` 注入,已让 title 是「初心/使命名」。所以
  **新卡全自动按使命冻主标题,用户零手动**。
- 冻结后 AI **永不自动改主标题**;副标题接管当前焦点。Rule 15 现在只服务**副标题**
  防抖(见 prior_title 改源)。**这是 DD-036 的进化**,不是推翻它。

### prior_title 回喂改源(`summarize.load_prior_title_for_sid`)

`name` 现在是冻结主标题,**不能**再回喂成 `<prior_title>`(否则 live title 被锁死、副
标题失去追焦点的能力)。改成喂 **session 自己上一轮 `.md` 的 `title`**:Rule 15 继续
逐字节防抖副标题;主标题的稳定走装配器 + 用户覆盖独立通道。Layer-1 prompt 不动。

### 「↻ 刷新主标题」(取代 pin —— 用户零手动是默认,这只是改错的逃生口)

**没有 pin/unpin 二元状态,也没有 📌 标记。** 主标题最初对话就冻结了(默认),错了才用
这个:

- 入口:主板卡 ⌄ 详情里的「↻ 刷新主标题」按钮(sealed 卡不提供)。
- 点开 → 小框,输入框**预填 AI 当前的建议**(= 该卡的 live title / 副标题,AI 此刻的
  判断),用户**直接用或手改** → 定下来即新主标题。清空 = 恢复 AI 自动命名。
- 持久化:沿用 `cache/user_overrides.json` 的 carry-forward 列表(和 `hidden_artifacts`
  一样,classify 保留不消费):
  ```json
  "anchor_overrides": [{"id": "card::<sid>", "anchor": "claude-stray 驾驶舱"}]
  ```
- API:`POST /api/set-anchor {id, anchor}`(空 anchor = 清除覆盖,回 AI 自动)。沿用
  `/api/save` 同款 `cache_lock("overrides")`;serve `_apply_anchor_overrides` 即时叠加,
  不等下一轮 assemble。

**不做迁移期批量自动改名**(grill 决议):那会惊动本来正常的老卡,且对已漂坏的主卡,
`# 目标`/仓库身份也凑不出「claude-stray 驾驶舱」(AI 没法凭空知道)。「刷新主标题」就是
更安全的「AI 给默认 + 用户改」,只在需要的那张卡上点一下。

## 字段方案(最小改动 + 防并行子卡合并冲突)

复用现有 `name` 字段承载**主标题**(语义从「live title」变为「frozen anchor」):所有现存
`r.name` 引用自动显示稳定主标题,改动面最小。新增 `subtitle` + `anchor_auto`。

| 字段 | 含义 | 备注 |
|---|---|---|
| `name` | = 主标题(用户覆盖 ?: `anchor_auto`) | 语义变更:冻结值,非 live title |
| `anchor_auto` | AI 自动冻结的主标题 | 用户覆盖永不污染它 → 清除覆盖即回落 |
| `anchor_frozen` | bool | 类比 `level_set_at`;True 后 carry 锁死 |
| `subtitle` | live Layer-1 title(≠ name 时才存) | 派生,不入 Layer-1 成本 |

老卡兼容:无 `anchor_frozen` 的存量卡,首次 assemble 若有 title 即冻结当前 title
(等价「已经叫这名就锁住」),零扰动;无 title 走临时名阶梯(同 DD-036)。

## 展示(grill 选定)

### 左侧会话族侧栏(`renderTermSide`)—— 所有卡两行

```
●claude-stray 驾驶舱        ← 主标题(粗,稳定)
  卡片命名 v2 与展示优化       ← 副标题(灰,当前焦点,截断)
○ retire-dualwrite
  正在退役双写表…
○ attention-unload
  summarize 注意力卸载…
```
- 主行 = 主标题(`ts-name`)。第二行 = 副标题(`ts-sub`,弱化小字单行截断,hover 看全)。
- 主卡 header(`tside-h`)同样两行。无 📌。

### 右侧外部资源面板(`renderTermRes` / `resChip`)—— 两行卡片 + 状态常驻

```
外部资源 · 4          ⟳实查
┃ MR  鉴权超时改可配置
┃     !1234 · 待评审 · 2h
┃ CR  预发域名评估单
┃     CR-5678 · 已通过 ✓
```
- 第一行 = 类型徽标 + 标题。第二行 = 元信息**常驻**(ref_id · 彩色状态胶囊 · 时效),
  不再藏在 `rc-sub` 的 hover 里。字号上调、行距加宽。代码位置(`loc`)保持单行点击复制。

### 刷新主标题入口 —— 收进卡的 ⌄ 详情

主板卡 ⌄ 详情里一个「↻ 刷新主标题」按钮 → `refreshTitleDialog`(预填 AI 建议、可改、
留空恢复自动)。不在侧栏/主板放常驻标记。

## 不变量兼容

| 不变量 | 关系 |
|---|---|
| id 稳定(DD-029) | 主标题/覆盖永不碰 `card::<sid>`;回归断言。 |
| sealed 冻结 | 不涉及:sealed 卡 carry 逐字节,不提供刷新。 |
| 老卡零扰动 | 有 title → 首轮冻结当前 title;无 title → 临时名阶梯。 |
| 生命周期(DD-025/034) | 零改动。 |
| overrides carry-forward | `anchor_overrides` 同 `hidden_artifacts`,classify 不消费。 |

## 实现切片(均已实现;commit 前 `git pull --rebase`)

并行子卡重叠提醒:retire-dualwrite 动 `classify/_assemble`、attention-unload 动
`summarize/cockpit`、multi-device 动 `cockpit/serve` —— 每片单独 commit。

1. **装配器**:`_assemble.compute_auto_anchor()`(替 `card_name`)+ `build_card` 写
   `name`/`anchor_auto`/`anchor_frozen`/`subtitle`;读 `anchor_overrides`。
2. **summarize**:`load_prior_title_for_sid` 改喂 session 自身上一轮 title。
3. **overrides**:`classify.load_anchor_overrides` + carry;`serve` `/api/set-anchor`
   + `_apply_anchor_overrides` 即时叠加;`_handle_save` 保留 `anchor_overrides`。
4. **前端**:侧栏/header 两行(主标题/副标题);`resChip` 两行状态常驻;⌄ 详情
   「↻ 刷新主标题」+ `refreshTitleDialog`。
5. **回归**:`test_card_naming.py`(冻结/carry/覆盖胜出/清除回落/临时名精化/老卡/
   prior_title 改源)+ serve set-anchor 助手冒烟 + node `--check` + playwright 快照。

## 验收

- **新卡**:开张即按使命自动冻主标题,**零手动**;之后不再漂。
- **副标题**:随 live title 实时变(`serve._freshen_progress_from_summaries` 叠加)。
- **改错的卡(含本主卡 `4d1cd841…`)**:⌄ → ↻ 刷新主标题 → 改成「claude-stray 驾驶舱」,
  5 秒搞定,不惊动其它卡。
- 侧栏所有卡两行清晰;右侧资源两行、状态常驻可读。

## 文件路径

`docs/design/DD-037-card-naming-v2.md`
