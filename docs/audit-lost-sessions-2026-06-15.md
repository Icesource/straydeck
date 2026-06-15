# Sessions 丢失存量审计 (2026-06-15)

任务 B：扫 `cache/dashboard.json` 找「非 sealed 且 `sessions: []`」的受害卡，
推断 origin sid 回填。

## 结论：0 受害卡，无需回填

| 指标 | 值 |
|---|---|
| 总卡 | 24 |
| sealed（设计上 `sessions:[]`，正常） | 2 |
| 有 sessions 的活卡 | 22 |
| **非 sealed 且 sessions 空（受害）** | **0** |

唯二空 sessions 卡均为 `sealed / archived`，是合法的冻结历史卡：
- `HSF app-doc strip-group 清洗(探索后弃用)`
- `调试 proxy 环境变量来源`

## 关键发现

1. **当年 1775d20 的真实受害卡已自愈**。
   `HSF app-doc 身份规范化与去重索引（FQCN）` —— 即守卫提交的案例卡 ——
   现状 `sessions: 1, status: paused`，会话已就地还回并随 carry-forward 保留。

2. **任务假设的安全网 `restore_lost_sessions()` 已不在代码里**。
   它在 1775d20 加入，DD-033(72fe8c4「Layer-2 全面机械化，AI 路径与九道防御
   工序删除」)随旧 classify.py AI 路径一并删除。当前**无 sessions 掏空守卫**。

3. **但裸奔无风险——掏空的元凶已结构性消除**。
   掏空 bug 的来源是旧 Layer-2 的 **AI 分类**会「忘记」把会话列进卡。
   DD-033 后由 `_assemble.py` 机械装配，每卡硬编 `"sessions": [sid]`
   (`bin/_assemble.py:257`)——确定性，非 AI 决策。没有 actor 再能掏空。

## 处置

用户决定：**只交审计结论，不补守卫**(2026-06-15)。
守卫防的是已被 DD-033 删除的 AI 路径，重新实现属冗余。
若未来重新引入任何 AI 改写 dashboard 的路径，需同步重建该守卫。
