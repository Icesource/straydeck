# 多端:手机/iPad 上「谁在等我」

躺床上、离开电脑时,用手机扫一眼有没有卡在等你 —— 还能回一句、派个子卡。
设计取舍见 [`docs/design/DD-040-multi-device-lan.md`](design/DD-040-multi-device-lan.md)。

形态:一个移动网页 `/m`(只读 triage + 轻量驾驶),顶部切换 `Mac | Win` 等多台机器。
**纯局域网,绝不内网穿透** —— 对公司管控的 mac 安全(见末尾「安全」)。

---

## 1. 在每台机器上开启局域网访问

默认 `stray --serve` 只绑 `127.0.0.1`(别人连不到)。加 `--lan` 让同一 wifi 的手机能连:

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

## 3. 加第二台机器(Win)

在 Win 上同样 `stray --serve --lan`,记下它的地址 + token。
手机 `/m` 页顶部点 **＋**:

- 名字:`Win`
- 地址:`http://your-pc.local:9876`(或 `http://192.168.1.50:9876`)
- token:Win 横幅里的那串

保存后顶部就有 `Mac | Win` 切换,点一下进对应机器的驾驶舱。
(点**当前**高亮的机器名 = 编辑/删除它。)

## 4. 能做什么

- **看**:`等你` 置顶(needs_you),下面 `AI 在跑` / `完成待看` / `其他`(折叠)。
- **回一句**:点开卡片 → 「回一句给这张卡」→ 发送。注入这张卡**活着的终端**里的
  claude(等于在终端里替你回话)。卡没有活终端时会提示——去电脑上用终端 resume。
- **派子卡**:点开卡片 → 「派个子卡去做」→ spawn。在该卡的 worktree 起一个子卡跑你
  写的任务(等同 `stray spawn`)。仓库未被信任时会失败提示。
- 纯拉取,每 12 秒刷新(页面在后台时暂停),不推送、不打扰。

## 5. 离家也想连自己的 Win(可选)

公司 mac **不要**装任何穿透工具。但 Win 是私人机,可单独装
[Tailscale](https://tailscale.com):

1. Win 装 Tailscale 登录,记下它的 tailnet IP(`100.x.y.z`)。
2. 手机也装 Tailscale 登录同一账号。
3. `/m` 里把 Win 那台的地址改成 `http://100.x.y.z:9876`,token 不变。

这样在外面(走 Tailscale 私有网)也能驾驶 Win 的项目;mac 始终只在家局域网可达。

## 6. 安全

- **局域网直连 ≠ 内网穿透**。这里手机直连本机 LAN 端口、纯 TCP、无第三方、流量不
  出你家网络 —— 和 AirDrop / 投屏 / 本地 dev server 同类。按「禁止内网穿透」的字面
  规则通常不违规。**但请按贵司 IT 红线自行确认**「同 LAN 设备直连本机端口」是否允许。
- **足迹最小**:默认 off;`--lan` 只绑 wifi 网卡 IP(不是 `0.0.0.0`),公司以太网/VPN
  上完全沉默;非 loopback 一律要 token。
- **防火墙**:macOS 若强制开「阻止所有传入」,首次会弹窗问是否允许 Python 接收连接
  —— 允许即可;若被静默拒,手机就连不上(不是违规,是被挡)。
- token 是静态长串,走明文 http(局域网内)。它只是把「同 wifi 的人也能看你驾驶舱」
  收紧成「拿到 token 的人才能」。别把带 `?k=` 的链接发到外部。

## 排查

| 现象 | 多半是 |
|---|---|
| `.local` 打不开 | 路由器/设备 mDNS 不稳 → 改用横幅里的 `192.168.…` 数字地址 |
| 数字地址也连不上 | 不在同一 wifi;或路由器开了「AP 客户端隔离」;或防火墙挡了传入 |
| 页面显示「鉴权失败」 | token 不对 → 点机器名重设,粘贴最新横幅里的 token |
| 横幅绑了 `0.0.0.0`,或手机连不上横幅给的 IP | 自动探测选错网卡(VPN 隧道/非私网 wifi)→ `STRAY_LAN_IP=<手机能连的IP> stray --serve --lan` |
| 「发送」提示没有活终端 | 这张卡的会话没开着终端 → 去电脑用卡片『终端』resume 后再回 |
