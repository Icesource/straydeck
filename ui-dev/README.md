# ui-dev — UI 沙盒(纯 mock,不接后端)

做任何大功能前,**先在这里把 UI 设计敲定,再去接后端**。省掉「改了才发现视觉/交互不对、
来回返工」的坑(用户 2026-07-14「UI/前端先行」)。

## 是什么

把**真正的 `bin/cockpit.html`**(零改动)用**纯假数据**跑起来,不需要真 serve / ttyd /
真会话。浏览器看到的是 100% 真实的 UI + 假数据。

原理:cockpit.html 的数据全走 `fetch(location.origin+'/api/...')` + SSE + `/term` iframe。
`mock-serve.py` 发真的 cockpit.html + 把所有 `/api/*` 端点喂 `fixtures.py` 的假数据。

## 用法

```sh
python3 ui-dev/mock-serve.py            # → http://127.0.0.1:9899
STRAY_MOCK_PORT=9900 python3 ui-dev/mock-serve.py
```

浏览器打开打印的地址。**改 `bin/cockpit.html` 或 `ui-dev/fixtures.py` → 刷新页面即见**
(都是每次现读,不用重启本 server;改 `mock-serve.py` 本身才需重启)。

终端(ttyd)在沙盒里是个占位黑框——UI 设计阶段不需要真终端。

## 加新功能的 UI 时

1. 在 `fixtures.py` 里加/改一张卡(或新字段),覆盖你要设计的**新 UI 状态**;
2. 在 `bin/cockpit.html` 里写渲染 + 交互,刷新页面对着假数据调到满意;
3. **UI 定稿后**再回 `bin/serve.py` 接真数据 —— 这时字段形状已经在 fixtures 里定好了,
   后端照着填即可。

`fixtures.py` 里全是**假数据**(工作区名/卡名/MR 号都是编的)——**脱敏、可入仓**,
别放真实内网信息。卡片落在哪个分带由 `build_live()` 的 live 状态 + 卡自身
`status/parked_until/sealed` 决定(逻辑见 `cockpit.html` 的 `bandFor`)。

## 覆盖的分带(现有 fixture)

等你(needs_you,带 reason + MR/CR 资源 + 里程碑)· 在跑(running,带 done_unread 子卡)·
完成待查看(done_unread,MR 已合)· 闲置(idle)· 已完成(sealed)· 挂起(parked)· 归档(archived)。
