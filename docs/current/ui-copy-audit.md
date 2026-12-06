---
kind: reference
status: implemented
applies_to: v2.2.0 + main
baseline: d344262
last_verified: 2026-12-06
---

# 应用界面文案盘点与去黑话优化清单

> 目标：将面向开发者的工程术语、英文缩写与内部架构名词，统一改写为普通用户一眼能懂、无心理负担的自然中文表达。本文档按页面模块完整盘点现状文案与源码位置，供逐项拍板后批量落地。

## 一、核心原则与全局词汇替换表

### 写给谁看
- 面向**日常知识工作者 / 桌面效率用户**，而不是了解 Git、YAML、KV Cache、Dry-Run、Seatbelt 或 CDP 的后端工程师。
- **三项底线**：
  1. **不暴露内部实现机制**：如 `worker.yaml`、`Git Worktree`、`KV Cache`、`SQLite`、`EventKit`、`Seatbelt`、`CDP`、`before_yaml / after_yaml`、`Unified Diff`，除非收进最底层的“查看技术详情”折叠区。
  2. **不把英文缩写当标签**：如 `EVO`、`Dry-Run`、`Steer`、`Diff`、`live`、`Tier A/B`、`slug`、`MCP (stdio/SSE)`。
  3. **用“用户收益/结果”替代“工程动作”**：如把「先跑回归门禁」改为「先模拟测试一下」，把「待应用后采样」改为「启用后统计」，把「踩坑复发率」改为「同类出错率」。

### 已拍板全局词汇（2026-12-06 确认）
- **Worker 统一叫法**：`专职助手`（替换「专职代理」「Worker」「`@slug`」）
- **文档名称**：`文档`（简化「活文档」）
- **菜单栏收集工具**：`文件暂存袋`（替换「投喂口袋」）
- **技术详情展示策略**：YAML / Git 提交 / 原始 Diff / 底层 ID 统一收进最底部的「查看技术详情」折叠区

### 高频黑话全局对照表

| 工程黑话 / 内部词 | 用户视角推荐词 | 说明 |
| :--- | :--- | :--- |
| `EVO` / `配置进化提案` | `优化建议` / `自动优化` | 去掉内部项目代号感 |
| `Dry-Run 回归门禁` | `启用前安全测试` / `历史问题复测` | 说明“用过去出错的例子先测一遍” |
| `先跑回归门禁` | `先测一下` / `运行测试` | 动作直白 |
| `门禁校验并应用` | `测试通过后启用` | 讲清条件与结果 |
| `worker.yaml 改动` / `Unified Diff` | `调整内容对比` / `具体改动` | 文件名与 diff 术语收进技术详情 |
| `一键 Git 回滚` | `恢复到修改前` / `撤销本次调整` | 用户关心能不能还原，不关心 Git |
| `踩坑` / `踩坑复发率` / `自愈` | `出错` / `同类出错率` / `已自动修正` | “踩坑/自愈”偏研发口语 |
| `待应用后采样` / `基线样本` | `启用后统计` / `调整前记录` | 去掉统计学/监控黑话 |
| `执行透视镜` / `执行轨迹` / `已放弃分支` | `执行过程` / `步骤记录` / `被替换的方案` | 更贴近日常理解 |
| `导出回归用例` | `导出为测试用例` / `保存问题样本` | 减少测试工程词 |
| `实时纠偏（Steer）` | `中途补充要求` / `调整方向` | 去掉英文括号 |
| `隔离工作树` / `Worktree` / `隔离试跑` | `草稿副本` / `安全试运行` | 强调“不影响正式文件” |
| `提议 Diff` / `直接写入` | `修改前先让我确认` / `直接修改` | 讲清用户控制权 |
| `槽位` / `主槽位备用` / `指数退避` | `备用模型` / `失败自动重试` | 去掉路由器/网络协议词 |
| `前缀缓存命中率` / `保护 KV Cache` | `上下文缓存命中`（或仅在高级统计展示） | 普通用户无需理解 KV Cache |
| `Seatbelt 内核隔离` / `沙箱` | `安全隔离运行` / `本地安全环境` | 强调安全边界而非 macOS API 名 |
| `CDP 地址` / `live 模式` / `allowed_domains` | `连接现有浏览器` / `允许访问的网站` | 去掉 Chrome DevTools Protocol 术语 |
| `Tier A/B` / `SHA-256` / `skill_discover` | `来源可信度` / `文件完整性` / 对话引导 | 隐藏内部工具名和哈希算法名 |
| `活文档` / `沉淀为活文档` | `文档` / `存为文档`（可讨论是否保留品牌词） | 需确认是否保留“活文档”概念 |
| `投喂口袋` | `暂存袋` / `文件收集箱`（可讨论是否保留） | 偏二次元/拟人化，确认产品调性 |

---

## 二、按页面模块逐项盘点

### 模块 1：优化建议弹窗与横幅（P0 · 截图所在页，黑话最密集）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Workers/WorkerProposalDiffSheet.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/WorkerProposalBanner.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/TraceModels.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 1.1 | `WorkerProposalDiffSheet.swift:32` | `indexLabel: "EVO"` | 英文内部代号，用户不知所云 | `优化`（或图标替代） | 待确认 |
| 1.2 | `WorkerProposalDiffSheet.swift:31` | `@slug · 工具参数 · 待确认` | 暴露 `@slug` 内部 ID 与“工具参数” | `助理名 · 参数调整 · 待确认` | 待确认 |
| 1.3 | `WorkerProposalDiffSheet.swift:41` | `门禁校验并应用` / `确认应用` | “门禁校验”是 CI/CD 黑话 | `测试通过后启用` / `确认启用` | 待确认 |
| 1.4 | `WorkerProposalDiffSheet.swift:52` | `一键 Git 回滚` / `回滚中…` | 暴露 Git 实现细节 | `撤销本次调整` / `撤销中…` | 待确认 |
| 1.5 | `WorkerProposalDiffSheet.swift:158` | `Dry-Run 回归门禁` | 连续两个研发黑话 | `启用前验证` | 待确认 |
| 1.6 | `WorkerProposalDiffSheet.swift:145` | `尚未运行 Dry-Run 回归校验` | 研发黑话 | `尚未用历史问题验证` | 待确认 |
| 1.7 | `WorkerProposalDiffSheet.swift:144` | `正在回放近 30 天踩坑用例…` | “回放/踩坑用例”偏工程 | `正在用近 30 天出错记录验证…` | 待确认 |
| 1.8 | `WorkerProposalDiffSheet.swift:146` | `近 30 天无历史踩坑，已跳过` | “踩坑”偏口语 | `近 30 天无出错记录，无需验证` | 待确认 |
| 1.9 | `WorkerProposalDiffSheet.swift:149` | `回归通过 X/Y` / `回归未通过 X/Y` | “回归”是 QA 术语 | `验证通过 X/Y 项` / `验证未通过 X/Y 项` | 待确认 |
| 1.10 | `WorkerProposalDiffSheet.swift:167` | `先跑回归门禁` / `校验中…` | “跑门禁”是研发黑话 | `先验证一下` / `验证中…` | 待确认 |
| 1.11 | `WorkerProposalDiffSheet.swift:199` | `应用前自动执行 Dry-Run 回归门禁（通过率不足时拦截）` | 长且充满黑话 | `启用前先用历史问题验证（未通过时不启用）` | 待确认 |
| 1.12 | `WorkerProposalDiffSheet.swift:269` | `观察窗口进度（改动前 7 天 vs 改动后 7 天）` | “观察窗口”偏实验平台术语 | `效果观察（调整前后 7 天对比）` | 待确认 |
| 1.13 | `WorkerProposalDiffSheet.swift:252` | `已采样 N 次` / `基线样本 N 次` | 监控采样黑话 | `已运行 N 次` / `调整前运行 N 次` | 待确认 |
| 1.14 | `WorkerProposalDiffSheet.swift:320` | `前后 7 天对照` | 略偏实验术语 | `调整前后 7 天对比` | 待确认 |
| 1.15 | `WorkerProposalDiffSheet.swift:359` | `踩坑复发率` | 研发口语 | `同类出错率` | 待确认 |
| 1.16 | `WorkerProposalDiffSheet.swift:489` | `待应用后采样` / `新增样本` | 监控采样黑话 | `启用后开始统计` / `首次统计` | 待确认 |
| 1.17 | `WorkerProposalDiffSheet.swift:415` | `worker.yaml 改动` / `Unified Diff` | 暴露文件名与 Git diff 格式 | `具体调整内容` | 待确认 |
| 1.18 | `WorkerProposalDiffSheet.swift:419` | `后端未返回 unified_diff。` | 暴露前后端接口字段 | `暂无改动详情。` | 待确认 |
| 1.19 | `WorkerProposalDiffSheet.swift:109` | `查看完整 before / after YAML 与 Git 提交` / `before_yaml` / `after_yaml` | 纯工程师视角 | `查看技术详情（原始配置与版本记录）` | 待确认 |
| 1.20 | `WorkerProposalBanner.swift:54` | `配置进化提案` / `查看 Diff` | “进化提案/Diff”偏工程 | `有新的优化建议` / `查看详情` | 待确认 |
| 1.21 | `TraceModels.swift:18-26` | `工具参数` / `路径越界` / `验收打回` / `绕路浪费` / `上下文溢出` / `Git 冲突` | 部分偏技术（路径越界/上下文溢出/Git 冲突） | `参数错误` / `无权访问路径` / `检查未通过` / `步骤冗余` / `内容超长` / `文件冲突` | 待确认 |
| 1.22 | `TraceModels.swift:617` | `指标劣化提醒：同类踩坑复发率由…建议一键 Git 回滚` | “指标劣化/踩坑复发率/Git 回滚” | `效果变差提醒：同类出错率从…建议撤销本次调整` | 待确认 |

---

### 模块 2：任务执行详情、过程记录与变更审阅（P0）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Workers/TaskTraceXRayView.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/TaskWorktreeControlView.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+TaskAndArtifactDetail.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/TraceModels.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 2.1 | `TaskTraceXRayView.swift:139` | `执行透视镜` | 概念造词，不够直白 | `执行过程` | 待确认 |
| 2.2 | `TaskTraceXRayView.swift:180-192` | `正在读取执行轨迹…` / `N 次踩坑已自愈` / `N 次未自愈` | “轨迹/踩坑/自愈”偏研发 | `正在读取步骤…` / `N 处异常已自动处理` / `N 处异常待处理` | 待确认 |
| 2.3 | `TaskTraceXRayView.swift:267` | `仅看踩坑 (N)` | 研发口语 | `仅看异常 (N)` | 待确认 |
| 2.4 | `TaskTraceXRayView.swift:270` | `对比已放弃分支 (N)` / `已放弃分支` | Git/树状执行模型术语 | `查看备选尝试 (N)` / `已替换的尝试` | 待确认 |
| 2.5 | `TaskTraceXRayView.swift:344` | `导出回归用例` | QA 工程术语 | `导出问题样本`（或收进“更多”菜单） | 待确认 |
| 2.6 | `TaskTraceXRayView.swift:415` | `当前采用分支 · main` | 暴露 `main` 分支名 | `最终采用方案` | 待确认 |
| 2.7 | `TraceModels.swift:52-56` | `路由` / `派发` / `执行` / `校验` / `交付` | “路由/派发”偏架构词 | `分配` / `准备` / `执行` / `检查` / `完成` | 待确认 |
| 2.8 | `TaskWorktreeControlView.swift:62` | `实时纠偏（Steer）：立即插队调整正在执行的步骤…` | 英文括号 + “插队”略生硬 | `中途补充要求：随时调整正在执行的任务…` | 待确认 |
| 2.9 | `TaskWorktreeControlView.swift:66` | `发送纠偏` | 偏控制论术语 | `发送补充` / `调整方向` | 待确认 |
| 2.10 | `TaskWorktreeControlView.swift:89` | `隔离工作树变更（N 个文件）` | 暴露 Git Worktree 概念 | `待确认的文件改动（N 个文件）` | 待确认 |
| 2.11 | `TaskWorktreeControlView.swift:96` | `一键合并到主工作区` | “合并/主工作区”偏 Git | `应用到正式文件` | 待确认 |
| 2.12 | `TaskWorktreeControlView.swift:136` | `已合并至主工作区（commit）` / `一键回滚` | 暴露 commit hash 与 Git 术语 | `已应用到正式文件` / `撤销改动` | 待确认 |
| 2.13 | `WorkspaceRootView+TaskAndArtifactDetail.swift:373` | `沙箱隔离` | 技术词 | `安全隔离` | 待确认 |
| 2.14 | `WorkspaceRootView+TaskAndArtifactDetail.swift:404` | `返工 ×N` | 略带负向工厂感 | `自动修正 ×N` | 待确认 |

---

### 模块 3：专职代理工作室（P0）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Workers/WorkersCenterView.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/WorkersStore.swift`
- `shell_macos/Sources/QimingxingUI/Features/Workers/WorkerModels.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 3.1 | `WorkersCenterView.swift:134` | `当前专职代理有尚未提交到 Git 的配置修改，离开后将会丢弃。` | 暴露 Git 持久化机制 | `当前助手有未保存的修改，离开后将会丢弃。` | 待确认 |
| 3.2 | `WorkersCenterView.swift:142` | `删除操作会自动记录到工作区 Git 历史，内置代理不可删除。` | 暴露 Git 历史 | `删除后可从历史记录恢复，内置助手不可删除。` | 待确认 |
| 3.3 | `WorkersCenterView.swift:536` | `输入测试语句，或 @ 引用工作区表格在临时 Worktree 试跑…` | 暴露 Worktree | `输入测试需求，或 @ 引用文件进行安全试运行（不改原文件）…` | 待确认 |
| 3.4 | `WorkersCenterView.swift:562` | `点击切换「构建与修改」与「隔离 Worktree 试跑」模式` | 暴露 Worktree | `点击切换「修改配置」与「安全试运行」模式` | 待确认 |
| 3.5 | `WorkersCenterView.swift:647` | `禁止 Shell 并改为仅提议 Diff` | 两个开发黑话 | `禁止运行终端命令，修改文件前先让我确认` | 待确认 |
| 3.6 | `WorkersCenterView.swift:790` | `隔离 Git Diff` / `工具轨迹（N 步）` | 工程师术语 | `文件改动预览` / `执行步骤（N 步）` | 待确认 |
| 3.7 | `WorkersCenterView.swift:1098` | `唯一标识 (slug)` / `lowercase_slug` | 暴露 `slug` 术语 | `英文代号`（高级折叠或自动生成） | 待确认 |
| 3.8 | `WorkersCenterView.swift:1141` | `终端 Shell 策略`：`禁止` / `仅安全命令` / `需审批` | “Shell 策略”偏运维 | `命令行权限`：`禁止使用` / `仅允许安全命令` / `每次需确认` | 待确认 |
| 3.9 | `WorkersCenterView.swift:1146` | `工作区写入策略`：`只读` / `提议 Diff` / `直接写入` | “写入策略/Diff”偏工程 | `文件修改权限`：`仅查看` / `修改前先确认` / `直接保存` | 待确认 |
| 3.10 | `WorkersCenterView.swift:1154` | `装配能力包（固定字典序以保护 KV Cache）` | 严重暴露内部性能优化细节 | `可用能力`（KV Cache 排序放代码注释即可） | 待确认 |
| 3.11 | `WorkersCenterView.swift:1187` | `显式禁用工具（逗号分隔）` / `shell_exec, web_image_search` | 暴露内部工具 ID | `禁用的具体功能（高级）` | 待确认 |
| 3.12 | `WorkersCenterView.swift:1198` | `默认产出面`：`对话报告` / `活文档` / `智能表` / `产物包` | “产出面/产物包”偏内部概念 | `默认输出形式`：`对话回复` / `文档` / `表格` / `文件包` | 待确认 |
| 3.13 | `WorkersCenterView.swift:1232` | `强制包含真实来源 URL` | “URL”偏技术 | `必须附带信息来源链接` | 待确认 |
| 3.14 | `WorkersStore.swift:424` | `已在临时 Git Worktree 完成隔离试跑，确定性验收全部通过。` | “Git Worktree / 确定性验收” | `安全试运行已完成，所有检查项均通过。` | 待确认 |
| 3.15 | `WorkerModels.swift:269` | `在隔离工作树中执行专属任务。` | 暴露工作树 | `在独立安全环境中执行专属任务。` | 待确认 |

---

### 模块 4：设置页 — 模型服务、路由与故障切换（P1）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Settings/SettingsRootView.swift`
- `shell_macos/Sources/QimingxingUI/Features/Settings/SettingsModels.swift`
- `shell_macos/Sources/QimingxingUI/Features/Settings/CustomProviderSheet.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 4.1 | `SettingsRootView.swift:1100` | `对话与感知` / `识图 / 看屏 / OCR` / `后台快任务` | “感知/OCR”略偏技术 | `常用模型` / `看图与屏幕识别` / `轻量辅助任务` | 待确认 |
| 4.2 | `SettingsRootView.swift:1110` | `高级模型路由与底层决策` / `展开自定义后台执行、规划验收与快筛阈值` | “路由/底层决策/快筛阈值”偏后端架构 | `高级模型分配与容错` / `展开自定义任务分工、失败重试与备用模型` | 待确认 |
| 4.3 | `SettingsRootView.swift:1182` | `启用独立决策快筛模型` / `用于停滞检测、召回过滤与快速复核` | “决策快筛/停滞检测/召回过滤” | `单独指定轻量判断模型` / `用于任务卡顿检测、资料筛选与快速检查` | 待确认 |
| 4.4 | `SettingsRootView.swift:1203-1237` | `单次决策超时` / `停滞检测最低置信度` / `召回过滤门槛` / `快速复核门槛` / `快速复核最低评分` | 内部算法超参数直接暴露给用户 | 建议整体收进二级「开发者参数」或改为通俗说明 | 待确认 |
| 4.5 | `SettingsRootView.swift:1244` | `故障切换与指数退避重试` / `上游发生 429 限流、5xx 或超时且尚未输出内容时，自动按指数退避重试并切换至备用槽位。` | “指数退避/429/5xx/上游/备用槽位”全套后端词 | `失败重试与备用模型` / `当主模型繁忙、超时或出错时，自动等待后重试，仍失败则切换到备用模型。` | 待确认 |
| 4.6 | `SettingsRootView.swift:1250` | `对话主槽位备用` / `后台执行备用` / `瞬时错误重试次数` / `初始退避间隔` / `最大退避上限` | “槽位/瞬时错误/退避” | `对话备用模型` / `后台任务备用模型` / `失败重试次数` / `首次重试等待` / `最长重试等待` | 待确认 |
| 4.7 | `SettingsModels.swift:208` | `对话模型 (chat)` / `后台快任务 (fast_utility)` / `后台执行 (worker)` / `规划模型 (worker_planner)` / `复核模型 (worker_critic)` | 括号里暴露英文内部槽位 ID | 去掉英文括号，只留中文名称（如 `对话模型`、`轻量辅助模型`） | 待确认 |
| 4.8 | `SettingsRootView.swift:1456` | `使用 Gemini 原生 googleSearch grounding 并附带来源` / `使用 Gemini urlContext 读取消息中的链接` | 直接暴露 API 字段名 `googleSearch grounding` / `urlContext` | `启用 Google 联网搜索并附带来源` / `自动读取消息中的网页链接` | 待确认 |
| 4.9 | `SettingsRootView.swift:1367` | `按 DeepSeek high 级别审核输入输出` | 暴露 API 枚举值 `high` | `开启更严格的内容安全审核` | 待确认 |
| 4.10 | `SettingsRootView.swift:1360` | `DeepSeek Flash 使用服务端检索并附来源引用` | “服务端检索”偏技术 | `由 DeepSeek 直接联网搜索并附带来源` | 待确认 |
| 4.11 | `SettingsRootView.swift:1525` | `剩余 X / Y Credit` | 英文计量词 | `剩余额度 X / Y` | 待确认 |
| 4.12 | `SettingsRootView.swift:1659` | `模型能力 · N` / `上下文` / `输出` / `工具` / `视觉` / `manual` | `source` 字段直接显示英文 `manual`/`catalog`/`provider_api` | 中文映射：`手动` / `内置` / `自动同步` | 待确认 |
| 4.13 | `CustomProviderSheet.swift:41-55` | `协议`（`OpenAI 兼容` / `Anthropic`）/ `Base URL` / `API Key` / `模型 ID` | 偏开发者表单，但自定义接口用户通常懂，建议补一句副标题 | 保留字段名，将 `Base URL` 改为 `接口地址 (Base URL)`，把底部说明简化 | 待确认 |

---

### 模块 5：设置页 — 知识库、后台、技能、浏览器与 MCP（P1）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Settings/SettingsRootView.swift`
- `shell_macos/Sources/QimingxingUI/Features/Settings/SkillsSettingsPane.swift`
- `shell_macos/Sources/QimingxingUI/Features/Settings/BrowserSettingsPane.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 5.1 | `SettingsRootView.swift:479` | `「浅色」呈现 Crisp Paper，「深色」呈现 Herdr Graphite` | 暴露内部设计系统主题代号 | `浅色为纸张白，深色为炭黑，或跟随系统自动切换` | 待确认 |
| 5.2 | `SettingsRootView.swift:662` | `日历与提醒事项（EventKit）` | 暴露 macOS 框架名 `EventKit` | `日历与提醒事项` | 待确认 |
| 5.3 | `SettingsRootView.swift:722` | `一键复制已脱敏的系统版本、权限与最近日志，方便提交 GitHub Issue` | “脱敏/GitHub Issue”偏开发者 | `一键复制已隐藏隐私信息的诊断信息，方便反馈问题` | 待确认 |
| 5.4 | `SettingsRootView.swift:791` | `以本地 Markdown 为唯一事实来源，SQLite 索引可随时重建；私密页不参与自动召回` | “唯一事实来源/SQLite 索引/自动召回” | `资料以本地文件保存，私密页面不会被 AI 自动读取` | 待确认 |
| 5.5 | `SettingsRootView.swift:800` | `自动汇总每日脉络、主题双链与研报产物` | “双链/产物”略抽象 | `自动整理每日摘要、关联主题与任务报告` | 待确认 |
| 5.6 | `SettingsRootView.swift:835` | `只读/排队任务从检查点续跑；写操作中断后仍转为等待审批，绝不静默重放` | “只读/检查点/写操作/静默重放” | `中断的任务会自动从断点继续；涉及修改文件的步骤仍会先征得你的同意` | 待确认 |
| 5.7 | `SettingsRootView.swift:844` | `启用本地 Python 数据分析沙箱` / `默认开启 macOS 内核级防越界隔离` | “Python 沙箱/内核级防越界隔离” | `启用本地数据分析环境` / `在受限安全环境中运行分析脚本，默认禁止越界访问` | 待确认 |
| 5.8 | `SettingsRootView.swift:897` | `强制 macOS Seatbelt 内核隔离` | 暴露 macOS 私有机制名 `Seatbelt` | `强制安全隔离运行` | 待确认 |
| 5.9 | `SettingsRootView.swift:914-934` | `导航召回门槛` / `自动沉淀门槛` / `写入日记门槛` | 内部算法分数门槛 | 移入高级参数，改称 `资料联想严格度` / `自动整理门槛` / `日记记录门槛` | 待确认 |
| 5.10 | `SettingsRootView.swift:965` | `前缀缓存命中率` | 模型推理底层词 | `缓存节省率`（或 `缓存命中率`） | 待确认 |
| 5.11 | `SettingsRootView.swift:2120` | `MCP 外部服务扩展` / `支持在 config.yaml 的 mcp.servers 中配置 stdio / SSE / HTTP 服务` | 面向普通用户过于极客 | `外部工具扩展 (MCP)` / `连接第三方服务与工具；可在配置文件中添加自定义服务` | 待确认 |
| 5.12 | `SkillsSettingsPane.swift:319` | `外部技能会经过来源分级（Tier A/B）、SHA-256 校验与双层安全扫描后安装。` | “Tier A/B / SHA-256 / 双层安全扫描” | `安装外部技能前会自动检查来源可信度、文件完整性与潜在风险。` | 待确认 |
| 5.13 | `SkillsSettingsPane.swift:331` | `在对话中让启明星用 skill_discover 发现、skill_install 安装` | 暴露内部工具函数名 | `在对话中直接让启明星搜索并安装需要的技能（安装前会先请你确认）` | 待确认 |
| 5.14 | `SkillsSettingsPane.swift:417` | `重置心得` / `伴生心得` | 略抽象的内部概念 | `清空使用记录`（或 `重置优化经验`） | 待确认 |
| 5.15 | `BrowserSettingsPane.swift:26-48` | `Playwright` / `pip install playwright && playwright install` | 开发环境安装命令 | `浏览器驱动` / `尚未安装（需安装浏览器自动化组件）` | 待确认 |
| 5.16 | `BrowserSettingsPane.swift:56-98` | `复用主浏览器（live）` / `CDP 地址` / `--user-data-dir` / `browser_profile/` / `allowed_domains` | 整页几乎全是开发者术语 | `连接你正在使用的浏览器` / `本机连接地址` / `仅限访问你授权的网站` / `独立浏览器数据` | 待确认 |

---

### 模块 6：操作审批弹窗（P1）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Approval/ApprovalSheetController.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 6.1 | `ApprovalSheetController.swift:580` | `允许在隔离沙箱中运行分析脚本？` | “隔离沙箱”偏技术 | `允许在安全环境中运行数据分析？` | 待确认 |
| 6.2 | `ApprovalSheetController.swift:594` | `来自外部技能源 · Tier A/B` | 暴露内部等级词 | `来自外部技能扩展` | 待确认 |
| 6.3 | `ApprovalSheetController.swift:593` | `来自 Python 沙箱` | 偏技术 | `来自本地数据分析` | 待确认 |
| 6.4 | `ApprovalSheetController.swift:603` | `复用主浏览器（live）` / `隔离浏览器（isolated）` | 不必在括号里露英文枚举 | `使用你的浏览器` / `使用独立隐私浏览器` | 待确认 |
| 6.5 | `ApprovalSheetController.swift:489` | `双层安全扫描` / `双层扫描通过` / `规则扫描与语义扫描已完成` | “双层/规则/语义扫描”偏工程 | `安全检查` / `安全检查通过` / `已完成安全风险检查，安装前请确认来源与权限。` | 待确认 |
| 6.6 | `ApprovalSheetController.swift:630` | `use_seatbelt` → `内核隔离` | 偏系统术语 | `安全隔离` | 待确认 |

---

### 模块 7：工作区、菜单栏与新手引导（P2 · 统一品牌词汇）

**涉及文件**：
- `shell_macos/Sources/QimingxingUI/Features/Workspace/WorkspaceRootView+*.swift`
- `shell_macos/Sources/QimingxingUI/App/MenuBarController.swift`
- `shell_macos/Sources/QimingxingUI/Features/Onboarding/OnboardingWindowController.swift`

| # | 文件与位置 | 当前文案 | 问题诊断 | 建议改写 | 状态 |
| :---: | :--- | :--- | :--- | :--- | :---: |
| 7.1 | `WorkspaceRootView+*.swift` | `活文档` / `沉淀为活文档` / `新建活文档` | “活文档/沉淀”偏概念造词（如作为品牌核心词可保留，否则建议简化） | 可选：`文档` / `保存为文档` / `新建文档` | 待确认 |
| 7.2 | `WorkspaceRootView+SidebarAndQuickJump.swift:396` | `在文档空间创建一篇空白 Markdown 文档` | 普通用户不必关心 Markdown | `新建一篇空白文档` | 待确认 |
| 7.3 | `MenuBarController.swift:150` | `投喂口袋` | 偏拟人/黑话，初次见不知用途 | 可选：`文件暂存袋` / `素材口袋` | 待确认 |
| 7.4 | `MenuBarController.swift:149` | `光标处插入` / `屏幕圈选问答` | 较清晰，但设置页写了 `原位替换 / 划词`，术语不统一 | 全应用统一为 `光标处写入` 与 `划词/圈选问答` | 待确认 |
| 7.5 | `OnboardingWindowController.swift:196` | `MORNINGSTAR · MACOS` / `V1.0 FOR MACOS` | 版本号写死 `V1.0` 且英文抬头与中文主体略割裂 | 改为动态版本号或统一中文品牌抬头 | 待确认 |
| 7.6 | `OnboardingWindowController.swift:175` | `step-router-v1` 等模型 ID 直接展示在卡片上 | 初次用户看不懂模型代号 | 显示中文名（如 `智能路由` / `主力对话`） | 待确认 |

---

## 三、建议优化节奏

建议按优先级分 3 批逐一确认并修改代码（每批改完同步跑 `swift test` + `ui_catalog.py check`）：

1. **第一批（P0，用户感知最强）**：模块 1（优化建议弹窗与横幅）+ 模块 2（任务执行过程与文件改动审阅）+ 模块 3（专职代理工作室）。
2. **第二批（P1，高频配置与安全）**：模块 4（模型与故障切换设置）+ 模块 5（知识库/技能/浏览器/MCP 设置）+ 模块 6（操作审批弹窗）。
3. **第三批（P2，品牌词统一）**：模块 7（确认是否保留「活文档」「投喂口袋」等品牌词，统一全应用叫法）。
