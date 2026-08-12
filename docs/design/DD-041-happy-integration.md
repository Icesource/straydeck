# DD-041:Happy 接入 —— stray 终端内嵌 happy(多端驱动)

**Status**: Design 定稿(grill 收敛 2026-06-21,实现中)
**Author**: Claude (with user)
**相关**: [DD-059](DD-059-card-and-agent-lifecycle.md)（Runtime/Workbench）、
DD-040（多端 LAN）、外部 [Happy](https://github.com/slopus/happy)

## Why / 定位
多端的「驱动」交给 Happy(它一进程多客户端,手机/桌面无缝切、E2E、推送),
stray 保留它的价值层:**注意力看板 + webterminal 这个形态**。所以定位是
**「stray 里内嵌 happy」**:stray 的 ttyd 窗口里跑的就是 happy 接管的 claude。
stray = 看板 + 窗口 + 入口,happy = 驱动底座。

## 关键事实(grill 期实测得到)
1. **happy 不在交互态叠自己的 tmux**:`useTmux` 仅当 `TMUX_SESSION_NAME` 设置时才真;
   普通 `happy --resume` 直接起 claude。→ 只要 stray 起 happy 前 **`unset $TMUX`**,
   就是 **stray 单层 tmux → happy → claude**,没有嵌套。实测输入/滚动/复制/输出全正常。
2. **用法是 `happy <claude flags>`**(happy 本身即 Claude),不是 `happy claude …`。
   resume:`happy --resume <sid>`;新建:`happy --session-id <sid>`。
3. **按需唤起成立**:happy daemon 有 `spawn-happy-session / resumeSession / stopSession`
   RPC,定位就是「spawn sessions away from your computer」。**用户手机实测:优雅关闭的
   会话能从手机 resume**(硬杀的不行)。→ 不必全量常驻。
4. **内存**:单个**在跑**的 happy 会话 ≈ claude(~60-90MB)+ happy 运行时(~40-60MB,
   做 E2E+中继同步,每会话一个)+ CLI 壳(~13MB)+ 全局 daemon ~25MB(共享)。
   **优雅停掉 = 本地 ~0**(只剩中继侧历史)。所以开销由**并发在跑数**封顶,不是注册数。

## 设计决议(grill)
- **机制**:stray holder 内 `unset TMUX TMUX_PANE` 后起 `happy <flags>`(单层 tmux)。
- **范围**:**一个全局「全开 / 全关」开关**(默认关,按机器)。
  - 砍掉 per-卡开关 + 父子级联 —— happy 的风险是 per-机器(开不开外联),per-卡抠粒度无意义。
- **常驻策略**:**不全量常驻**。注册(各起一次进 happy)→ **优雅停省内存** → 手机/stray 按需唤。
  内存只花在「此刻真在跑的几个」。
- **硬约束**:停 happy 会话**必须优雅**(daemon stopSession / 善后信号),**绝不 kill -9**,
  否则会变成「唤不醒」的死会话。
- **合并不受影响**:子卡合并是独立 merge-agent + 纯 git(`_merge.py`),不依赖驱动终端的 tmux。

## 实现切片
1. **基础(已实测)**:`_wrap_in_holder` 在 happy 模式下 `unset $TMUX`;`_claude_launch="happy"`。
2. **全局开关 UI ✅ 已实现**:cockpit 📱 面板「🍵 Happy 驱动(全局)」switch → `GET/POST /api/happy`
   写 `cache/config.json {happy_terminal}`(`_set_happy_config`,保留其它键、加锁;`_happy_enabled()`
   每次开终端现读 → 下次开终端生效、无需重启)。`_happy_state` 暴露 enabled/installed/config/
   env_forced,未装 happy / `STRAY_HAPPY` 强制 / 配置已开但未生效都在 UI 标注。默认关。
3. **优雅停止机制 ✅ 已实测确定**:
   - **停**:`happy daemon stop-session <happySessionId>`(CLI,实测回 "Session stopped",
     daemon active 数减一、离开列表;= 手机 close 走的同一条 daemon stopSession)。
     也可 `POST http://127.0.0.1:<httpPort>/stop-session {sessionId}`(httpPort 见
     `~/.happy/daemon.state.json`)。**SIGTERM/kill 不行**(会变唤不醒)。
   - **拿 happySessionId**:`happy daemon list` 给 `{happySessionId, pid}`;stray spawn 时
     记下 happy CLI pid,起来后查 list 按 pid 映射到 hid,存「claude-sid ↔ hid」。
   - **唤醒**:stray 重开 = `happy --resume <claude-sid>`(实测可,claude 从 jsonl 起+重新注册);
     手机 = daemon spawn(用户实测可)。注:裸 `happy resume <hid>` 需 `agent.key`,我们两条
     真实路径都不走它,无关。
4. **注册 pass ✅ 已实现(范围已修正)**:对活跃卡逐张 `happy --resume <sid>`(注册)→ 映射 hid →
   `stop-session` 优雅停;覆盖「电脑没点开过」的卡。新建卡自动纳入。
   注:**关掉 stray 终端 ≠ 停会话**(daemon 会让它继续后台跑),省内存必须显式 `stop-session`。

   > **⚠ 实测修正(2026-06-21,daemon 日志铁证)**:注册 pass **只能同步历史(手机可读),不能让手机冷唤醒**。
   > 手机 resume 走 daemon `resume-happy-session` RPC,要求 session 仍被 daemon **跟踪**;而 `stop-session`
   > 把它移出跟踪 → 注册完(`ok+stopped`)再点手机 resume,daemon 报 `Session <hid> is not tracked by
   > this daemon`(失败 hid 正是注册表里 stopped 的那批)。grill 期「优雅停→手机按需唤」的假设**不成立**。
   > Happy daemon API:RPC `resume-/spawn-/stop-happy-session`;httpPort 路由 `/list /session-started
   > /spawn-session /stop /stop-session`。推断只有 **daemon 自己 spawn 的会话**停掉后仍可远程重唤,
   > `happy --resume` 直起的(本 pass 用的)一旦 stop 即唤不醒。
   > **当前决议(用户选)**:保持现状 —— 注册=同步历史;要在手机上**驱动**,先从驾驶舱终端打开那张卡
   > (起一个 running/tracked 的会话),手机即可 resume 加入。UI 文案已据此更正(注册按钮标「同步历史」)。
   > **未来若要真冷唤醒**:注册改走 daemon `/spawn-session`(session daemon-owned)或不 stop 保持常驻(费内存、限张数)。
   - **pid→hid 映射**:sessions.json 是 E2E 加密的,本地唯一链路是运行进程的 cmdline
     (`--resume <sid>`);`happy daemon list` 给 `{hid,pid}`,按 pid 的 `ps -o command` 反查 sid →
     `_happy_hid_for_sid`(对 LIVE daemon 实测 3/3 round-trip)。
   - **生命周期**(`_happy_register_one`):detached 无 ttyd 的 tmux holder(unset $TMUX 单层)起
     happy → 轮询 list 拿 hid → `stop-session`(失败重试 1 次,仍失败则**保留 holder 不硬杀**)→
     拆 holder;**注册超时(从未上线)= 没建中继会话 → 拆 holder 安全**。
   - **候选**(`_happy_register_candidates`):跳过 filed / 正在生成 / 已开终端(防 jsonl 分叉)/
     已注册(`force` 可重注册)/ `exclude`。
   - **触发**:`POST /api/happy-register` 后台串行+capped(峰值 +1 会话);`_happy_register_loop`
     每 240s 自动纳入新卡,**INERT 除非全局开关 ON** —— housekeeping,非会话看门狗。

## 非目标
- per-卡开关 / 父子级联(已砍)。
- 全量常驻在线(用按需唤起替代)。
- happy 会话命名(happy 现按路径标;命名要改 happy 源码,后话)。
