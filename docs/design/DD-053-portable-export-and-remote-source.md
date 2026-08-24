# DD-053：远程数据源；退役 `.straypack` 导入导出

**状态**：远程数据源已实施；可移植导入导出已否决并退役

**首次决策日期**：2026-08-02

**退役日期**：2026-08-24

**相关**：DD-040（LAN 多端）、DD-051（桌面宿主所有权）、DD-059（Card 运行时权威）

## 1. 当前决策

Stray 保留客户端远程数据源访问，但不再提供 `.straypack` 导出、检查或导入，也不承诺
在机器之间复制完整开发环境。

这两个能力彼此独立：

1. **保留**：驾驶舱选择一个本地或远程 Stray 数据源，整页连接该主机的 HTML、API、
   SSE 和 `/term/`；切换不复制或修改任一主机的数据。
2. **退役**：`stray export`、`stray inspect-pack`、`stray import` 以及对应的 portable
   control-plane/project/transcript/Skill 打包协议。

## 2. 退役原因

真实迁机证明，完整环境迁移不是一个可由通用 ZIP 可靠解决的边界：

- Git 主仓库、linked worktree 和 Card cwd 是不同的轴；仅从 Card cwd 发现项目会遗漏
  没有 Card 的 main checkout 或 worktree，也可能把 worktree 错还原成独立 clone。
- 聚合 workspace 可能在父仓库的 `.gitignore` 下包含多个独立源码仓库。父仓库 bundle
  不包含它们，而普通 ignored-file 规则无法区分源码仓库、依赖和构建产物。
- Agent transcript 可达数 GB；即使流式传输和裁剪避免内存故障，低频迁移仍然耗时、
  难以验证，并且不能等价于 provider 原生 resume 已恢复。
- Card 状态、Git 拓扑、未提交文件、Skills、凭证和工具链拥有不同的冲突、恢复与安全
  语义。把它们包装成一个原子迁移承诺造成了持续的特殊情况和误导性“导入成功”。

继续为这些情况增加扫描和恢复规则，会让 Stray 成为一套不完整的环境部署系统。该成本
与功能的低使用频率不匹配。

## 3. 用户替代路径

- 跨机器查看和操作现有 Stray：使用驾驶舱的远程数据源选择器，或直接打开目标主机的
  `/`、`/m` 地址。
- 在另一台机器独立开发：使用 Git、组织已有的 workspace/bootstrap 工具和凭证登录流程
  准备项目，再在该机器独立安装 Stray。
- Stray 不在两台主机之间同步、聚合或冻结 Card，也不复制运行中的 Agent、terminal、
  tmux/ttyd、PID、owner lease 或凭证。

已有 `.straypack` 文件是历史格式；当前 Stray 不再提供受支持的导入入口。退役不修改
已有 Card、项目、transcript 或远程数据源配置。

## 4. 远程数据源不变量

数据源是客户端本地偏好，不进入 Card Store：

```jsonc
{
  "id": "mac-mini",
  "name": "Mac mini",
  "base_url": "https://reachable-stray.example",
  "auth_ref": "<local secure-storage reference>"
}
```

- 一次只选择一个数据源。
- 页面、API、SSE 和 `/term/` 必须来自同一 `base_url`。
- 连接前读取 `/ping`，并显示主机和 serve build。
- 切换不修改、同步、归档或冻结任一端 Card。
- macOS Overlay 仍只管理本机 serve；远程页面不能控制本机 serve。
- 手机可以直接收藏目标主机的 `/m`。
- 网络可达性沿用用户已有方案；Stray 不提供公网 relay。

## 5. 实现边界

保留：

- `bin/cockpit.html` 中的数据源注册、验证、选择和整页导航；
- DD-040 的 LAN/token 访问；
- `/m` 对目标 Stray 的直接访问。

移除：

- `bin/_transfer.py`；
- `stray export`、`stray inspect-pack`、`stray import`；
- `.straypack` 专属测试和 control-plane portable snapshot/import 接口；
- 用户文档中的完整迁机承诺。

## 6. 否决方案

- **继续修补 format v1**：无法从 Git ignore 或 Card cwd 可靠推导用户想迁移的完整环境。
- **扫描并复制所有 ignored 内容**：会重新引入依赖、构建产物、秘密和无界体积。
- **把 Stray 做成 SSH/rsync 环境部署器**：属于另一产品边界，维护成本与使用频率不匹配。
- **因迁移退役而删除远程数据源**：两者没有数据或运行时依赖；远程访问直接复用源机器，
  恰好避免完整迁移的复杂性。
