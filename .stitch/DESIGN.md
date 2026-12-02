# Design System: Qimingxing (启明星) — Warm Editorial macOS Desktop Workbench (v2.1.0)

> **Single Source of Truth**: [`design-tokens.json`](../design-tokens.json)
> **Stitch Project**: `projects/12669618342539363563`
> **Stitch Design System**: `assets/canvas_node_node_mcp-ds-node-assets1102733204978141809`
> **Last Synced**: `2026-12-02T13:20:06Z` (18 screens + 1 design system)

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
- **Primary Ink (`text.primary`):** `#F4F2EC` (secondary `#A39E93`, tertiary `#767168`)
- **Whisper Hairline (`border.hairline`):** `rgba(244, 242, 236, 0.08)`
- **Primary Monochrome CTA:** `#F4F2EC` fill with `#111110` text
- **Brand Accent — Dawn Indigo Dark (`accent.default`):** `#7BA0D0` (`rgba(123, 160, 208, 0.14)` soft)
- **Warning / Unsaved Dot:** `#D49556`
- **Editorial Diff & Status:**
  - Add / Success: `#58A679` on `rgba(88, 166, 121, 0.14)`
  - Remove / Error: `#E07A6B` on `rgba(224, 122, 107, 0.14)`

---

## 3. Typography Rules (Native macOS Optical Stack)

Both SwiftUI (`DesignSystem.swift`) and the offline TipTap WebView (`LiveDocEditorView`) map the exact scale from `design-tokens.json` onto native macOS optical fonts (never web fallback `Inter`):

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
  1. **Left Navigation Rail (`176px`, `#F5F3EE` / `#111110`):** Translucent macOS sidebar with thin monochrome SF Symbols and right-aligned tabular counts.
  2. **Middle List Column (`256px`, `#FAF9F6` / `#161614`, collapsible via `⌘\`):** Quiet search input, crisp header icon actions (no full-width colored `+ New` banner), underline filter tabs (`tabs-horizontal`), and scannable list rows.
  3. **Hero Main Stage (`flex: 1`, `#FFFDF9` / `#1C1C19`):** Quiet `44px` single top toolbar, centered `760px–780px` editorial canvas (expanding smoothly in Focus Mode `⌘\`), and a `36px` default-collapsed bottom neighbors strip.
- **Controls:** `30px` button height, `7px` button radius, `28px` icon buttons, `40px` collapsed historical turn rows, `56px` deliverable artifact rows, `36px` spacing between expanded conversation turns.

---

## 5. Commercial Anti-Patterns (Strictly Banned)

- **Zero Tailwind / AI-Template Clichés:** No `#2563EB` default blue, no `#18181B` cold zinc, no `#059669` neon emerald, no purple/cyan gradients, no glowing borders, no `✨` sparkle icons.
- **Zero Box-in-Box / Pill Soup:** No colored left-border callout boxes on user questions, no full-width colored `+ New Document` bars, no green `已保存` pill badges, no colorful tag pills.
- **Zero Ant-Text:** Nothing below `12px`.
- **Zero Fictional SaaS Chrome:** Qimingxing is a local-first single-user macOS desktop app — never render user avatars, workspace/team switchers, cloud sync/latency badges, or duplicate bottom AI prompt boxes inside document editors.

---

## 6. Real Qimingxing Workspace Information Architecture (Source of Truth)

### Left Navigation Rail (`176px`)
- **Header:** `MorningStarMark` (`14px`) + `工作区` (`14px` Semibold).
- **Group 1 — 用户工作区:**
  - `文档` (`docs/*.md`, origin filter `全部 / 人工创建 / AI 产出`, inline `/ai` & `⌘J` assist, delete confirmation)
  - `表格` (`待开发` placeholder; hides middle list column when active)
  - `产物` (deliverable files with quiet `AI 产出` / `人工创建` origin badges)
- **Group 2 — AI 沉淀:**
  - `今天` (`sun.max`, Today Hub) · `对话` (`bubble.left.and.bubble.right`) · `任务` (`clock`)
  - *Hairline divider*
  - `日记` (`calendar`) · `主题库` (`books.vertical`) · `来源库` (`link`)

### Middle List Column (`256px`, collapsible via `⌘\`, hidden on `表格`)
- **用户工作区 (`文档 / 产物`):** Quiet search input, crisp header icon actions (`square.and.pencil` 新建文档 + `arrow.clockwise` 刷新), minimal underline origin/tag filter tabs (`全部 / 人工创建 / AI 产出`), and scannable rows.
- **AI 沉淀 (`今天 / 对话 / 任务 / 日记 / 主题库 / 来源库`):** Contextual search input, day-grouped conversation threads, background tasks (with quiet `6px` status dot), daily journal entries, topic pages, and source library entries.

### Hero Main Stage (`flex: 1`, centered `760–780px` column)
- **Live Document View (`docs/*.md` & `WikiStore` local `.md`):**
  - `44px` topbar: `⌘\` list toggle, back arrow, monospace path (`docs/xxx.md` or `topics/xxx.md`), silent save indicator (invisible when saved; `6px` warm amber dot when dirty), `</>` source mode toggle, privacy lock icon, monochrome dark `协作` primary CTA, and `•••` menu (including delete confirmation).
  - Canvas: `26px` display title inside editor, TipTap WYSIWYG blocks, `#2F4F7F` understated `[[wikilink]]` links, editorial Inline Diff review bar (`待审阅 N 处修改` · `全部接受` / `全部拒绝`) with muted terracotta/forest tints, and dark `#1C1B18` floating selection Bubble Menu (`润色 | 精简 | 改写 | B | I | 链接`).
  - Bottom `36px` collapsed neighbors strip: `关联：N 主题 · M 来源 · K 避坑 ⌄`.
- **Editor Micro-Interaction Specs (Plan B & 4-Stage Inline AI):**
  - **行内 AI 协作全链路状态 (`780×837`):** Full 4-stage state machine for `/ai` and `⌘J` (`等待` → `生成` → `待确认` → `落盘`), aligned 1-to-1 with Protocol v1.0 `surface.action` streaming and diff confirmation.
  - **斜杠菜单方案 B (`520×342` + `780×520`):** Left-right linked preview dual-pane slash command palette with a complete miniature preview atlas covering all remaining 6 insertable block/reference items.
- **Long-Thread Conversation View:**
  - `44px` topbar: `⌘\` toggle, date & turn count (`今天 · 共 N 轮`), borderless dropdown `本线程目录 (N 轮) ⌄`, copy icon, monochrome dark `继续对话` primary CTA.
  - Canvas: when turns `> 3`, earlier turns collapse into `40px` single-row summary rows; recent turns expand with clean editorial typography (`你 · HH:MM` metadata + `16.5px Semibold` question heading, NO left colored bar), book-like `15px` AI answers with hairline tables, quiet top-right `沉淀为活文档` (`POST /api/wiki/page` into `docs/` with `origin: "ai"`) + `复制` actions (hover-emphasized), and neutral `#EFECE6` source chips.
  - **继续对话方案 B (`760×180`):** Bottom continuation dock combining contextual follow-up suggestion chips with a compact refined input capsule.
- **Background Task & Artifact Detail View:**
  - `44px` topbar: `⌘\` toggle, `后台任务 · MM月DD日 HH:mm`, secondary `打开产物目录` button.
  - Canvas: `24px` title, quiet inline status + 3-step trajectory (`规划 — 执行 — 验收`) + `沙箱隔离` tag, understated knowledge promotion bar (`已自动沉淀至知识库主题：…` + `打开活文档 →` in `#2F4F7F`), `执行结论` summary & hairline table, and `56px` native deliverable rows (`快速预览` · `复制文件` · `在访达显示`).
- **Secondary Workspace Views (`1440×900`):**
  - `今天工作区首页 · Today Hub`, `产物库与来源库 · Artifacts & Sources`, `日记 · Daily Journal`, `主题库 · Topic Library`, and `表格工作台（待开发）· Tables Placeholder`.

---

## 7. QuickEntry Floating Panel & System Settings

- **QuickEntry Floating Panel (`760pt` width, Redesign `1A+2B+3B+4B`):**
  - Re-skinned from the `760×716` current baseline to the `760×582` **Warm Morning Paper + Dawn Indigo** floating workbench (`1A+2B+3B+4B`), eliminating cold zinc/blue chrome while preserving fast keyboard-first capture.
  - **1A Expandable Multi-File Drawer (`760×270`):** Dedicated drawer for managing multiple attached local files/screenshots without crowding the prompt composer.
  - **Model Picker Dual-Column Drawer (`760×205`):** Full-width dual-column drawer for clean provider/model switching without nested popover clutter.
- **System Settings (`1440×1024`):**
  - Aligned to the `1440×1024` desktop workbench baseline using the same Warm Morning Paper tonal hierarchy (`#F5F3EE` sidebar + `#FFFDF9` detail canvas), covering General, Models, Skills, Browser, Worker Profiles, and Permissions/Diagnostics.

---

## 8. Complete Stitch Screen Inventory (18 Screens, Synced 2026-12-02)

| # | Category | Screen Title | Dimensions | Stitch Screen ID |
| :--- | :--- | :--- | :--- | :--- |
| 01 | `workspace_core` | 活文档工作台 · Live Document Workbench | `1440×1024` | `node_12222238834528172674` |
| 02 | `workspace_core` | 长对话工作台 · Long-Thread Conversation | `1440×1024` | `node_11203123917726494245` |
| 03 | `workspace_core` | 专注写作与协同模式 · Focus Mode | `1440×1706` | `node_12145402412110562187` |
| 04 | `workspace_core` | 后台任务与产物详情 · Background Task & Artifact Detail | `1440×1024` | `node_3964534131471626188` |
| 05 | `workspace_secondary` | 今天工作区首页 · Today Hub | `1440×900` | `node_14870184791371232885` |
| 06 | `workspace_secondary` | 产物库与来源库 · Artifacts & Sources | `1440×900` | `node_10665519316996893606` |
| 07 | `workspace_secondary` | 日记 · Daily Journal | `1440×900` | `node_16557621764332989403` |
| 08 | `workspace_secondary` | 主题库 · Topic Library | `1440×900` | `node_2131336278260307966` |
| 09 | `workspace_secondary` | 表格工作台（待开发）· Tables Placeholder | `1440×900` | `node_17808475334974634389` |
| 10 | `editor_interaction` | 行内 AI 协作全链路状态 · 等待 / 生成 / 待确认 / 落盘 | `780×837` | `node_11460387850232513427` |
| 11 | `editor_interaction` | 斜杠菜单方案 B · 左右联动预览双面板 | `520×342` | `node_8904383401654287191` |
| 12 | `editor_interaction` | 斜杠菜单方案 B · 其余 6 项右侧微缩预览图集 | `780×520` | `node_18065479682301340811` |
| 13 | `editor_interaction` | 继续对话方案 B · 追问芯片 + 精炼输入舱 | `760×180` | `node_123223615523040105` |
| 14 | `quick_entry` | QuickEntry 现状 · 悬浮快问浮窗 (760pt) | `760×716` | `node_4346167757325829368` |
| 15 | `quick_entry` | QuickEntry 重构终版 · 晨雾暖纸 + 拂晓深靛 (1A+2B+3B+4B) | `760×582` | `node_8761474849777157071` |
| 16 | `quick_entry` | QuickEntry 1A 展开态参考 · 多文件管理抽屉 | `760×270` | `node_15893407966077434133` |
| 17 | `quick_entry` | QuickEntry 模型选择展开态参考 · 全宽双列抽屉 | `760×205` | `node_10338313184665746490` |
| 18 | `settings` | 系统设置 · Settings | `1440×1024` | `node_14401495567757821697` |
