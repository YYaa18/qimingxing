import AppKit
import SwiftUI

/// Built-in "Desktop control" capability: install, detect and authorize the
/// pinned cua-driver runtime without leaving Settings.
struct CuaDriverSettingsView: View {
    @StateObject private var manager: CuaDriverManager
    @State private var confirmInstall = false
    @State private var confirmForceReinstall = false
    @State private var confirmUninstall = false
    @State private var accessibilityGranted = false
    @State private var screenRecordingGranted = false
    @State private var showTechnicalDetails = false

    init(manager: CuaDriverManager? = nil) {
        _manager = StateObject(wrappedValue: manager ?? CuaDriverManager())
    }

    private func refreshPermissionStatus() {
        accessibilityGranted = PermissionGuideHelper.isGranted(.accessibility)
        screenRecordingGranted = PermissionGuideHelper.isGranted(.screenRecording)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            header
            statusCard
            if manager.isBusy || !manager.logLines.isEmpty {
                logCard
            }
            if case .ready = manager.status {
                permissionCard
            }
        }
        .task {
            manager.loadPin()
            await manager.refresh()
            refreshPermissionStatus()
        }
        .alert("安装桌面驱动？", isPresented: $confirmInstall) {
            Button("安装") {
                let force = confirmForceReinstall
                confirmForceReinstall = false
                Task { await manager.install(force: force) }
            }
            Button("取消", role: .cancel) {
                confirmForceReinstall = false
            }
        } message: {
            Text(installMessage)
        }
        .alert("卸载桌面驱动？", isPresented: $confirmUninstall) {
            Button("卸载", role: .destructive) { Task { await manager.uninstall() } }
            Button("取消", role: .cancel) { }
        } message: {
            Text("会删除 ~/Library/Application Support/Qimingxing/runtime/cua-driver。系统设置中的辅助功能与屏幕录制授权需要手动移除。")
        }
    }

    private var header: some View {
        HStack(alignment: .center, spacing: QMXSpacing.sm) {
            VStack(alignment: .leading, spacing: 3) {
                Text("桌面控制")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("安装后，启明星可在你确认的任务中对目标窗口执行点击、键入与读取控件树；使用前需在系统设置中手动开启「辅助功能」与「屏幕录制」权限。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            Spacer(minLength: QMXSpacing.sm)
            Button("重新检测") {
                Task {
                    await manager.refresh()
                    refreshPermissionStatus()
                }
            }
            .buttonStyle(.qmxSecondary)
            .disabled(manager.isBusy)
        }
    }

    private var statusCard: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                Image(systemName: statusIcon)
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(statusColor)
                VStack(alignment: .leading, spacing: 3) {
                    Text(statusTitle)
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(statusDetail)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .textSelection(.enabled)
                }
                Spacer(minLength: QMXSpacing.sm)
                actionButtons
            }
            if case .ready = manager.status {
                HStack(spacing: QMXSpacing.sm) {
                    statusPill(
                        label: "驱动：已就绪",
                        color: QMXTheme.success
                    )
                    statusPill(
                        label: (accessibilityGranted && screenRecordingGranted)
                            ? "系统权限：已授予"
                            : "系统权限：待授权（辅助功能\(accessibilityGranted ? "已授" : "未授") · 屏幕录制\(screenRecordingGranted ? "已授" : "未授")）",
                        color: (accessibilityGranted && screenRecordingGranted) ? QMXTheme.success : QMXTheme.warning
                    )
                }
            }
            if case .failed(let message) = manager.status {
                QMXInlineStatusBanner(message: message, isError: true) {
                    manager.dismissError()
                }
            }

            if let technicalDetail = technicalVerificationDetail {
                DisclosureGroup("校验与签名详情", isExpanded: $showTechnicalDetails) {
                    Text(technicalDetail)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                        .padding(.top, 4)
                }
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard()
    }

    private var logCard: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            Text("安装日志")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(manager.logLines.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .textSelection(.enabled)
                    }
                }
            }
            .frame(maxHeight: 160)
        }
        .padding(QMXSpacing.md)
        .qmxCard()
    }

    private var permissionCard: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            Text("系统授权")
                .font(QMXTypography.cardTitle)
                .foregroundStyle(QMXTheme.textPrimary)
            Text("首次使用前，在系统设置里为执行动作的二进制开启辅助功能与屏幕录制。授权后可点「重新检测」。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
            permissionRow(
                title: "辅助功能",
                detail: "用于点击、输入与读取控件树",
                granted: accessibilityGranted,
                action: "打开辅助功能设置",
                url: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
            )
            permissionRow(
                title: "屏幕录制",
                detail: "仅用于需要视觉兜底时截取目标窗口",
                granted: screenRecordingGranted,
                action: "打开屏幕录制设置",
                url: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
            )
        }
        .padding(QMXSpacing.md)
        .qmxCard()
    }

    private func statusPill(label: String, color: Color) -> some View {
        HStack(spacing: 5) {
            Circle()
                .fill(color)
                .frame(width: 6, height: 6)
            Text(label)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textPrimary)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(color.opacity(0.12), in: Capsule())
    }

    private func permissionRow(title: String, detail: String, granted: Bool, action: String, url: String) -> some View {
        HStack(alignment: .center, spacing: QMXSpacing.sm) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(title)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(granted ? "已授予" : "未授予")
                        .font(QMXTypography.caption)
                        .foregroundStyle(granted ? QMXTheme.success : QMXTheme.warning)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1)
                        .background((granted ? QMXTheme.success : QMXTheme.warning).opacity(0.12), in: Capsule())
                }
                Text(detail)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            Spacer(minLength: QMXSpacing.sm)
            Button(action) {
                if let target = URL(string: url) {
                    NSWorkspace.shared.open(target)
                }
            }
            .buttonStyle(.qmxSecondary)
        }
    }

    @ViewBuilder
    private var actionButtons: some View {
        if manager.isBusy {
            Button("取消") { manager.cancel() }
                .buttonStyle(.qmxSecondary)
        } else {
            switch manager.status {
            case .unsupported:
                EmptyView()
            case .notInstalled:
                Button("一键安装") {
                    confirmForceReinstall = false
                    confirmInstall = true
                }
                    .buttonStyle(.qmxProminent)
            case .ready:
                Button("重新安装") {
                    confirmForceReinstall = true
                    confirmInstall = true
                }
                    .buttonStyle(.qmxSecondary)
                Button("卸载") { confirmUninstall = true }
                    .buttonStyle(QMXButtonStyle(variant: .destructive))
            case .failed:
                Button("重试安装") {
                    confirmForceReinstall = true
                    confirmInstall = true
                }
                    .buttonStyle(.qmxProminent)
            }
        }
    }

    private var statusIcon: String {
        switch manager.status {
        case .unsupported: return "exclamationmark.triangle"
        case .notInstalled: return "square.and.arrow.down"
        case .ready: return "checkmark.circle.fill"
        case .failed: return "xmark.octagon"
        }
    }

    private var statusColor: Color {
        switch manager.status {
        case .unsupported: return QMXTheme.warning
        case .notInstalled: return QMXTheme.textTertiary
        case .ready: return QMXTheme.success
        case .failed: return QMXTheme.danger
        }
    }

    private var statusTitle: String {
        switch manager.status {
        case .unsupported: return "当前系统不支持"
        case .notInstalled: return "未安装"
        case .ready(let version, _, _, _): return "驱动已就绪 · v\(version)"
        case .failed: return "驱动异常"
        }
    }

    private var statusDetail: String {
        switch manager.status {
        case .unsupported(let current):
            return "cua-driver 需要 macOS 14 或更高；当前为 \(current)。"
        case .notInstalled:
            return "新增控制范围：按任务点击、键入及读取界面元素；需手动授予辅助功能与屏幕录制权限。"
        case .ready(_, _, let installedAt, _):
            return "已安装于 \(installedAt)，可响应桌面操控任务。"
        case .failed(let message):
            return message
        }
    }

    private var technicalVerificationDetail: String? {
        switch manager.status {
        case .unsupported:
            return nil
        case .notInstalled, .failed:
            let version = manager.pin?.version ?? "固定版本"
            let sha = manager.pin?.sha256 ?? "待加载"
            return "驱动版本：\(version)\nSHA-256：\(sha)\n安装方式：用户显式确认后校验哈希并使用本机证书重签名，应用不会静默下载。"
        case .ready(let version, let identifier, let installedAt, let localCertificate):
            let signature = localCertificate ? "本机证书签名" : "ad-hoc 签名（升级后可能需要重新授权）"
            let sha = manager.pin?.sha256 ?? "固定校验清单"
            return "驱动版本：v\(version)\n签名标识：\(identifier)\n签名方式：\(signature)\nSHA-256：\(sha)\n安装时间：\(installedAt)"
        }
    }

    private var installMessage: String {
        let version = manager.pin?.version ?? "固定版本"
        let sha = manager.pin?.sha256.prefix(12).description ?? "固定哈希"
        return "将下载 cua-driver \(version)（SHA-256 \(sha)…），校验后安装到 ~/Library/Application Support/Qimingxing/runtime/cua-driver，并用本机证书重签名。全程不需要 sudo。"
    }
}
