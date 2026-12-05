---
kind: release
status: published
applies_to: v2.0.1
---

# 启明星 v2.0.1 发布说明

> 发布日期：2026-12-04
> 基线：`v2.0.0`（`b0c72d5`）→ `v2.0.1`

## 概览

v2.0.1 是一次样式与交互体验小版本更新，完成 Herdr Graphite / Crisp Paper 双主题收尾、首次使用引导、阶跃星辰 Step Plan 原生接入，以及表格绘制与诊断隐私修复。

## 主要更新

- **首次使用引导**：60 秒三步引导、外观实时预览、主力模型快选与连通测试、核心快捷键教学；新工作区幂等生成欢迎文档和示例智能表。
- **阶跃星辰 Step Plan**：内置 `stepfun` 服务商与 Step Router V1 模型目录，对话和快任务默认智能路由，识图 / 看屏路由至原生多模态模型。
- **双主题体验**：统一设计 Token 与残余硬编码色值，精修浅色智能表、编辑器、仪表盘和原生浮层；锁定 Web `color-scheme`，避免原生控件串色。
- **快捷键速查**：工作台 `⌘/`、侧栏键盘按钮和 `⌘K` 命令面板三种入口，展示当前实际配置的快捷键。
- **诊断与隐私**：设置页一键复制脱敏环境诊断，覆盖 Bearer、API Key、访问令牌及 JSON / YAML / 查询参数格式。
- **表格绘制修复**：移除整表焦点蓝框，修正粘性表头与正文绘制层级，解决 WKWebView 横向滚动时选中行覆盖粘性列的问题。

## 验证

| 验证维度 | 结果 |
| :--- | :--- |
| Python `pytest` 全量回归 | `571 passed, 1 skipped` |
| macOS Swift `XCTest` 全量回归 | `176 passed, 0 failed` |
| `sheet_web` Vitest | `40 passed` |
| `editor_web` Vitest | `8 passed` |
| 桌面端构建、签名与实机走查 | 安装成功、签名有效、应用 / Brain / Senses 正常运行 |

## 升级与安装

```bash
./scripts/build_macos_app.sh --install
```

- 安装位置：`/Applications/Qimingxing.app`
