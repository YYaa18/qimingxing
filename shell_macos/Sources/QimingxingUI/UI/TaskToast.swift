import AppKit
import SwiftUI

enum TaskToastStyle: Equatable, Sendable {
    case success
    case warning
    case error
    case info
}

struct TaskToastBannerView: View {
    let title: String
    let message: String
    let style: TaskToastStyle
    let actionTitle: String?
    let onOpen: () -> Void
    let onClose: () -> Void
    var onHoverChanged: ((Bool) -> Void)? = nil

    @Environment(\.colorScheme) private var colorScheme
    @State private var isCloseHovered = false
    @State private var isActionHovered = false

    private var isDark: Bool { colorScheme == .dark }

    private var badgeSymbolName: String {
        switch style {
        case .success: return "checkmark"
        case .warning, .error: return "exclamationmark"
        case .info: return "info"
        }
    }

    var body: some View {
        // Warm Morning Paper + Dawn Indigo editorial toast (unified with v2.1.0)
        ZStack {
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .fill(QMXTheme.surface)
                .shadow(color: Color.black.opacity(isDark ? 0.42 : 0.12), radius: 14, y: 6)

            contentLayout
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
        }
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
        .frame(width: TaskToastController.bannerSize.width, height: TaskToastController.bannerSize.height)
        .onHover { hovering in
            onHoverChanged?(hovering)
        }
    }

    private var contentLayout: some View {
        HStack(alignment: .center, spacing: 12) {
            iconBadge

            VStack(alignment: .leading, spacing: 3) {
                Text(title.isEmpty ? "后台任务" : title)
                    .font(.system(size: 14.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                    .truncationMode(.tail)

                if !message.isEmpty {
                    Text(message)
                        .font(.system(size: 12.5, weight: .regular))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(2)
                        .truncationMode(.tail)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            VStack(alignment: .trailing, spacing: 6) {
                dismissButton
                if let actionTitle, !actionTitle.isEmpty {
                    actionPillButton(title: actionTitle)
                }
            }
        }
    }

    private var iconBadge: some View {
        let fg: Color = {
            switch style {
            case .success: return QMXTheme.success
            case .warning: return QMXTheme.warning
            case .error: return QMXTheme.danger
            case .info: return QMXTheme.accent
            }
        }()
        let bg: Color = {
            switch style {
            case .success: return QMXTheme.successSoft
            case .warning: return QMXTheme.warningSoft
            case .error: return QMXTheme.dangerSoft
            case .info: return QMXTheme.accentSoft
            }
        }()
        return ZStack {
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(bg)
            Image(systemName: badgeSymbolName)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(fg)
        }
        .frame(width: 34, height: 34)
    }

    private var dismissButton: some View {
        Button(action: onClose) {
            HStack(spacing: 4) {
                Image(systemName: "xmark")
                    .font(.system(size: 9.5, weight: .semibold))
                Text("关闭")
                    .font(.system(size: 12))
            }
            .foregroundStyle(isCloseHovered ? QMXTheme.textPrimary : QMXTheme.textTertiary)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            isCloseHovered = hovering
        }
    }

    private func actionPillButton(title: String) -> some View {
        Button(action: onOpen) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.accent)
                .padding(.horizontal, 10)
                .frame(height: 26)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(isActionHovered ? QMXTheme.accentSoft : QMXTheme.listSurface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            isActionHovered = hovering
        }
    }
}

/// A non-activating Liquid Glass toast banner. It complements UNUserNotification
/// (which can be suppressed by Focus or denied permission) and optionally mirrors
/// notifications to macOS Notification Center via `nativeNotificationHandler`.
@MainActor
final class TaskToastController {
    static let shared = TaskToastController()
    static let bannerSize = NSSize(width: 436, height: 106)

    var nativeNotificationHandler: ((String, String, NotificationRoute, String?) -> Void)?

    private var panel: NSPanel?
    private var dismissTask: Task<Void, Never>?
    private var dismissAfterSeconds: TimeInterval = 6.5

    func show(
        title: String,
        message: String,
        isError: Bool = false,
        style: TaskToastStyle? = nil,
        actionTitle: String? = "查看结果",
        route: NotificationRoute = .quickEntry,
        mirrorToSystem: Bool = true,
        dismissAfter: TimeInterval = 6.5,
        onOpen: @escaping () -> Void = {}
    ) {
        let resolvedStyle = style ?? (isError ? .error : .success)

        if mirrorToSystem {
            nativeNotificationHandler?(title, message, route, actionTitle)
        }

        guard DesktopActions.inAppToastEnabled || QMXTheme.isHeadlessDump else {
            return
        }

        close()

        let width = Self.bannerSize.width
        let height = Self.bannerSize.height
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: width, height: height),
            styleMask: [.nonactivatingPanel, .borderless],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        panel.isMovableByWindowBackground = false
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.contentMinSize = Self.bannerSize
        panel.contentMaxSize = Self.bannerSize

        let view = TaskToastBannerView(
            title: title,
            message: message,
            style: resolvedStyle,
            actionTitle: actionTitle,
            onOpen: { [weak self] in
                self?.close()
                onOpen()
            },
            onClose: { [weak self] in
                self?.close()
            },
            onHoverChanged: { [weak self] hovering in
                self?.handleHoverChanged(hovering)
            }
        )

        let hosting = NSHostingView(rootView: view)
        hosting.frame = NSRect(x: 0, y: 0, width: width, height: height)
        hosting.wantsLayer = true
        hosting.layer?.backgroundColor = NSColor.clear.cgColor
        panel.contentView = hosting

        let targetOrigin: NSPoint
        if let screen = activeToastScreen() {
            let frame = screen.visibleFrame
            targetOrigin = NSPoint(x: frame.midX - width / 2, y: frame.maxY - height - 20)
        } else {
            panel.center()
            targetOrigin = panel.frame.origin
        }

        let startOrigin = NSPoint(x: targetOrigin.x, y: targetOrigin.y + 10)
        panel.setFrameOrigin(startOrigin)
        panel.alphaValue = 0
        panel.orderFrontRegardless()

        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.22
            context.timingFunction = CAMediaTimingFunction(name: .easeOut)
            panel.animator().alphaValue = 1
            panel.animator().setFrameOrigin(targetOrigin)
        }

        self.panel = panel
        dismissAfterSeconds = dismissAfter
        scheduleAutoDismiss(seconds: dismissAfter)
    }

    func close() {
        dismissTask?.cancel()
        dismissTask = nil
        guard let panel else { return }
        self.panel = nil
        panel.alphaValue = 0
        panel.orderOut(nil)
    }

    private func handleHoverChanged(_ hovering: Bool) {
        guard panel != nil else { return }
        if hovering {
            dismissTask?.cancel()
            dismissTask = nil
        } else {
            scheduleAutoDismiss(seconds: dismissAfterSeconds)
        }
    }

    private func scheduleAutoDismiss(seconds: TimeInterval) {
        dismissTask?.cancel()
        let nanos = UInt64(max(0.5, seconds) * 1_000_000_000)
        dismissTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: nanos)
            guard !Task.isCancelled else { return }
            self?.close()
        }
    }

    private func activeToastScreen() -> NSScreen? {
        let mouse = NSEvent.mouseLocation
        if let hovered = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) }) {
            return hovered
        }
        return NSScreen.main ?? NSScreen.screens.first
    }
}
