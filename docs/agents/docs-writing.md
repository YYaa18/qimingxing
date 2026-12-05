# 文档编写规范

> 当前工作流规范｜适用于 main@f61a51d；最后核对 2026-12-06。

## 1. 先判断文档类型

| 类型 | 放置位置 | 回答的问题 |
| :--- | :--- | :--- |
| 当前参考 | `docs/current/` | 现在如何实现、契约是什么 |
| 架构决策 | `docs/adr/` | 为什么做这个决定，代价是什么 |
| 设计史 | `docs/design-history/` | 产品思想如何演化，为什么这样设计 |
| 发布记录 | `docs/releases/` | 某个版本交付了什么 |
| 历史工程档案 | `docs/archive/` | 旧计划、历史验收与指标快照 |
| Agent 指南 | `docs/agents/` | AI 应如何执行某类工作 |
| 证据资产 | `docs/assets/` | 截图、基准数据与验收证据 |

不要把当前规格、旧计划、发布说明和验收报告继续平铺到 `docs/` 根目录。

## 2. 元数据与状态

当前参考文档必须在开头包含：

```yaml
---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---
```

- `applies_to` 是产品版本，`baseline` 是代码提交，`last_verified` 是核对日期，三者不能互相替代。
- 状态至少区分：`current`、`active`、`draft`、`accepted`、`published`、`partial`、`superseded`、`historical`。
- 历史文档在标题后加可见横幅：`历史记录｜本文保留用于追溯，不代表当前实现。`
- 被取代文档必须链接替代文档，不能只写“已过期”。

## 3. 写作原则

- **先写结论，再写背景**：让读者在前 30 秒知道文档用途和适用边界。
- **区分事实、目标与历史**：使用“当前已实现 / 目标 / 历史记录”等明确措辞。
- **代码与生成 Schema 优先**：文档解释契约，不复制维护第二份 Schema、配置或测试清单。
- **少写重复过程日志**：实施步骤、测试数和包体变化放 release notes 或 archive，不塞进当前参考。
- **保持可扫描**：优先短段落、表格、列表和代码块；避免无层级长文。
- **面向 AI 可读**：明确路径、符号、命令、状态和禁用场景；不要只依赖截图传达规则。

## 4. 链接与路径

- 仓库内链接使用相对路径，禁止本机绝对路径与 `file://`。
- 移动文档时同步更新 Markdown 链接、图片、反引号裸路径和外部入口。
- `docs/adr/`、`docs/agents/`、`docs/assets/` 是稳定路径，不为形式统一随意迁移。
- 旧路径不保留大量跳转 stub；通过 git 历史与 `docs/README.md` 的迁移映射追溯。
- 提交前运行：

```bash
python3 scripts/check_docs_links.py
```

## 5. ADR 与 Release Notes

- ADR 记录决策、替代方案和后果，不直接改写历史；新决策写新 ADR，旧 ADR 标 `superseded`。
- Release notes 记录版本事实，不覆写历史结论；修正使用补记或新版本说明。
- 当前协议文档只描述当前契约，不重复维护 ADR 的实施阶段表。

## 6. 冲突处理

1. 当前行为以代码、生成 Schema、测试为准。
2. 不可违反约束以 accepted ADR 与 `CODING_STANDARDS.md` 为准。
3. 代码与 accepted ADR 冲突时，建 issue 并显式报告，不静默选边。
4. 历史文档与当前文档冲突时，当前文档胜出，历史文档保留并链接替代文档。

## 7. 提交前清单

- [ ] 文档放在正确目录，类型与状态明确。
- [ ] 当前文档包含 `applies_to/baseline/last_verified`。
- [ ] 历史文档有横幅，未被改写成当前事实。
- [ ] 所有链接、图片、锚点和裸路径有效。
- [ ] 根 README、AGENTS 或其他入口已同步。
- [ ] `python3 scripts/check_docs_links.py` 通过。
- [ ] `git diff --check` 通过。
