# AI Smart Table (`live_sheet`) 协议对接文档（Protocol v1.0 增量扩展）

> 适用对象：`brain/` 路由与工具层、macOS 原生壳、`sheet_web/`（离线单文件表格前端）以及未来 Windows `WebView2` 宿主。
> 架构决策见 [ADR-0003](adr/0003-live-sheet-workbench-and-quickentry-context.md)；活文档协议见 [protocol-surface.md](protocol-surface.md)。

---

## 1. 设计原则与兼容性

- **保持 `PROTOCOL_VERSION = "1.0"`**：`ClientCapabilities.surfaces` 新增 `live_sheet`，`surface.context_changed` 新增可选 `sheet_*` 字段，均为纯增量扩展。
- **L3 动态尾部注入**：智能表上下文只缓存于 Hub 内存，在 Turn 启动时写入 `extra_l3_sections`，永不进入 L0/L1 静态系统提示词。
- **非破坏性审阅**：AI 的表格修改提案不直接写盘；由 `sheet_web` 以 Inline Diff 呈现，用户接受后通过带 `base_revision` 的 `PUT /api/sheet` 持久化。
- **只读工具不依赖打开的 Workspace**：`sheet_read` / `sheet_query` 直接读磁盘，因此 QuickEntry 在 Workspace 关闭时也能回答表格问题。

---

## 2. 握手声明（`system.hello`）

```json
{
  "capabilities": {
    "native_desktop": true,
    "surfaces": ["live_doc", "live_sheet"]
  }
}
```

> macOS 壳自 Phase 1b-2 起声明 `["live_doc", "live_sheet"]`；只有安装 `LiveSheetSurfaceBridge` 后才加入 `live_sheet`，避免宿主声明了无法处理的动作。

---

## 3. `surface.context_changed`（`live_sheet` 增量字段）

在 `live_doc` 既有字段之外新增：

| 字段 | 类型 | 约束 |
| :--- | :--- | :--- |
| `surface_type` | `string` | 固定 `"live_sheet"` |
| `surface_id` | `string` | 固定 `"workspace_live_sheet"` |
| `sheet_path` | `string` | 相对 `sheets/` 的 `.qtable.json` 路径 |
| `sheet_title` | `string` | 表格标题 |
| `sheet_revision` | `string` | 12 位小写 hex 内容哈希 |
| `active_view` | `string` | 当前视图 ID/名称 |
| `sheet_schema` | `object` | `{columns: [...]}`，服务端最多保留 60 列 |
| `sheet_selection` | `object \| null` | `{row_ids, column_ids, cell_range, selected_text}` |
| `sample_rows` | `object[]` | 最多 8 行；单元格字符串截断到 500 字符 |
| `bound_scripts` | `object[]` | 最多 12 个绑定脚本摘要 |

服务端会把 `sheet_selection.selected_text` 截断到 2000 字符，并对 L3 渲染结果统一调用 `redact_secrets`。`surface_type="live_sheet"` 与 `live_doc` 使用独立的 `(client_id, surface_type)` 快照，可同时存在。

---

## 4. 修订号（`sheet_revision`）

1. 取 `.qtable.json` 根对象，**排除顶层 `revision` 字段**（避免自引用）；
2. 使用 UTF-8、键排序、紧凑分隔符（`,` / `:`）、`ensure_ascii=False`、LF 规范化；
3. `sheet_revision = sha256(canonical_bytes).hexdigest()[:12]`。

金额/小数建议以十进制字符串存储，避免 Python/Swift/JS 浮点序列化差异。`PUT /api/sheet` 的 `base_revision` 不匹配时返回 `409 Conflict` 与 `current_revision`。

---

## 5. `surface.action`（Phase 1b 起）

| `action` | 入参 `args` | 行为 |
| :--- | :--- | :--- |
| `sheet.open` | `{sheet_path, view_id?, focus_row_id?}` | 唤起 Workspace、切换到智能表并聚焦视图/行 |
| `sheet.propose_diff` | `{proposal_id, sheet_path, base_revision, summary, ops}` | 在打开的表格内挂起 Inline Diff 审阅层 |

`sheet.open` 与 `doc.open` 一样依赖在线 Host 声明 `live_sheet`。QuickEntry 冷启动跳转走 `open_qimingxing_ui(action="open_workspace", sheet_path=...)`：先尝试 `sheet.open`，`not_supported` 时回退 `ui.command("open_workspace", {"sheet_path": ...})`。

新增 `error_code`：`stale_revision`（提案基线已过期）、`proposal_expired`（服务端待审提案过期）、`not_found`（表格不存在）。

---

## 6. 静态读工具（Phase 1a 已实现）

### `sheet_read`

参数：`path`、`mode`（`schema` / `rows` / `summary`）、`limit`（≤ 200）、`offset`、`columns`、`include_views`。

- 只读磁盘 `.qtable.json`，不读取编辑器未保存内容；
- 输出列/视图、行预览或列统计；
- 行预览默认 50 行，最多 200 行；输出总长按 12000 字符截断；
- 文本输出统一 `redact_secrets`。

### `sheet_query`

参数：`path`、`filters`、`sort`、`limit`（≤ 200）、`offset`、`columns`、`search`。

- 支持 `eq/ne/contains/not_contains/in/not_in/gt/gte/lt/lte/is_empty/is_not_empty`；
- 行按稳定 `row_id` 寻址，不按数组下标；
- 返回 `matched`、`returned`、`truncated` 与行数据；
- 扫描行数上限 50000，超过时返回明确错误。

两个工具均注册在 `ROUTER_TOOL_NAMES`，并加入 `knowledge_wiki` / `doc_office` Worker pack。

### 6.1 QuickEntry `context_refs`

- `input.text` 与 `input.action` 新增可选 `context_refs: List[WorkspaceContextRef]`：`{kind, ref, revision?, view_id?, mode}`，`mode` 取值 `explicit` / `auto` / `pinned`。
- 最多 8 个引用；Brain 侧 `WorkspaceContextAssembler` 负责路径校验、私密文档过滤、`redact_secrets` 与 L3 预算截断（`l3_context_refs_tokens`，默认 2000）。
- 支持 `live_sheet` / `live_doc` / `topic` / `journal` / `source` / `recipe`；`artifact` / `thread` 暂返回“未接入”提示。

---

## 7. 体积与性能预算

- `sheet_web/index.html` ≤ **250 KB raw**（CI `wc -c` 门禁）。Gzip 体积只作趋势记录，不作门禁：产物通过 `WKWebView.loadFileURL` 本地加载，gzip 不减少安装体积或解析成本。参照 `LiveDocEditor/index.html`：约 750 KB raw / 243 KB `gzip -9`。
- 交互编辑支持 **10k 行 × 30 列**：打开 < 1.5s、滚动 60fps、筛选 < 300ms。
- 只读/查询支持 **50k 行**；超过 50k 行走筛选/视图/脚本/导出路径，UI 显示大表提示而不是全量 DOM 渲染。
- 读工具：200 行/页、50k 扫描上限、单表 32 MB；超限返回明确错误，不静默截断。
- 虚拟滚动是硬要求：只渲染可视区与少量缓冲，禁止为每个单元格创建常驻 DOM 节点。

---

## 8. 存储与安全边界

- `SheetStore` 根 = `WikiConfig.root_dir / "sheets"`，不是 `WikiStore` page root；Markdown FTS/索引不会扫描 `.qtable.json`。
- 路径守卫：拒绝 `..`、控制字符、保留目录（`.snapshots` / `_recipes`）、符号链接与越界路径；表格文件必须以 `.qtable.json` 结尾。
- 单文件大小上限 32 MB；非法 JSON 在列表时跳过，在直接读取时返回明确错误。
- `GET /api/sheet?path=...` 与 `GET /api/sheet/index` 为只读接口（loopback-only，走 `SheetStore` 路径守卫）。
- Phase 1c-1 增加写入口：`PUT /api/sheet` 接受 `{path, table | ops, base_revision}`；冲突返回 `409 {detail, current_revision}`，写盘前自动快照到 `sheets/.snapshots/`。
- Proposal API：`GET /api/sheet/proposals?path=...`、`POST /api/sheet/proposals/{id}/apply`、`DELETE /api/sheet/proposals/{id}`。
- 导入/导出：`POST /api/sheet/import`（multipart `file`，支持 csv/txt/xlsx/xlsm）与 `GET /api/sheet/export?path=...&format=csv|xlsx`（CSV 使用 UTF-8 BOM）。
- 索引：保存/导入/提案落盘后更新 `memory_fts`（`item_type='sheet'`）与单元格 `[[wikilink]]`（`wiki_links.relation='sheet_wikilink'`）；wiki 重建索引不会清掉表格链接。
- 提案审阅：`sheet_web` 通过宿主消息 `sheet.refresh_proposals` 拉取、`sheet.apply_proposal` / `sheet.reject_proposal` 处理；宿主分别调用 proposal list / apply / delete API，并在接受后重新下发 `sheet.load`。
- 脚本/配方：`GET /api/sheet/scripts?path=...`、`POST /api/sheet/scripts`、`POST /api/sheet/run_script`。运行在 Seatbelt `python_sandbox` 中读取只读快照，脚本把 op 列表写入 `output_diff.json`，校验后进入提案队列。
- `sheet_read` / `sheet_query` 默认 `risk=safe`、`concurrency_safe=True`；写路径工具（`sheet_propose_diff` / `sheet_run_script`）在后续阶段以 `confirm` 风险加入。

---

## 9. 分阶段状态

| 阶段 | 内容 | 状态 |
| :--- | :--- | :--- |
| Phase 1a | 协议字段、SurfaceBroker 泛化、只读 `SheetStore`、`sheet_read` / `sheet_query`、schema 导出、回归用例 | 已实现 |
| Phase 1b-1 | `sheet_web` 骨架、虚拟滚动、字段/行详情/⌘J 占位、1k/10k/50k fixtures、250KB raw 门禁 | 已实现（40.3KB raw） |
| Phase 1b-2 | `LiveSheetSurfaceBridge`、握手声明、Workspace 面板、真实 `.qtable.json`、`sheet.open` / `sheet.focus_row` | 已实现（WKWebView 性能复测待补） |
| Phase 1b-3 | QuickEntry `@` 选择器、`context_refs`、`WorkspaceContextAssembler`、沉淀/追加预览 | 已实现 |
| Phase 1c-1 | `PUT /api/sheet`、`sheet_propose_diff`、SQLite proposals、快照 | 已实现 |
| Phase 1c-2a | CSV/XLSX 导入导出、FTS/wikilink 索引 | 已实现 |
| Phase 1c-2b | `sheet_web` AI 提案审阅/接受/拒绝 UI + host 刷新/应用/拒绝桥接 | 已实现 |
| Phase 2a | 持久化脚本/配方、`sheet_run_script` 沙箱、脚本配方面板 | 已实现 |
| Phase 2b | 多脚本批量执行、参数编辑、图表/摘要预览、脚本升级配方 | 待实现 |
| Phase 1c | `PUT /api/sheet`、`sheet_propose_diff`、SQLite proposals、快照、CSV/XLSX | 待实现 |
| Phase 2 | 持久化脚本/配方、`sheet_run_script`、批量执行面板 | 待实现 |
| Phase 3 | 看板/甘特/仪表盘/画廊视图 | 待实现 |
