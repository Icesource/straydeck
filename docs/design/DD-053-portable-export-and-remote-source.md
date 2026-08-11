# DD-053：`.straypack` 导出导入与远程数据源

**状态**：Implemented（format v1）

**日期**：2026-08-02

**相关**：DD-040（LAN 多端）、DD-059（Card 运行时权威）、DD-051（桌面宿主所有权）

## 1. 问题

用户希望把当前 Stray 的卡片、会话、项目和 Skills 导出成一个文件，在 Mac mini 上导入
并继续使用；之后当前电脑可以在“本机”和“Mac mini”两个 Stray 数据源之间切换。

这个需求是一次性复制和远程访问，不是双向同步。导出后源端照常使用，Stray 不把它改成
只读、不归档卡片，也不限制用户继续在任一端工作。

不能直接复制整个 cache 或 `control-plane.sqlite`：其中的 PID、端口、tmux/ttyd、
owner lease 和 launch attempt 只属于源机器。项目 worktree 也包含源机器绝对路径，必须
在目标端重建。

## 2. 决策

Stray 提供三个独立能力：

1. 导出一个 `.straypack` 文件；
2. 在另一台 Stray 主机上显式导入；
3. 客户端选择当前连接本机还是远端 Stray。

三者不建立同步关系，也不聚合多台主机。数据源切换只决定当前页面和命令连接哪个
Stray，不修改任何一端的数据。

## 3. 范围

`.straypack` 默认包含：

- Card id、父子关系、名称、cwd、work_state；
- Session 链、Claude/Codex transcript 和必要的 provider 元数据；
- Workbench tab 顺序、Reader 状态、资源事实和用户 override；
- 提取结果与 AI summary，供目标端重建 dashboard read model；
- Card 引用的项目、Git 分支、worktree 和未提交修改；
- 用户安装的 Skills；
- 语言、主题、默认 Agent 等 allowlist 配置。

明确不包含：

- PID、端口、launch attempt、terminal runtime/adapter/holder；
- owner lease、锁、日志、成本账本和 `dashboard.json`；
- OAuth、API key、Keychain、LAN token 或其它凭证；
- ignored 依赖和构建产物；
- 系统内置 Skill 和插件缓存。

首版不做双向同步、导出后冻结源端、运行中 Agent 进程迁移、多主机聚合或公网 relay。
`.straypack` 可能包含源码和对话，用户负责通过可信方式传输和保存；包加密可以以后独立
增加。

## 4. 文件格式

`.straypack` 是一个 ZIP 容器，根目录包含版本化 `manifest.json`：

```jsonc
{
  "format": "straypack",
  "format_version": 1,
  "exported_at": "2026-08-02T10:30:00Z",
  "source": {
    "hostname": "my-macbook",
    "stray_build": "<source digest>",
    "control_plane_schema": 7
  },
  "sections": ["state", "agents", "skills", "projects"]
}
```

每个包内文件记录相对路径、大小和 SHA-256。导入器先验证版本、路径和哈希，只能解压到
临时 staging 目录；损坏包或路径越界必须在写入目标前失败。

状态由各 owner 输出逻辑快照，不能复制原始 SQLite 或兼容 JSON。目标端重新生成
`dashboard.json`，当前 Attention 从目标端的新事件重新观察。

## 5. 项目、Skills 与 Session

Git 项目按 common repository 去重。导出保存仓库历史和分支，并为每个 checkout/worktree
保存相对路径及工作区修改；导入时在用户选择的项目根目录重建仓库和 worktree，不能原样
复制源 worktree 的 `.git` 指针。非 Git cwd 作为普通目录归档并显示大小。

Skills 按 provider 和安装根保存，导入到目标机对应的用户 Skill 根。登录态和机器相关配置
由用户在目标端独立设置。

Agent transcript 随包复制，但只有经过真实 Claude/Codex 验收的组合才能标记为可原生
resume。若 provider 无法恢复原 sid，Card、历史和 summary 仍然保留，并明确显示需要创建
续接 Session；不能把“文件已复制”误报为“会话已恢复”。

## 6. 导出与导入

导出是只读快照：

- 不暂停或停止 Agent；
- 不修改源端 Card、配置、数据库或运行时；
- UI 显示导出起止时间和导出时仍在运行的 Card 数量；
- 导出后源端可以继续正常使用。

导入是显式 maintenance，持有与 `serve.py` 相同的 cache owner lease。普通 serve 启动和
HTTP read path 不得自动导入 `.straypack`。

导入顺序为：验证包、展开 staging、预检空间和冲突、恢复项目/Skills/Session、事务写入
逻辑状态、重建 read model。目标端导入的 Card 没有 live terminal、holder 或 attempt；
第一次打开时走普通 `OpenCard/ContinueCard`，创建目标端自己的运行时。

导入绝不静默覆盖。相同内容可幂等跳过；首版遇到项目路径、Card/Session id、配置或
Skill 文件冲突时整体停止，用户可改用另一个 `--projects-root` 或清理目标后重试。细粒度的
跳过、覆盖和另存交互以后再单独增加。包校验失败时不得写入业务状态。

## 7. 数据源切换

数据源是客户端本地偏好，不进入 Card Store 或 `.straypack`：

```jsonc
{
  "id": "mac-mini",
  "name": "Mac mini",
  "base_url": "https://reachable-stray.example",
  "auth_ref": "<local secure-storage reference>"
}
```

规则：

- 一次只选择一个数据源；
- 页面、API、SSE 和 `/term/` 全部来自同一 base URL；
- 切换不修改、同步、归档或冻结任一端 Card；
- 连接前读取 `/ping`，显示主机和 serve build；
- macOS Overlay 仍只管理本机 serve；format v1 的数据源选择器属于完整 cockpit 页面，
  选择远端后页面退回同源 Web workbench，不授权远端页面控制本机 serve；
- 手机可直接收藏目标主机的 `/m`，无需经过本机 Stray；
- 网络可达性沿用用户已有方案，本 DD 不指定 LAN、Tailscale 或反向代理。

## 8. 组件边界

实现时新增独立 transfer owner，避免继续扩大 `serve.py`：

| 组件 | 责任 |
|---|---|
| `bin/_transfer.py` | manifest、哈希、staging 和导出/导入编排 |
| `bin/_control_plane.py` | Card/Session/Workbench typed snapshot |
| resource owner | 资源事实与 override snapshot |
| Agent adapter | transcript 发现、安装和 resume 验证 |
| Git/worktree helper | 项目打包、重建和路径映射 |
| maintenance CLI | 用户入口和 cache owner lease |
| desktop host | 数据源注册和 Board/Overlay 同源切换 |
| cockpit/mobile | 显示当前源，不保存远端业务状态 |

## 9. 验收

1. 导出前后源端文件、SQLite snapshot 和运行时进程集合不变；
2. Card 关系、work_state、Session、资源和 tab 顺序在目标一致；
3. Git 分支、提交、工作区修改和 non-ignored untracked 文件在目标一致；
4. Skills 文件一致，凭证和 ignored 文件未进入包；
5. 导入后没有 terminal runtime；第一次打开只产生一个 Agent driver；
6. Claude/Codex 分别证明 resume，失败时准确显示续接状态；
7. 损坏包、路径穿越和取消冲突不产生部分业务状态；
8. 数据源切换后读写和 terminal 全部命中所选主机；
9. 数据源切换和导出均不改变任一端 Card。

测试使用临时 home、cache 和 Git 仓库。Session、worktree 和进程边界落地后，再在隔离
testbox 中运行真实导出→导入→resume 验收；不得使用生产 9876。

## 10. 实现切片

1. 已完成：format v1、逻辑状态导出/导入和源端不变测试；
2. 已完成：项目、Agent transcript、Skills 恢复，以及 Claude/Codex adapter 可发现性测试；
   真实账号下的 provider CLI resume 仍需隔离环境验收，命令结果不得把它误报为已验证；
3. 已完成：完整 cockpit 的数据源注册、`/ping` 验证和整页同源切换；
4. 已复用：`/m` 继续直接消费目标主机 API；移动页体验不在 format v1 中改造。

## 11. 否决方案

- 复制整个 cache/SQLite：会携带机器专属运行时所有权；
- 双向同步：不属于用户需求；
- 导出后冻结源端：擅自改变用户工作方式；
- 用 Happy 或 Agent Remote 实现 `/m`：手机页面应直接连接目标 Stray；
- 客户端聚合多主机：把简单数据源选择扩成新的控制面。
