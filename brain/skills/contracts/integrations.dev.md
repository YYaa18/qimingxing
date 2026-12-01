---
domain: integrations
fields:
  - mcp_servers
runtime: brain.skills.profile_merge.project_profile
three_state: inherit / null-reset / value-override
---
# integrations 组件契约

## 作用域

声明场景关联的 MCP Server，投影为 `mcp:<server>` 能力包。MCP 工具仍由现有
`mcp_servers` 配置挂载，Profile 只声明需要哪些 server，不携带启动命令或凭证。

## 允许字段

- `mcp_servers` (string[])：server 名称数组，整体替换；`null` 回到空数组。
  名称会去重并以 `mcp:<server>` 追加到有效 `allowed_packs`。

## 运行时投影

`project_profile()` 将 server 名称写入 `ProfileProjection.mcp_servers` 和有效
mandate 的能力包列表；`build_worker_registry()` 按 `mcp:<server>` 前缀筛选工具。

## 红线

- 不得在 Profile 中写 `command` / `args` / `env` / token；MCP 启动配置只来自
  主配置与审批流程。
- 未知 server 不会凭空创建连接；缺少配置时该包为空。
- 不得通过 integrations 引入 Router 工具。

## 校验

`validate_components()` 数组校验 + `tests/test_surface_guard.py` 检查投影字段。
