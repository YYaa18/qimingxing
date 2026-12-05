# Qimingxing UI Catalog

启明星的 UI 组件资产目录：一份账本同时服务可视化浏览、AI 查询和 CI 一致性检查。

## 打开

直接用浏览器打开 [`catalog.html`](./catalog.html)，无需启动服务或联网。

AI 会话先读 [`AI_INDEX.md`](./AI_INDEX.md)，或运行：

```bash
python3 scripts/ui_catalog.py list
python3 scripts/ui_catalog.py list 表格
python3 scripts/ui_catalog.py show swift.native-table-grid
```

## 目录边界

- **产品资产**：当前 SwiftUI 组件、交互模式、Live Doc / Live Sheet Web 模块。
- **设计参考**：32 份 Stitch v2.1 历史稿，从 `.stitch/metadata.json` 自动投影，标记为 `historical`。
- **不收录**：构建目录、依赖、运行时用户媒体、临时截图和第三方风格库实体。

首批产品资产以核心输入、卡片、富内容、媒体、导航和 Web surface 为主；未覆盖的组件继续按同一契约登记。

## 维护

```bash
python3 scripts/ui_catalog.py build
python3 scripts/ui_catalog.py check --strict-tokens
```

- 修改 `catalog.json` 后必须重新生成。
- `catalog.html` 与 `AI_INDEX.md` 是生成物，不手改。
- 新增预览放入 `previews/` 并在账本中引用；目录不允许孤儿预览。
- 预览必须标注 fidelity：`actual`、`headless`、`online-source`、`offline-source` 或 `reference`。

完整规则见 [`docs/agents/ui-catalog.md`](../docs/agents/ui-catalog.md)。

## 预览再生成

原生场景截图（仅 DEBUG）：

```bash
swift build --package-path shell_macos
mkdir -p /tmp/qmx-ui-catalog
./shell_macos/.build/debug/Qimingxing --dump-ui /tmp/qmx-ui-catalog --no-panel-lifecycle
```

从 `/tmp/qmx-ui-catalog` 挑选场景截图复制到 `previews/`。这些截图来自 headless 渲染，可能替换毛玻璃、WebView、动画和拖拽行为。

Web 模块：

```bash
npm --prefix editor_web run build
npm --prefix sheet_web run build
```

然后用本机 Chrome 打开对应 `Resources/LiveDocEditor/index.html` 或 `Resources/LiveSheetTable/index.html?rows=24&cols=8` 截图。Web 截图为真实浏览器渲染；空 Live Doc 截图代表空文档状态，不代表完整内容布局。
