# 多端:在手机 / iPad / 另一台电脑上访问这台机器的 stray

同一 wifi 下,从别的设备访问这台机器的驾驶舱:
- **手机 / iPad** → 移动页 `/m`:扫一眼谁在等你、回一句、派子卡、和会话聊天。
- **另一台电脑** → 完整桌面驾驶舱 `/`:看板、卡片、产出、**内嵌终端(经代理)**。

设计取舍见 [`docs/design/DD-040-multi-device-lan.md`](design/DD-040-multi-device-lan.md)。
**纯局域网直连,绝不内网穿透** —— 对公司管控的 mac 安全(见末尾「安全」)。

---

## 1. 在这台机器上开启局域网访问

默认 `stray --serve` 只绑 `127.0.0.1`(别人连不到)。两种方式开启外部访问:

**A. 页面里点开关(推荐,免重启)**:驾驶舱右上角 **📱** → 拨开关。即时生效,
面板里直接给出手机/电脑用的地址 + token(各带「复制」),不用碰命令行。

**B. 启动时带 `--lan`**:
```sh
stray --serve --lan
```

启动横幅会打印手机要用的地址和 token:

```
[serve] LAN mode: reachable from your phone/iPad on this wifi.
        mobile view :  http://192.168.1.23:9876/m?k=AbC123…
        via mDNS    :  http://your-mac.local:9876/m?k=AbC123…
        token       :  AbC123…   (loopback needs none)
        ⚠ same-LAN only — never tunnel a company-managed mac.
```

- **桌面不受影响**:主监听仍在 `127.0.0.1`(免 token);`--lan` 只是*额外*在你
  的 wifi 网卡 IP 上再开一个监听,且强制 token。
- **绑哪个 IP**:自动探测家里 wifi 的私网地址(`192.168.*`/`10.*`/`172.16-31.*`)。
  探错了(比如选了 VPN 隧道那张看着像私网、手机却连不上的网卡,或你的真 wifi 是
  `30.x` 这类非私网段被跳过)→ 用 **`STRAY_LAN_IP=<手机能连的那个IP> stray --serve --lan`**
  显式指定手机面向的网卡(仍保留 loopback 免 token,只多绑这一张)。指定后**自动
  换网跟随会让位给你**(不再自动改这张),所以换 wifi 时记得更新它。
- **token**:每台机器一个,存在 `cache/lan_token`,只在横幅和该文件里出现,
  不会进 `/api/data`。重置:删掉 `cache/lan_token` 再启动。

## 2. 在手机上打开

1. 手机和电脑在**同一个 wifi**。
2. 浏览器打开横幅里的 **mobile view** 或 **mDNS** 地址(带 `?k=…`)。
   - `*.local` 走 mDNS,macOS/Win10+ 自带,iPhone/iPad 原生解析,换 IP 不怕。
   - 不通就用 `192.168.…` 那个数字地址(见「排查」)。
3. iOS Safari:分享 → 「添加到主屏幕」,就有个 app 图标(纯网页,免装)。

第一次打开会自动把**这台机器**记下来(名字取自主机名,可改)。

### 一个固定不变的网址(换 wifi 也不用改)

**用 `*.local` 那个地址当永久书签** —— 比如 `http://your-mac.local:9876/m?k=…`。
主机名不随网络变,白天公司 wifi、晚上回家 wifi,**同一个书签都能用**:

- mDNS 把 `your-mac.local` 解析成 mac 当前网络下的 IP(自动跟着变)。
- serve 也会**自动跟随换网**:每 20 秒探测一次当前 wifi 的 IP,换网了就把监听挪到新
  IP(日志 `network changed → LAN listener moved to …`)。所以换 wifi 后**不用重启
  stray、不用改书签**,等几十秒(或在页面点 ↻)即可。
- 数字 IP(`192.168.…`)会随网络变,**别拿它当书签**;它只是 `.local` 不通时的备用。
  token 自始至终不变。

## 3. 在另一台电脑上打开完整桌面驾驶舱

手机看的是精简的 `/m`;另一台**电脑**屏幕大,可以开**完整驾驶舱** `/`(带内嵌终端):

```
http://your-mac.local:9876/?k=<token>
```

- 第一次带 `?k=` 打开即可;token 会种进该浏览器(cookie),之后直接
  `http://your-mac.local:9876/` 也能进。
- **内嵌终端能用**:终端经 `:9876` 反向代理(ttyd 本身绑 loopback,远程到不了,
  所以走代理)。点卡片「终端」就能在另一台电脑上 resume 会话、敲命令。
  - 首次打开某条**老会话**的终端会重起一下(它的 ttyd 建于代理之前),之后秒回。
- 看板、卡片、产出、发消息、spawn 全部可用。

### 把当前 Stray 一次搬到 Mac mini

这不是同步。它只是把当前状态复制一次；导出后原电脑照常使用，两边以后各自演进。

在原电脑导出一个文件（导出不会停 Agent，也不会修改 Card）：

```sh
stray export ~/Desktop/my-stray.straypack
stray inspect-pack ~/Desktop/my-stray.straypack
```

把文件传到 Mac mini。先停掉 Mac mini 上的 Stray，再导入；`--projects-root` 是项目和
worktree 在 Mac mini 上重建的位置：

```sh
stray stop
stray import ~/Downloads/my-stray.straypack --projects-root ~/Code
stray --serve --lan
```

包里包含 Card/Session/工作台、summary、Git 全部分支历史（bundle）加未提交改动和
untracked 文件（干净的 tracked 文件由 bundle 还原，不重复打包）、非 Git 目录的全部
文件、Claude/Codex transcript、用户 Skills，以及语言/主题/默认 Agent。它不包含 PID、
终端、锁、凭证、LAN token、日志、依赖和构建产物；Mac mini 第一次打开卡片时会创建
自己的终端运行时。目标位置已有不同内容时导入会直接报冲突，不会静默覆盖。

先用 `stray export --dry-run` 预览：它只读地列出会带走哪些卡、哪些项目目录、每个
transcript 的原始/保留体积和总量估算，不写任何文件。确认后再真正导出。

导出按卡片状态划定范围：active/snoozed 卡全量（项目目录 + transcript）；archived 卡
只带卡片历史（快照行 + summary），不带 transcript 和工作区；已删除的卡只留墓碑。
Codex transcript 还会自动瘦身：codex 每次压缩上下文都把整份替换历史追加成一条
`compacted` 记录，长命会话的 rollout 会被过期快照撑到几个 GB。打包时永远保住
resume 核心（会话头 + 最后一份快照 + 其后全部记录），再按每会话预算
（`--transcript-cap-mb`，默认 64）从新到旧回填旧历史；resume 重建结果不变，
源机器上的原文件不做任何修改。

之后在原电脑的完整驾驶舱顶部点当前数据源（默认显示“本机”）→“添加 Mac”，粘贴
Mac mini 的完整访问地址，例如：

```text
http://mac-mini.local:9876/?k=<Mac mini 的 token>
```

Stray 会先检查目标 `/ping`，成功后才加入。点击“Mac mini”会整页切到那台主机，因此
页面、API、SSE 和内嵌终端都来自 Mac mini；切回“本机”也只是换连接，不会复制、归档
或冻结任一端的数据。手机仍然可以直接收藏 Mac mini 的 `/m?k=…`。

### 在 Windows Chrome 里复用一个 MR 小浏览器

企业 SSO 在普通跨站 iframe 里可能因为第三方 Cookie 限制反复跳回登录页。可选的
**Stray Companion** 会把 MR 等远程页面放进一个可复用的 Chrome popup；它是浏览器
顶层页面，直接沿用 Windows Chrome 已有的登录态。本地 Markdown、HTML、源码、图片、
PDF 和 git diff 仍在工作面内联打开。

1. 在 Windows 下载 `http://your-mac.local:9876/stray-companion.zip`。
2. 解压到一个长期保留的目录。
3. 打开 `chrome://extensions`（Edge 用 `edge://extensions`），开启「开发者模式」。
4. 点「加载已解压的扩展程序」，选择包含 `manifest.json` 的 `stray-companion` 目录。
5. 刷新一次 Stray。之后点击任意远程资源都会打开或复用同一个小窗口；窗口最后的
   位置和尺寸会保留。

扩展不会把 Cookie 复制给 Mac，也不会保存凭证；远程页面只是运行在同一个 Chrome
Profile 的普通顶层窗口里。

## 4. 加第二台机器(Win)

在 Win 上同样 `stray --serve --lan`,记下它的地址 + token。
手机 `/m` 页顶部点当前机器名 →「添加一台机器」，给它取名后直接粘贴 Win 横幅里的
完整 `/m?k=…` 地址。也可以分开填写 `http://your-pc.local:9876`（或数字 IP）和 token。

保存前 Stray 会验证目标的 `/ping` 和 token；通过后自动切到新机器。以后点顶部机器名，
就能在底部机器列表里切换、编辑或删除连接。切换只改变当前查看的数据源，不会复制或
修改任一机器上的 Card。

## 5. 在手机 `/m` 上能做什么

- **先看注意力**：首屏直接说有几件事等你、几个 Agent 仍在跑；「全部 / 等你 / 在跑 /
  待看」四个按钮可以快速筛选。子卡仍嵌在父 Card 下，子卡等你时会把父 Card 提上来。
- **再展开细节**：Card 默认只显示名字、状态、原因和活动时间。点开后才显示进展、产出、
  挂起、归档、合并、关闭和派子卡等动作。
- **聊天对话**：点开 Card →「打开对话」，即可读最近消息并回一句；会话不在线时点
  「唤醒」再继续。手机返回键或页面左上的返回都会回到原来的 Card 列表。
- **安全操作**：归档、强制合并、强制关闭和删除机器使用页面内确认，不会弹浏览器原生
  对话框；连接中断时保留上次结果，并在顶部标明状态。
- 页面每 12 秒拉取一次，切到后台时暂停；不推送、不打扰，也不在手机保存 Card 副本。

(电脑上的完整驾驶舱 `/` 见上面第 3 节 —— 那里还能开内嵌终端。)

## 6. 离家也想连自己的 Win(可选)

公司 mac **不要**装任何穿透工具。但 Win 是私人机,可单独装
[Tailscale](https://tailscale.com):

1. Win 装 Tailscale 登录,记下它的 tailnet IP(`100.x.y.z`)。
2. 手机也装 Tailscale 登录同一账号。
3. `/m` 里把 Win 那台的地址改成 `http://100.x.y.z:9876`,token 不变。

这样在外面(走 Tailscale 私有网)也能驾驶 Win 的项目;mac 始终只在家局域网可达。

## 7. 安全

- **局域网直连 ≠ 内网穿透**。这里手机直连本机 LAN 端口、纯 TCP、无第三方、流量不
  出你家网络 —— 和 AirDrop / 投屏 / 本地 dev server 同类。按「禁止内网穿透」的字面
  规则通常不违规。**但请按贵司 IT 红线自行确认**「同 LAN 设备直连本机端口」是否允许。
- **足迹最小**:默认 off;`--lan` 只绑 wifi 网卡 IP(不是 `0.0.0.0`),公司以太网/VPN
  上完全沉默;非 loopback 一律要 token。
- **防火墙**:macOS 若强制开「阻止所有传入」,首次会弹窗问是否允许 Python 接收连接
  —— 允许即可;若被静默拒,手机就连不上(不是违规,是被挡)。
- token 是静态长串,走明文 http(局域网内)。它只是把「同 wifi 的人也能看你驾驶舱」
  收紧成「拿到 token 的人才能」。别把带 `?k=` 的链接发到外部。
- **内嵌终端 = 完整 shell**。开启局域网访问后,它也经 `:9876` 暴露(同样 token 守门、
  只在同 wifi)。拿到 token 的人等于能在这台机器上开终端 —— 所以更要管好那条链接;
  不用时在 📱 面板把开关关掉,连远程入口一起关。

## 排查

| 现象 | 多半是 |
|---|---|
| `.local` 打不开 | 路由器/设备 mDNS 不稳 → 改用横幅里的 `192.168.…` 数字地址 |
| 数字地址也连不上 | 不在同一 wifi;或路由器开了「AP 客户端隔离」;或防火墙挡了传入 |
| 页面显示「鉴权失败」 | token 不对 → 点机器名重设,粘贴最新横幅里的 token |
| 横幅绑了 `0.0.0.0`,或手机连不上横幅给的 IP | 自动探测选错网卡(VPN 隧道/非私网 wifi)→ `STRAY_LAN_IP=<手机能连的IP> stray --serve --lan` |
| 对话里发消息没反应 | 会话没在跑 → 点「唤醒会话」拉起来再发 |
| 另一台电脑上终端打不开/显示 127.0.0.1 拒绝 | 用的是旧页面 → 带 `?k=` 重新加载驾驶舱(种 cookie),老会话首次会重起一下终端 |
| 手机/电脑同 wifi 仍连不上 | 公司 wifi 常把设备隔到不同网段/开 AP 隔离 → 对比两端 IP 网段;不同就只能回家用 |
