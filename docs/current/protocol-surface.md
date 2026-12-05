---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---

# Collaborative Surface 协议对接文档（Protocol v1.0 增量扩展）

> 适用对象：`brain/` 路由与工具层、macOS 原生壳（`WKWebView` + Swift Bridge）、`editor_web/`（TipTap v2 离线包）以及未来 Windows `WebView2` 宿主开发者。
> 领域术语见 [GLOSSARY.md](../../GLOSSARY.md)，架构决策见 [ADR-0002](../adr/0002-live-doc-workbench-and-surface-protocol.md) 与 [ADR-0001](../adr/0001-host-capability-bridge.md)。

---

## 1. 设计原则与兼容性

- **保持 `PROTOCOL_VERSION = "1.0"`**：新增 `ClientCapabilities.surfaces` 及 `surface.context_changed` / `surface.action` / `surface.action_result` 均为纯增量扩展，既有客户端零破坏。
- **L3 动态尾部注入（保护 KV Prefix Cache）**：**Surface Context** 只缓存于 Hub 内存并在 Turn 启动时写入 `extra_l3_sections`，永不进入 L0/L1 静态系统提示词。
- **Fail-Fast 与防重放**：`surface.action` 与 `host.capability_invoke` 遵守相同传输契约——禁止进入断连 `outbox` 队列；宿主断开时在 `Hub.unregister()` 立即结算为 `host_disconnected`；回包 `surface.action_result` 校验来源 `client_id`。
- **非破坏性审阅**：`doc.propose_diff` 永不直接写盘，只在编辑器中挂起 **Inline Diff Proposal**，待用户接受或手动编辑后由前端通过带乐观锁的 `PUT /api/wiki/page` 持久化。

---

## 2. 握手声明（`system.hello`）

支持 **Live Document** 的桌面 **Host** 在 `system.hello` 的 `capabilities` 对象中声明 `surfaces`：

```json
{
  "capabilities": {
    "mirror_turns": true,
    "native_approvals": true,
    "native_desktop": true,
    "audio_output": true,
    "host_capabilities": [
      "calendar.list",
      "calendar.create",
      "reminders.list",
      "reminders.mutate",
      "clipboard.read",
      "desktop.action",
      "desktop.get_selection",
      "browser.tabs",
      "notes.search",
      "notes.create",
      "mail.search",
      "mail.draft"
    ],
    "surfaces": ["live_doc"]
  }
}
```

---

## 3. 修订号规范（`doc_revision`）

前后端（`WikiStore` 与 `editor_web/`）对同一篇正文计算修订号采用统一算法：

1. 将 `body_markdown`（不含 YAML frontmatter）的换行统一规范化为 `\n`（替换 `\r\n` 与 `\r` 为 `\n`）；
2. 计算 UTF-8 字节流的 SHA-256 十六进制摘要并取前 **12 位小写字符**：
   `doc_revision = sha256(normalized_body_utf8).hexdigest()[:12]`。

> 注意：用户编辑尚未保存时，编辑器内本地 `doc_revision` 会随内容变化立即更新；`surface.context_changed` 上报的是编辑器当前实时 `doc_revision`，`PUT /api/wiki/page` 携带的 `base_revision` 则是上次从服务端加载/保存成功时的磁盘 `doc_revision`。

---

## 4. WebSocket 事件契约

### 4.1 `host → brain`：`surface.context_changed`

宿主在打开文档、切换页面、选区变化或内容稳定后（建议去抖 250–400 ms）主动上报；离开/关闭活文档视图时发送 `active: false` 清空焦点上下文。

```json
{
  "v": "1.0",
  "id": "evt_surf_ctx_01",
  "ts": 1764655000000,
  "source": "body",
  "type": "surface.context_changed",
  "payload": {
    "surface_id": "workspace_live_doc",
    "surface_type": "live_doc",
    "active": true,
    "doc_path": "topics/architecture.md",
    "doc_title": "跨平台架构演进",
    "doc_revision": "a1b2c3d4e5f6",
    "dirty": false,
    "heading_path": ["跨平台架构演进", "宿主能力桥接"],
    "selection": {
      "from": 120,
      "to": 186,
      "selected_text": "目前仍由 brain 侧直接调用 osascript，后续计划迁移。"
    },
    "surrounding_excerpt": "...前文摘录（上限 1200 字符）..."
  }
}
```

| 字段 | 类型 | 约束 |
| :--- | :--- | :--- |
| `surface_id` | `string` | 实例标识，v1 固定 `"workspace_live_doc"` |
| `surface_type` | `string` | 对应握手 `surfaces` 声明，v1 为 `"live_doc"` |
| `active` | `bool` | `false` 表示当前无激活文档，清空该连接的 Surface 快照 |
| `doc_path` | `string` | 相对 `WikiStore` 根目录路径（如 `topics/foo.md`） |
| `doc_title` | `string` | 页面标题 |
| `doc_revision` | `string` | 12 位小写 hex 正文哈希 |
| `dirty` | `bool` | 编辑器是否存在未保存的本地改动 |
| `heading_path` | `string[]` | 光标/选区所在的标题层级（可选） |
| `selection` | `object \| null` | `{from, to, selected_text}`，`selected_text` 服务端二次截断上限 2000 字符 |
| `surrounding_excerpt` | `string` | 光标周边只读摘录，服务端截断上限 1500 字符并经 `redact_secrets` 脱敏 |

### 4.2 `brain → host`：`surface.action`

```json
{
  "v": "1.0",
  "id": "evt_sact_01",
  "turn_id": "turn_abc123",
  "ts": 1764655001000,
  "source": "brain",
  "type": "surface.action",
  "payload": {
    "request_id": "sact_9f8e7d6c5b4a",
    "surface_type": "live_doc",
    "surface_id": "workspace_live_doc",
    "action": "doc.propose_diff",
    "args": {
      "proposal_id": "prop_01",
      "doc_path": "topics/architecture.md",
      "base_revision": "a1b2c3d4e5f6",
      "summary": "更新宿主能力桥接现状为已落地 EventKit 与剪贴板原生接管",
      "hunks": [
        {
          "hunk_id": "h1",
          "mode": "replace",
          "old_text": "目前仍由 brain 侧直接调用 osascript，后续计划迁移。",
          "new_text": "macOS 宿主现已通过 Host Capability Bridge 原生接管 EventKit、剪贴板与桌面动作。",
          "reason": "反映 PR #71/#72 已合入后的最新状态"
        }
      ]
    },
    "timeout_ms": 8000
  }
}
```

#### v1 标准动作清单

| `action` | 入参 `args` | 行为语义 |
| :--- | :--- | :--- |
| `doc.open` | `{"doc_path": "topics/...", "focus_heading": ""}` | 唤起 Workspace 窗口、切换到对应 Wiki 页面并聚焦编辑器（可选滚动到指定标题） |
| `doc.propose_diff` | `{"proposal_id", "doc_path", "base_revision", "summary", "hunks": [{hunk_id, mode, old_text, new_text, reason?}]}` | 校验当前打开文档与 `base_revision`，定位锚点并挂起非破坏性 Inline Diff 审阅层；`mode` 取值 `replace` / `insert_after` / `append` |

#### `doc.propose_diff` 锚点定位规则

1. 若当前激活文档路径与 `doc_path` 不一致，返回 `ok=false, error_code="not_open"`；
2. 若当前编辑器实时 `doc_revision != base_revision`，返回 `ok=false, error_code="conflict"`（并在 `data.current_revision` 返回最新修订号）；
3. 逐个校验 hunk（全量校验通过才挂起，保持原子性）：
   - `mode == "append"`：无需 `old_text`，挂起在文档末尾新增块；
   - `mode == "replace"` / `"insert_after"`：要求 `old_text` 非空；先在当前用户选区范围内匹配，未命中则在全文匹配（同时支持直接匹配从 `wiki_read` 复制的带 Markdown 格式的多行文本）——仅当命中 **唯一 1 处** 时定位成功；命中 0 处返回 `anchor_not_found`，命中 ≥2 处返回 `anchor_ambiguous`。

### 4.3 `host → brain`：`surface.action_result`

```json
{
  "v": "1.0",
  "id": "evt_sres_01",
  "turn_id": "turn_abc123",
  "ts": 1764655001120,
  "source": "body",
  "type": "surface.action_result",
  "payload": {
    "request_id": "sact_9f8e7d6c5b4a",
    "surface_type": "live_doc",
    "action": "doc.propose_diff",
    "ok": true,
    "status": "staged",
    "data": {
      "proposal_id": "prop_01",
      "doc_path": "topics/architecture.md",
      "staged_hunks": 1
    },
    "error_code": "",
    "error_message": ""
  }
}
```

#### 标准 `status` 与 `error_code`

- `ok=true` 时 `status` 取值：`"opened"`（`doc.open`）、`"staged"`（`doc.propose_diff` 已挂起审阅）。
- `ok=false` 时 `error_code` 取值：
  - `not_open`：目标文档未打开或非当前激活文档
  - `conflict`：`base_revision` 已过期（用户已并发修改）
  - `anchor_not_found`：`old_text` 在文档中未找到
  - `anchor_ambiguous`：`old_text` 出现多次无法唯一确定
  - `not_supported`：未连接声明 `live_doc` 的在线宿主或不支持该动作
  - `timeout`：等待宿主回包超时
  - `host_disconnected`：宿主在途断开连接
  - `invalid_args`：参数缺失或 `hunks` 非法
  - `execution_failed`：其它执行错误

---

## 5. Wiki HTTP 持久化、行内 AI 与多模态资产契约（Loopback-Only）

### 5.1 `GET /api/wiki/page?path=...`（增量扩展）

在既有返回 JSON 基础上新增字段：
- `revision`: `string`（12 位正文 SHA-256 摘要，与第 3 节完全一致）。

### 5.2 `POST /api/wiki/page`（新建活文档）

请求体：`{"title": "...", "kind": "doc", "markdown": "", "tags": [], "origin": "user"}`。
- 自动生成 CJK 友好 slug，写入带 frontmatter 的 `.md` 文件并刷新索引，返回 `201 Created` 与完整页面 JSON（含 `path` 与 `revision`）。

### 5.3 `PUT /api/wiki/page`（乐观锁保存）

请求体：

```json
{
  "path": "topics/architecture.md",
  "markdown": "# 跨平台架构演进\n\n...",
  "base_revision": "a1b2c3d4e5f6",
  "title": "跨平台架构演进",
  "tags": ["architecture", "protocol"]
}
```

- `path` 与 `markdown`（正文，不含 YAML frontmatter）必填；`title` 与 `tags` 可选（未传时保留原 frontmatter 值）。
- 服务端计算当前磁盘正文修订号：若传入 `base_revision` 且与磁盘不一致，返回 **HTTP `409 Conflict`**（`{"detail": "Revision conflict", "current_revision": "..."}`），拒绝覆盖。
- 校验通过后无损合并原 YAML frontmatter（保留 `private`、自定义元数据等所有字段），原子写回 `.md` 文件并立即刷新 SQLite FTS 与 `[[wikilink]]` 索引，返回更新后的完整页面 JSON（含新 `revision`）。

### 5.4 `DELETE /api/wiki/page?path=...`（安全删除）

校验路径位于 `WikiStore` 根目录内后删除对应 `.md` 文件，并同步清理 SQLite FTS 与 `[[wikilink]]` 索引。

### 5.5 `POST /api/wiki/inline-assist`（文档内流式行内 AI）

以 `text/event-stream`（SSE）流式返回文档内行内 AI 协作结果，复用与 QuickEntry 对等的记忆、上下文与工具闭环：
- 请求体：`{"doc_path", "doc_title", "markdown", "selected_text", "instruction", "preset", "history": [{"role", "content"}]}`。
- 流式事件类型：`meta`（模型与上下文元信息）、`status`（工具执行进度）、`chunk`（正文增量文本）、`done`（完成汇总与用量）、`error`（错误说明）。

### 5.6 多模态本地资产（`POST /api/wiki/asset` & `GET /api/wiki/asset/{asset_name}`）

- `POST /api/wiki/asset`：支持 `multipart/form-data`（`file` 字段）或 JSON（`{"filename", "data_base64"}`），校验扩展名与大小后落盘至 `wiki/assets/`，返回 `201 Created` 与资产路径。
- `GET /api/wiki/asset/{asset_name}`：Loopback-Only 静态媒体回源，供活文档编辑器离线渲染图片、音频与本地视频块。

---

## 6. `WKWebView` ↔ Swift Bridge 契约（`editor_web/`）

为保证 macOS `WKWebView` 与未来 Windows `WebView2` 100% 复用同一编辑器前端包，定义极简 JSON 消息通道：

### Swift → JS（`window.QMXEditor.receive(message)`）
- `editor.load`: `{doc_path, title, markdown, revision, theme, read_only, asset_base_url?}`
- `editor.mark_saved`: `{revision}`（持久化成功后同步前端已保存修订号，清除 `dirty` 状态）
- `editor.stage_diff`: `{request_id, proposal_id, doc_path, base_revision, summary, hunks}`
- `editor.clear_diff`: `{proposal_id?}`
- `editor.focus_heading`: `{heading}`
- `editor.set_theme`: `{theme: "light" | "dark"}`
- `editor.set_source_mode`: `{enabled: bool}`
- `editor.insert_media`: `{kind: "image" | "audio" | "video" | "link", src, title?}`
- `editor.open_media_popover`: `{kind}`（从宿主顶栏按钮打开编辑器内多媒体插入弹层）
- `editor.open_inline_ai`: `{preset?, auto_run?}`（唤起原地四阶段行内 AI 协同块）
- `editor.inline_ai_meta`: `{request_id, ...}`
- `editor.inline_ai_status`: `{request_id, status, label}`
- `editor.inline_ai_chunk`: `{request_id, text}`
- `editor.inline_ai_done`: `{request_id, ...}`
- `editor.inline_ai_error`: `{request_id, message}`

### JS → Swift（`window.webkit.messageHandlers.qmxEditor.postMessage(message)`）
- `editor.ready`: `{}`
- `editor.context_changed`: `{doc_path, doc_title, doc_revision, dirty, heading_path, selection, surrounding_excerpt}`
- `editor.save_requested`: `{doc_path, markdown, revision}`（手动 `⌘S` 或去抖自动保存 / 接受 Diff 后触发）
- `editor.diff_result`: `{request_id, ok, status, data, error_code, error_message}`
- `editor.ask_ai`: `{doc_path, doc_title, doc_revision, selected_text, prompt_preset}`（转发选中上下文至 QuickEntry 或行内 AI）
- `editor.inline_ai_request`: `{request_id, doc_path, doc_title, markdown, selected_text, instruction, preset, history}`
- `editor.inline_ai_cancel`: `{request_id}`
- `editor.pick_media`: `{kind}`（唤起原生文件选择器挑选本地图片/音频/视频）
- `editor.upload_asset`: `{filename, data_base64}`（粘贴或拖拽文件时由宿主上传至 `POST /api/wiki/asset`）
- `editor.open_wikilink`: `{target}`（点击 `[[wikilink]]` Chip 跳转到目标 Wiki 页）
- `editor.open_external_url`: `{url}`（点击外链由宿主安全交由系统默认浏览器打开）
