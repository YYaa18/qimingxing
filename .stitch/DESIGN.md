# Design System: Qimingxing (启明星) — Warm Editorial macOS Desktop Workbench (v2.1.0)

> **Status**: Historical v2.1 Warm Editorial reference. Current v3 product components and tokens are indexed in [`ui-catalog/AI_INDEX.md`](../ui-catalog/AI_INDEX.md); values below are preserved for design archaeology and are not the current implementation contract.
> **Historical Single Source of Truth**: [`design-tokens.json`](../design-tokens.json) (now v3.0.0; no longer synchronized with this v2.1 document)
> **Stitch Project**: `projects/12669618342539363563`
> **Stitch Design System**: `assets/canvas_node_node_mcp-ds-node-assets1102733204978141809`
> **Last Synced**: `2026-12-03T02:29:50Z` (32 screens + 1 design system)

---

## 1. Visual Theme & Atmosphere

**Qimingxing (启明星)** is a local-first, single-user AI desktop workbench for macOS. Its aesthetic direction is a **commercial native macOS editorial studio** inspired by Things 3, Bear, Craft, Linear, and Apple macOS Sequoia HIG: warm, calm, architectural, and print-like in clarity, paired with a restrained engineering/research tool temperament. Zero generic SaaS or Tailwind AI-template clutter.

- **Density:** Daily App Balanced (`5/10`) — generous vertical breathing room, clear 3-tier typographic hierarchy, strict `>= 12px` text floor.
- **Material Layering:** Depth comes from tonal warm-paper surfaces (`#F5F3EE` sidebar → `#FAF9F6` list → `#FFFDF9` paper canvas) and `0.5px–1px` whisper hairlines, never box-in-box heavy borders.
- **Progressive Disclosure:** Secondary per-item actions stay quiet until hover; save status stays invisible when saved (only a subtle `6px` warm amber dot when unsaved).

---

## 2. Color Palette & 90 / 8 / 2 Discipline

- **90% Neutral Paper & Ink** (warm stone mist, archival paper, charcoal ink)
- **8% Subtle Warm Elevation** (hover fills, quiet chips, whisper hairlines)
- **≤ 2% Semantic & Brand Accent** (desaturated Dawn Slate Indigo for links/focus/active states; muted warm amber for unsaved/warning; muted forest green & terracotta red for diff/status)

### Light Mode (`semantic.light`)
- **Window & Sidebar (`surface.window` / `surface.sidebar`):** `#F5F3EE`
- **Middle List (`surface.list`):** `#FAF9F6`
- **Hero Paper Canvas (`surface.canvas`):** `#FFFDF9` (warm archival paper, never harsh `#FFFFFF`)
- **Subtle / Hover / Active (`surface.subtle`):** `#EFECE6`
- **Primary Ink (`text.primary`):** `#1C1B18` (never pure `#000000` or cold `#18181B`)
- **Secondary Ink (`text.secondary`):** `#5F5B53`
- **Tertiary Ink (`text.tertiary`):** `#6B665D` (muted metadata `#928D84`)
- **Whisper Hairline (`border.hairline`):** `rgba(28, 27, 24, 0.08)` / subtle border `#E5E2DC`
- **Primary Monochrome CTA (`action.primaryBg` / `primaryFg`):** `#1C1B18` fill (`#2E2C27` hover) with `#FFFDF9` text
- **Brand Accent — Dawn Indigo (`accent.default` / `accent.soft`):** `#2F4F7F` / `#EAEFF5`
- **Warning / Unsaved Dot (`status.warning` / `unsavedDot`):** `#B87333` (`rgba(184, 115, 51, 0.11)` soft)
- **Editorial Diff & Status:**
  - Add / Success: `#246340` text on `#EAF2ED`
  - Remove / Error: `#9E3326` text on `#F8ECE9`

### Dark Mode Parity (`semantic.dark`)
Calibrated warm obsidian surfaces (never inverted light values, never pure `#000000`):
- **Window & Sidebar (`surface.window`):** `#111110`
- **Middle List (`surface.list`):** `#161614`
- **Hero Canvas (`surface.canvas`):** `#1C1C19`
- **Subtle / Elevated (`surface.subtle`):** `#242420` (hover `#2A2A25`, active `#2E2E29`)
- **Primary Ink (`text.primary`):** `#F4F2EC` (secondary `#ABA69B`, tertiary `#938E84`, calibrated `>= 4.5:1` WCAG AA across obsidian surfaces)
- **Whisper Hairline (`border.hairline`):** `rgba(244, 242, 236, 0.08)`
- **Primary Monochrome CTA:** `#F4F2EC` fill with `#111110` text
- **Brand Accent — Dawn Indigo Dark (`accent.default`):** `#7BA0D0` (`rgba(123, 160, 208, 0.14)` soft)
- **Warning / Unsaved Dot:** `#D49556`
- **Editorial Diff & Status:**
  - Add / Success: `#58A679` on `rgba(88, 166, 121, 0.14)`
  - Remove / Error: `#E07A6B` on `rgba(224, 122, 107, 0.14)`

---

## 3. Typography Rules (Native macOS Optical Stack)

Both SwiftUI (`DesignSystem.swift`) and embedded WebViews (`editor_web/` & `sheet_web/`) map the exact scale from `design-tokens.json` onto native macOS optical fonts (never web fallback `Inter`):

- **Primary Sans Stack:** `-apple-system`, `SF Pro Display`, `SF Pro Text`, `PingFang SC`, sans-serif.
- **Monospace Stack:** `SF Mono`, `ui-monospace`, `Menlo`, monospace with `tabular-nums` strictly for timestamps, file paths, and counters.
- **Strict Type Scale (Zero ant-text below `12px`):**
  - `displayLg` / `displayMd`: `28px` / `26px` Bold (`700`), tracking `-0.02em` — lives **inside** the paper canvas, never squeezed into the top toolbar.
  - `headlineLg` (Task / Item Title): `24px` Bold (`700`), tracking `-0.015em`.
  - `headlineMd` (`H1`): `22px` Bold (`700`), `20px` top margin.
  - `headlineSm` (`H2`): `18.5px` Semibold (`600`), `16px` top margin.
  - `titleLg` (`H3` / User Question Anchor): `16.5px` Semibold (`600`).
  - `bodyLg` / `bodyMd`: `15.5px` / `15px` Regular (`400`), line-height `1.70–1.75`, centered reading column capped at `760px–800px`.
  - `bodySm` (List Titles / Table Cells): `13.5px` Medium (`500`).
  - `labelLg` / `labelMd` / `labelSm` / `monoSm`: `13px` / `12.5px` / `12px` / `12px`.

---

## 4. Layout & Component Geometry

- **Default Flagship Window Size:** `1200 × 780` (clamped dynamically to `78% × 80%` of the active screen's `visibleFrame`, capped at `1360 × 880`; min `820 × 540`).
- **3-Pane Proportion:**
  1. **Left Navigation Rail (default `176px`, resizable `160px–240px`, `#F5F3EE` / `#111110`, 用户确认不锁 204px):** Translucent macOS sidebar with thin monochrome SF Symbols, compact `⌘K` header trigger, borderless `surface.subtle` active fill, and right-aligned tabular counts.
  2. **Middle List Column (`256px`, `#FAF9F6` / `#161614`, collapsible via `⌘\`):** Quiet list-scoped search input, crisp header icon actions (no full-width colored `+ New` banner), underline filter tabs (`tabs-horizontal`), and scannable list rows.
  3. **Hero Main Stage (`flex: 1`, `#FFFDF9` / `#1C1C19`):** Quiet `44px` single top toolbar, centered `760px–780px` editorial canvas for documents/threads (or fluid wide canvas for Smart Tables), and a `36px` default-collapsed bottom neighbors strip.
- **Controls:** `30px` button height, `7px` button radius, `28px` icon buttons, `40px` collapsed historical turn rows, `56px` deliverable artifact rows, `36px` spacing between expanded conversation turns.

---

## 5. Commercial Anti-Patterns (Strictly Banned)

- **Zero Tailwind / AI-Template Clichés:** No `#2563EB` default blue, no `#18181B` cold zinc, no `#059669` neon emerald, no purple/cyan gradients, no glowing borders, no `✨` / `sparkles` icons.
- **Zero Box-in-Box / Pill Soup:** No colored left-border callout boxes on user questions, no full-width colored `+ New Document` bars, no green `已保存` pill badges, no colorful tag pills.
- **Zero Ant-Text:** Nothing below `12px`.
- **Zero Fictional SaaS Chrome:** Qimingxing is a local-first single-user macOS desktop app — never render user avatars, workspace/team switchers, cloud sync/latency badges, or Excel ribbons.

---

## 6. Real Qimingxing Workspace Information Architecture (Source of Truth)

### Left Navigation Rail (default `176px`, resizable `160px–240px`)
- **Header:** `MorningStarMark` (`14px`) + `工作区` (`13.5px` Semibold) + compact `⌘K` global quick-jump trigger + collapse toggle.
- **Group 1 — 用户工作区:**
  - `文档` (`docs/*.md`, origin filter `全部 / 人工创建 / AI 产出`, inline `/ai` & `⌘J` assist, delete confirmation)
  - `表格` (`sheets/*.qtable.json`, AI Smart Table workbench with persisted Python sandbox recipes & multi-view support; see ADR-0003)
  - `产物` (deliverable files with soft Dawn Indigo `AI 产出` capsule [用户确认保留] / neutral `人工创建` origin badges)
- **Group 2 — AI 沉淀:**
  - `今天` (`sun.max`, Today Hub) · `对话` (`bubble.left.and.bubble.right`) · `任务` (`clock`)
  - *Hairline divider*
  - `日记` (`calendar`) · `主题库` (`books.vertical`) · `来源库` (`link`)

### Hero Main Stage Surfaces
- **Live Document View (`live_doc`, `docs/*.md` & `WikiStore`):**
  - `44px` topbar, `26px` display title inside editor, TipTap WYSIWYG blocks, `#2F4F7F` `[[wikilink]]` chips, right-margin `240px` revision sidebar, **Inline AI 4-Stage Lifecycle** (`等待 / 生成 / 待确认 / 落盘`), and **Slash Menu Plan B** (`520×342` left-right linked preview dual-pane + 6-item miniature preview atlas).
- **AI Smart Table View (`live_sheet`, `sheets/*.qtable.json`, 9-Screen Suite — ADR-0003):**
  - Lightweight AI-native structured information table (NO Excel coordinate grid or ribbon): typed comprehensive columns (`文本 / 长文本 / 单多选状态 / 日期 / 数字货币 / 复选框 / 链接与[[双链]] / AI 智能列 / 轻公式 / 跨表关联`), field config popover (`960×475`), record inspector slide-over drawer, dedicated in-table `⌘J` collaboration panel with non-destructive Diff review, and **persisted reusable Python sandbox script & recipe batch runner** (`sheets/<slug>.scripts/` + `sheets/_recipes/`).
  - Multi-view extensions over the same `.qtable.json` model: Kanban Swimlane (`看板泳道视图`), Gantt Timeline (`甘特时间线视图`), Summary Dashboard (`汇总仪表盘视图`), and Gallery & Lineage (`画廊与血缘视图`).
- **Long-Thread Conversation & Background Task Views:**
  - Thread view with `>3` earlier-turn quiet fold, `本线程目录 (N 轮)`, `沉淀为活文档`, and **Continue Chat Plan B** (`760×180` follow-up chips + refined composer).
  - Task detail with 3-segment Dawn Indigo micro-track, knowledge promotion margin note, and native deliverables hairline table.

---

## 7. QuickEntry Floating Panel & System Settings

- **QuickEntry Floating Panel (`760pt` width, `1A+2B+3B+4B` + Cross-Workspace Context States 1–5):**
  - Warm Morning Paper + Dawn Indigo floating workbench (`760×582`) with `1A` expandable multi-file/context drawer (`760×270`) and full-width dual-column model picker drawer (`760×205`).
  - **Cross-Workspace Fast Q&A & Direct Jump (States 1–5):** Users can query any Smart Table / Live Document directly from QuickEntry without opening Workspace (auto-recalled or explicitly attached via `@` context picker `760×410`), run cross-table sandbox verification (`760×415`), preview promoting results into a new Smart Table / appending with column mapping (`760×433` / `760×503`) or into a Live Document with `[[wikilink]]` insertion (`760×503`), and jump directly into Workspace (`打开智能表 →`).
- **System Settings (`1440×1024` design / `920×700` default macOS window):**
  - Standalone macOS Preferences window with centered 9-tab topbar, unified Warm Morning Paper `editorialSection` layout, and unified instant auto-save across all panes (用户确认统一为即时保存; zero connection status badge or redundant shortcut in window titlebar).

---

## 8. Complete Stitch Screen Inventory (32 Screens, Synced 2026-12-03)

> **Local source of truth**: the 32 DESIGN_V2 HTML exports live in `.stitch/designs/` and are tracked in git. They embed the v2.1.0 Tailwind config, but still reference the Tailwind Play CDN and Google Fonts; offline they are source references, not self-contained renderings.

| # | Category | Screen Title | Dimensions | Stitch Screen ID | 本地 HTML |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 01 | `workspace_core` | 活文档工作台 · Live Document Workbench | `1440×1024` | `node_12222238834528172674` | `.stitch/designs/01-live-doc-workbench.html` |
| 02 | `workspace_core` | 长对话工作台 · Long-Thread Conversation | `1440×1024` | `node_11203123917726494245` | `.stitch/designs/02-long-thread-conversation.html` |
| 03 | `workspace_core` | 专注写作与协同模式 · Focus Mode | `1440×1706` | `node_12145402412110562187` | `.stitch/designs/03-focus-mode.html` |
| 04 | `workspace_core` | 后台任务与产物详情 · Background Task & Artifact Detail | `1440×1024` | `node_3964534131471626188` | `.stitch/designs/04-task-artifact-detail.html` |
| 05 | `workspace_secondary` | 今天工作区首页 · Today Hub | `1440×1024` | `node_14870184791371232885` | `.stitch/designs/05-today-hub.html` |
| 06 | `workspace_secondary` | 产物库与来源库 · Artifacts & Sources | `1440×1024` | `node_10665519316996893606` | `.stitch/designs/06-artifacts-and-sources.html` |
| 07 | `workspace_secondary` | 日记 · Daily Journal | `1440×1024` | `node_16557621764332989403` | `.stitch/designs/07-daily-journal.html` |
| 08 | `workspace_secondary` | 主题库 · Topic Library | `1440×1024` | `node_2131336278260307966` | `.stitch/designs/08-topic-library.html` |
| 09 | `smart_table` | 智能表格工作台 · AI Smart Table Workbench | `1440×1024` | `node_4909882446176492879` | `.stitch/designs/09-smart-table-workbench.html` |
| 10 | `smart_table` | 多维表格 · 新增字段列配置浮层（AI 字段 / 公式 / 跨表关联） | `960×475` | `node_14930960852269516339` | `.stitch/designs/10-smart-table-field-config.html` |
| 11 | `smart_table` | 智能表格 · 看板泳道视图 | `1440×1024` | `node_8650787517844459746` | `.stitch/designs/11-smart-table-kanban-view.html` |
| 12 | `smart_table` | 智能表格 · 甘特时间线视图 | `1440×1024` | `node_8579624866811367281` | `.stitch/designs/12-smart-table-gantt-view.html` |
| 13 | `smart_table` | 智能表格 · 汇总仪表盘视图 | `1440×1024` | `node_4335992204287203414` | `.stitch/designs/13-smart-table-dashboard-view.html` |
| 14 | `smart_table` | 智能表格 · 画廊与血缘视图 | `1440×1024` | `node_6033481810180362663` | `.stitch/designs/14-smart-table-gallery-lineage-view.html` |
| 15 | `smart_table` | 智能表格 · 卡片展开行详情抽屉 | `1440×1024` | `node_11106955010588915705` | `.stitch/designs/15-smart-table-record-inspector.html` |
| 16 | `smart_table` | 智能表格 · 脚本配方批量执行面板 | `1440×1024` | `node_10726624116431763608` | `.stitch/designs/16-smart-table-script-recipe-runner.html` |
| 17 | `smart_table` | 智能表格 · 协同 ⌘J 对话面板 | `1440×1024` | `node_8829389850655877306` | `.stitch/designs/17-smart-table-inline-ai-panel.html` |
| 18 | `editor_interaction` | 行内 AI 协作全链路状态 · 等待 / 生成 / 待确认 / 落盘 | `780×837` | `node_11460387850232513427` | `.stitch/designs/18-inline-ai-lifecycle.html` |
| 19 | `editor_interaction` | 斜杠菜单方案 B · 左右联动预览双面板 | `520×342` | `node_8904383401654287191` | `.stitch/designs/19-slash-menu-plan-b-dual-pane.html` |
| 20 | `editor_interaction` | 斜杠菜单方案 B · 其余 6 项右侧微缩预览图集 | `780×520` | `node_18065479682301340811` | `.stitch/designs/20-slash-menu-plan-b-preview-atlas.html` |
| 21 | `editor_interaction` | 继续对话方案 B · 追问芯片 + 精炼输入舱 | `760×180` | `node_123223615523040105` | `.stitch/designs/21-continue-chat-plan-b.html` |
| 22 | `quick_entry` | QuickEntry 重构终版 · 晨雾暖纸 + 拂晓深靛 (1A+2B+3B+4B) | `760×582` | `node_8761474849777157071` | `.stitch/designs/22-quick-entry-redesign-final.html` |
| 23 | `quick_entry` | QuickEntry 1A 展开态参考 · 多文件管理抽屉 | `760×270` | `node_15893407966077434133` | `.stitch/designs/23-quick-entry-1a-files-drawer.html` |
| 24 | `quick_entry` | QuickEntry 模型选择展开态参考 · 全宽双列抽屉 | `760×205` | `node_10338313184665746490` | `.stitch/designs/24-quick-entry-model-picker-drawer.html` |
| 25 | `quick_entry` | QuickEntry 跨工作区免打开问答与 @ 上下文引用态 | `760×549` | `node_12065480222614208671` | `.stitch/designs/25-quick-entry-cross-workspace-qa.html` |
| 26 | `quick_entry` | QuickEntry 状态 1 · @ 工作区上下文选择器浮层 | `760×410` | `node_7382156421062215686` | `.stitch/designs/26-quick-entry-state-1-at-picker.html` |
| 27 | `quick_entry` | QuickEntry 状态 2 · 跨表沙箱核对与推理中 | `760×415` | `node_10262676749941875093` | `.stitch/designs/27-quick-entry-state-2-sandbox-verify.html` |
| 28 | `quick_entry` | QuickEntry 状态 3 · 沉淀为智能表 / 活文档确认抽屉 | `760×433` | `node_229995153901806781` | `.stitch/designs/28-quick-entry-state-3-promote-drawer.html` |
| 29 | `quick_entry` | QuickEntry 状态 4 · 追加至现有表列映射预览态 | `760×503` | `node_7979943858689714560` | `.stitch/designs/29-quick-entry-state-4-append-mapping.html` |
| 30 | `quick_entry` | QuickEntry 状态 5 · 沉淀为活文档与双链插入预览态 | `760×503` | `node_1765176040030861640` | `.stitch/designs/30-quick-entry-state-5-promote-doc-preview.html` |
| 31 | `settings` | 系统设置 · Settings | `1440×1024` | `node_14401495567757821697` | `.stitch/designs/31-system-settings.html` |
| 32 | `design_spec` | SwiftUI DesignSystem Token 映射规范 (v2.1.0) | `960×1256` | `node_17263266599642859712` | `.stitch/designs/32-swiftui-token-mapping-spec.html` |
