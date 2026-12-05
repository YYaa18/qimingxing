---
kind: release
status: published
applies_to: v1.8.0
---

# 启明星 v1.8.0 发布说明

> 发布日期：2026-12-01
> 基线：`v1.7.0`（`d64f8d8`）→ `v1.8.0`
> 验证：**461 pytest passed / 1 skipped**、**130 XCTest passed**；真实 **21 例 3× L2 基线中位数 `21/21 = 100%`**（Score `.9767`、平均步数 `10.90`、成本 `¥1.4311`）

## 概览

v1.8.0 聚焦于 **P3 外部领域技能自进化、P4 WorkerProfile 编排进化层与全栈可视化管理**，在严守 `ROUTER_TOOL_NAMES` 与 KV Prefix-Cache 静态边界的前提下，把启明星的进化能力从「单次任务的文本技能学习」升级为覆盖 **外部技能安全引入 → Worker 运行配置三态补丁 → 跨会话宏观取证 → L2 回归门禁驱动的避坑晋升与减法** 的完整闭环：

- **外部领域技能自进化（P3）**：新增 `brain/skills/` 安全扫描与外部技能仓库，采用「只读原件 `SKILL.md`（SHA-256 校验）+ 可演化伴生心得 `overlay.json`」分离架构与 L0/L1/L2 渐进披露，并补齐离线 L1 去重与冷技能归档（`consolidate`）。
- **WorkerProfile 三态补丁与宏观取证（P4）**：将 Worker 侧的 Pack 组合、Mandate 边界、工具参数收窄（`argument_narrowing`）与额外验收条款封装为可版本化、可脱敏分享的 `WorkerProfile`；新增基于 `work_history` 与 `message_feedback` 的有界宏观取证器（`MacroForensics`）、避坑晋升规划器（`PromotionPlanner`）、发布前脱敏门禁（`redaction_gate`）与单源契约防漂移测试（`test_surface_guard.py`）。
- **macOS 原生壳与 CLI 全栈管理**：设置中心补齐外部技能管理（含完整性复检与心得重置）与独立「WorkerProfile」管理页（新建/编辑自动校验、默认 Profile 切换、脱敏导出、受控导入）；CLI 新增 `forensics`、`worker-profiles` 与 `consolidate` 子命令。
- **21 例 100% L2 新基线与返工磁盘守卫**：新增 `l2_external_skill_01` 与 `l2_worker_profile_01` 真实端到端用例并锁定 21 例新基线；新增 `verify_rework_disk_change()` 捕获「返工口头声称修正但磁盘文件未更新」的静默缺陷。

## 亮点

### 1. P3 外部领域技能自进化与知识新陈代谢

- **三道安全防线与只读/心得分离**：新增 `brain/skills/security_scanner.py`、`external_store.py`、`discovery.py` 与 `overlay_learner.py`。外部技能落盘至 `data/external_skills/<slug>/`，上游 `SKILL.md` 保持只读并在加载前校验 SHA-256，实战心得与 telemetry 独立演化在 `overlay.json` 中，支持自动转正与低胜率降权。
- **渐进披露与预算控制**：沿用已验证的 L0 导航懒加载范式，初始上下文仅注入轻量 L0 目录卡，按需通过工具加载 L1 正文与 L2 参考文档，避免上下文膨胀。
- **离线记忆压实（`consolidate`）**：`brain/memory/cli.py` 新增 `consolidate` 子命令（默认 dry-run，`--apply` 落盘），支持确定性 L1 事实聚类去重（旧条目标记 `superseded`）与 60 天未命中冷技能归档（`cold`）。

### 2. P4 WorkerProfile 三态补丁、跨会话取证与防漂移门禁

- **Worker 侧三态补丁层**：新增 `brain/skills/profile_store.py` 与 `profile_merge.py`，支持「缺省继承 / `null` 重置 / 有值覆盖」合并语义、种子哈希无损更新与任务切换时的禁用工具显式释放，不触碰 `ROUTER_TOOL_NAMES`。
- **跨会话宏观取证与受控减法**：新增 `brain/skills/macro_forensics.py`（已兼容历史轨迹中的 `args` 与 `arguments` 双字段）与 `brain/skills/promotion.py`。所有轨迹聚合在本地 Python 有界完成并先经 `redaction_gate.py` 脱敏，产出人工预审提案；`--delete-skills` 强制要求同时提供 `--baseline` 与 `--eval` 且通过 L2 回归门禁，防止误删有效技能。
- **单源契约与防漂移测试**：新增 `brain/skills/contracts/` 与 `contract_loader.py`，配套 `tests/test_surface_guard.py` 在 CI 中持续校验配置面、投影层与契约同步。

### 3. macOS 原生设置页与后端 API 联调

- **外部技能管理（`SkillsSettingsPane.swift` + `brain/app/routes/skills.py`）**：原生设置页完整展示外部技能的 Tier、安全风险等级、`integrity_ok`、使用统计与 `overlay` 心得，支持启停、卸载、`/api/skills/{id}/revalidate` 完整性复检与 `/api/skills/{id}/overlay/reset` 心得重置。
- **WorkerProfile 管理页（`shell_macos/Sources/QimingxingUI/Features/WorkerProfiles/` + `brain/app/routes/worker_profiles.py`）**：提供独立设置面板、草稿编辑器（保存前自动调用 `/api/worker_profiles/validate`）、默认 Profile 切换、启用开关、`allow_shared_import` 共享导入开关、脱敏 JSON 导出与损坏 Profile 告警。
- **CLI 运维能力**：`python -m brain.memory.cli` 新增 `forensics`、`worker-profiles`（`list` / `validate` / `export` / `import`）与 `consolidate` 子命令。

### 4. L2 评测基线升级与返工磁盘守卫

- **新增真实端到端用例**：补齐 `l2_external_skill_01` 与 `l2_worker_profile_01`（覆盖前置任务禁用 `doc_generate` → 主任务切换释放 → `argument_narrowing` 拦截 `forbidden.md` → 正常生成 `summary.md` → checkpoint 核验，3× 实跑 `3/3` 全通过）。
- **返工未落盘守卫**：新增 `verify_rework_disk_change()`，当返工回复声称「已修正/更新/重写」但交付文件的 `mtime_ns` 与大小未发生变化时直接判为不通过并写入问题清单（已在真实 L2 Run 2 的 `l2_code_02` 实测触发拦截）。
- **评测工程修复**：修复报告模型标注误取 `chat` 槽位的问题（改为读取 `worker` 槽位）；`--gate` 强制校验基线与本次 case id 一致，并新增 pytest 守护 `evals/baselines/l2-p4-baseline-21.json`。

## 验证

### 自动化测试与实机取证

| 项 | 结果 |
| :--- | :--- |
| pytest 全量回归 | `461 passed, 1 skipped`（含 `test_external_skills.py`、`test_worker_profiles.py`、`test_surface_guard.py`、`test_macro_forensics.py` 等） |
| XCTest 全量回归 | `130 passed`（含 `SkillsP1Tests`、外部技能与 WorkerProfile 设置页回归用例） |
| 真实数据库副本 `forensics` 验证 | 基于 `data/qimingxing_memory.db` 临时副本实测通过：正确提取 legacy `args` 证据、产出 `shell_exec` 前置约束提案、`/Users/` 路径全部脱敏为 `***REDACTED***` |
| 打包与签名 | `./scripts/build_macos_app.sh --dmg` 重新打包 `dist/Qimingxing.app`（394 MB）；`dist/Qimingxing-1.8.0-arm64.dmg` 为 **175 MB（183,065,013 bytes）**；`codesign --verify --deep --strict` 通过，`CFBundleShortVersionString = 1.8.0` |

### 21 例 3× 真实 L2 基线（`evals/baselines/l2-p4-baseline-21.json`）

| Run | Pass | Score | Steps | Cost |
| :--- | ---: | ---: | ---: | ---: |
| Run 1 | 21/21 | `.9976` | `10.90` | `¥1.3282` |
| Run 2 | 21/21 | `.9767` | `10.95` | `¥1.4311` |
| Run 3 | 20/21 | `.9619` | `10.86` | `¥1.4794` |
| **中位数** | **21/21 = 100%** | **.9767** | **10.90** | **¥1.4311** |

- **已知波动记录**：Run 3 唯一失败为 `l2_research_02`（实时网页搜索波动导致的参数/价格未核实）；新基线有意锁定 100% 中位数作为「宁严勿松」的后续回归门禁。

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
- 发布包：`dist/Qimingxing-1.8.0-arm64.dmg`（175 MB）
- 已完成 `macro_forensics.py` legacy `args` 兼容修复、版本升至 `1.8.0` 并重新打包 DMG；安装包体积见下方验证表。
