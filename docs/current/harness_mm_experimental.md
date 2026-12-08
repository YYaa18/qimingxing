---
kind: reference
status: current
applies_to: v2.3.0 + main
baseline: 68772eb
last_verified: 2026-12-08
---

# HarnessMM 实验性确定性计划

## 结论与适用边界

`harness_plan` 是默认关闭的前台实验能力：模型一次提交最多 4 个确定性工具步骤，执行器逐条执行，全部成功后直接生成结果摘要，不再为步骤之间的确定交接请求模型。

当前仅支持 `shell_exec`、`wiki_search`、`wiki_read`、`web_search`、`web_fetch`。不支持后台 Worker、durable checkpoint、任意表达式或条件分支。

## 启用与关闭

配置位于 `config.yaml`：

```yaml
experimental:
  harness_mm_guard: true
  # 可选、独立开关；A/B on 臂仅测试计划，不开启 pytest 直接收尾。
  harness_mm_direct_guard: false
```

两个开关默认值均为 `false`，且互不隐式开启：

- `harness_mm_guard` 控制前台计划能力。关闭后前台不额外注入 `shell_exec` / `web_fetch`，不生成 `harness_plan` schema，模型幻觉调用计划会被拒绝，执行路径恢复原有直接工具调用。
- `harness_mm_direct_guard` 仅控制成功且可识别的前台 `pytest` 命令由确定性守卫直接收尾，不再请求模型复述工具结果；它不开启计划能力。

完整 schema 仅供显式高级调用；生产自动模式使用紧凑 schema，并且只对确定性多步意图暴露。动态文件列表意图（例如“列出 Python 测试文件并运行 pytest”）可选择完整 schema。调用方未提供 `user_text` 且未显式指定模式时默认 `off`，避免 inline assist 等入口隐式获得完整计划。

## 执行契约

- 计划必须独占一个模型工具轮。
- Shell 步骤使用单条 `command`，禁止管道、重定向、链式执行和命令替换。
- 其他步骤使用 `tool + arguments`。
- 参数可通过完整 JSON Pointer 引用前序 `ToolResult.data`，步骤序号从 1 开始。
- Pointer 只允许标量或最多 20 个标量的列表。
- 每步仍走原有权限、审批、沙箱、Trace 和取消检查。
- 任一步失败、被拒绝、取消或收到 Steer，停止剩余计划并交还模型。
- `ToolResult.data` 只存在于当前计划执行内存，原始对象不进入模型消息、Trace 或数据库持久化。但 JSON Pointer / `{files}` 渲染后的标量会成为后续步骤的真实工具参数，因此会照常出现在审批详情、Trace 与失败记录中；这些参数仍受原有脱敏与隐私边界约束。

## 安全边界

- Shell 计划不复用会话批准缓存。
- Web 直连先校验 URL，再连接校验后的 IP，并保留原 Host 与 TLS SNI。
- 自动重定向已关闭；直连最多跟随 3 跳，每跳重新校验并固定 IP。
- 本地直连不使用环境代理。Provider 远端抓取的 DNS 策略由 Provider 负责。
- 当前 schema 不可见的 `harness_plan` 调用会被拒绝，不会执行或升级到 Worker。

## 评测

使用独立隔离 workspace、Wiki 和 SQLite；评测 Shell 限制在运行目录内且禁用网络，Web 工具使用 fake Provider：

```bash
python scripts/run_harness_plan_ab.py --router real --arms off,on --repeats 6 --execute
```

真实调用必须显式添加 `--execute`。当前任务集覆盖 Shell、Wiki、Web、普通聊天、单步工具、动态文件列表和工具缺失负例。报告包含任务成功率、计划使用率、模型调用、Token、缓存命中、成本与延迟；小样本仅作方向性结论。

相关实现：

- [计划解析与 schema](../../brain/tools/harness_plan.py)
- [工具执行循环](../../brain/tools/executor.py)
- [A/B 评测器](../../brain/eval_harness_plan_ab.py)
- [Agent harness 测试方法](agent-harness-testing-research.md)
