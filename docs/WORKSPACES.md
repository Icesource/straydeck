# 清单工作区

项目根目录存在 `.workspace.yaml` 时，新卡会保存一份固定清单。清单只描述项目
仓库和目录；卡片、会话、分支起点等运行信息由 Stray 自己保存。没有清单的目录
继续使用原有工作方式。

## 在界面中使用

打开卡片，在工作面顶部选择“工作区”，中间区域会显示目录树和仓库详情。
入口与主会话、fork 放在一起；左侧不再显示仓库数量按钮，子卡数量保持原样。
终端尚未连接或启动失败时，也能使用工作区。

- 工作区内的卡片选择器可查看同组主卡或子卡各自的副本。
- 左侧显示项目目录，支持“已启用”“有改动”筛选；历史仓库默认隐藏。
- 选择未启用仓库后点击“启用”。有来源卡时使用来源提交；没有来源时填写明确的远端分支。
- 选择已启用仓库，查看分支、提交、源码入口及已暂存／未暂存／未跟踪文件，点击文件看 diff。
- “刷新”重新检查本地 Git 状态；不会自动 fetch。领先／落后只表示本地已知的上游状态。
- 点击主会话、fork 或按 Esc 返回会话。切换视图保留终端连接，不重启 Agent；
  工作区显示期间不会把被遮住的会话结果标为已读。

已有卡也会自动读取清单，直接显示目录树和本卡已有仓库的 Git 状态、diff，
不需要点击“接入”。worktree 中没有清单时，会从同组或原始 Git checkout 查找；
目录和改动始终来自当前卡片自己的工作目录。
查看保持只读。首次准备／补充仓库时自动保存快照并登记已有目录，保留原有分支和
未提交改动；路径或仓库地址不匹配时显示错误。已保存的快照不会动态更新。

## 在 IDEA 打开项目

工作面顶部的 **IDEA** 打开当前卡片上次选择的项目，旁边的下拉按钮用于切换。
首次选择仓库或模块，例如 `pandora-sar/duct-client`；打开的始终是当前卡的实际目录。
工作区仓库详情及“源码入口”也可以进入同一个选择器。

选择器显示项目目录、所属 Git 仓库、分支，以及最后修改该目录的提交。
点击提交号复制完整 SHA，然后在 IDEA Git Log 的 **Go to Hash/Branch/Tag** 中定位。
打开项目本身不会切换分支或自动跳转提交。

未接入清单的老卡也能使用 IDEA 入口。已有子仓、清单组件和 Maven 声明的模块会列为
候选；其他项目可以填写卡内相对目录。最近成功选择按 Card 保存，打开失败可直接重试。
启动器使用本机 `idea` 命令，macOS 也支持从应用目录打开 IntelliJ IDEA。

## 在 Agent 中使用

```bash
stray workspace show
stray repo ensure failover
stray repo ensure pandora-sar --base feature/warmup
stray repo ensure --group client --base pandora-sar=feature/warmup --base application-warmup=main
```

从普通终端调用时，使用 `--card <card_id>` 明确指定卡片。`--json` 返回同一接口的
结构化结果。只有需要手动指定其他位置的清单时，才使用：

```bash
stray workspace attach --card <card_id> --manifest /path/to/.workspace.yaml
```

“＋ 子卡”和“＋ 继承”都拥有独立目录。创建时记录来源卡已启用仓库的 HEAD，
实际副本按需准备；后来才启用的仓库，在子卡首次准备时读取来源。未提交改动不会复制。
卡内“＋ fork”共用所属卡的目录。
`--base` 只用于来源卡尚无该仓库的情况，不覆盖已记录的提交。命令等待准备完成后
返回；按组启用途中失败时，前面成功的仓库会保留，可直接重试。

新准备的子仓库没有对来源卡 Git objects 的持久依赖。准备完成后，来源卡继续开发
不会改变子卡的文件或索引。准备命令不会推送；交付仍由用户指定仓库和目标分支。
旧的整卡合并入口不适用于清单工作区。

## 临时需要清单外的仓库

让 Agent 使用补充仓库命令，无需修改 `.workspace.yaml`：

```bash
stray repo add git@code.example.com:team/tools.git --base feature/testing
```

命令返回实际开发目录，例如本卡根目录下的 `external/code.example.com/team/tools/`。
同一主卡及其子卡可以看到该仓库，但各自按需准备独立副本。有来源卡的已提交版本时，
可以省略 `--base`；重复添加不会覆盖已有文件或切换分支。已在清单中的仓库仍使用
`stray repo ensure <id>`，不会再创建一份补充副本。

`external/` 必须被外层 Git 忽略，项目 `.gitignore` 或个人全局 ignore 都有效。
命令会核验规则，不自动修改项目文件。全局文件中使用 `/external/`，只匹配各
Git 仓库根目录的这个目录；例如已配置 `core.excludesFile=~/.gitignore_global`
时，把这一行加入该文件即可。

已有仓库可原地接入，保留当前分支和改动：

```bash
stray repo add git@code.example.com:team/mstest.git --adopt mstest
```

`--adopt` 相对本卡工作区根目录，需已是匹配远端的独立仓库，并被外层 Git 忽略。
其他卡片后来准备的新副本仍放在 `external/`，不照搬来源卡的旧目录布局。

工作区界面提供“＋ 补充仓库”，添加后可以查看状态和 diff。“工作区文档”中会提示
根目录直接子仓库和 `external/` 内发现的未登记仓库，点击后填写仓库地址接入。
其他位置的已有仓库可以直接用 `--adopt` 指定。发现不会自动登记，清理检查仍覆盖
整个待删除目录；补充仓库中的未提交文件、stash 和本地独有提交同样受保护。

## 最小清单

```yaml
schema_version: 1
name: "Example workspace"
repositories:
  server:
    path: "server"
    url: "ssh://git@example.com/team/server.git"
    description: "服务端"
    components:
      api:
        path: "src/api"
```

`path` 相对工作区根目录；组件路径相对所属仓库。仓库目录需在外层 Git 中被忽略。
嵌套独立仓库还必须声明 `parent: <仓库标识>`，并被该父仓库忽略。组件只用于展示
源码入口，不会创建另一个 Git 仓库。可选 `archived: true` 标识历史仓库。
仓库组必须声明 `selection: "explicit"` 和 `repositories: [...]`。

YAML 采用简单数据子集：唯一字符串键、普通映射与列表、`true`／`false` 布尔值；
不接受多文档、锚点、别名、合并键及自定义标签。建议字符串加引号。

新建副本会自动跟踪明确的远端起始分支，或继承来源卡在同一仓库的远端上游。
本地分支和提交起点保持独立，领先／落后按本地已知远端提交计算；来源没有上游时不猜分支。
旧的 Stray 创建副本可再次运行 `stray repo ensure <id>` 补齐缺失关联，已有上游和改动会保留。
打开工作区只读取状态，不修改 Git 配置。

删除子卡前会检查内层仓库。未提交文件、stash、只保存在该副本的提交、未登记仓库
或无法核验的 Git 状态都会提示风险。选择“强制删除”后，删除本卡整个 worktree
及其内层仓库，不再被这些检查阻塞；卡片和终端的身份校验仍然保留。
本期不提供自动归档回收或跨仓库合并。

设计与接口契约见 [DD-062](design/DD-062-manifest-workspaces.md)。
