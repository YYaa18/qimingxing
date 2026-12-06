# UI Catalog 消费与维护

修改或新增 UI 前，先查组件资产，再决定复用、组合还是新建。

## 查询

```bash
python3 scripts/ui_catalog.py list
python3 scripts/ui_catalog.py list 输入
python3 scripts/ui_catalog.py show swift.chat-composer
python3 scripts/ui_catalog.py check
python3 scripts/ui_catalog.py pages
python3 scripts/ui_catalog.py pages --strict
```

- `list`：列出或搜索当前产品组件。
- `show <id>`：输出完整结构化契约，包含源码、用途、禁用场景、示例、token、状态和预览。
- `check`：校验账本、源码/预览路径、token 引用、生成物一致性、Web 源码→bundle 可重复构建和机械 token 绑定。
- `pages`：报告原生页面契约、共享骨架消费和页面样式基线；默认不因消费漂移失败，`--strict` 才阻断。
- 可视化：直接打开 `ui-catalog/catalog.html`，无需服务或网络。

## 硬性规则

1. **优先复用**：已有组件时，不另写一个视觉近似、行为不同的实现。
2. **先读禁用场景**：`usage.notWhen` 与 `when` 同样重要。
3. **使用 token**：颜色、圆角、间距、动效引用登记 token；产品派生布局值可以存在，但不得冒充 canonical token。
4. **新增可复用组件必须登记**：同一次修改更新 `ui-catalog/catalog.json`，再运行 `build`。
5. **Web bundle 不手改**：`editor_web` / `sheet_web` 从源码构建，登记 `generated.paths` 与命令。
6. **历史稿不是当前实现**：`.stitch` 是 v2.1 Warm Morning Paper 参考；当前 v3 以产品源码和 `design-tokens.json` 为准。
7. **如实标注 preview fidelity**：
   - `actual`：真实组件/模块预览；
   - `headless`：离屏降级渲染，可能替换毛玻璃、WebView、动画与拖拽；
   - `online-source`：需 CDN 才能完整渲染的源稿；
   - `offline-source`：可离线打开的源稿；
   - `reference`：纯参考。
8. **静态检查不等于视觉验收**：截图存在、页面能打开，不代表交互与像素正确。
9. **新页面必须登记页面契约**：工作台页面在 `catalog.json` 的 `pages` 中登记，并从 Workspace `detail`、窗口 root 或 Sheet 挂载缝接入；可通过私有 `var/func` 包装，但必须保持挂载链可解析。`reference` 页面必须消费 `QMXPageScaffold` 及契约声明的共享组件。
10. **页面样式只许改善**：`page-baseline.json` 按规则和文件封顶；新增文件从零开始，已有文件不得增加直接系统字号、数值圆角或手造卡片表面。

## 页面消费检查

`pages` 以 `catalog.json` 的 `pages` 契约为准，不把所有 `View` 都当作页面。检查器从三类真实挂载缝开始做有界引用遍历：

- Workspace `detail`；
- Features 中窗口/面板 Controller 的 `NSHostingController/NSHostingView(rootView:)`；
- `.sheet` 内容闭包。

解析支持同类型私有 `var/func`、`@ViewBuilder`、extension 跨文件成员、`root/rootView/view` 局部变量、条件赋值，以及 `Group`、`VStack/HStack/ZStack`、`ScrollView`、`GeometryReader`、`AnyView` 等透明包装。`PAGE-001` 会输出完整挂载链，例如 `detail -> reportsPage -> ReportsPageView`。

遇到具体项目 View 后停止进入其 `body`；`ForEach`、`List`、`Button`、`Menu`、`TextField`、context menu、overlay、Task 和生命周期回调视为不透明边界。直接挂载接受任意项目 View；间接 helper 只自动接纳 `*PageView`、`*Pane`、`*RootView`、`*CenterView`、`*Sheet`、`*EditorView` 等页面语义明确的类型，避免把行、空态和辅助组件升级为页面。

新页面应挂载到上述缝并登记契约。私有叶子视图、Preview、测试、共享 UI 自身和图形几何不按页面规则扫描。

首版规则：

- `PAGE-001`：真实挂载页面未登记。
- `PAGE-002`：`reference` 页面缺少契约声明的共享框架。
- `PAGE-003`：真实挂载缝存在无法解析的动态 factory、跨作用域 root、泛型 `AnyView` 或显式 Sheet content；这是覆盖警告，不阻断 strict。
- `STYLE-FONT-001`：页面直接 `.font(.system(...))`。
- `STYLE-RADIUS-001`：页面使用数值 `cornerRadius`。
- `STYLE-CARD-001`：页面用 `QMXTheme.cardRadius` 手造卡片，且没有使用共享卡片。

`migrating` 页面必须写原因和 `expiresAt`；`custom-shell` 必须写理由。基线按 `rule + path` 计数，不保存行号。当前数量低于基线时会提示更新基线；高于基线或新文件出现违规时，`pages --strict` 与 `check --strict-pages` 失败。

`PAGE-003` 只写入 warning，不改变 `PageCheckResult.ok` 或 strict 退出码。输出包含 `reason`、`seam`、截断后的 `unresolved` 表达式和修复提示；同一诊断去重并排序。已解析页面、已解析内联 helper、原生布局、共享 `UI/Core`、通用 `content()`、Preview 和 opaque `Button/ForEach` 不产生该警告。可通过登记页面契约、改用具体 View 挂载或提供可静态解析的 ViewBuilder helper 消除警告。

## 登记粒度

每条记录对应一个可复用组件、运行模块或重要交互模式，不按文件机械拆条目。

- 页面、Controller、Store、纯业务 Model 不登记为组件；若包含可复用 View，登记该 View。
- 私有子视图归入所属组件；只有跨页面复用或具有独立契约时才单独登记。
- 复杂组件必须登记依赖和 fixture 难点，避免 AI 在无状态环境下直接实例化。

## 数据源与生成

```text
ui-catalog/catalog.json       产品组件唯一账本与页面契约
ui-catalog/page-baseline.json  页面样式历史基线（只许减少，不许新增）
ui-catalog/token-bindings.json 机械 token 对照关系
ui-catalog/schema/             JSON Schema（编辑器校验）
ui-catalog/template.html       离线页面模板
ui-catalog/catalog.html        生成产物，不手改
ui-catalog/AI_INDEX.md         生成产物，不手改
scripts/ui_catalog.py          校验、生成与查询工具
```

`.stitch/metadata.json` 是 32 份 Stitch 稿的 canonical metadata；生成器将它投影为 `historical` 条目，不重复维护第二份清单。

修改账本后：

```bash
python3 scripts/ui_catalog.py build
python3 scripts/ui_catalog.py check
```

CI 会执行 `check`，生成物过期即失败。Token 漂移默认报告为 `DRIFT`，便于区分 canonical token 与产品派生值；确认是源令牌错误时修正源，确认是派生值时在 token bindings 中说明并调整检查范围，不静默忽略。

### Web bundle 一致性

`check`（包括默认不带参数的形式）会对 `editor_web` 与 `sheet_web` 执行账本中的 `generated.command`，逐字节比较构建前后 `generated.paths`。内容变化即报 `bundle is stale`，构建失败也会报错；两种情况都会恢复原 bundle，不在工作树留下构建结果。修复方式是修改对应 Web 源码并运行其 `npm run build`，再提交源码与 bundle。

校验要求 `node`、`npm` 和相应项目的 `node_modules` 已安装；不会自动 `npm install`，也不访问网络安装依赖。工具或依赖缺失、构建失败均明确失败，不静默跳过。CI/Linux 需在运行前准备锁文件对应的依赖。

纯 catalog 单元测试通过 `build(check=True, bundle_builder=...)` 注入 fake builder，不调用 Node/npm；真实构建一致性由 `scripts/ui_catalog.py check --strict-tokens` 覆盖。
