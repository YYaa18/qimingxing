---
domain: skills
fields:
  - visibility
  - allowed_tags
  - pinned_skill_ids
runtime: brain.skills.profile_merge.project_profile + brain.worker_context._load_skills
three_state: inherit / null-reset / value-override
---
# skills 组件契约

## 作用域

声明 Worker 看到哪些自进化技能与外部技能，而不是把技能正文静态复制进 Profile。
技能仍由 `memory_skills` 与 `data/external_skills/` 管理。

## 允许字段

- `visibility`：`inherit`（默认，全部召回）、`scoped`（只保留 `allowed_tags`
  命中的技能与固定挂载项）、`strict`（只保留固定挂载项）。
- `allowed_tags` (string[])：与技能 `pack_tags` 做大小写无关交集。
- `pinned_skill_ids`：数组整体替换。每项可为字符串，或
  `{skill_id, evolution_mode: "evolve"|"pinned"}`。`pinned` 表示即使词面不相关
  也注入；`evolve` 允许在任务结束后继续被学习器更新。

## 运行时投影

`worker_context._load_skills()` 与 `_load_external_skill_cards()` 接收投影后的
可见性、标签与固定挂载 ID。固定挂载项在 strict 下仍可见；scoped 下固定项优先于
标签过滤。L0 卡片仍占很小预算，正文由 `skill_load` 懒加载。

## 红线

- Profile 目录不得存放技能正文副本；技能更新仍走既有学习/外部技能生命周期。
- 不可通过 Profile 绕过外部技能 SHA-256 完整性校验或安全扫描。
- 不得把 `ext_` 外部技能伪装成 learned skill 注入。

## 校验

`_pinned_items()` 归一化 + `validate_components()` 枚举/数组校验 +
`tests/test_worker_profiles.py`。
