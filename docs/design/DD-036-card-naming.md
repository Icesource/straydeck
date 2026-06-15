# DD-036: 卡片命名 —— 名字直通 Layer-1 title,装配器不再焊死

**Status**: Implemented 2026-06-12(tests/test_card_naming.py + 全套回归)
**Author**: Claude (with user, grill 定稿)
**Predecessors**: DD-033(卡名下沉 Layer-1,Rule 15 prior 回喂防抖)、DD-030(占位名
阶梯)、DD-034(落地后子卡存活,× 关闭即删)、DD-029(id 与 name 解耦)

## Why

名字是用户在驾驶舱里区分卡片(尤其同一主卡下多张子卡)的唯一信息源。设计张力
(用户原话):名字要「相对稳定,但该更新时要更新」。

### 触发案例(生产数据,全程可考)

子卡 `344ad33b…`(`--name issue-pr-submit`):

1. spawn 任务 = **「了解仓库即可, 暂时不做任何动作」**——一张待机卡;
2. 第一轮 Layer-1 总结如实给出 title「HSF 工作区概览」,顶掉占位名落卡;
3. 用户**改派**它去提 ISSUE(meta-center 预发域名评估单),任务完成;
4. Layer-1 后续总结按 Rule 15 的改向豁免自纠:title = 「meta-center 预发域名
   评估单创建」——**正确的使命级名字已经产出**;
5. 但 `_assemble.card_name()` 让 prior 无条件赢,自纠的 title 被装配器丢弃,
   卡名永远停在「HSF 工作区概览」。

### 诊断

- 漂移(名字变成对话黑话)是旧 AI Layer-2 的历史病,DD-033 已根治;
- 现病是**僵死**:DD-033 矫枉过正,装配器 prior-wins 把 Layer-1 留的改向通道
  (Rule 15:「逐字节照抄 prior_title,除非根本目标真变了」)整个堵死;
- 生产实测(2026-06-12):全库 dashboard 名与 Layer-1 title 不一致的卡**只有
  触发案例这一张**——Rule 15 的 prompt 级防抖在主卡上已稳定运行,装配器的
  二道冻结是冗余且有害的。

## 决议(2026-06-12 grill 记录,六问)

1. **定名机制:直通 Layer-1 title**。卡名 = 每轮总结的 `title:`;稳定性的唯一
   职责方是 Rule 15 的 prior 回喂(当前卡名注入 `<prior_title>`,逐字节照抄,
   除非真改向)。否决:「第一次来回 AI 定名后冻结」(用户最初提案)——触发案例
   证明子卡会被改派,第一次来回 ≠ 最终使命,冻结即复发;「title_pivot 显式举证
   协议 + name_pinned 钉名 + prior_names 追溯 + /api/rename」(本文件首版草稿,
   见 git history)——机制过重,否决。
2. **`--name` 只当 slug/占位名**,Layer-1 title 一到即顶。它的实际用途是
   worktree/分支机器名,不是人读的卡名。
3. **委派任务喂给 Layer-1**:summarize 从 created-cards.json 取子卡的
   `initial_task`,注入 `<delegated_task>` 块;Rule 15 新增「命名使命,不命名
   阶段」条款(反例在册:「HSF 工作区概览」)。改派场景以对话为准。
4. **不加机械防抖**。直通后的残余风险 = Layer-1 偶发换措辞,prompt 级防线
   (Rule 15)已在生产验证;子卡短命,闪一下代价微小,坏了再加二轮确认缓冲。
5. **主子卡统一一条规则**。直通上线当天主卡零改名(实测仅触发案例一张不一致);
   无 title 的 13 张 DD-033 前老卡走 prior 继承,零扰动。
6. **生命周期零改动**:「任务完成即删」即现状——× 关闭 = 删 worktree+分支+
   注册表+墓碑(DD-025);land 后子卡存活,用户 × 才删(DD-034)。

## 方案

### `_assemble.card_name()`(机械,全部卡)

```
title 存在  → 卡名 = title[:60]          (直通;稳定性归 Rule 15)
title 不存在 → prior 名 → 「# 目标」首句 → created slug → ws 名   (老卡阶梯)
```

占位名升级规则(DD-030「好名字拷贝」)被直通自然包含,删除专用分支。

### Layer-1(语义,唯一会措辞的地方)

- `<delegated_task>`:子卡(注册表 parent 非空且 initial_task 非空)注入 spawn
  任务文本(截 500 字),要求 title 命名委派使命;用户改派则以对话为准。
- Rule 15 v2:新增「Name the MISSION, not a phase」条款;稳定性条款补一句
  「dashboard 现在直通你的 title——无谓换措辞 = 卡在 UI 上自己改名」。
- `<prior_title>` 回喂通路不变(`load_prior_title_for_sid`:dashboard 名优先,
  直通后两者恒等,环路自洽)。

### 不变量兼容

| 不变量 | 关系 |
|---|---|
| id 稳定(DD-029) | 直通永不碰 `card::<sid>`;回归测试断言。 |
| sealed 冻结 | 不涉及:sealed 卡 carry 逐字节,`mint_sealed_initiatives` 不变。 |
| 老卡零扰动 | 无 title → prior 继承;有 title 的存量卡 title≡name(实测)。 |
| 生命周期(DD-025/034) | 零改动。 |

## 实现

1. `_assemble.card_name()` 直通重写(prior-wins 与占位集合分支删除);
2. `summarize.py`:`CREATED_FILE` + `load_delegated_task_for_sid()` +
   `build_prompt` 注入 `<delegated_task>`;
3. `prompts/summarize-session.md` Rule 15 v2;
4. 回归:`tests/test_card_naming.py`(直通自愈触发案例 / 主子卡同规则 / 无 title
   保 prior / 阶梯兜底 / 截断 / id 不变 / delegated_task 加载与注入 / prompt 条款
   在册);`test_assemble.py::test_name_precedence`、`test_assemble_e2e.py` 按新
   语义更新。

## 验收

触发案例:下一轮 assemble,卡名从「HSF 工作区概览」自愈为 Layer-1 已产出的
「meta-center 预发域名评估单创建」,零人工干预。此后改派子卡的名字随使命走,
措辞抖动由 Rule 15 回喂压制。
