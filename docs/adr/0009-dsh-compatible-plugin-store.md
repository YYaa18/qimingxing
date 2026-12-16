---
kind: adr
status: accepted
applies_to: v2.4.0+
baseline: 4d83eb9
last_verified: 2026-12-10
---

# ADR-0009：DSH 兼容插件商店与在线分发（DSH-Compatible Plugin Store）

> **已接受｜采用独立 Public 仓库承载经审核的 DSH 兼容包，启明星通过 HTTPS 拉取目录与不可变 Release Asset，并复用现有插件审批与代际机制。**
> 关联文档：[插件系统规格](../current/plugin-system-spec.md)、[ADR-0008 插件宿主与沙箱化信任分层](0008-plugin-host-and-sandboxed-trust-tiers.md)、[安全模型](../../SECURITY.md)

## 1. 背景与问题（Context）

DSH 插件依赖 TypeScript、Cordis、DSH Session Projection 与 Web Client 运行时，不能作为原包直接在启明星执行。当前手工移植虽然可行，但缺少可维护的分发方式。我们需要一个在线商店，同时保证：

1. 商店不成为绕过插件审批、沙箱、权限与不可变代际的新入口。
2. 下载内容必须经过完整性校验，且目录不能诱导宿主访问任意 URL。
3. 第一阶段只收录经审核的 DSH 兼容包，不承诺任意 DSH 插件自动兼容。
4. 后续维护集中在独立商店仓库，不引入自建服务端。

## 2. 决策（Decision）

采用**独立 Public GitHub 仓库 + 静态目录 + GitHub Releases**的 curated store：

- 仓库：`YYaa18/qmx-plugin-store`
- 目录：`catalog.json`
- 插件包：确定性 ZIP，发布为不可变 GitHub Release Asset
- 客户端仅从官方仓库拉取目录，并只接受该仓库的 Release 下载路径
- 商店分发的是标准 `qmx-plugin.yaml` 包，不运行 DSH 原版 TypeScript

### 2.1 商店目录

目录记录展示元数据、版本、平台、引擎范围、兼容等级、DSH 上游来源、许可、ZIP SHA-256、ZIP 大小与 QMX normalized tree digest。插件权限仍以 `qmx-plugin.yaml` 为事实源；商店目录中的权限快照必须与 `prepare` 结果一致，否则拒绝安装。

### 2.2 下载与安装

1. Brain 拉取并缓存官方目录，离线时返回有时间戳的缓存。
2. 用户选择插件后，Brain 将 Release Asset 流式下载到私有临时目录。
3. 校验 HTTPS、精确域名、公网 IP、重定向、大小、ZIP SHA-256 与 tree digest。
4. 调用现有 `PluginKernel.prepare()`，复用现有一次性 challenge、权限审批与 Tier 1/2 长按确认。
5. 用户确认后调用现有 `PluginKernel.commit()`；升级、回滚、隔离与卸载不变。

商店不提供自动安装、静默更新或任意远程 URL 安装。

### 2.3 来源与真实性

v1 的信任边界是 GitHub 官方账号控制的 Public 仓库、HTTPS 传输、不可变 Release Asset 与双重 digest 校验。该模式不防御 GitHub 账号或仓库本身被攻陷；此类风险由仓库权限、分支保护和发布审核降低。未来如需第三方提交，再引入 Ed25519/minisign 签名目录与固定公钥。

### 2.4 兼容范围

第一阶段只收录：

- 可原样打包的 DSH Skills 与静态资源
- 可映射到 QMX Tier-1 stdio 的只读工具
- 可映射到 QMX 沙箱 Hook 的安全 Hooks

暂不收录 DSH Web UI、Session Projection、进程内高权限插件与无法证明权限边界的组件。

## 3. 后果（Consequences）

- 维护者只需更新商店仓库中的源码、目录与 Release，不需要运营服务端。
- 在线安装仍受现有本地审批、沙箱、代际与回滚机制约束。
- 每个上架包必须保留上游来源、固定 commit、许可与兼容等级。
- DSH 插件生态不能被描述为“启明星即装即用”；商店明确销售或分发的是 QMX 兼容包。
- 主应用与商店仓库可以独立演进，但主应用 CI 必须持续校验官方目录与当前插件契约的兼容性；每日契约工作流会实际下载 Release Asset 并复核 ZIP/tree digest。
