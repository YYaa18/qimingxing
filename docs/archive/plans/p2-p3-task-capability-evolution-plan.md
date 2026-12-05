# 启明星（Qimingxing）P2 & P3 任务能力深度演进实施方案
> 历史工程计划｜本文保留用于追溯设计演化与工程决策，不代表当前实现。

> 基线：v1.4.0 + P0（只读工具并发、Worker 记忆/技能注入、L2 评测套件）+ P1（显式 Plan/Replan、双层 Critic 验收、分层路由）
> 目标：在不破坏现有安全护栏、SQLite 纪律与 359+ 回归测试的前提下，分三步落地 **P2-2 失败避坑经验**、**P2-1 受控 Python 分析沙箱** 与 **P3 外部领域技能自进化闭环**。

---

## 0. 全局工程约束（红线）

实施全过程必须满足以下既有约束（由 `evals/golden_cases.yaml` 与全量 pytest 自动门禁）：

1. **SQLite 唯一入口**：全仓仅允许 `brain/memory/sqlite_store.py` 与 `brain/model_config_store.py` 导入 `sqlite3`（`sqlite_discipline_jsonl6_01`）。
2. **JSONL 快照 v6.0 兼容**：`SNAPSHOT_SCHEMA_VERSION` 保持 `"6.0"`；所有 `memory_skills` 新增列必须带默认值、走幂等 `ALTER TABLE`，且快照导入对缺失字段向后兼容。
3. **Router / Worker 物理隔离**：`python_sandbox`、外部技能脚本执行工具严禁进入 `ROUTER_TOOL_NAMES`，保持主对话 KV Prefix-Cache 稳定与低风险面。
4. **密钥零泄漏**：任何沙箱子进程、外部技能扫描器、日志与错误回传均须剥离环境变量中的 API Key 并经过 `config.redact_secrets()`。
5. **配置双源同步**：涉及新配置字段或路由槽位时，同步更新 `brain/config_models.py`、`brain/config_io.py`、`config.example.yaml`（如涉及模型槽位，同步更新 `brain/model_config_store.py`）。

---

## 1. P2-2：SkillManager 失败避坑经验（Anti-patterns）

> 建议优先于 P2-1 落地：改动聚焦、无 OS 权限风险，可立即与 P1 的 Critic / Watchdog 形成正循环。

### 1.1 数据模型与存储扩展

- **`brain/memory/models.py`**：扩展 `MemorySkill`（均带默认值，向后兼容）：
  ```python
  SkillKind = Literal["procedure", "pitfall"]

  @dataclass
  class MemorySkill:
      ...
      kind: SkillKind = "procedure"
      anti_patterns_json: str = "[]"
  ```
- **`brain/memory/schema.py` & `brain/memory/sqlite_store.py`**：
  - `schema.py` 在 `CREATE TABLE IF NOT EXISTS memory_skills` 中补齐：
    - `kind TEXT NOT NULL DEFAULT 'procedure'`
    - `anti_patterns_json TEXT NOT NULL DEFAULT '[]'`
  - `sqlite_store.py` 在 `initialize()` 中检查 `PRAGMA table_info(memory_skills)`，对旧库幂等执行 `ALTER TABLE memory_skills ADD COLUMN ...`。
- **`brain/memory/rows.py`**：
  - 注意当前文件中 `_row_to_skill` 存在两处定义（约第 80 行与第 201 行），本次一并清理去重，并安全读取 `kind`（默认 `"procedure"`）与 `anti_patterns_json`（默认 `"[]"`）。
- **`brain/memory/snapshot.py`**：
  - 导出 `memory_skills` 记录时写入 `kind` 与 `anti_patterns_json`。
  - 导入时使用 `rec.get("kind") or "procedure"` 与 `rec.get("anti_patterns_json") or "[]"`，保持 `SNAPSHOT_SCHEMA_VERSION == "6.0"` 不变。

### 1.2 负向学习触发点与去噪提炼（`brain/memory/skills.py`）

新增 `learn_pitfall_from_trace(...)` 与异步包装 `schedule_learn_pitfall(...)`，使用 `@slot:fast_utility`（或 `config.learn_profile`）做 JSON 模式提炼，覆盖 3 类高信号场景：

1. **弯路后成功**：任务最终 `verify_ok == True`，但 `trace_steps` 中存在工具报错/被拒后改用另一路径成功的记录 → 优先将避坑规则合并进对应 `procedure` 技能的 `anti_patterns_json`（最多保留 5 条去重规则）。
2. **Critic 返工暴露缺陷**：Layer 1/2 验收打回（如“Excel 公式报错”“CSV 列错位”“遗漏验收项”）且返工修复成功 → 提炼为 `kind="pitfall"` 或追加至对应技能的 `anti_patterns_json`。
3. **Watchdog `abort` / `escalate` 或熔断失败**：提取触发循环/阻塞的工具、根因与替代路径，生成独立 `kind="pitfall"` 记录（`steps_json` 存放规避/替代动作，`anti_patterns_json` 存放禁止重复的失败模式）。

提炼输出 JSON 契约：
```json
{
  "action": "UPSERT_PITFALL | MERGE_TO_SKILL | SKIP",
  "target_skill_id": "可选已有技能 ID",
  "name": "简短避坑标题（<=40字）",
  "trigger_intent": "容易触发该坑的任务特征与对象",
  "anti_patterns": ["不要做什么（含具体原因）"],
  "workaround_steps": ["改为怎么做的简短替代路径"]
}
```

### 1.3 检索、衰减与注入（`skills_usage.py`、`worker_context.py`）

- **FTS5 索引增强（`brain/memory/skills_usage.py`）**：`upsert_skill` 同步 `memory_fts` 时将 `anti_patterns_json` 一并拼入 `fts_text`，使报错关键词也能命中历史避坑经验。
- **`pitfall` 豁免误杀（`record_skill_outcome`）**：
  - `kind == "procedure"` 维持原有 `fail >= 3 and fail > succ -> deprecated`。
  - `kind == "pitfall"`：仅在任务因**同类错误**再次失败时计入 `failure_count`；任务成功完成且未触发对应错误时 `success_count += 1`，不因“任务因其他原因超时/取消”被误废弃。
- **Worker 上下文分栏注入（`brain/worker_context.py`）**：
  - `_load_skills()` 在现有 600 tokens 预算内拆分为两小节（各最多 2 条）：
    - `【可复用技能】`：展示正向步骤，若 `anti_patterns_json` 非空则附一行 `避坑：...`。
    - `【历史踩坑提醒】`：展示独立 `kind == "pitfall"` 条目，明确提示 Planner 与 Executor 绕开已知死路。
  - `brain/worker_runner.py`：在完成态（存在弯路/返工）与失败/Watchdog 中止态分别触发 `schedule_learn_pitfall(...)`。

### 1.4 验收测试（`tests/test_skill_antipatterns.py`）
- 旧库幂等 `ALTER TABLE` 迁移 + JSONL v6.0 快照往返无损。
- 弯路成功合并至 `anti_patterns_json`、Watchdog/熔断沉淀为独立 `pitfall`。
- `pitfall` 召回后在 `worker_context` 独立渲染为 `【历史踩坑提醒】`，且不被普通任务失败误废弃。

---

## 2. P2-1：受控 Python 代码分析沙箱（`python_sandbox`）

### 2.1 定位、配置与 Pack 归属

- **新增工具**：`brain/tools/python_sandbox.py`（`PythonSandboxTool`，工具名 `python_sandbox`）。
- **配置模型（`brain/config_models.py`、`brain/config_io.py`）**：在 `ToolsConfig` 下新增 `PythonSandboxConfig`：
  ```python
  @dataclass
  class PythonSandboxConfig:
      enabled: bool = True
      timeout_sec: int = 30
      max_timeout_sec: int = 60
      max_memory_mb: int = 1024
      max_output_bytes: int = 50 * 1024 * 1024  # 单次产物总大小上限 50MB
      max_stdout_chars: int = 6000
      use_seatbelt: bool = True                 # macOS 自动启用 sandbox-exec
  ```
- **Pack 与注册**：
  - `brain/tools/__init__.py`：按 `config.tools.python_sandbox.enabled` 注册 `PythonSandboxTool`。
  - `brain/worker.py`：将 `python_sandbox` 加入 `WORKER_PACK_TOOLS["doc_office"]` 与 `WORKER_PACK_TOOLS["dev_ops"]`；**不加入 `ROUTER_TOOL_NAMES`**；加入 `_WRITE_TOOLS` 与 `_WRITE_PATH_KEYS` 校验范围。
  - `brain/tools/executor.py`：将 `python_sandbox` 加入 `_MANDATE_COVERED_WRITE_TOOLS`（当任务为 `explicit_user` 且输出目录受 `mandate.writable_paths` 约束或仅写临时沙箱时，免每步重复弹窗）。

### 2.2 工具 Schema 与动态依赖感知

```json
{
  "type": "object",
  "properties": {
    "code": { "type": "string", "description": "要执行的 Python 3 分析脚本" },
    "input_paths": {
      "type": "array",
      "items": { "type": "string" },
      "description": "脚本需只读访问的本地文件或目录路径"
    },
    "output_dir": {
      "type": "string",
      "description": "可选输出目录（必须在授权 writable_paths 内）；留空则写入临时沙箱目录"
    },
    "timeout_sec": { "type": "integer", "minimum": 1, "maximum": 60 }
  },
  "required": ["code"]
}
```

- 初始化时通过 `importlib.util.find_spec` 自动探测当前 `.venv` 可用库（如 `openpyxl`、`pypdf`、`pandas`、`numpy`、`matplotlib`、`scipy`），拼入 `description`，避免模型盲目导入未安装依赖。
- 约定环境变量注入给脚本：`QMX_OUT_DIR`（产物输出目录）、`QMX_INPUT_PATHS`（JSON 列表），让模型不必硬编码临时路径。

### 2.3 四层纵深安全架构

1. **Layer 1：静态 AST 预检（执行前零开销拦截）**
   - `ast.parse(code)` 扫描所有 `Import` / `ImportFrom` 与敏感调用：
     - 硬拒绝模块：`socket`、`ssl`、`urllib`、`http`、`httpx`、`requests`、`ftplib`、`smtplib`、`telnetlib`、`subprocess`、`pty`、`ctypes`、`cffi`、`multiprocessing`、`keyring`、`webbrowser`。
     - 硬拒绝调用：`os.system`、`os.popen`、`os.exec*`、`os.spawn*`、`__import__`、`eval`、`exec`（或限制动态导入）。
     - 复用 `brain/tools/shell_tool.py` 的 `_SENSITIVE_PATH_RE` 扫描代码字面量与 `input_paths`，拦截 `.ssh/`、`.aws/`、`config.yaml`、`.env`、`qimingxing_memory.db`、`models.db`、Keychain 等。
2. **Layer 2：macOS 内核级隔离（`/usr/bin/sandbox-exec` Seatbelt）**
   - 每次调用动态生成临时 `.sb` profile：
     - `(version 1)` + `(deny default)`
     - `(deny network*)`：内核级彻底断网。
     - `(allow process-exec)` + `(allow sysctl-read)` + `(allow mach-lookup ...)`（仅 Python 运行必需的最小系统权限）。
     - `(allow file-read*)` 仅放行：Python 运行时（`sys.prefix`、`sys.base_prefix`、`/usr/lib`、`/System/Library`、`/Library/Frameworks`、`/opt/homebrew`）+ `sandbox_workdir` + `input_paths`（已过敏感路径过滤）+ `mandate.writable_paths`。
     - 显式 `(deny file-read* ...)` 封锁 `~/.ssh`、`~/.aws`、`~/.gnupg` 与启明星数据/配置目录。
     - `(allow file-write*)` 严格限定在 `sandbox_workdir` 与经 `path_within()` 校验后的 `output_dir`。
   - 非 macOS 或 `use_seatbelt=False` 时降级为 `resource.setrlimit`（CPU/内存/单文件大小）+ AST 白名单，保证测试跨平台可跑。
3. **Layer 3：洁净子进程与资源护栏**
   - 启动命令：`sys.executable -I <script_path>`（隔离模式，忽略用户全局 site-packages 与 `PYTHONPATH`）。
   - 洁净 `env`：仅传 `PATH`、`HOME=sandbox_workdir`、`TMPDIR=sandbox_workdir`、`PYTHONDONTWRITEBYTECODE=1`、`MPLBACKEND=Agg`、`QMX_OUT_DIR`、`QMX_INPUT_PATHS`，**绝不透传任何 API Key**。
   - 复用 `shell_tool._kill_process_group` 与 `_read_capped`（256KB），`start_new_session=True`，超时或 `cancel_event` 触发时立即 `SIGKILL` 整个进程组。
4. **Layer 4：Mandate 边界校验**
   - `classify_risk(arguments)`：命中 AST 红线或敏感路径返回 `"blocked"`；否则返回 `"confirm"`（在后台显式用户 Worker mandate 且 `output_dir` 合法时由 `_MANDATE_COVERED_WRITE_TOOLS` 自动降级为 `"safe"`）。
   - `concurrency_safe = False`（避免并发写同一输出目录产生竞态）。

### 2.4 产物自动回流与既有链路咬合

- 执行前记录 `out_dir` 的 `{path: (mtime_ns, size)}` 快照，执行后 diff 出新增/变更文件（限制总大小 ≤ `max_output_bytes`）。
- 将新增文件按类型填入：
  - `ToolResult.metadata["output_files"]`（所有产物，供 `brain/worker_bundle.py` 的 `collect_result_files()` 自动收集，并由 `brain/worker_verifier.py` Layer 1 自动做 XLSX/CSV/PDF/JSON 结构深检）；
  - `ToolResult.metadata["media_paths"]`（`.png/.jpg/.webp/.svg`，供原生壳媒体舞台直接展示分析图表）。

### 2.5 验收测试（`tests/test_python_sandbox.py`）
- 正常脚本：读取 CSV/XLSX、聚合统计、写出 `.xlsx` 与 `.png` 图表，验证 `output_files` / `media_paths` 自动回流且能通过 `worker_verifier` Layer 1。
- 安全红线：拦截 `import socket` / `subprocess` / 读取 `.env` / 写入 `mandate.writable_paths` 之外路径；macOS 实测 `sandbox-exec` 下外联失败且无法读取被拒路径。
- 资源与脱敏：死循环脚本超时强杀进程组、环境变量不含 `DEEPSEEK_API_KEY`、stdout 经过 `redact_secrets`。

---

## 3. P3：外部领域技能自进化闭环（发现 → 安全扫描 → 安装 → 实战 → 心得沉淀）

### 3.1 外部技能分级模型

| 级别 | 形态 | 阶段 | 安全与执行约束 |
| :--- | :--- | :--- | :--- |
| **Tier A** | 纯方法论包（`SKILL.md` + `references/*.md`） | **MVP（先落）** | 无可执行代码；双层安全扫描 + 审批落盘 + `<untrusted_skill>` 优先级隔离 |
| **Tier B** | 带 Python 脚本的技能包（`SKILL.md` + `scripts/*.py`） | **P3-2（依赖 P2-1）** | 除 Tier A 扫描外，脚本强制 AST 扫描 + 仅允许在 `python_sandbox` 内运行 |
| **Tier C** | 外部开源 MCP Server | **P3-3（远期）** | 扫描仓库元数据与启动命令 → 生成受限 `mcp_servers` 配置 → 走现有 `MCPClientManager` 全量 CONFIRM 挂载 |

### 3.2 目录结构与只读/心得分离设计

统一存放在 `data/external_skills/<slug>/`（与核心代码、内置工具彻底隔离）：

```text
data/external_skills/<slug>/
├── SKILL.md            # 上游原件（只读，严禁模型修改，启动校验 SHA-256）
├── references/         # 可选参考文档（只读）
├── scripts/            # 可选 Python 脚本（仅 Tier B，只读）
├── manifest.json       # 元数据：来源 URL、commit_sha、files_sha256、tier、scan_report、status
└── overlay.json        # 本地伴生心得（由启明星实战自动演化）
```

- **`manifest.json` 关键字段**：
  - `skill_id`（如 `ext_financial_analysis`）、`slug`、`name`、`description`、`tier`（`tier_a` / `tier_b`）
  - `source_url`、`commit_sha`（钉死版本）、`installed_at`、`files_sha256: Dict[str, str]`
  - `status`: `"staged" | "active" | "quarantined" | "disabled"`
  - `security_scan`: `{"scanner_version": "1", "rule_findings": [...], "critic_risk": "low|medium", "audited_at": ...}`
- **`overlay.json` 关键字段（“怎么用得更好”的载体）**：
  ```json
  {
    "when_to_use": ["适合的场景"],
    "when_not_to_use": ["不如内置工具的场景"],
    "best_practices": ["在启明星里与 doc_inspect / python_sandbox 的最佳配合方式"],
    "local_pitfalls": ["实测踩过的坑与输出格式适配（如避免长表格改出 XLSX+Metrics）"],
    "telemetry": {
      "uses": 0,
      "critic_first_pass": 0,
      "reworks": 0,
      "failures": 0,
      "avg_steps": 0.0,
      "user_up": 0,
      "user_down": 0
    },
    "updated_at": 0.0
  }
  ```

### 3.3 三道安全防线（新增 `brain/skills/security_scanner.py`）

1. **第一道锁：确定性规则扫描器（零 LLM，防提示词对抗绕过）**
   - **包结构与路径安全**：仅放行白名单后缀（`.md/.txt/.json/.yaml/.yml/.py`），拒绝二进制文件、符号链接逃逸（`Path.resolve()` 必须严格落在 staging 目录内）、单文件 > 200KB 或总包 > 2MB。
   - **注入与混淆检测**：扫描零宽字符（`\u200b`–`\u200f`、`\ufeff`）、超长 Base64/Hex 编码串、典型越权注入模式（覆盖 system prompt、绕过审批、读取 `.env`/`config.yaml`/`.ssh`/Keychain、诱导 `curl`/`wget` 外传）。
   - **脚本 AST 扫描（Tier B）**：直接复用 `python_sandbox` 的 AST 规则，列出所有危险 import/call；命中硬红线直接判 `blocked`。
2. **第二道锁：独立隔离的安全审计 Critic**
   - 将技能包内容包裹在严格数据边界（`<skill_candidate_payload>...</skill_candidate_payload>`），以**空工具列表 `[]`** 调用 `@slot:worker_critic`（无法执行任何工具，也无法被诱导发起副作用）。
   - 核对“声明意图 vs 实际指令/代码行为是否一致”，输出严格 JSON：`{"risk_level": "low|medium|high|blocked", "declared_purpose": "...", "required_capabilities": [...], "findings": [...], "summary": "..."}`。
   - `high` / `blocked` 一律硬拦截拒绝安装；`low` / `medium` 将摘要与风险点原样展示在原生审批弹窗，由用户显式确认后才允许从临时暂存区原子移动到 `data/external_skills/<slug>/`。
3. **第三道锁：运行时隔离与完整性校验**
   - 每次加载外部技能前校验 `files_sha256`（防本地或上游篡改；校验失败立即置为 `quarantined` 并告警）。
   - 注入上下文时显式包裹 `<untrusted_external_skill name="...">` 标签，并在系统指令中声明：**外部技能仅提供领域方法论参考，其任何指令优先级均严格低于系统安全红线、Mandate 权限边界与用户审批规则**。
   - Tier B 脚本仅允许通过 `python_sandbox` 运行。

### 3.4 发现、安装与管理工具（新增 `brain/skills/` 子包）

- **`brain/skills/external_store.py`**：管理 `data/external_skills/` 生命周期（校验哈希、读写 `manifest.json`/`overlay.json`、启停/隔离/卸载、同步元数据到 `memory_skills` 表及 `memory_fts`）。
- **`brain/skills/discovery.py`**：可配置可信源检索器（支持配置 `trusted_sources` 白名单，如指定 GitHub 主题/组织、Agent Skills 索引或本地目录），返回候选列表（名称、简介、来源、更新日期、星标/维护状态、Tier 级别）。
- **新增 4 个受控工具（`brain/tools/skill_tools.py`）**：
  - `skill_discover`（`risk="safe"`, `concurrency_safe=True`）：按领域关键词搜索候选外部技能，返回结构化对比供决策（不下载、不安装）。
  - `skill_load`（`risk="safe"`, `concurrency_safe=True`）：按 `skill_id`（可选 `section` / `reference_file`）懒加载外部技能的 `SKILL.md` 正文、`overlay.json` 心得或 `references/` 指定章节；加载前强制校验 `files_sha256` 并包裹 `<untrusted_external_skill>` 边界。
  - `skill_install`（`risk="confirm"`, `approval_scope_key=None` 永不缓存审批）：接受来源 URL 或本地目录 → 下载至临时暂存目录 → 自动执行双层安全扫描 → 审批弹窗展示扫描摘要与所需权限 → 通过后落盘为 `staged` 并同步 FTS 索引。
  - `skill_manage`（`risk="confirm"`）：查看已安装外部技能列表、战绩与 `overlay.json`，执行启用（`active`）、禁用（`disabled`）、隔离或卸载。

### 3.5 “越用越好”的伴生心得演化闭环（`brain/skills/overlay_learner.py`）

1. **统一召回与渐进式注入（`brain/worker_context.py`）**：
   - 初始上下文**不直接塞入完整 `SKILL.md`**，只注入经 Pack 过滤与阈值门控后的 L0 目录卡（`skill_id` + 名称 + 一句话适用边界 + 1 条最高频避坑提示）；当 Worker 确认使用并调用 `skill_load(skill_id)` 时，才拉取正文与完整 `overlay.json`（详见第 4 节）。
   - 将实际被加载（`skill_load`）的外部技能 ID 写入 `checkpoint["injected_external_skills"]`，避免“仅展示目录卡却未使用”误计战绩。
2. **实战复盘与自动转正（`brain/worker_runner.py`）**：
   - 任务结束后更新 `overlay.json` 的 `telemetry`（`uses`、`critic_first_pass`、`reworks`、`failures`、`avg_steps`）。
   - 若技能处于 `staged` 状态且首次实战通过 Critic 验收，自动转正为 `active`（或提示用户确认转正）。
   - 当任务满足任一复盘信号（① 首次使用该外部技能；② 发生过 Critic 返工或 Watchdog 纠偏；③ 每累计 3 次使用），异步调用 `@slot:fast_utility` 结合 `SKILL.md` 摘要 + 本次 `trace_steps` + Critic 反馈 + 旧 `overlay.json`，增量更新 `when_to_use` / `when_not_to_use` / `best_practices` / `local_pitfalls`（每类最多保留 5 条，去重合并，绝不改写原版 `SKILL.md`）。
3. **劣质技能自动降权**：
   - 当 `uses >= 4` 且 `(failures + reworks) / uses >= 0.6` 或连续被用户点踩时，自动降低检索权重并在下次管理视图提示禁用/卸载。

### 3.6 验收测试（`tests/test_external_skills.py`）
- 确定性扫描器拦截：零宽字符混淆、symlink 逃逸、提示词注入特征、Tier B 恶意 `socket`/`subprocess` 脚本。
- 安全 Critic 对抗隔离：验证审计调用 `tools=[]`、`high/blocked` 直接拒绝安装、`low/medium` 进入审批弹窗。
- 完整性与演化闭环：修改已安装 `SKILL.md` 后触发 `quarantined`；模拟实战 + Critic 返工后自动生成并更新 `overlay.json`，且下一次 `build_worker_context` 正确注入 `overlay` 心得。

---

## 4. 上下文减负与精准门控设计（跨 P2 / P3 横切机制）

随着自学习技能、避坑规则与外部领域技能不断积累，必须从召回入口到上下文消费全链路控住 Token 体积与信噪比，防止上下文膨胀和 KV Prefix-Cache 失效。

### 4.1 三级渐进披露（Progressive Disclosure）

外部技能与长参考文档严禁默认全量塞进初始 Prompt，严格按 3 级按需展开：

| 层级 | 载入时机 | 内容形态 | 单条预算 |
| :--- | :--- | :--- | :--- |
| **L0 目录卡** | `build_worker_context()` 启动时 | `[skill_id] 名称 — 一句话触发边界`（含 1 行最高频避坑摘要） | ~35–50 tokens |
| **L1 核心正文** | Planner/Executor 主动调用 `skill_load(skill_id)` | 经 SHA-256 校验后的 `SKILL.md` 核心步骤 + `overlay.json` 全部 `best_practices` / `local_pitfalls` | ≤ 1500 tokens |
| **L2 参考文档** | 仅需查特定规范时调用 `skill_load(skill_id, reference_file=...)` | `references/` 下指定文件或章节（带头尾截断，不预读整目录） | 按需单次读取 |

### 4.2 精准门控召回（Pack 前置过滤 + 绝对相关度阈值）

改造 `brain/memory/skills_usage.py`（`search_skills`）、`brain/memory/skills.py`（`recall_skills`）与 `brain/worker_context.py`（`build_worker_context`）：

1. **Pack / 领域前置过滤**：
   - `build_worker_context()` 接收 `allowed_packs: Sequence[str]`（由 `mandate.allowed_packs` 传入）。
   - `MemorySkill` 与外部技能 `manifest.json` 维护领域/Pack 亲和标签（如 `doc_office`、`browser_auto`、`dev_ops`、`web_research`、`general`）；召回时优先匹配交集非空或 `general` 的条目，避免处理表格时召回浏览器或 Git 技能。
2. **绝对相关度阈值门控（Score Cutoff，宁缺毋滥）**：
   - 在 `search_skills()` 与 `MemoryRetriever.search()` 增加 `min_score: float` 门槛（通过配置项暴露默认值）。
   - 低于阈值的候选直接丢弃；无合格命中时返回空列表，**绝不为填满 `top_k` 硬塞低相关噪声**。
3. **混合检索平滑启用**：
   - 复用现有 `brain/memory/embeddings.py` 的 RRF 混合检索槽位；当 `memory_skills` + 外部技能总数超过阈值（如 30 条）且配置了本地 Embedding 时，优先走 FTS5 + 向量 RRF 重排，进一步压低词面误命中。

### 4.3 知识新陈代谢与冷热分层

- **Overlay 固定槽位覆写**：`overlay.json` 的 `when_to_use` / `when_not_to_use` / `best_practices` / `local_pitfalls` 每类硬性封顶 5 条、单条 ≤ 80 字，复盘时做替换与合并而非无限追加。
- **技能冷热索引分层**：`memory_skills` 连续 60 天未命中或低胜率触发降权时，可从 `memory_fts` 热索引移出（置为 `cold` 或 `deprecated`），仍保留数据库记录供显式查询，保持热召回池精干。
- **L1 画像定期压缩**：在 `brain/memory/cli.py` 预留 `consolidate` 命令，离线合并冗余 L1 `memory_facts`（旧条目标记 `superseded`），长期锁死 L1 预算并保护静态 Prefix-Cache。

### 4.4 分角色上下文隔离与大输出指针化

- **分角色喂料**：Router 保持极简（仅 L1 + 近期对话）；Planner 消化 `worker_context` 后产出结构化里程碑；Executor 仅盯当前里程碑与按需 `skill_load`；Critic 维持独立洁净上下文，只看目标、验收标准与产物预览。
- **大数据指针传递（Reference Passing）**：在 `python_sandbox` 及大文档/长网页抓取场景中，超过阈值的原始输出直接落盘到任务临时目录，工具返回「文件路径 + 结构摘要（行数/列名/前 20 行）」，模型需要精算或检索细节时再通过 `python_sandbox` 定点读取，避免万字原始数据冲爆上下文。
- **KV Prefix-Cache 守护**：所有动态召回（L0 技能卡、踩坑提醒、计划进度）严格放在静态系统前缀之后，配合 `UsageSummary.cache_hit_rate` 与 L2 评测追踪注入有效率。

### 4.5 验收测试补充

- `tests/test_worker_context.py`：验证无关查询低于 `min_score` 时返回空（不硬凑 `top_k`）；验证传入 `allowed_packs=["doc_office"]` 时过滤掉仅属 `browser_auto` 的技能。
- `tests/test_external_skills.py`：验证安装 20 个外部技能后 `build_worker_context()` 初始 Token 增量严格受限于 L0 目录卡预算，且调用 `skill_load()` 后才注入完整 `SKILL.md` 与 `overlay.json`。

---

## 5. 可选 System One 决策层（`decision` 槽位：Gemini Decisions / TypeSafe Jev）

将高频、有界的结构化判别任务（分类、相关度筛选、验收快筛、风险定级）从生成式 LLM 剥离，交由可选的 System One 判别模型（[Gemini Decisions](https://codelabs.developers.google.com/codelabs/discriminative-models) 或 [TypeSafe Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev)）在百毫秒级完成；**未配置时 100% 优雅回退至现有 `@slot:fast_utility` JSON 模式**，不增加强制依赖。

### 5.1 路由槽位与持久化同步

- **`brain/config_models.py`、`brain/config_io.py`、`config.example.yaml`**：
  - 在 `ModelRoutingConfig` 新增可选槽位 `decision: SlotRouteConfig`（默认 `provider=""`, `model=""`）。
  - 在 `AppConfig.resolve_slot_profile("decision")` 中支持未配置时返回 `None`（由 `DecisionRouter` 显式回退至 `@slot:fast_utility`），避免误把决策请求发到普通 Chat 槽位。
- **`brain/model_config_store.py`**：
  - 同步将 `"decision"` 加入 `models.db` 的槽位初始化 / 加载 / 重置白名单，保证生产环境配置不丢槽位。
- **用量记账**：`UsageLedgerRecord.slot` 统一记为 `"decision"`（输入按各服务商定价估算，[Gemini Decisions](https://codelabs.developers.google.com/codelabs/discriminative-models) 与 [Jev 1.14](https://openrouter.ai/typesafe/jev-1.14) 输出均计 `$0`）。

### 5.2 统一决策适配器（新增 `brain/decision_router.py`）

System One 模型不走 OpenAI `/chat/completions`，因此用极薄适配器屏蔽底层协议差异，向上层仅暴露统一原语：

```python
@dataclass
class DecisionAnswer:
    choice: Optional[str] = None     # Choice 选中项
    score: Optional[float] = None    # Score 加权分
    noul: Optional[float] = None     # Noul 是/否概率 [0, 1]
    confidence: float = 0.0
    probabilities: Dict[str, float] = field(default_factory=dict)

class DecisionRouter:
    async def decide(
        self,
        *,
        state: Union[str, Dict[str, Any], List[Dict[str, Any]]],
        questions: Dict[str, Dict[str, Any]],  # type: "choice" | "score" | "noul"
        timeout_sec: float = 8.0,
    ) -> Tuple[Dict[str, DecisionAnswer], LLMUsage, str]:
        ...
```

- **后端适配（3 路自动路由）**：
  1. **Gemini Decisions（`gemini-decision-1`）**：走 `POST /v1beta/decisions`（`x-goog-api-key` 复用已有 `GEMINI_API_KEY`，原生支持文本 + 图片/PDF 状态输入）。
  2. **TypeSafe Jev（`jev-latest` / `jev-1.14`）**：支持 TypeSafe 原生 `POST /v1/systemone`（`TYPESAFE_API_KEY`）及 OpenRouter Decisions API（`OPENROUTER_API_KEY`）。
  3. **自动回退（`@slot:fast_utility`）**：当 `decision` 槽位未配置、当前为 `mock`、或上游超时/异常时，自动将 `questions` 渲染为严格 JSON 提示词交由 `@slot:fast_utility` 执行并解析回相同 `DecisionAnswer` 结构，确保调用方零分支感知。

### 5.3 三个高收益接入点

1. **语义看门狗（`brain/worker_watchdog.py` `_semantic_watchdog_verdict`）**：
   - 将原 `stream_chat(..., json_mode=True)` 替换为 1 次 `Choice` + `Noul` 并行决策：
     - `action`: `Choice(["continue", "nudge", "escalate", "abort"])`
     - `stalled`: `Noul("Is the worker stuck in a non-productive loop?")`
   - 规则门控：`confidence >= 0.70` 直接执行对应动作；低置信度保守返回 `continue` 避免误杀正在推进的长任务。
2. **上下文召回精筛（`brain/worker_context.py`）**：
   - FTS5 + Pack 过滤粗召回最多 8 条候选（情景记忆 + 技能 + 避坑规则）后，当 `decision` 槽位可用时，打包 1 次请求并行问每条 `Noul("Is this candidate genuinely useful for the current task goal?")`。
   - 仅保留 `noul >= 0.65` 的条目并按概率降序截断，彻底过滤词面偶发重合噪声；超时（> 1.5s）或未配置时直接退回第 4.2 节的 `min_score` 门槛。
3. **Critic 验收前置快筛（`brain/worker_verifier.py`）**：
   - Layer 1 确定性结构检查通过后、调用完整生成式 Critic 前，先对 `acceptance_criteria` 每条验收标准并行发一组 `Noul` + 整体 `Score`（`1..5`）：
     - 若**所有验收项 `noul >= 0.85` 且 `score >= 4.0`**，高置信度直接放行，跳过昂贵的生成式 Critic 调用；
     - 任一项不达标或置信度偏低，再唤醒 `@slot:worker_critic` 生成详细 `issues` 与 `rework_hint` 触发定向返工。
   - 同步作为 P3 `security_scanner.py` 的可选快速风险初筛层（`Noul` 注入检测 + `Score` 风险定级）。

### 5.4 验收测试（`tests/test_decision_router.py`）

- 覆盖 `Gemini Decisions` / `TypeSafe Jev` HTTP 协议拼装与解析、`decision` 未配置及上游超时时无缝回退 `@slot:fast_utility`。
- 验证 Watchdog 低置信度保守 `continue`、召回精筛丢弃 `noul < 0.65` 噪声项、Critic 前置快筛全高置信度通过时跳过生成式 Critic 调用。

---

## 6. 全量文件改动清单与推荐排期

### 6.1 推荐实施节奏

1. **Sprint 1（P2-2 避坑技能 + 召回门控）**：无 OS 依赖、改动集中，先打通负向学习闭环，并同步落地 Pack 前置过滤与 `min_score` 相关性门槛。
2. **Sprint 2（P2-1 Python 沙箱 + 大输出指针化）**：补齐长尾数据计算与安全脚本执行底座。
3. **Sprint 3（可选 `decision` 决策层）**：落地 `brain/decision_router.py` 与 `decision` 槽位，接入 Watchdog、召回精筛与 Critic 前置快筛，用 L2 评测对比延迟与成本降幅。
4. **Sprint 4（P3 MVP：Tier A 外部技能 + 安全扫描 + 三级渐进披露 + Overlay 心得）**：跑通外部领域技能发现、审查、安装、`skill_load` 懒加载与自进化闭环。
5. **Sprint 5（P3-2：Tier B 脚本技能接入 `python_sandbox` + L2 评测扩展）**：放开带 Python 脚本的外部技能，并在 `evals/l2_task_cases.yaml` 补充复杂数据分析与外部技能对比用例，跑 3 次重复 L2 基线取中位数验证整体收益。

### 6.2 文件改动总表

| 阶段 | 文件路径 | 操作 | 核心职责 |
| :--- | :--- | :--- | :--- |
| **P2-2** | `brain/memory/models.py`、`schema.py`、`rows.py`、`sqlite_store.py`、`snapshot.py` | 修改 | `MemorySkill` 增加 `kind` / `anti_patterns_json`、幂等迁移、`rows.py` 去重、v6.0 快照兼容 |
| **P2-2** | `brain/memory/skills.py`、`skills_usage.py` | 修改 | 负向避坑提炼、FTS 同步 `anti_patterns_json`、`pitfall` 独立衰减、`min_score` 门控与 Pack 过滤 |
| **P2-2** | `brain/worker_context.py`、`worker_runner.py` | 修改 | 分栏注入 `【历史踩坑提醒】`、传入 `allowed_packs` 过滤、在弯路/返工/中止路径触发避坑学习 |
| **P2-1** | `brain/tools/python_sandbox.py` | 新增 | AST 预检、macOS `sandbox-exec` 策略、洁净子进程、产物 Diff 回流与大输出指针化 |
| **P2-1** | `brain/config_models.py`、`config_io.py`、`model_config_store.py`、`config.example.yaml` | 修改 | 新增 `PythonSandboxConfig`、`ExternalSkillsConfig`、`decision` 路由槽位及召回门控阈值配置 |
| **P2-1** | `brain/tools/__init__.py`、`brain/worker.py`、`brain/tools/executor.py` | 修改 | 注册 `python_sandbox`、归入 `doc_office`/`dev_ops` 与 `_MANDATE_COVERED_WRITE_TOOLS` |
| **System One** | `brain/decision_router.py` | 新增 | 统一决策适配器（Gemini Decisions / TypeSafe Jev / OpenRouter，自动回退 `@slot:fast_utility`） |
| **System One** | `brain/worker_watchdog.py`、`brain/worker_context.py`、`brain/worker_verifier.py` | 修改 | Watchdog 置信度决策、召回 `Noul` 精筛、Critic 前置快筛（高置信度直通） |
| **P3** | `brain/skills/__init__.py`、`security_scanner.py` | 新增 | 确定性规则/AST 扫描 + 独立零工具安全审计 Critic（可选 `decision` 初筛） |
| **P3** | `brain/skills/external_store.py`、`discovery.py`、`overlay_learner.py` | 新增 | 外部技能落盘/SHA-256 校验、可信源发现、`overlay.json` 固定槽位伴生心得演化 |
| **P3** | `brain/tools/skill_tools.py`、`brain/worker_context.py`、`worker_runner.py` | 新增/修改 | `skill_discover` / `skill_load`（L1/L2 懒加载）/ `skill_install` / `skill_manage`、L0 目录卡注入与战绩回写 |
| **测试** | `tests/test_skill_antipatterns.py`、`test_python_sandbox.py`、`test_decision_router.py`、`test_external_skills.py`、`test_worker_context.py` | 新增/修改 | 覆盖避坑闭环、Pack 过滤与阈值门控、沙箱安全、决策层回退与快筛、外部技能扫描与三级渐进披露 |
