# ui-dev — UI 沙盒与真实隔离验证

做任何大功能前,**先在这里把 UI 设计敲定,再去接后端**。省掉「改了才发现视觉/交互不对、
来回返工」的坑(用户 2026-07-14「UI/前端先行」)。

## 是什么

把**真正的 `bin/cockpit.html`**(零改动)用**纯假数据**跑起来,不需要真 serve / ttyd /
真会话。浏览器看到的是 100% 真实的 UI + 假数据。

原理:cockpit.html 的数据全走 `fetch(location.origin+'/api/...')` + SSE + `/term` iframe。
`mock-serve.py` 发真的 cockpit.html + 把所有 `/api/*` 端点喂 `fixtures.py` 的假数据。

## 两种跑法

### A. 浏览器层(快,调网页 UI)

```sh
python3 ui-dev/mock-serve.py            # → http://127.0.0.1:9899
```

浏览器打开。看板 + 工作面(cockpit 的 `#surface=<sid>` 模式)都能调。**改 `bin/cockpit.html`
或 `ui-dev/fixtures.py` → 刷新即见**(现读,不重启;改 `mock-serve.py` 本身才重启)。
适合调卡片/分带/资源/子卡这些**网页**的样式与交互。

#### 完全隔离的 Docker 验证

状态内核也可以跑在一套**真实 Stray + 真实 ttyd + 真实 Codex** 环境中。它只读注入宿主的
Codex 登录凭据；cache、Codex JSONL、terminal registry 和可写 Git 仓库全部使用独立 Docker
volume，不读取或写入宿主的真实会话，也不会重启当前 9876 或桌面壳：

```sh
docker compose -f ui-dev/compose.state-kernel.yml up --build -d
```

需要带着当前 Codex 与 Claude 历史测试时，复制一份完整快照到 Docker 私有卷（不是宿主目录
挂载，不会写回）；现有 Layer-1 摘要也会一并复制，避免为了展示旧卡重新消耗额度：

```sh
bash ui-dev/import-history-snapshot.sh
```

从容器的 `/data/cache/lan_token` 读取 token 后，本机打开
`http://127.0.0.1:19876/?k=<token>`；同一局域网的 Windows 使用
`http://<Mac-LAN-IP>:19876/?k=<token>`。新建任务时选择建议目录 `/workspace/sandbox`，可以真实
创建 Codex 卡片、worktree、文件、提交和 JSONL。彻底删除测试数据使用：

```sh
docker compose -f ui-dev/compose.state-kernel.yml down -v
```

### B. 整个软件层(真桌面壳 + 假数据)

```sh
bash desktop/dev/run-mock.sh
```

跑【真桌面壳】(灵动岛 / 看板 / 工作面 / dock),连 mock-serve 假数据。**桌面端的原生行为
——⌥1/2/3 切换、全屏独立 Space、工作面悬浮、毛玻璃、打字(占位终端)——全是真的**,因为
是真 Tauri 壳;数据全假,不碰真 serve / 真 cache / 真会话。灵动岛和看板都从同一个 mock 后端
拿数据。⌘Q 退出会一并停 mock-serve。

> ⚠️ 为什么 B 要跑真壳:**切应用/全屏/悬浮/毛玻璃是 macOS 原生窗口行为,不是网页**,纯浏览器
> (A)给不了。要调这些,只能真壳 + 假数据。run-mock 连的是 :9898,**不撞真 9876**。
> 有 `tauri dev`(run-real)在跑时先停掉它(会和 cargo build 抢锁)。

浏览器 Mock 与真桌面壳 Mock 的终端仍是占位黑框；上面的隔离 Docker 使用真实 ttyd + Codex。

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
