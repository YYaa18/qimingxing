# Design System: Qimingxing (启明星) — Warm Editorial macOS Desktop Workbench (v2.1.0)

> **Single Source of Truth**: [`design-tokens.json`](../design-tokens.json)
> **Stitch Project**: `projects/12669618342539363563`
> **Stitch Design System**: `assets/canvas_node_node_mcp-ds-node-assets1102733204978141809`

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
- **Group 1 — 动态:** `今天` (`sun.max`) · `全部` (`tray.full`) · `对话` (`bubble.left.and.bubble.right`) · `任务` (`clock`) · `产物` (`doc.richtext`).
- **Group 2 — 知识:** `日记` (`calendar`) · `主题库` (`books.vertical`) · `来源库` (`link`).

### Middle List Column (`256px`, collapsible via `⌘\`)
- **Knowledge mode (`日记 / 主题库 / 来源库`):** Search input (`搜索知识库`), header icon buttons (`square.and.pencil`新建文档 + `arrow.clockwise`刷新), minimal underline tag tabs (`全部` + real page tags), and scannable `.md` page rows.
- **Dynamic mode (`今天 / 全部 / 对话 / 任务 / 产物`):** Search input (`搜索对话与产物`), day-grouped conversation threads, background tasks (with quiet `6px` status dot), and file artifacts.

### Hero Main Stage (`flex: 1`, centered `760–780px` column)
- **Live Document View (`WikiStore` local `.md`):**
  - `44px` topbar: `⌘\` list toggle, back arrow, monospace path `topics/xxx.md`, silent save indicator (invisible when saved; `6px` warm amber dot when dirty), `</>` source mode toggle, privacy lock icon, monochrome dark `协作` primary CTA, and `•••` menu.
  - Canvas: `26px` display title inside editor, TipTap WYSIWYG blocks, `#2F4F7F` understated `[[wikilink]]` links, editorial Inline Diff review bar (`待审阅 N 处修改` · `全部接受` / `全部拒绝`) with muted terracotta/forest tints, and dark `#1C1B18` floating selection Bubble Menu (`润色 | 精简 | 改写 | B | I | 链接`).
  - Bottom `36px` collapsed neighbors strip: `关联：N 主题 · M 来源 · K 避坑 ⌄`.
- **Long-Thread Conversation View:**
  - `44px` topbar: `⌘\` toggle, date & turn count (`今天 · 共 N 轮`), borderless dropdown `目录 (N 轮) ⌄`, copy icon, monochrome dark `继续对话` primary CTA.
  - Canvas: when turns `> 3`, earlier turns collapse into `40px` single-row summary rows; recent turns expand with clean editorial typography (`你 · HH:MM` metadata + `16.5px Semibold` question heading, NO left colored bar), book-like `15px` AI answers with hairline tables, quiet top-right `沉淀为活文档` + `复制` actions (hover-emphasized), and neutral `#EFECE6` source chips.
- **Background Task & Artifact Detail View:**
  - `44px` topbar: `⌘\` toggle, `后台任务 · MM月DD日 HH:mm`, secondary `打开产物目录` button.
  - Canvas: `24px` title, quiet inline status + 3-step trajectory (`规划 — 执行 — 验收`) + `沙箱隔离` tag, understated knowledge promotion bar (`已自动沉淀至知识库主题：…` + `打开活文档 →` in `#2F4F7F`), `执行结论` summary & hairline table, and `56px` native deliverable rows (`快速预览` · `复制文件` · `在访达显示`).
