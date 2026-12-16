---
kind: adr
status: proposed
applies_to: v2.4.0 + main
baseline: ea9a14b
last_verified: 2026-12-10
---

# ADR-0010: Runtime Asset 供给（本地安装脚本）

## Status

Proposed (2026-12-10)

## Context

[ADR-0009](0009-dsh-compatible-plugin-store.md) 把商店限定为「确定性 ZIP 的 `qmx-plugin.yaml` 包」，其安全模型建立在声明式内容之上。[ADR-0007](0007-computer-use-and-vm-sandbox.md) 所需的 GUI 执行核（`cua-driver`，MIT）是原生 Mach-O 二进制，需要辅助功能与屏幕录制授权。

产品已明确两条约束：

1. **不申请 Developer ID**，应用以本机自签名证书分发，不做公证；
2. **不走 App Store 售卖**，运行时不需要商店分发渠道。

在这两条约束下，"应用内下载二进制并执行"不可行：网络落盘的二进制会带 quarantine，未公证会被 Gatekeeper 拦截；TCC 又按代码签名 requirement 授权，自签名证书只存在于构建者的钥匙串中。靠去除 quarantine 绕过校验属于规避系统机制，不应写入架构。

因此运行时的唯一可行供给方式是：**用户在终端显式运行一个附带脚本**，脚本完成下载、校验、重签名与安装。这与 Homebrew / rustup 等开发工具的安装模式一致，也把"执行第三方二进制"的决定权明确留在用户手里。

## Decision

### 1. 两类产物、两个信任边界

| 类型 | 内容 | 校验 | 供给方式 |
| :--- | :--- | :--- | :--- |
| `plugin`（沿用 ADR-0009） | 声明式技能 / Worker / 静态资源 / Tier-1 脚本 | ZIP SHA-256 + tree digest | 商店 `prepare/commit` |
| `runtime_asset`（本 ADR） | 原生可执行运行时 | 固定版本 + 上游 SHA-256 + 本机重签名 | 仓库内安装脚本，用户显式运行 |

插件可以声明依赖某个运行时，但**不负责安装它**；运行时缺失时能力返回结构化 `not_supported`。

### 2. `install_mode` 只有两种，v1 只用脚本

```json
{
  "kind": "runtime_asset",
  "id": "cua_driver",
  "version": "0.73.7",
  "install_mode": "installer-script",
  "installer": "scripts/install_cua_driver.sh",
  "platforms": ["darwin-universal"],
  "min_macos": "14.0",
  "license": "MIT",
  "source": {
    "kind": "upstream-binary",
    "repository": "https://github.com/trycua/cua",
    "release": "cua-driver-rs-v0.73.7",
    "asset": "cua-driver-rs-0.73.7-darwin-universal-binary.tar.gz",
    "sha256": "5a20e20d1decb87a411edbc9bacc5da3496761abd09033a50fba56fe5876c9b9"
  }
}
```

- `bundled`：运行时随 app 内置（预留，本阶段不采用，包体代价 43–69 MB）；
- `installer-script`：由仓库脚本供给，**app 自身永不下载或执行运行时**。

### 3. 脚本契约（`Resources/CuaDriver/install_cua_driver.sh` + `cua_driver_pin.json`）

脚本与 pin 的唯一权威副本位于
`shell_macos/Sources/QimingxingUI/Resources/CuaDriver/`，随 app 一起打包；
`scripts/install_cua_driver.sh` 只是转发同一脚本的 CLI 包装，避免两份实现漂移。
设置页「知识与扩展 → 桌面控制」通过 `/bin/bash` 运行包内脚本，并提供安装、
取消、卸载、重新检测与系统授权深链。

1. **显式运行**：只能由用户手动执行，app 不代跑；脚本拒绝 root 运行。
2. **版本固定**：版本、Release tag、资产名与 SHA-256 全部写死在 `cua_driver_pin.json`；升级等于修改 pin 并复跑，没有自动更新。
3. **传输与归档**：仅 HTTPS，校验 SHA-256，归档必须只含一个普通文件 `cua-driver`，拒绝绝对路径、`..`、符号链接与非普通文件。
4. **安装路径固定**：`~/Library/Application Support/Qimingxing/runtime/cua-driver/bin/cua-driver`，原子替换；保留 `versions/<version>/` 供回滚。
5. **重签名**：默认用本机证书 `Qimingxing Local Code Signing` 与固定标识 `com.qimingxing.runtime.cua-driver` 重签；找不到证书时**默认失败**，只有显式设置 `CUA_DRIVER_ALLOW_ADHOC=1` 才降级为 ad-hoc 并提示 TCC 风险。
6. **无静默降级**：`min_macos` 不满足、架构不支持、校验失败时直接退出非零，不安装半成品。
7. `--check` 只读报告环境与安装状态；`--uninstall` 删除运行时并提示手动清理 TCC 条目。

### 4. TCC 与签名稳定性

- 固定安装路径 + 固定签名标识，目标是让 TCC 授权在升级后仍然有效；
- 实际授权主体（`cua-driver` 还是 `Qimingxing`）以 M0 实测为准，脚本输出与设置页文案都按"实际执行动作的二进制"描述，不假设继承；
- 使用 ad-hoc 签名时，升级会改变 cdhash，TCC 需要重新授权，这一点必须在界面与文档中如实说明。

### 5. 商店的角色

- 商店只承载声明式插件（ADR-0009 不变）；
- 可以选择登记 `runtime_asset` 元数据用于展示与版本对照，但**客户端不依据目录下载或执行运行时**；
- 目录里的 `installer` 字段必须指向仓库内受版本控制的脚本路径，不能是任意 URL。

## Alternatives Considered

- **应用内下载 + 执行**：被否决。未公证二进制会被 Gatekeeper 拦截；去掉 quarantine 属于规避校验。
- **申请 Developer ID + 公证后再下载**：产品已明确不申请（付费）且不上架，因此不作为路线。
- **自研原生 Swift AX 驱动**：被否决。只覆盖 observe/click/type/focus 也需要自己填大量 AX 边缘用例，维护成本高于按脚本装一个成熟驱动。
- **把二进制放进插件 ZIP**：被否决。代际路径导致 TCC 反复失效，且二进制不适合进入商店源码树。

## Consequences

- **正向**：无需付费证书即可使用成熟 GUI 驱动；执行第三方二进制成为用户的显式动作；版本与校验全部可审计；商店与运行时解耦。
- **代价**：没有一键安装与自动更新，用户需要跑一次脚本；每次升级要改 pin 并复跑；ad-hoc 场景下 TCC 会重新授权；脚本本身决定"执行哪个二进制"，必须像代码一样 review。
- **残余风险**：脚本安装的二进制未经 Apple 公证，用户需要接受"运行未公证开发者工具"这一事实；这与当前自签名分发模型一致，不额外引入新的信任假设。

## References

- [ADR-0007 Computer-Use & VM Sandbox](0007-computer-use-and-vm-sandbox.md)
- [ADR-0009 DSH-Compatible Plugin Store](0009-dsh-compatible-plugin-store.md)
- [安全模型](../../SECURITY.md)
- `shell_macos/Sources/QimingxingUI/Resources/CuaDriver/install_cua_driver.sh`、`cua_driver_pin.json`
- `scripts/install_cua_driver.sh`（CLI 包装）
