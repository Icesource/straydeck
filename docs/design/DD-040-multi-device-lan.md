# DD-040: 多端统一入口(局域网版)—— 手机/iPad 选机器进驾驶舱

**Status**: Design 定稿 2026-06-15(4 项取舍 grill 收敛,实现中)
**Author**: Claude (with user)
**相关**: [DD-059](DD-059-card-and-agent-lifecycle.md)（注意力模型）、
DD-051（当前桌面宿主）、本 DD 的多端入口决策

## Why

用户场景从「躺床上扫一眼谁在等我」升级为**多端统一入口**:在手机/iPad 上选
`Mac | Win`,进对应机器的驾驶舱,躺床上也能干活 —— 既能干公司 mac 的活,也能
干私人 Win 台式机上的项目(游戏开发/AI 视频)。

主力环境:**Mac(公司机,安全管控)** 与 **Win(私人高性能台式机)**。设备通常同
局域网。

## 安全前提:局域网直连 ≠ 内网穿透(决定整个架构)

- **内网穿透**(ngrok/frp/Tailscale/ZeroTier/反向 SSH):公网↔机器打通,或桥接
  内网服务出去。公司 DLP/EDR 监控/封杀 → **公司 mac 禁用**。
- **局域网直连**(同 wifi,手机直连 mac 的 LAN IP,纯 TCP,无第三方无隧道):同
  AirDrop/投屏/本地 dev server/打印机共享一类,**通常不算穿透**。

按「禁止内网穿透」字面规则,局域网直连大概率不违规。但公司托管 mac 上有别的层会
**挡或记录**(非违规):macOS 防火墙(强制时拦入站,会弹窗问允许 Python)、EDR
记录监听端口(`0.0.0.0` 比 `localhost` 显眼但属常见 dev 行为)、always-on 零信任
VPN(一般排除 RFC1918 本地子网)、AP 客户端隔离(连不上,非违规)。

**降足迹策略(本设计内建)**:`--lan` 才开,**默认 `127.0.0.1`**;开时优先绑探测到
的 LAN 网卡 IP(而非全网卡 `0.0.0.0`),只在家 wifi 监听,公司以太网/VPN 上沉默;
强制 token;沿用非特权端口 9876。用户自行确认贵司「同 LAN 设备直连本机端口」是否
允许 —— 工具默认 off,开不开由用户定。

## 4 项取舍决议(grill 收敛,全选推荐项)

| # | 取舍 | 决议 | 理由 |
|---|---|---|---|
| ① 移动能力 | 只读 / **+轻量驾驶** / +内嵌终端 | **+轻量驾驶** | 只读基础上能给卡发消息、spawn 子卡(复用 `/api/send`、`/api/new-session`);躺床上能推进/开活,不引入移动端难用的重交互。终端后置。 |
| ② 寻址 | **mDNS `.local`** / 静态 IP / 手填 | **mDNS** | `mac.local`/`win.local`,macOS(Bonjour)+Win10+ 自带广播,iOS 原生解析,DHCP 换 IP 不怕。零代码(系统自带)。 |
| ③ Win 远程 | **仅 Win 装 Tailscale** / 全 LAN-only | **仅 Win Tailscale** | 私人机不受管控,装 Tailscale 离家也能驾驶 Win 项目;**mac 严格 LAN-only**。两台策略不同各自最优。 |
| ④ 形态 | **Web/PWA 先行** / 原生 App | **Web/PWA** | `/m` 网页今天就能用、可加主屏当 app,以后无痛包 Tauri(低后悔,符合 CLAUDE.md)。 |

## 架构

- **两台各跑 `stray serve`**;新增 `--lan`(或 `STRAY_BIND`):绑 LAN 网卡 IP +
  强制 token。默认 `127.0.0.1` 免 token,**桌面零影响**。
- **鉴权**:首次生成静态 token 存 `cache/config.json`;**非 loopback 请求**强制校验
  (`?k=<token>` 或 `X-Stray-Token` 头),loopback 旁路。
- **`/m` 移动页 = 入口 + 机器切换器**:顶部 `Mac | Win` 切换,每台的
  `{name, baseURL, token}` 存手机 localStorage;复用各机 `/api/data`(CORS 已放开)。
  默认视图 = needs_you 置顶的减负 triage;轻量驾驶 = 发消息/spawn。
- **寻址**:文档用 `<hostname>.local:9876`,无需代码。
- **Win 离家**:Win 上装 Tailscale,手机加 Win 的 tailnet IP 为一台机器条目即可;
  纯运维,无代码。

## 实现切片

1. **serve.py**:`--lan`/`STRAY_BIND` 绑 LAN IP + token 生成与校验(loopback 旁路)。
2. **`/m` 页**:`bin/mobile.html` + 路由;机器切换器 + needs_you triage(只读)。
3. **轻量驾驶**:发消息(`/api/send`)、spawn 子卡(`/api/new-session`)接入 `/m`。
4. **文档**:LAN 启用、mDNS 寻址、Win Tailscale、防火墙/EDR 足迹说明。

## 非目标(本卡不做)

- mac 上的任何内网穿透。
- 移动端内嵌 ttyd 终端(后置,见 ① 决议)。
- 原生 App / Tauri 打包(后置,见 ④ 决议)。
- 推送(纯拉取;真要推后置成 ntfy/Bark 单行去抖、可关)。
