from __future__ import annotations

from typing import Dict, Tuple

from brain.connectors.manifest import (
    ConnectorAuthSpec,
    ConnectorEventSourceSpec,
    ConnectorManifest,
    ConnectorRuntimeSpec,
    ConnectorToolSpec,
)


def build_builtin_manifests() -> Tuple[ConnectorManifest, ...]:
    """Milestone 1 zero-external-account builtin connectors."""
    local_fs = ConnectorManifest(
        connector_id="local_fs",
        version="1.0.0",
        display_name="本地收件箱与目录监听",
        description="基于 macOS FSEvents 监听授权目录（默认 ~/Desktop/给启明星），自动防抖并拦截凭据路径。",
        category="local",
        builtin=True,
        runtime=ConnectorRuntimeSpec(kind="builtin_native"),
        auth=ConnectorAuthSpec(kind="none"),
        tools=[
            ConnectorToolSpec(
                name="fs_read_metadata",
                description="读取受控目录内文件的元信息与安全摘要",
                risk="safe",
                side_effect=False,
            ),
        ],
        event_sources=[
            ConnectorEventSourceSpec(
                event_type="file.created",
                display_name="新文件落入目录",
                mode="fsevents",
                default_trust_tier="local_event",
                requires_allowlist=True,
            ),
            ConnectorEventSourceSpec(
                event_type="file.modified",
                display_name="文件内容更新",
                mode="fsevents",
                default_trust_tier="local_event",
                requires_allowlist=True,
            ),
        ],
    )

    macos_native = ConnectorManifest(
        connector_id="macos_native",
        version="1.0.0",
        display_name="macOS 原生套件",
        description="复用 12 项 Host Capabilities 感知日程临近与原生应用状态，非 macOS 自动降级为 Noop。",
        category="os_native",
        builtin=True,
        runtime=ConnectorRuntimeSpec(kind="builtin_native"),
        auth=ConnectorAuthSpec(kind="none"),
        tools=[
            ConnectorToolSpec(
                name="calendar_list_events",
                description="读取 EventKit 日历事件",
                risk="safe",
                side_effect=False,
            ),
            ConnectorToolSpec(
                name="reminders_list",
                description="读取 EventKit 提醒事项",
                risk="safe",
                side_effect=False,
            ),
            ConnectorToolSpec(
                name="mail_create_draft",
                description="在 Apple Mail 创建待审阅草稿",
                risk="safe",
                side_effect=False,
            ),
        ],
        event_sources=[
            ConnectorEventSourceSpec(
                event_type="calendar.upcoming",
                display_name="会前日程临近",
                mode="cursor_poll",
                default_trust_tier="local_event",
                poll_interval_sec=60,
                requires_allowlist=False,
            ),
        ],
    )

    webhook = ConnectorManifest(
        connector_id="webhook",
        version="1.0.0",
        display_name="通用 Webhook 网关",
        description="本机回环 / 可选 Tunnel 入站回调，每条规则独立 Keychain HMAC-SHA256 验签与 5 分钟防重放。",
        category="webhook",
        builtin=True,
        runtime=ConnectorRuntimeSpec(kind="builtin_webhook"),
        auth=ConnectorAuthSpec(
            kind="keychain_secret",
            keychain_service="qimingxing.connector.webhook",
        ),
        tools=[],
        event_sources=[
            ConnectorEventSourceSpec(
                event_type="webhook.received",
                display_name="收到已验签 Webhook",
                mode="webhook",
                default_trust_tier="verified_webhook",
                requires_allowlist=True,
            ),
        ],
    )

    return (local_fs, macos_native, webhook)


BUILTIN_MANIFEST_MAP: Dict[str, ConnectorManifest] = {
    m.connector_id: m for m in build_builtin_manifests()
}
