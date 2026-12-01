---
domain: mandate
fields:
  - max_steps
  - max_prompt_tokens_total
  - max_wall_seconds
  - browser_mode
  - allowed_domains
  - allow_downloads
  - allow_private_browser
  - max_page_actions
  - require_approval_risks
runtime: brain.skills.profile_merge.project_profile
three_state: inherit / null-reset / value-override
---
# mandate 组件契约

## 作用域

在显式用户 mandate 之上收紧或调整 Worker 执行边界。`origin` 与
`writable_paths` 不属于本域：Profile 永远不能自行扩大写入授权。

## 允许字段

- `max_steps` / `max_prompt_tokens_total` / `max_wall_seconds`：正整数，运行期仍
  受全局 `background_tasks` 上限约束。
- `browser_mode`：`isolated` 或 `live`；`live` 仍需 `allowed_domains` 非空。
- `allowed_domains`：数组整体替换；`null` 回到默认空数组。
- `allow_downloads` / `allow_private_browser`：布尔；后者只有显式 Profile 才能
  打开 localhost fixture。
- `max_page_actions` / `require_approval_risks`：数组/整数整体替换。
- 任一字段缺省继承，`null` 显式重置为 `WorkerMandate` 默认值。

## 运行时投影

`project_profile()` 输出有效 `WorkerMandate`，并写入 checkpoint 的
`effective_mandate`；Watchdog 优先读取该快照，避免把 Profile 收紧后的预算
误判为原始预算。`record.mandate` 始终保留底座值，保证恢复任务时不会二次叠加补丁。

## 红线

- 不得放宽 `writable_paths`、Approval 风险集合的底座硬校验。
- 不得把 `browser_mode=live` 与空域名白名单同时使用。
- 只能收紧、不能升级派发时未批准的风险能力：isolated 不能变 live，
  `allow_private_browser` / `allow_downloads` 不能由 false 变 true，
  `allowed_domains` 必须是用户派发时域名的子集。
- `allow_private_browser` 默认 false，本地 fixture 用例必须显式打开。

## 校验

`WorkerMandate.from_dict()` 的上下限钳制 + `validate_components()` 枚举校验 +
`tests/test_worker_profiles.py` 三态用例。
