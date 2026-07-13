# DD-046: 卡身份与 agent 会话解耦(card id ⊥ session id)

**Status**: Implemented (2026-07-13) — S1-S3 shipped on branch worktree-task-37521a
(commits 7cb8bb2 / e8d4cf7 / 42826d1). `sessions[]` shape kept as bare-sid list
(all consumers read it that way); the rich `{agent,from}` segments live in the
`_cards` registry instead. `_created` claude path left untouched (avoids id drift).
**Author**: Claude (sub-card) + 用户(设计主张来自用户)
**Date**: 2026-07-09
**Predecessors**: DD-016(卡=单 session)、DD-027(placeholder→real 交接)、
DD-030(创建即公民 / `_created` 注册表)、DD-033(`_migrate_card_ids`)
**Enables**: DD-045(可替换底层 agent / codex 接入)

> 本 DD **只做设计**,不含实现。

---

## 0 — Problem

现在卡的对外 id **字面等于**会话 id:

```python
cid = "card::" + sid                                    # _assemble.py:251
"id": "card::" + sid if sid else "pending::" + token    # _created.py:273
```

这条等式带来三个问题,一个比一个硬:

**(1) 卡 id 在生命周期中途会变。** 卡出生时还没有 sid,叫 `pending::<token>`;
`capture_sid()` 拿到 sid 后,id 变成 `card::<sid>`。**这是一次改名**,前端得跟着换 key。
DD-030 自己的注释把这类交接称作 *"the bug engine of DD-027's placeholder→real-card swap"*
(`_created.py:7-8`)—— 而它自己仍然保留了这次改名。「卡改名 / 卡重复 / 卡消失」的一部分
根因在此。

**(2) 会话 id 换了,卡就断链。** `codex fork` 会生成新 thread id;会话断裂/重开同理。
在「id = sid」的模型下,新 sid = 新卡,历史从卡上消失。

**(3) 不能预铸 id 的 agent 装不进来。** codex 没有 `--session-id`(DD-045 §2 实测),
sid 只能在进程启动后由 `SessionStart` hook 回填。若卡 id 必须等于 sid,卡就无法在
t=0 存在 —— 直接与 DD-030「创建即公民」冲突。

### 这不违反 DD-016

DD-016 的结论是**基数**:一张卡对应一个会话(聚类作废)。本 DD 改的是**标识符**:
卡不再拿会话的 id 当自己的名字。基数语义完全保留 —— 一张卡仍然只对着**一条会话线**,
只是这条线可以由多个物理 session 续接而成(resume / fork),而不是多个不相关任务的聚合。

### 一半的机制已经存在

`_created.py` 的注册表**本来就以 `token` 为主键**,`sid` 是后绑字段:

> *Shape — keyed by the creation `token`, indexable by captured `sid`.*
> *`register()` at creation (no sid yet). `capture_sid()` ~10s later when the child jsonl appears.*

**而且卡片 schema 里早就有 `sessions` 数组。** 实测线上 `cache/dashboard.json`(2026-07-09,31 张卡):

| 事实 | 数值 |
|---|---|
| 卡片字段含 `sessions` | ✅(与 `id` 并存) |
| `sessions` 长度分布 | `{1: 26, 0: 5}` —— 全部 ≤1 |
| `id == "card::" + sessions[0]` 的卡 | **26 / 26**(全部) |
| `sessions` 长度 >1 的卡 | 0 |

即:**`id` 与 `sessions[0]` 今天是纯冗余关系**。本 DD 做的事只有两件:
1. 让 `id` 不再从 `sessions[0]` 派生(出生即铸,永不变);
2. 把 `sessions` 的元素从裸 sid 字符串,升级为 `{agent, sid, from, started_at}`。

数据结构不用新建,**只是把已有字段的语义扶正**。

---

## 1 — Goals / non-goals

**Goals**
- 卡 id 出生即定,**到删除为止永不改变**(消除 placeholder→real 交接)。
- 卡与 agent 会话是**显式映射**,支持一卡多 session(有序链)。
- 支持多种 CLI 入口(claude / codex / 未来),包括**不能预铸 id** 的 agent。
- 零数据迁移。

**Non-goals**
- 不恢复 DD-016 作废的**跨会话聚类**(多个不相关会话合成一卡)。
- 不改会话级产物的命名(`cache/sessions|summaries|live/<sid>.*` 保持以 sid 为文件名)。
- 不改前端交互;卡 id 反而变稳定。

---

## 2 — Proposal

### 2.1 卡 id
```
card::<uuid4>          # stray 自铸,出生即定,永不变,与任何 agent 无关
```
不再有 `pending::` 这个**过渡形态**。「还没有会话」只是卡的一个**状态**(`starting`),
不是另一个 id。

### 2.2 会话链(1:N,有序)
```jsonc
{
  "id": "card::7f3a…",
  "status": "running",
  "sessions": [
    { "agent": "claude", "sid": "019f45be-…", "from": "startup", "started_at": "…" },
    { "agent": "claude", "sid": "01a0c7d2-…", "from": "fork",    "started_at": "…" }
  ]
}
```
- **末位 = `current_session`** —— 唯一活跃会话。分带、终端 resume、转录读取一律只看它。
- `from ∈ {startup, resume, fork, compact}` —— 记录这一段是怎么来的。
- 数组只增不减(历史不丢);删卡时整体消失。

> **不变量**:`current_session` 恒为末位,且恒定唯一。live 分带(`needs_you`/`running`)
> 只由 `current_session` 决定 —— 否则两个 sid 会各写各的 live 记录,分带打架。

### 2.3 反向索引(硬约束驱动)

**hook 只知道 sid,不知道卡 id。** claude 与 codex 的 hook payload 里都只有 `session_id`
(DD-045 §2.5 实测)。因此:

- `cache/live/<sid>.json` **继续以 sid 命名**(hook 写盘时只能这么写);
- serve 侧必须能 **`sid → card_id` 反查**,才能把 live 记录挂回卡上。

故注册表需**双向索引**:`card_id → sessions[]` 与 `sid → card_id`。反向索引是派生的,
可从正向重建(崩溃安全:以正向为准,启动时重建反向)。

### 2.4 会话级产物不动
`cache/sessions/<sid>.json`(`extract.py:257` 用 `path.stem`)、`cache/summaries/<sid>.md`、
`cache/live/<sid>.json` —— 这些是**会话的**产物,以 sid 为键天经地义。装配时通过
`card.sessions[]` 把它们聚到卡上即可。**本 DD 不碰它们。**

---

## 3 — Changes by component

| 文件 | 变更 |
|---|---|
| `bin/_cards.py`(新) | 卡注册表:`new_card()` 铸 `card::<uuid4>`;`bind_session(card_id, agent, sid, from_)`;`card_for_sid(sid)`;`current_session(card_id)`。双向索引 + 原子写 |
| `bin/_created.py:273/298` | 不再按有无 sid 切换 id;`register()` 直接铸卡 id,`capture_sid()` → `bind_session()` |
| `bin/_assemble.py:251` | `cid = "card::" + sid` → 由 `card_for_sid(sid)` 查回卡 id(查不到则视为「非 stray 创建的野生会话」,按现规则新建卡) |
| `bin/serve.py:3569-3570` | 删卡反解 `iid[len("card::"):]` → 直接用 card_id 查 `sessions[]` 再清理 |
| `bin/serve.py:485-570` `live_snapshot()` | 读 `cache/live/<sid>.json` 后,用 `card_for_sid(sid)` 挂回卡;**只认 `current_session` 的记录** |
| `bin/live-state.py` | 不变(仍以 sid 写盘) |
| `bin/_migrate_card_ids.py` | 不新增迁移;见 §4 |

**接口草案(签名,非实现)**
```python
def new_card(name, cwd, parent=None) -> str          # -> "card::<uuid4>"
def bind_session(card_id, agent, sid, from_) -> None # 追加到 sessions[],成为 current
def card_for_sid(sid) -> str | None                  # 反查(hook 路径要用)
def current_session(card_id) -> dict | None          # 末位;分带/resume 只看它
```

---

## 4 — Migration:零数据迁移

存量卡的 id 形如 `card::<sid>`。**把它当不透明字符串保留**——值不变,语义变(它只是个
id,不再"是" sid)。同时为每张老卡写入 `sessions: [{agent:"claude", sid:<原 sid>,
from:"startup"}]`,反向索引随之建立。

于是:老卡 id 不变(前端、外部资源挂载、父子链全部无感),新卡才用 `card::<uuid4>`。
**不需要跑 `_migrate_card_ids.py`。**

---

## 5 — Cost / risk

| 风险 | 说明 | 缓解 |
|---|---|---|
| **幽灵卡** | sid 永不回填(启动失败 / hook 没跑),卡永远 `starting` | 沿用 `_created.TTL = 900`:15 分钟无 session 绑定 → 判定失败启动,墓碑化。**注意:codex 的 `SessionStart` 是毫秒级到达(DD-045 §2.5),TTL 主要防的是进程根本没起来** |
| **反向索引不一致** | 崩溃/并发写导致 `sid → card` 丢失 → live 记录挂不回卡 | 反向索引仅作缓存,以 `sessions[]` 为唯一真相,启动时重建 |
| **`current` 歧义** | 一卡多 sid 后,若两条 sid 同时有 live 记录,分带会打架 | 不变量:只有末位是 current;非 current 的 live 记录一律忽略 |
| **野生会话** | 用户在终端直接跑 claude(非 stray 创建),`card_for_sid` 查不到 | 保持现状:`_assemble` 按会话新建卡,同时 `bind_session` 补登记 |
| **hook trust / 未装 hook 的 agent** | 拿不到 sid → 退化 | 退化为「按 cwd + 时间窗口捕获 jsonl」的旧路径(即今天 `capture_sid` 做的事),作为 fallback 而非主路径 |

---

## 6 — Alternatives considered

1. **1:1 覆盖式(卡只持一个 sid,fork 时覆盖)** —— 改动最小、最贴近现状。
   **否决**:`codex fork` / 会话断裂后,旧会话从卡上断链,转录与历史找不回来。
   而 fork 恰恰是 codex 的常用姿势。
2. **维持 `card::<sid>`,只为 codex 加 `pending::` 长期态** —— 保留改名交接,
   等于保留 DD-027 的 bug 引擎,且 codex 卡的 id 会在毫秒后突变。**否决**。
3. **卡 id 用 `token`(现有 `uuid4().hex[:8]`)** —— 8 位十六进制熵不足(2^32),
   卡数量上去后有碰撞尾风险。**改用完整 uuid4。**

---

## 7 — 与 DD-045 的关系

DD-045 的**唯一硬伤**是「codex 不能预铸 session id」。本 DD 一旦落地,那条硬伤
**从根上消失**:卡 id 本就与 agent 无关,codex 的 sid 只是 `SessionStart` 之后
`bind_session()` 进来的一个值。

因此 **DD-046 是 DD-045 Phase 0 的前置**:先解耦身份,再抽 `Agent` 接口,
`mint_session_id() -> str | None` 里那个 `None` 分支才有落脚点。
