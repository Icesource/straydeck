---
name: stray-context
description: 将用户指定的 MR 讨论或开发经验整理为个人编码、设计及交付规则，保存或更新到 Stray 上下文库；也可搜索、读取已有规则。用于“沉淀规则”“总结编码偏好并存入 Stray”或明确管理个人上下文。
---

# Stray 上下文库

使用当前已运行的 Stray 服务。CLI 是服务适配器，不直接改数据库；服务不可用时说明未保存，不启动第二个服务或写入替代存储。

## 从讨论沉淀

用户要求保存时，从指定且可访问的讨论中提炼已确认的约定。保留适用边界、例外和可用来源；不能把一次项目特例扩大为通用规则。尚未定论的建议单独告知用户，不作为确定规范保存。只要求总结时不写库；已授权保存无需逐条确认。

1. `stray context search "<主题>" --json` 查重；查到相关条目后读取正文，优先增补同一主题。
2. 用结构化 JSON 文件保存内容，调用 `stray context put --file <path> --operation-id <本次操作的唯一ID> --json`。网络失败后重试同一内容要沿用操作 ID。不同内容使用新 ID。
3. 更新需携带原条目的 `id` 和 `revision`。遇到并发冲突重新读取、合并，不强制覆盖。
4. 回读条目，简要报告新增/更新内容与加载方式。保存成功但 `publication.ok=false` 表示指令分发未完成，应报告具体原因，不能声称已生效。

单条文件示例（路径自选，不将用户规范提交到 Stray 源码仓库）：

```json
{
  "title": "关键方法说明调用契约",
  "summary": "修改 Java 核心方法时说明调用约束，普通自解释代码不机械补注释。",
  "body": "## 规则\n对核心方法说明调用方必须知道的行为和约束；沿用准确的已有文档。\n\n## 边界\n只处理本次涉及的代码，不扩大为全仓补注释。",
  "tags": ["编码", "Java", "注释"],
  "projects": [],
  "condition": "修改 Java 核心类或关键方法时",
  "mode": "on_demand",
  "enabled": true,
  "sources": []
}
```

`projects` 是适用项目的绝对根目录数组，空数组代表全局。`sources` 记录真实的讨论、文件或 MR 地址，不编造链接。默认 `on_demand`；`manual` 只在明确选择时使用；`always` 用于用户要求常驻的短规则。摘要最多 300 字，普通正文建议 2,000 字以内；完整文档可保留并按章节读取。单文档上限 1 MiB，不截断内容来绕过限制。始终提供的正文限单条 1,000 字、合计 4,000 字；超限仍保存，但不发布新的指令。

## 发现与读取

```bash
stray context search "<当前任务主题>" --applicable --json
stray context read <id> --outline --json
stray context read <id> --section <目录返回的章节ID> --json
stray context read <id> --json
```

摘要帮助判断是否相关，不能代替正文。长文先读目录，只读取需要的部分；用户当前要求和项目规范优先。
CLI 尝试从精确会话身份解析归属，也可显式传 `--session`；不使用 Card ID 或 cwd 猜测会话。
返回 `binding_status=unbound` 时是全局查询，没有应用会话临时选择，也不会登记该会话已读取。
读取记录只证明文本已交付，不能证明遵守。配置更新不会撤回当前对话中已有内容。

`stray context sources --json` 发现本机现有 Skill。引用使用返回的 `source_path`（来源列表中的 `path`），原文件保留为正文权威；不要复制一份后两边分别维护。源 Skill 禁止自动调用时保留 `manual`，不能用库设置绕过。`stray context history <id> --json` 查看版本；`stray context publish --json` 重试指令分发。
