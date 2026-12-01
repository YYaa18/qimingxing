---
domain: packs_and_tools
fields:
  - allowed_packs
  - enable_tools
  - disable_tools
  - argument_narrowing
runtime: brain.skills.profile_merge.project_profile + apply_tool_policy
three_state: inherit / null-reset / value-override
---
# packs_and_tools 组件契约

## 作用域

组合 Worker 能力包与内置工具可见性。Router 表面是静态封闭集合，本域不能
新增 Router 工具，也不能让 Worker 获得 `ROUTER_TOOL_NAMES` 之外的执行入口。

## 允许字段

- `allowed_packs` (string[])：整体替换 `WorkerMandate.allowed_packs`。缺省继承，
  `null` 回到 `WorkerMandate` 默认（空数组）。
- `enable_tools` (string[])：从完整工具注册表补充 Worker 子注册表工具，仅限
  `WORKER_PACK_TOOLS` 已知工具、`ask_user`、`plan_update`。
- `disable_tools` (string[])：从 Worker 子注册表移除工具；应用顺序在
  `enable_tools` 之前。
- `argument_narrowing` (object)：按工具、参数收窄调用。每个参数支持
  `allowed_values` / `allow_prefix` / `deny_patterns` / `max_chars` / `required`。
  `deny_patterns` 在加载期编译失败即 fail-fast。

## 运行时投影

`apply_tool_policy()` 只修改当前任务新建的子注册表；完整注册表永远不被改写，
因此任务切换不会把上一个 Profile 的禁用状态泄漏到下一个任务。
`check_argument_narrowing()` 在 `ToolExecutor` 的 mandate 校验之后、风险分级之前
执行；命中即记录 `blocked` 轨迹并拒绝执行。

## 红线

- 未知工具名、正则语法错误、非对象规则一律拒绝加载。
- 不允许通过 `enable_tools` 打开 `task_dispatch`、`bg_task_submit` 等控制面工具。
- `shell_exec` / `python_sandbox` 的参数收窄不能替代审批与沙箱。

## 校验

`validate_components()` + `project_profile()` + `tests/test_worker_profiles.py` +
`tests/test_surface_guard.py`。
