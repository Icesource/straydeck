# DD-038 · 挂起态(parked)— 注意力第三态

> 状态:**已实现交付**(用户拍板②=到点不弹等你、留挂起带变暖色;其余按推荐)。
> serve:parked.json + /api/park,unpark + sidecar 叠加;cockpit:挂起带 + 对话框。
> tests/test_parked.py(6 例)+ playwright 实测均通过。commit de…/499d7bf。
> 范围已由用户拍板:手动挂起 + 设唤醒时间 + 到点自动醒 + 随时解挂;**不做**资源联动自动唤醒(留扩展点)。

## 一句话

给卡片加一个用户**主动按下**的「挂起」态:卡在外部限制(等评审、封网)、**现在啥也做不了**的卡,从「等你」请走,**不抢注意力**,到设定的唤醒时间**自动弹回**。

## 三态分清

| 态 | 谁触发 | 含义 | 注意力 |
|---|---|---|---|
| 等你 needs_you | 系统判定 | 你现在得动手 | 抢,置顶 |
| 搁置 paused | 被动(时间衰减) | 没人管、自然休眠 | 折叠淡出 |
| **挂起 parked(新)** | **用户主动按** | **卡在外部、有唤醒时间** | **不抢,到点自动醒** |

## 5 个关键决策(含推荐)

**① 新带 vs 复用搁置 → 推荐:新增独立「挂起」带。**
搁置=被动衰减、按时间自然折叠;挂起=主动+带唤醒时间。语义正交,复用会把「主动按下」和「没人管」混成一锅。`RANK`:挂起排在 `done`(4)之后、`paused` 之前 → 挂起=5,搁置降到 6。两者都 `collapse:true`,但挂起给独立 glyph(`🅵`/`⏾`)和「挂起中·周一唤醒」文案,跟搁置一眼分得开。

**② 到点醒了弹去哪 →(用户拍板)不弹「等你」,继续留在挂起带,只用特殊颜色提醒。**
挂起就是「我现在不想被它打扰」——到点也别硬抢注意力。卡**始终留在挂起带**,只是 `now >= wake_at` 后这一行换成**到点高亮色**(暖色,区别于挂起中的冷灰),文案 `⏰ 到点了 · 可继续`。折叠的挂起带头部显示 `⏾ 挂起 · N(1 到点)`,这样即使折叠也能看见有卡醒了。到点行除「解挂」外多给「**再挂 / 改时间**」,用户可继续调大挂起时间,不必解挂再挂。`bandFor` 因此更简单:**挂起态一律落挂起带**,`wake_at` 只决定行内颜色,不改 band 落点、不存在「弹回等你」的跳带逻辑。

**③ 存哪(扛 Layer-2 重建)→ 推荐:新建 `cache/parked.json`,完全照搬 `deleted_ids.json` 模式。**
```json
{ "version": 1,
  "parked": [{ "id": "...", "sessions": ["..."], "wake_at": "2026-06-16T01:00:00Z",
               "note": "等 MR 评审", "parked_at": "2026-06-15T..." }],
  "updated_at": "..." }
```
服务端 `/api/park` `/api/unpark` 写入(走 `_cache_lock("overrides")`)。在 `/api/data` 出口做 **sidecar 叠加**(同 resource_events 路子):把 `parked_until` / `parked_note` 注到对应 initiative 上。classify/Layer-2 永不碰它 → 重建打不掉。`bandFor` 只读 `init.parked_until`,保持纯函数。

**④ 设唤醒时间 UI → 推荐:点「挂起…」弹轻量 popover,快捷 chip + 自定义。**
chip:`明天上午` / `周一` / `3天后` / `1周后` / `自定义`(date-time input)。默认高亮「明天上午」。不上重模态。

**⑤ 驾驶舱呈现 → 推荐:折叠的「挂起」带,行内倒计时 + 解挂,到点变色。**
折叠带头部「⏾ 挂起 · N(M 到点)」;展开每行两态:
- 挂起中(冷灰):`挂起中 · 周一上午唤醒`(相对时间)+「解挂」。
- 已到点(暖色高亮):`⏰ 到点了 · 可继续` +「解挂」+「再挂/改时间」。
归档/删除按钮旁也放一个「挂起…」。

## 优先级规则(bandFor 落点)

```
sealed → done
live running(会话真的在跑)→ running，并隐式解挂(你在动手就不算挂起)
parked(无论 now 与 wake_at)→ parked 带          ← 新增,高优先级;一律落挂起带
   ├ now <  wake_at → 行内冷灰「挂起中 · 周一唤醒」
   └ now >= wake_at → 行内暖色高亮「⏰ 到点了 · 可继续」(不跳带)
…（现有 needs_you/done_unread/… 级联不变)
```
- **到点不跳带、不抢注意力**:挂起态永远在挂起带,`bandFor` 每轮(8s 轮询)只用 `now` vs `wake_at` 决定行内**颜色**,不改 band。
- **无需后台线程**:到点变色纯客户端瞬时生效。服务端只做**收尾 GC**:复用 `_resource_poll_loop` 清掉已解挂的残留条目;未来挂这里发系统通知。

## 明确不做(留扩展点)

- **资源联动自动唤醒**(MR merged 自动醒)本期**不做**。`parked.json` 的 `wake_at` 已是统一唤醒信号:未来 DD-035 S4 资源监听器只需在 MR merged 时把某卡 `wake_at` 改成 `now`(或直接解挂),即可零改造接入。设计为此预留,不实现。

## 改动面(确认后)

- `bin/serve.py`:`PARKED_JSON` 常量 + `_handle_park`/`_handle_unpark` + do_POST 路由 `/api/park` `/api/unpark` + `/api/data` sidecar 叠加 + `_resource_poll_loop` 末尾 GC。
- `bin/cockpit.html`:`BANDS`/`RANK` 加 parked;`bandFor` 加两条优先级;挂起 popover + `park()`/`unpark()`;行内倒计时与「挂起…/解挂」按钮;主题色变量。
- 小步提交;每次 commit 前 `git pull --rebase`(main 上有并行子卡同动 cockpit.html)。
