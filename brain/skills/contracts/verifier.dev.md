---
domain: verifier
fields:
  - acceptance_criteria
runtime: brain.skills.profile_merge.project_profile + brain.worker_runner._run_task
three_state: inherit / null-reset / value-override
---
# verifier 组件契约

## 作用域

为当前场景追加验收条款，交给 `worker_verifier` 的语义 Critic 使用。它只能追加，
不能删除或削弱底座 Layer 1 硬校验（文件存在性、后缀深检、mandate 路径）。

## 允许字段

- `acceptance_criteria` (string[])：整体替换，最多 8 条进入投影；`null` 回到空数组。
  每条应是可判定的交付条件，而不是过程叙述。

## 运行时投影

`worker_runner._run_task()` 将计划验收条款与 Profile 条款去重合并后传给
`verify_semantic()`。即使没有 Plan，Profile 条款仍参与 Critic 验收。

## 红线

- 不能声明“无需检查文件是否存在”或“跳过 Critic”。
- 不能包含用户隐私、绝对路径或密钥；导出前经过脱敏门禁。
- 不能替代审批：验收通过不代表写操作可绕过 Approval。

## 校验

`validate_components()` 数组/长度校验 + `tests/test_worker_profiles.py` 运行期
checkpoint 与提示注入用例。
