---
kind: reference
status: current
applies_to: v2.1.0 + main
baseline: f61a51d
last_verified: 2026-12-06
---

# Host Capability Bridge 协议对接文档（Protocol v1.0 增量扩展）

> 适用对象：macOS 原生壳（如 EventKit / Pasteboard / NSWorkspace 接管）与 Windows / 其它平台原生 **Host** 开发者。
> 领域术语见 [GLOSSARY.md](../../GLOSSARY.md)，架构决策见 [ADR-0001](../adr/0001-host-capability-bridge.md)。

---

## 1. 设计原则与兼容性

- **保持 `PROTOCOL_VERSION = "1.0"`**：本次为向后兼容的纯增量扩展，未修改任何既有信封或字段，v1.8.0 Swift 壳无需改动即可零回归运行。
- **按能力按需接管**：**Host** 在握手时声明自己支持的 **Host Capability** 列表；未声明的能力由 `brain` 的 **Host Capability Broker** 自动回退到 **Local Platform Adapter**（macOS 走本机兜底，非 macOS 返回 `not_supported`）。
- **已声明即负责（Fail-Fast，禁止静默回退）**：一旦在线 **Host** 声明了某项能力，该次调用若返回 `ok=false`、超时或中途断开连接（`host_disconnected`），`brain` 将直接返回结构化错误，**绝不静默回退本地适配器**（避免写操作重复执行，也避免绕过宿主权限拒绝）。
- **隐私与安全守卫强制留在 Brain 侧**：前台隐私窗口拦截（`clipboard.read`）、敏感浏览器标签过滤（`browser.tabs`）、敏感路径与存在性校验（`desktop.get_selection` / `desktop.action`）以及密钥脱敏均由 `brain` 强制执行，但 **Host** 仍应遵守最小权限原则。

---

## 2. 握手能力声明（`system.hello`）

旧版 v1.8.0 壳发送字符串数组形式的 `capabilities`（如 `["mirror_turns", "native_approvals", "native_desktop", "audio_output"]`）仍 100% 兼容，默认 `host_capabilities = []`。

新版 **Host** 如需声明 **Host Capability**，请以 JSON 对象形式发送 `capabilities`：

```json
{
  "v": "1.0",
  "id": "evt_hello_01",
  "ts": 1764645000000,
  "source": "body",
  "type": "system.hello",
  "payload": {
    "client_name": "qimingxing-macos",
    "role": "body",
    "client_type": "body_macos",
    "platform": "macos",
    "app_version": "1.9.0",
    "capabilities": {
      "mirror_turns": true,
      "native_approvals": true,
      "native_desktop": true,
      "audio_output": true,
      "host_capabilities": [
        "calendar.list",
        "calendar.create",
        "reminders.list",
        "reminders.mutate",
        "clipboard.read",
        "desktop.action",
        "desktop.get_selection",
        "browser.tabs",
        "notes.search",
        "notes.create",
        "mail.search",
        "mail.draft"
      ]
    }
  }
}
```

### 多客户端路由与主连接优先级

当多个在线且未断开的客户端声明同一能力时，**Host Capability Broker** 按以下优先级路由：
1. 当前前台 Turn 的发起连接（`origin_conn`），若其在线且声明了该能力；
2. 非 `body_godot` 且 `capabilities.native_desktop == true` 的 `body` 连接；
3. 其它声明了该能力的 `body` 连接；
4. 声明了该能力的 `senses` 连接。

Hub 主桌面连接选择（`_get_primary_body_conn`）已移除 `body_macos` 硬编码：`body_macos`、`body_windows` 等原生桌面壳按能力地位完全平等，`body_godot` 永远不会抢占主路由。

---

## 3. RPC 信封契约

### 3.1 `brain → host`：`host.capability_invoke`

```json
{
  "v": "1.0",
  "id": "evt_inv_01",
  "turn_id": "turn_abc123",
  "ts": 1764645001000,
  "source": "brain",
  "type": "host.capability_invoke",
  "payload": {
    "request_id": "hcap_8f1a2b3c4d5e",
    "capability": "calendar.list",
    "args": {
      "days": 7,
      "calendar_name": ""
    },
    "timeout_ms": 8000
  }
}
```

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `request_id` | `string` | 本次 RPC 唯一关联 ID，回包必须原样带回 |
| `capability` | `string` | 标准点分能力名（见第 4 节 12 项清单） |
| `args` | `object` | 能力入参对象 |
| `timeout_ms` | `int` | 建议客户端超时阈值（100–120000 ms，默认 8000） |

### 3.2 `host → brain`：`host.capability_result`

```json
{
  "v": "1.0",
  "id": "evt_res_01",
  "turn_id": "turn_abc123",
  "ts": 1764645001120,
  "source": "body",
  "type": "host.capability_result",
  "payload": {
    "request_id": "hcap_8f1a2b3c4d5e",
    "capability": "calendar.list",
    "ok": true,
    "data": {
      "items": [
        {
          "calendar": "工作",
          "summary": "周会",
          "start": "2026-12-03T10:00:00Z",
          "end": "2026-12-03T11:00:00Z",
          "location": "3F-A"
        }
      ]
    },
    "error_code": "",
    "error_message": ""
  }
}
```

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `request_id` | `string` | 对应 `host.capability_invoke.request_id` |
| `capability` | `string` | 对应能力名（可选，建议回传） |
| `ok` | `bool` | 是否成功 |
| `data` | `object` | **必须为 JSON 对象**（禁止顶层返回数组或纯字符串） |
| `error_code` | `string` | `ok=true` 时为 `""`；失败时取下方 6 个规范枚举之一 |
| `error_message` | `string` | 面向用户的可读错误说明（已脱敏） |

### 3.3 标准 `error_code` 枚举

| `error_code` | 含义 |
| :--- | :--- |
| `permission_denied` | OS 权限未授予或用户拒绝（如 EventKit / 自动化权限拒绝） |
| `not_supported` | 当前宿主/系统不支持该能力或具体动作 |
| `timeout` | 宿主侧或 Broker 等待超时 |
| `host_disconnected` | 宿主在途断开连接（Hub `unregister` 立即结算） |
| `invalid_args` | 参数缺失或格式非法 |
| `execution_failed` | 其它运行时执行错误 |

---

## 4. 12 项标准 Host Capability 契约

| Capability | 风险/审批（Brain 侧） | 入参 `args` | 成功出参 `data`（JSON 对象） | Brain 侧强制守卫 |
| :--- | :--- | :--- | :--- | :--- |
| `clipboard.read` | `safe` | `{}` | `{"text": "..."}` | 前台隐私窗口拦截 + `redact_secrets` |
| `desktop.get_selection` | `safe` | `{}` | `{"paths": ["/abs/path", ...]}` | `build_path_manifest` + `is_sensitive_path` 过滤 |
| `desktop.action` | HTTP loopback | `{"action": "quick_look\|copy_file\|reveal\|open_external", "path": "/abs/path"}` | `{"status": "ok", "action": "...", "path": "..."}` | 动作白名单 + `is_sensitive_path` + 路径存在性校验 |
| `notes.search` | `safe` | `{"query": "", "limit": 10}` | `{"items": [{"name": "...", "body": "..."}]}` | `redact_secrets` + 截断 |
| `notes.create` | `confirm` | `{"title": "...", "body": "...", "folder": ""}` | `{"title": "...", "folder": "..."}` | 审批确认 + `app:notes` 独占锁 |
| `calendar.list` | `safe` | `{"days": 7, "calendar_name": ""}` | `{"items": [{"calendar", "summary", "start", "end", "location"}]}` | `redact_secrets` + 截断 |
| `calendar.create` | `confirm` | `{"title", "start_iso", "end_iso", "calendar_name", "description"}` | `{"calendar": "...", "summary": "..."}` | 审批确认 + `app:calendar` 独占锁 |
| `reminders.list` | `safe` | `{"list_name": "", "limit": 20}` | `{"items": [{"list", "name", "due", "body"}]}` | `redact_secrets` + 截断 |
| `reminders.mutate` | `confirm` | `{"action": "create\|complete", "title", "list_name", "due_iso", "notes"}` | `{"action": "...", "title": "...", "list": "..."}` | 审批确认 + `app:reminders` 独占锁 |
| `browser.tabs` | `safe` | `{"browser": "all\|safari\|chrome\|arc"}` | `{"items": [{"browser", "title", "url"}]}` | `filter_browser_tabs`（网银/密码管理器/隐私窗）+ `redact_secrets` |
| `mail.search` | `safe` | `{"query": "", "limit": 10}` | `{"items": [{"subject", "sender", "date", "snippet"}]}` | `redact_secrets` + 截断 |
| `mail.draft` | `confirm` | `{"to", "subject", "body", "cc"}` | `{"draft_created": true, "to": "...", "subject": "..."}` | 审批确认 + `app:mail` 独占锁（严禁自动外发） |

---

## 5. 执行覆盖范围

前台 Router Turn、后台 Worker（`macos_office` / `dev_ops` 等 pack）与 `POST /api/desktop/open_action` 均统一经由同一个 **Host Capability Broker** 调度。macOS 原生壳现已通过 `EventKitCapabilityProvider`（4 项）、`DesktopHostCapabilityProvider`（2 项）与 `AutomationHostCapabilityProvider`（6 项）完整声明全部 12/12 项标准 Host Capabilities：日历与提醒走原生 EventKit，剪贴板与桌面动作走原生 `NSPasteboard`/`DesktopActions`，访达/浏览器/备忘录/邮件自动化由签名后的 `Qimingxing.app` 统一承接（TCC 自动化权限归属 `Qimingxing.app`），非 macOS 环境则自动走 `NoopPlatformAdapter` 优雅降级、零隐式 `osascript` 调用。
