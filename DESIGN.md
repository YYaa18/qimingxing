# Qimingxing (启明星) — Design System Specification v3.0

> Canonical design system baseline for Stitch (`Herdr Graphite Dark + Crisp Paper Light`, 90 / 8 / 2 visual hierarchy).
> Single source of truth in code: `design-tokens.json`, `shell_macos/Sources/QimingxingUI/UI/DesignSystem.swift`, `QMXPageScaffold.swift`, `QMXControls.swift`.

---

## 1. Visual Identity & Aesthetic Principles

- **Platform**: Native macOS desktop AI workbench (SwiftUI + embedded TipTap Live Doc & Live Sheet WebViews).
- **Theme Philosophy (90 / 8 / 2)**:
  - **90% Quiet Neutral Chrome**: Crisp Paper Light / Herdr Graphite Dark matte surfaces, hairline borders, generous whitespace.
  - **8% High-Contrast Monochrome Action**: Primary CTA uses inverted ink (`#18181B` on light, `#EDEDEF` on dark) with zero rainbow noise.
  - **2% Surgical Semantic Color**: Reserved strictly for active focus, live execution status, pitfall alerts, and space icon identity.
- **No Visual Clutter**: No heavy drop shadows on body elements, no pill-soup tags, no arbitrary hardcoded radii or font sizes.
- **Bilingual Chinese-First Typography**: Clean `SF Pro Display / SF Pro Text / PingFang SC` for UI & reading; `SF Mono` with tabular numerals (`monospacedDigit`) for counters, timestamps, tokens, metrics, and keyboard shortcuts.

---

## 2. Color Tokens (Dual Appearance)

### Light Mode — Crisp Paper
- **Window / Canvas Bed**: `#F2F3F6` (base) / `#F4F5F6` (semantic window)
- **List / Secondary Strip**: `#F8F9FA`
- **Main Surface (Card / Canvas)**: `#FFFFFF`
- **Elevated / Subtle Pill**: `#ECEEF0`
- **Active / Muted Fill**: `#E4E6EA`
- **Text**: Primary `#111113` (`#18181B`), Secondary `#3F3F46` (`#63636A`), Tertiary `#686873` (`#8E8E93`)
- **Borders**: Hairline `rgba(24, 24, 27, 0.07)`, Subtle `#E4E6EA`, Strong `rgba(24, 24, 27, 0.16)`
- **Primary CTA**: Background `#18181B`, Foreground `#FFFFFF`
- **Semantic Status**:
  - Accent (Dawn Indigo): `#2F4F7F` (soft `#EAEFF5`)
  - Success (Forest): `#246340` (soft `#EAF2ED`)
  - Warning (Amber): `#B87333` (soft `rgba(184, 115, 51, 0.11)`)
  - Danger (Terracotta): `#DC2626` (soft `#FEE2E2`)

### Dark Mode — Herdr Graphite
- **Window / Canvas Bed**: `#121216` (base) / `#111113` (semantic window)
- **List / Secondary Strip**: `#141417`
- **Main Surface (Card / Canvas)**: `#17171A` (elevated card `#1C1C22`)
- **Elevated / Subtle Pill**: `#1F1F24`
- **Active / Muted Fill**: `#28282E`
- **Text**: Primary `#F5F5F7` (`#EDEDEF`), Secondary `#B4B4BC` (`#8E8E93`), Tertiary `#82828C` (`#5E5E66`)
- **Borders**: Hairline `rgba(255, 255, 255, 0.065)`, Subtle `rgba(255, 255, 255, 0.09)`, Strong `rgba(255, 255, 255, 0.18)`
- **Primary CTA**: Background `#EDEDEF`, Foreground `#111113`
- **Semantic Status**:
  - Accent: `#60A5FA` (soft `rgba(96, 165, 250, 0.14)`)
  - Success: `#30D158` (soft `rgba(48, 209, 88, 0.14)`)
  - Warning: `#F5A524` (soft `rgba(245, 165, 36, 0.12)`)
  - Danger: `#FF453A` (soft `rgba(255, 69, 58, 0.14)`)

### Space Identity Accents (Icon Badges Only)
- **今天 (Today)**: `#D97706` (light) / `#F5A524` (dark)
- **文档 (Docs)**: `#2563EB` (light) / `#60A5FA` (dark)
- **表格 (Sheets)**: `#16A34A` (light) / `#34D399` (dark)
- **对话 (Conversations)**: `#7C3AED` (light) / `#A78BFA` (dark)
- **产物 (Artifacts)**: `#EA580C` (light) / `#FB923C` (dark)
- **专职代理 (Workers)**: Accent Indigo (`#2F4F7F` / `#60A5FA`)

---

## 3. Typography, Spacing & Radii

- **Minimum Font Size**: `12pt` (never use sub-11pt micro text in main surfaces).
- **Type Roles (`QMXTypography`)**:
  - `pageTitle`: 19pt Semibold
  - `sectionTitle`: 16pt Semibold
  - `rowTitle`: 14pt Semibold
  - `cardTitle`: 13.5pt Semibold
  - `body` / `bodyMono`: 13pt Regular
  - `label`: 12pt Medium
  - `caption`: 12pt Regular
  - `monoLabel` / `monoValue`: 12pt Medium/Semibold Monospaced (tabular digits)
- **Spacing Scale**: `xs: 4`, `sm: 8`, `ms: 12`, `md: 16`, `lg: 24`, `xl: 32`, `pageInset: 28`
- **Corner Radii**:
  - Floating shell cards (sidebar & right workspace pane): `14pt` continuous
  - Windows / Modals: `12pt`
  - Content cards (`cardRadius`): `10pt`
  - Controls / inputs (`controlRadius`): `6pt`
  - Keycaps (`keycapRadius`): `4pt`
  - Browse toolbar pills & segmented tracks: `Capsule` (full pill)

---

## 4. Window Shell, Alignment & Navigation Architecture

- **Window Dimensions**: Default `1200 × 780`, Adaptive max `1360 × 880`, **Hard Minimum `820 × 540`**.
- **Two-Card Floating Shell**:
  - Left floating sidebar card (`default: 252pt`, `min: 220pt`, `max: 320pt`) + Right floating workspace pane card, both with `4pt` top inset (`8pt` outer edges).
  - **Single `y = 26pt` Top Baseline**: macOS traffic lights (`topOffset: 20pt`), native `.unified` `sidebar.left` toggle button, sidebar brand header (`✨ 启明星` + `⌘K`), timeline top bar, and right-pane `44pt` topbar controls all share the exact same `y = 26pt` vertical center.
  - **Shared Collapsed-Sidebar Clearance (`122pt`)**: When the left sidebar collapses (`⌘⌥S`), the top-left active bar (`workspaceTabBar`, `QMXPageHeader`, `driveBrowserToolbar`, or `todayHubView`) automatically reserves `122pt` leading clearance via `qmxTopLeadingClearance` so nothing ever overlaps traffic lights or the sidebar toggle.
  - **Collapsed Timeline Behavior**: When the sidebar is collapsed on a 2-column list space (e.g. Today), the top `44pt` of the list column stays clean for window chrome, and the full-width search field sits cleanly below the horizontal divider above the first card (`今日简报`).
- **6 Primary Sidebar Spaces (`⌘1` – `⌘6`)**:
  1. `今天` (Today Hub + Timeline)
  2. `文档` (Docs / Journal / Topics — Netdisk Drive Browser + TipTap Live Doc)
  3. `表格` (Sheets — Netdisk Drive Browser + Live Sheet Grid)
  4. `对话` (Conversations / Tasks — Drive Browser + Multi-turn Thread & Task Detail)
  5. `产物` (Artifacts / Sources — Drive Browser + Deliverables)
  6. `专职代理` (Workers Center — Overview Grid + Split Co-Builder Studio + Dry-Run & Evolution Proposals)

---

## 5. Unified Toolbar & Button Standard (Docs & Sheets Benchmark)

All workbench toolbars strictly follow **two canonical tiers**:

### Tier A — Browse / Overview Toolbar (`52pt` height, Docs & Sheets benchmark)
- Used by: Docs Library, Sheets Library, Conversations Library, Artifacts Library, Workers Overview.
- **Left**: Frosted-glass `Capsule` (`32pt` height, `driveGlassTrack` fill + `0.75pt` `driveGlassBorder`) sub-tab switcher or breadcrumbs.
- **Right**: Frosted-glass `Capsule` utility island (inline search | sort | grid/list toggle) + unified **`+ 新建 ⌄`** / **`+ 新建代理`** frosted-glass `Capsule` action button (`32pt` height).

### Tier B — Detail / Editor Toolbar (`44pt` height, Live Doc benchmark)
- Used by: Live Doc Editor, Live Sheet Detail, Today Hub, Workers Studio, Task & Artifact Detail.
- **Left**: Optional focus-mode toggle (`⌘\`) + single-line truncated metadata (`lineLimit(1)`, middle/tail truncation).
- **Right**: At most **1 primary CTA** (`height: 28–30pt`) + `28×28` icon buttons + 1 `···` overflow menu for secondary/compact actions.

### Mandatory 3-Tier Responsive Breakpoints (Zero Overlap at `820pt`)
Measured on usable bar width (after subtracting `122pt` collapsed clearance if active):
- **Wide (`≥ 620pt`)**: Full labels, count badges, `164–210pt` inline search, shortcut keycaps (`⌥Space`).
- **Medium (`440–619pt`, typical `820pt` window with sidebar open)**: Hide non-essential count badges & keycaps; compress search field to `108–132pt`; truncate secondary status text.
- **Compact (`< 440pt`, narrow split pane)**: Collapse inline search into a `32×32` magnifying-glass popover button; fold secondary buttons into `+ 新建 ⌄` or `···` overflow menu; switch primary action to compact icon or short label.

---

## 6. Core Product Surfaces for Next-Stage Design

1. **Workspace Shell & Today Hub**: Unified `y = 26pt` header, Today overview metrics strip, EventKit schedule, active background tasks, recent docs & sheets.
2. **Drive Browser (Docs / Sheets / Conversations / Artifacts)**: Blueprint subtle crosshair canvas, virtual folders, folded-corner document cards, smoked-glass list view with right quick-preview inspector, responsive glass toolbar.
3. **Workers Center & Co-Builder Studio**: 6-module WorkerSpec cards with 7-day stats & Top-3 pitfall tags; split AI Co-Builder chat + collapsible attribute inspector + inline Git Worktree Dry-Run report; Worker optimization proposal banner & before/after 7-day diff sheet.
4. **Task Detail & Execution X-Ray (Observability + Evolution)**: 3-segment phase micro-track, collapsible **Execution X-Ray** capsule (`12 步 · 18.4s · 2 次踩坑已自愈`, auto-expanded on failure/unresolved pitfall) with causal span tree, pitfall-only filter, abandoned branch side-by-side comparison, live Steer bar, and Git Worktree Diff/Merge/Revert controls.

---

## 7. Stitch v3.0 Design Project & Screen Index

- **Active Stitch v3.0 Project**: `projects/8278444854518124242` (`MIGRATED COPY of 启明星 Qimingxing v3.0 — Unified Design System`, `DESIGN_V2`)
- **Seed Design System Asset**: `assets/4790552843835714106` (`Qimingxing (启明星) — v3.0 Herdr Graphite & Crisp Paper`, seeded in `projects/12212890045367460704`)
- **17 Generated Reference Screens**:
  - **Stage 1 (Baseline — 1)**: 今日工作台与统一外壳
  - **Stage 2 (6 Spaces Unified + 1280×800 Light / 820×540 Dark — 10)**: 今天 (Light + Dark/Collapsed 820), 文档库与表格库 (Light + Dark 820), 专职代理总览 (Light + Dark 820), 对话 (Light + Dark 820), 产物 (Light + Dark 820)
  - **Stage 3 (Observability & Evolution — 6)**: 任务详情 + 执行透视镜（健康折叠态 / 踩坑展开态 / 820×540）, 专职代理工作室（标准态 / 820×540）, 配置进化提案 Diff 与 7 天前后对照
- **SwiftUI Landing Overrides**:
  1. Strictly enforce `minimumFontSize: 12pt` via `QMXTypography` (never port 10–11px sub-caption sizes from HTML).
  2. Keep Drive Browser on a single `52pt` Tier A frosted-glass toolbar (`QMXResponsiveBar`) rather than double-stacked headers.
  3. Format cost metrics in CNY (`¥`) matching backend `average_cost_cny`.
