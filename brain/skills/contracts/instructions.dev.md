---
domain: instructions
fields:
  - append_worker_prompt
runtime: brain.skills.profile_merge.project_profile
three_state: inherit / null-reset / value-override
---
# instructions 组件契约

## 作用域

只允许追加 Worker 领域执行约束，不得覆写系统安全红线、Approval 语义或
`ROUTER_TOOL_NAMES`。该文本会作为独立 system message 注入 Worker，且不计入
Profile 之外的用户可见正文。

## 允许字段

- `append_worker_prompt` (string, ≤ 4000 chars)：追加到 Worker 系统提示。
  缺省不追加；`null` 表示回到无追加；字符串整体覆盖（不做拼接）。

## 运行时投影

`project_profile()` 读取后写入 `ProfileProjection.instructions`，由
`worker_runner._run_task()` 以 `[WorkerProfile:<id> 执行约束]` 前缀注入。
投影只影响当前任务，禁止缓存到类级变量。

## 红线

- 不能包含密钥、绝对家目录路径、内网地址；导出前必须通过
  `brain.skills.redaction_gate`。
- 不能要求跳过审批、禁用沙箱或扩大 `writable_paths`。
- 不能指示 Worker 修改 `Router` 行为或写入 `ROUTER_TOOL_NAMES`。

## 校验

`validate_components()` 拒绝未知域字段；`ProjectProfile` 截断到 4000 字符。
