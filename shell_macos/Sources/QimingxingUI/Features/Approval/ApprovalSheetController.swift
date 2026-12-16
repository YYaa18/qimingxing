import AppKit
import SwiftUI

enum PluginInstallTrustTier: String, Equatable, Sendable {
    case declarative
    case sandboxed
    case inProcessTrusted = "in_process_trusted"

    var tierLabel: String {
        switch self {
        case .declarative: return "Tier 0 · 声明式"
        case .sandboxed: return "Tier 1 · 沙箱隔离"
        case .inProcessTrusted: return "Tier 2 · 进程内信任"
        }
    }

    var requiresHold: Bool { self != .declarative }
}

/// Public projection of the server's digest-bound one-time plugin install approval.
/// The challenge is retained for the commit flow but never rendered as selectable text.
struct PluginInstallScan: Equatable, Sendable {
    let pluginId: String
    let stagingId: String
    let digest: String
    let trustTier: PluginInstallTrustTier
    let hostVersion: String
    let permissions: [String: String]
    let challenge: String
    let expiresAt: String
    let readablePaths: [String]
    let writablePaths: [String]
    let allowedDomains: [String]
    let hooks: [String]

    var tierLabel: String { trustTier.tierLabel }

    static func parse(details: [String: String]) -> PluginInstallScan? {
        guard let pluginId = details["plugin_id"], !pluginId.isEmpty,
              let tier = PluginInstallTrustTier(rawValue: details["trust_tier"] ?? "")
        else { return nil }

        let nested = jsonObject(details["permissions"])
        func values(_ key: String) -> [String] {
            if let direct = stringArray(details[key]) { return direct }
            return stringArray(nested?[key]) ?? []
        }

        let permissions: [String: String] = nested?.mapValues { value in
            JSONHelper.stringified(value)
        } ?? [:]

        return PluginInstallScan(
            pluginId: pluginId,
            stagingId: details["staging_id"] ?? "",
            digest: details["pkg_sha256"] ?? "",
            trustTier: tier,
            hostVersion: details["host_version"] ?? "",
            permissions: permissions,
            challenge: details["challenge"] ?? "",
            expiresAt: details["expires_at"] ?? "",
            readablePaths: values("readable_paths"),
            writablePaths: values("writable_paths"),
            allowedDomains: values("allowed_domains"),
            hooks: hookNames(details["hooks"] ?? nested?["hooks"])
        )
    }

    private static func jsonObject(_ raw: String?) -> [String: Any]? {
        guard let raw, let data = raw.data(using: .utf8) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    private static func hookNames(_ value: Any?) -> [String] {
        if let hooks = stringArray(value) { return hooks }
        let objects: [[String: Any]]
        if let raw = value as? [[String: Any]] {
            objects = raw
        } else if let raw = value as? String,
                  let data = raw.data(using: .utf8),
                  let parsed = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] {
            objects = parsed
        } else {
            return []
        }
        return objects.compactMap { hook in
            if let point = hook["point"] as? String { return point }
            return nil
        }
    }

    private static func stringArray(_ value: Any?) -> [String]? {
        if let values = value as? [String] { return values }
        if let raw = value as? String,
           let data = raw.data(using: .utf8),
           let values = try? JSONSerialization.jsonObject(with: data) as? [String] {
            return values
        }
        return nil
    }
}

struct HoldToApproveState: Equatable {
    static let requiredHoldSeconds: TimeInterval = 0.45
    static let reduceMotionCooldownSeconds: TimeInterval = 0.40

    private(set) var progress: Double = 0
    private(set) var isHolding: Bool = false
    private(set) var didTrigger: Bool = false
    var appearedAt: Date = Date()

    mutating func beginHold() {
        guard !didTrigger else { return }
        isHolding = true
    }

    mutating func cancelHold() {
        isHolding = false
        if !didTrigger {
            progress = 0
        }
    }

    mutating func reset(appearedAt: Date = Date()) {
        progress = 0
        isHolding = false
        didTrigger = false
        self.appearedAt = appearedAt
    }

    mutating func advance(dt: TimeInterval) -> Bool {
        guard isHolding, !didTrigger else { return false }
        let clampedDt = min(max(dt, 0.001), 0.1)
        progress = min(1.0, progress + clampedDt / Self.requiredHoldSeconds)
        if progress >= 1.0 {
            didTrigger = true
            isHolding = false
            return true
        }
        return false
    }

    func canClickInReduceMotion(now: Date = Date()) -> Bool {
        !didTrigger && now.timeIntervalSince(appearedAt) >= Self.reduceMotionCooldownSeconds
    }
}

@MainActor
final class HoldToApproveDriver: ObservableObject {
    @Published private(set) var progress: Double = 0
    @Published private(set) var isHolding: Bool = false
    @Published private(set) var cooldownReady: Bool = false

    private var state = HoldToApproveState()
    private let displayLink = DisplayLinkDriver()
    nonisolated(unsafe) private var cooldownTimer: Timer?
    var onApprove: (() -> Void)?

    func reset() {
        displayLink.stop()
        cooldownTimer?.invalidate()
        cooldownTimer = nil
        state.reset(appearedAt: Date())
        progress = 0
        isHolding = false
        cooldownReady = false

        let timer = Timer(timeInterval: HoldToApproveState.reduceMotionCooldownSeconds, repeats: false) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.cooldownReady = true
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        cooldownTimer = timer
    }

    func beginHold() {
        guard !state.isHolding, !state.didTrigger else { return }
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            if state.canClickInReduceMotion() {
                triggerApprove()
            }
            return
        }
        state.beginHold()
        isHolding = true
        displayLink.start { [weak self] dt in
            self?.tick(dt: dt)
        }
    }

    func endHold() {
        guard state.isHolding || state.progress > 0 else { return }
        displayLink.stop()
        state.cancelHold()
        isHolding = false
        if !state.didTrigger {
            withAnimation(.spring(response: 0.22, dampingFraction: 0.78)) {
                progress = 0
            }
        }
    }

    func triggerInReduceMotion() {
        guard state.canClickInReduceMotion() else { return }
        triggerApprove()
    }

    private func tick(dt: TimeInterval) {
        let completed = state.advance(dt: dt)
        progress = state.progress
        if completed {
            displayLink.stop()
            isHolding = false
            triggerApprove()
        }
    }

    func triggerImmediate() {
        displayLink.stop()
        cooldownTimer?.invalidate()
        cooldownTimer = nil
        isHolding = false
        progress = 1.0
        triggerApprove()
    }

    /// VoiceOver activation replaces the physical 0.45s press, while retaining
    /// the same short cooldown that protects Reduce Motion users from stray taps.
    func triggerAccessibleApproval() {
        guard state.canClickInReduceMotion() else { return }
        triggerApprove()
    }

    private func triggerApprove() {
        NSHapticFeedbackManager.defaultPerformer.perform(.levelChange, performanceTime: .now)
        let action = onApprove
        onApprove = nil
        action?()
    }

    deinit {
        cooldownTimer?.invalidate()
    }
}

enum ApprovalDetailOrder {
    static let order: [String] = [
        "operation", "tool", "path", "target_path", "destination", "url",
        "command", "cmd", "selector", "text", "reason", "risk",
    ]

    static func sortedKeys(_ keys: [String]) -> [String] {
        let filtered = keys.filter { $0 != "preview_image_path" }
        return filtered.sorted { lhs, rhs in
            let li = order.firstIndex(of: lhs) ?? Int.max
            let ri = order.firstIndex(of: rhs) ?? Int.max
            if li != ri { return li < ri }
            return lhs < rhs
        }
    }

    static func requiresHold(
        riskLevel: String,
        toolName: String,
        details: [String: String] = [:]
    ) -> Bool {
        let risk = riskLevel.lowercased()
        let tool = toolName.lowercased()
        if tool == "plugin_install" {
            if let tier = PluginInstallTrustTier(rawValue: details["trust_tier"] ?? "") {
                return tier.requiresHold
            }
        }
        if tool == "skill_install" {
            let scanText = [
                details["risk_flags"] ?? "",
                details["scan_summary"] ?? "",
                details["scan_risk"] ?? "",
            ]
            .joined(separator: " ")
            .lowercased()
            let risky = ["warning", "high", "danger", "critical", "高危", "风险", "需人工复核"]
            if risky.contains(where: { scanText.contains($0) }) {
                return true
            }
        }
        return risk == "high" || risk == "danger" || tool == "browser_act"
    }
}

@MainActor
final class ApprovalQueueModel: ObservableObject {
    @Published private(set) var items: [PendingApprovalItem] = []
    @Published var selectedIndex: Int = 0

    var currentItem: PendingApprovalItem? {
        guard items.indices.contains(selectedIndex) else { return items.first }
        return items[selectedIndex]
    }

    func sync(_ next: [PendingApprovalItem]) {
        let currentId = currentItem?.approvalId
        items = next
        if let currentId, let idx = next.firstIndex(where: { $0.approvalId == currentId }) {
            selectedIndex = idx
        } else {
            selectedIndex = min(selectedIndex, max(0, next.count - 1))
        }
    }

    func remove(approvalId: String) {
        items.removeAll { $0.approvalId == approvalId }
        selectedIndex = min(selectedIndex, max(0, items.count - 1))
    }

    func step(by delta: Int) {
        guard !items.isEmpty else { return }
        selectedIndex = (selectedIndex + delta + items.count) % items.count
    }
}

/// Borderless windows cannot become key by default; the approval surface must
/// own the keyboard so typing never leaks into QuickEntry behind it.
private final class ApprovalWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

@MainActor
final class ApprovalSheetController {
    private var window: NSWindow?
    private var windowLease: WindowLease?
    private weak var brainClient: BrainClient?
    private let windowCoordinator: WindowCoordinator?
    private let queueModel = ApprovalQueueModel()
    private let holdDriver = HoldToApproveDriver()
    private var keyMonitor: Any?

    init(brainClient: BrainClient, windowCoordinator: WindowCoordinator? = nil) {
        self.brainClient = brainClient
        self.windowCoordinator = windowCoordinator
    }

    func syncPending(_ items: [PendingApprovalItem]) {
        queueModel.sync(items)
        if items.isEmpty {
            closeAll()
        } else {
            showOrUpdateWindow()
        }
    }

    func closeWindow(approvalId: String) {
        queueModel.remove(approvalId: approvalId)
        if queueModel.items.isEmpty {
            closeAll()
        } else {
            holdDriver.reset()
        }
    }

    private func closeAll() {
        holdDriver.endHold()
        removeKeyMonitor()
        if let lease = windowLease, let windowCoordinator {
            windowCoordinator.dismiss(lease)
        }
        windowLease = nil
        window?.close()
        window = nil
    }

    private func respond(_ item: PendingApprovalItem, approved: Bool, remember: Bool, answerText: String) {
        brainClient?.respondToApproval(
            approvalId: item.approvalId,
            turnId: item.turnId,
            approved: approved,
            rememberForSession: remember,
            answerText: answerText
        )
        closeWindow(approvalId: item.approvalId)
    }

    private func showOrUpdateWindow() {
        if let window {
            window.makeKeyAndOrderFront(nil)
            if windowCoordinator == nil {
                NSApp.activate(ignoringOtherApps: true)
            }
            return
        }

        windowLease = windowCoordinator?.present(
            WindowRequest(role: .approval, activation: .required)
        )
        holdDriver.reset()
        let rootView = ApprovalQueueView(
            model: queueModel,
            holdDriver: holdDriver,
            onRespond: { [weak self] item, approved, remember, answerText in
                self?.respond(item, approved: approved, remember: remember, answerText: answerText)
            }
        )

        let hosting = NSHostingController(rootView: rootView)
        hosting.view.wantsLayer = true
        hosting.view.layer?.backgroundColor = NSColor.clear.cgColor

        let win = ApprovalWindow(contentViewController: hosting)
        win.title = "启明星 · 操作审批"
        win.styleMask = [.borderless]
        win.isOpaque = false
        win.backgroundColor = .clear
        win.hasShadow = true
        win.level = .floating
        win.isMovableByWindowBackground = true
        win.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        let isPluginInstall = queueModel.currentItem?.toolName == "plugin_install"
        win.setContentSize(NSSize(width: isPluginInstall ? 480 : 440, height: isPluginInstall ? 496 : 404))
        win.center()
        if windowCoordinator == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
        win.makeKeyAndOrderFront(nil)
        self.window = win
        installKeyMonitor()
    }

    func focusIfVisible() {
        guard let window, window.isVisible, !window.isKeyWindow else { return }
        window.makeKeyAndOrderFront(nil)
    }

    private func installKeyMonitor() {
        removeKeyMonitor()
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp, .flagsChanged]) { [weak self] event in
            guard let self, let win = self.window, win.isKeyWindow,
                  let item = self.queueModel.currentItem
            else { return event }

            if event.type == .flagsChanged {
                if !event.modifierFlags.contains(.command), self.holdDriver.isHolding {
                    self.holdDriver.endHold()
                }
                return event
            }

            if event.keyCode == 53, event.type == .keyDown {
                self.respond(item, approved: false, remember: false, answerText: "")
                return nil
            }

            // Never intercept Return in clarification text fields, except swallowing
            // accidental bare Return for approval modals.
            if !item.isClarification && (event.keyCode == 36 || event.keyCode == 76) {
                let hasCommand = event.modifierFlags.contains(.command)
                let needsHold = ApprovalDetailOrder.requiresHold(
                    riskLevel: item.riskLevel,
                    toolName: item.toolName,
                    details: item.details
                )
                if event.type == .keyDown {
                    if hasCommand {
                        if !event.isARepeat {
                            if needsHold {
                                self.holdDriver.beginHold()
                            } else {
                                self.holdDriver.triggerImmediate()
                            }
                        }
                    }
                    // Swallow both bare Return and Cmd+Return so bare Enter
                    // can never accidentally approve a pending action.
                    return nil
                } else if event.type == .keyUp {
                    if needsHold {
                        self.holdDriver.endHold()
                    }
                    return nil
                }
            }

            return event
        }
    }

    private func removeKeyMonitor() {
        if let keyMonitor {
            NSEvent.removeMonitor(keyMonitor)
            self.keyMonitor = nil
        }
    }
}

private struct ApprovalQueueView: View {
    @ObservedObject var model: ApprovalQueueModel
    @ObservedObject var holdDriver: HoldToApproveDriver
    let onRespond: (PendingApprovalItem, Bool, Bool, String) -> Void

    var body: some View {
        if let item = model.currentItem {
            ApprovalModalView(
                item: item,
                queueIndex: model.selectedIndex,
                queueTotal: model.items.count,
                externalHoldDriver: holdDriver,
                onNavigate: { delta in
                    model.step(by: delta)
                    holdDriver.reset()
                },
                onRespond: { approved, remember, answerText in
                    onRespond(item, approved, remember, answerText)
                }
            )
            .id(item.approvalId)
        }
    }
}

struct ApprovalModalView: View {
    let item: PendingApprovalItem
    var queueIndex: Int = 0
    var queueTotal: Int = 1
    var externalHoldDriver: HoldToApproveDriver? = nil
    var onNavigate: ((Int) -> Void)? = nil
    let onRespond: (Bool, Bool, String) -> Void

    @State private var customReply: String = ""
    @State private var rememberChoice: Bool = false
    @StateObject private var fallbackHoldDriver = HoldToApproveDriver()

    private var activeHoldDriver: HoldToApproveDriver {
        externalHoldDriver ?? fallbackHoldDriver
    }

    init(
        item: PendingApprovalItem,
        queueIndex: Int = 0,
        queueTotal: Int = 1,
        externalHoldDriver: HoldToApproveDriver? = nil,
        onNavigate: ((Int) -> Void)? = nil,
        onRespond: @escaping (Bool, Bool, String) -> Void
    ) {
        self.item = item
        self.queueIndex = queueIndex
        self.queueTotal = queueTotal
        self.externalHoldDriver = externalHoldDriver
        self.onNavigate = onNavigate
        self.onRespond = onRespond
    }

    var body: some View {
        ZStack {
            VisualEffectBlur(material: .popover, blendingMode: .behindWindow)

            VStack(alignment: .leading, spacing: 16) {
                header

                Text(item.summary)
                    .font(.system(size: 14))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)

                if item.isClarification {
                    clarificationBody
                } else {
                    detailsCard
                    rememberRow
                    Divider().opacity(0.55)
                    actionButtons
                        .layoutPriority(1)
                }
            }
            .padding(20)
        }
        .frame(width: item.toolName == "plugin_install" ? 480 : 440)
        .clipShape(RoundedRectangle(cornerRadius: QMXTheme.approvalRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.approvalRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
        .onAppear {
            if externalHoldDriver == nil {
                fallbackHoldDriver.reset()
            }
            activeHoldDriver.onApprove = {
                onRespond(true, rememberChoice, "")
            }
        }
        .onChange(of: rememberChoice) { _ in
            activeHoldDriver.onApprove = {
                onRespond(true, rememberChoice, "")
            }
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 11) {
            Image(systemName: item.isClarification ? "questionmark.circle.fill" : "shield.lefthalf.filled")
                .font(.system(size: 18, weight: .medium))
                .foregroundStyle(item.isClarification ? QMXTheme.accent : QMXTheme.warning)

            VStack(alignment: .leading, spacing: 3) {
                Text(humanTitle)
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(sourceText)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
            }

            Spacer()

            if queueTotal > 1 {
                HStack(spacing: 4) {
                    Button {
                        onNavigate?(-1)
                    } label: {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 10, weight: .semibold))
                            .frame(width: 18, height: 20)
                    }
                    .buttonStyle(.plain)

                    Text("\(queueIndex + 1) / \(queueTotal)")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .monospacedDigit()

                    Button {
                        onNavigate?(1)
                    } label: {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .frame(width: 18, height: 20)
                    }
                    .buttonStyle(.plain)
                }
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.horizontal, 6)
                .frame(height: 22)
                .background(Capsule().fill(QMXTheme.surfaceRaised))
                .overlay(Capsule().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
            }
        }
    }

    private var detailsCard: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 7) {
                if let rawPath = item.details["preview_image_path"],
                   !rawPath.isEmpty,
                   let image = NSImage(contentsOfFile: rawPath) {
                    Image(nsImage: image)
                        .resizable()
                        .scaledToFit()
                        .frame(maxHeight: 120)
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                }
                if item.toolName == "plugin_install", let scan = PluginInstallScan.parse(details: item.details) {
                    pluginInstallScanCard(scan)
                }
                if item.toolName == "skill_install" {
                    skillInstallScanCard
                }
                ForEach(
                    ApprovalDetailOrder.sortedKeys(Array(item.details.keys)).filter {
                        $0 != "allow_remember"
                            && (item.toolName != "skill_install"
                                || !["scan_summary", "risk_flags", "source_tier", "writable_paths"]
                                    .contains($0))
                            && (item.toolName != "plugin_install"
                                || !["plugin_id", "staging_id", "pkg_sha256", "trust_tier", "host_version",
                                     "permissions", "challenge", "expires_at", "readable_paths", "writable_paths",
                                     "allowed_domains", "hooks"].contains($0))
                    },
                    id: \.self
                ) { key in
                    HStack(alignment: .top, spacing: 10) {
                        Text(humanKey(key))
                            .font(.system(size: 12, weight: .medium, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 92, alignment: .leading)
                        Text(displayValue(key, item.details[key] ?? ""))
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .textSelection(.enabled)
                        Spacer(minLength: 0)
                    }
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .frame(
            minHeight: item.toolName == "plugin_install" ? 180 : 100,
            maxHeight: item.toolName == "plugin_install" ? 272 : 176
        )
        .clipShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    private var scanStatus: (color: Color, label: String) {
        let text = [
            item.details["risk_flags"] ?? "",
            item.details["scan_summary"] ?? "",
            item.details["scan_risk"] ?? "",
        ]
        .joined(separator: " ")
        .lowercased()
        let blocking = ["danger", "critical", "blocked", "高危", "高风险", "拦截", "禁止"]
        let review = ["warning", "high", "风险", "需人工复核", "复核"]
        if blocking.contains(where: { text.contains($0) }) {
            return (QMXTheme.danger, "高危拦截")
        }
        if review.contains(where: { text.contains($0) }) {
            return (QMXTheme.warning, "需人工复核")
        }
        return (QMXTheme.success, "安全检查通过")
    }

    private func pluginInstallScanCard(_ scan: PluginInstallScan) -> some View {
        PluginInstallScanCard(scan: scan)
    }

    private var skillInstallScanCard: some View {
        let status = scanStatus
        let summary = item.details["scan_summary"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        let tier = item.details["source_tier"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let writable = item.details["writable_paths"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Circle()
                    .fill(status.color)
                    .frame(width: 7, height: 7)
                Text("安全检查")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer(minLength: 0)
                Text(status.label)
                    .font(QMXTypography.label)
                    .foregroundStyle(status.color)
            }
            Text(
                summary?.isEmpty == false
                    ? summary!
                    : "已完成安全风险检查，安装前请确认来源与权限。"
            )
            .font(.system(size: 12))
            .foregroundStyle(QMXTheme.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Text("来源 \(tier.isEmpty ? "未声明" : tier)")
                Text("权限 \(writable.isEmpty ? "未声明额外写权限" : writable)")
            }
            .font(.system(size: 12, design: .monospaced))
            .foregroundStyle(QMXTheme.textTertiary)
            .lineLimit(1)
        }
        .padding(9)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(status.color.opacity(0.08))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(status.color.opacity(0.28), lineWidth: 0.5)
        )
    }

    @ViewBuilder
    private var rememberRow: some View {
        if item.allowRemember {
            Toggle("允许本次相同操作", isOn: $rememberChoice)
                .font(QMXTypography.caption)
                .toggleStyle(.checkbox)
                .foregroundStyle(QMXTheme.textSecondary)
                .help("相同工具与参数会自动通过；换参数会重新确认")
        }
    }

    private var actionButtons: some View {
        let needsHold = ApprovalDetailOrder.requiresHold(
            riskLevel: item.riskLevel,
            toolName: item.toolName,
            details: item.details
        )
        return HStack(spacing: 10) {
            ApprovalButton(title: "拒绝 Esc", isPrimary: false, haptic: .generic) {
                onRespond(false, false, "")
            }

            Spacer()

            if needsHold {
                HoldToApproveButton(driver: activeHoldDriver)
            } else {
                ApprovalButton(title: "允许 ⌘↩", isPrimary: true, haptic: .levelChange) {
                    activeHoldDriver.triggerImmediate()
                }
            }
        }
    }

    @ViewBuilder
    private var clarificationBody: some View {
        if !item.options.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(item.options, id: \.self) { option in
                    Button {
                        onRespond(true, false, option)
                    } label: {
                        Text(option)
                            .font(.system(size: 13))
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(QMXTheme.surfaceRaised)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                            )
                    }
                    .buttonStyle(.plain)
                }
            }
        }

        HStack(spacing: 8) {
            TextField("输入答复", text: $customReply)
                .textFieldStyle(.roundedBorder)

            ApprovalButton(title: "发送", isPrimary: true, haptic: .generic) {
                let answer = customReply.trimmingCharacters(in: .whitespacesAndNewlines)
                if !answer.isEmpty {
                    onRespond(true, false, answer)
                }
            }
            .disabled(customReply.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

            ApprovalButton(title: "取消", isPrimary: false, haptic: .generic) {
                onRespond(false, false, "")
            }
        }
    }

    private var humanTitle: String {
        if item.isClarification { return "需要你的确认" }
        switch item.toolName {
        case "macos_notes_create": return "允许写入 Apple 备忘录？"
        case "macos_notes_search": return "允许读取 Apple 备忘录？"
        case "macos_calendar_create": return "允许创建日历日程？"
        case "macos_calendar_list": return "允许读取日历日程？"
        case "macos_reminders_create": return "允许创建提醒事项？"
        case "macos_reminders_list": return "允许读取提醒事项？"
        case "macos_mail_search": return "允许读取邮件？"
        case "macos_mail_draft": return "允许创建邮件草稿？"
        case "macos_browser_tabs": return "允许读取浏览器标签页？"
        case "browser_open": return "允许接入浏览器？"
        case "browser_act": return "允许执行网页高危操作？"
        case "wiki_compile": return "允许更新本地知识库主题页？"
        case "journal_append": return "允许写入今日知识库日记？"
        case "python_sandbox": return "允许在安全环境中运行数据分析？"
        case "screen_understand": return "允许读取当前屏幕并理解画面内容？"
        case "skill_install": return "允许安装外部领域技能？"
        case "plugin_install": return "允许安装此插件？"
        case "skill_manage": return "允许修改或卸载技能配置？"
        default: return "允许执行这项操作？"
        }
    }

    private var sourceText: String {
        if item.isClarification { return "启明星需要补充一点信息" }
        if item.toolName.hasPrefix("macos_") { return "来自 macOS 应用联动" }
        if item.toolName.hasPrefix("mcp") { return "来自外部扩展工具" }
        switch item.toolName {
        case "wiki_compile", "journal_append": return "来自启明星知识库"
        case "python_sandbox": return "来自本地数据分析"
        case "screen_understand": return "来自当前对话的主动看屏"
        case "skill_install": return "来自外部技能扩展"
        case "plugin_install": return "来自插件扩展 · 提交前请核对扫描结果"
        case "skill_manage": return "来自启明星技能管理"
        default: return "来自启明星"
        }
    }

    private func displayValue(_ key: String, _ value: String) -> String {
        if key == "browser_mode" {
            if value == "live" { return "使用你的浏览器" }
            if value == "isolated" { return "使用独立隐私浏览器" }
        }
        return value
    }

    private func humanKey(_ key: String) -> String {
        switch key {
        case "app": return "应用"
        case "folder": return "文件夹"
        case "title": return "标题"
        case "body_preview": return "正文预览"
        case "to": return "收件人"
        case "cc": return "抄送"
        case "subject": return "主题"
        case "start": return "开始"
        case "end": return "结束"
        case "calendar_name": return "日历"
        case "list_name": return "列表"
        case "browser_mode": return "浏览器模式"
        case "allowed_domains": return "授权网站"
        case "target_url": return "目标网址"
        case "target": return "目标操作"
        case "tab_hint": return "标签页"
        case "preview_image_path": return "页面截图"
        case "reason": return "原因"
        case "instruction": return "需要你做什么"
        case "topic_path": return "主题页"
        case "source_tier": return "来源可信度"
        case "scan_summary": return "安全检查"
        case "risk_flags": return "风险提醒"
        case "writable_paths": return "可写目录"
        case "use_seatbelt": return "安全隔离"
        case "scope": return "读取范围"
        case "purpose": return "用途"
        case "focus": return "观察重点"
        default: return key.replacingOccurrences(of: "_", with: " ")
        }
    }
}

struct PluginInstallScanCard: View {
    let scan: PluginInstallScan

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 7) {
                Image(systemName: "shippingbox.fill")
                    .foregroundStyle(QMXTheme.accent)
                Text(scan.pluginId)
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 0)
                Text(scan.tierLabel)
                    .font(QMXTypography.label)
                    .foregroundStyle(scan.trustTier.requiresHold ? QMXTheme.warning : QMXTheme.success)
            }
            Text("安装前请核对信任等级、文件权限、外联域名与 Hook。确认后服务端将消费一次性挑战并锁定整包 SHA-256。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            row("包指纹", scan.digest.isEmpty ? "未提供" : scan.digest, monospaced: true)
            if !scan.stagingId.isEmpty { row("暂存标识", scan.stagingId, monospaced: true) }
            if !scan.hostVersion.isEmpty { row("宿主版本", scan.hostVersion) }
            row("可读目录", scan.readablePaths.isEmpty ? "未声明额外读取权限" : scan.readablePaths.joined(separator: "\n"))
            row("可写目录", scan.writablePaths.isEmpty ? "未声明额外写入权限" : scan.writablePaths.joined(separator: "\n"))
            row("外联域名", scan.allowedDomains.isEmpty ? "禁止外联" : scan.allowedDomains.joined(separator: "\n"))
            row("Hooks", scan.hooks.isEmpty ? "无" : scan.hooks.joined(separator: "\n"))
            if !scan.expiresAt.isEmpty { row("挑战有效期", scan.expiresAt, monospaced: true) }
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(QMXTheme.accentSoft.opacity(0.45))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.5)
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("插件安装扫描：\(scan.pluginId)，\(scan.tierLabel)")
    }

    private func row(_ title: String, _ value: String, monospaced: Bool = false) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(title)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: 64, alignment: .leading)
            Text(value)
                .font(monospaced ? QMXTypography.monoLabel : QMXTypography.label)
                .foregroundStyle(QMXTheme.textPrimary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
    }
}

/// Reusable Settings-pane approval for a prepared package. The server remains
/// authoritative for the challenge, digest, permissions and one-time commit.
struct PluginInstallApprovalView: View {
    let scan: PluginInstallScan
    var isBusy: Bool = false
    var errorMessage: String = ""
    let onApprove: () -> Void
    let onCancel: () -> Void

    @StateObject private var holdDriver = HoldToApproveDriver()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("确认安装 \(scan.pluginId)")
                .font(QMXTypography.sectionTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
            ScrollView {
                PluginInstallScanCard(scan: scan)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(minHeight: 180, maxHeight: 320)
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            if !errorMessage.isEmpty {
                Text(errorMessage)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Divider().opacity(0.55)
            HStack(spacing: 10) {
                ApprovalButton(title: "拒绝 Esc", isPrimary: false, haptic: .generic, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                    .disabled(isBusy)
                Spacer()
                if scan.trustTier.requiresHold {
                    HoldToApproveButton(driver: holdDriver)
                        .disabled(isBusy)
                } else {
                    ApprovalButton(title: "安装", isPrimary: true, haptic: .levelChange) {
                        holdDriver.triggerImmediate()
                    }
                    .disabled(isBusy)
                }
            }
            .layoutPriority(1)
        }
        .padding(16)
        .frame(width: 480)
        .onAppear {
            holdDriver.reset()
            holdDriver.onApprove = { if !isBusy { onApprove() } }
        }
        .onChange(of: isBusy) { busy in
            holdDriver.onApprove = { if !busy { onApprove() } }
        }
    }
}

private struct HoldToApproveButton: View {
    @ObservedObject var driver: HoldToApproveDriver
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var pressed = false

    var body: some View {
        let fillFraction = reduceMotion ? (driver.cooldownReady ? 1.0 : 0.35) : driver.progress
        let label = reduceMotion ? "允许高危操作" : "长按允许"

        ZStack {
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.primaryFill.opacity(0.84))

            GeometryReader { geo in
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.primaryFill)
                    .frame(width: max(0, geo.size.width * fillFraction))
            }
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))

            HStack(spacing: 6) {
                Text(label)
                    .font(QMXTypography.cardTitle)
            }
            .foregroundStyle(QMXTheme.primaryText)
            .padding(.horizontal, 18)
        }
        .frame(minWidth: 136)
        .frame(height: 34)
        .fixedSize(horizontal: true, vertical: true)
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        .scaleEffect(reduceMotion ? 1.0 : (driver.isHolding ? 0.97 : 1.0))
        .animation(.easeOut(duration: 0.12), value: driver.isHolding)
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { _ in
                    guard !pressed else { return }
                    pressed = true
                    if reduceMotion {
                        driver.triggerInReduceMotion()
                    } else {
                        driver.beginHold()
                    }
                }
                .onEnded { _ in
                    pressed = false
                    if !reduceMotion {
                        driver.endHold()
                    }
                }
        )
        .opacity(reduceMotion && !driver.cooldownReady ? 0.65 : 1.0)
        .accessibilityLabel(reduceMotion ? "允许高危操作" : "长按允许")
        .accessibilityHint(reduceMotion || driver.cooldownReady
            ? "双击确认；键盘可使用 Command 加 Return"
            : "请稍候片刻后双击确认；键盘可按住 Command 加 Return 0.45 秒")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction(.default) {
            if reduceMotion {
                driver.triggerInReduceMotion()
            } else {
                driver.triggerAccessibleApproval()
            }
        }
        .accessibilityIdentifier("approval.holdToApprove")
        .help("长按 0.45 秒以确认高危操作；Reduce Motion 或 VoiceOver 可双击确认")
    }
}

private struct ApprovalButton: View {
    let title: String
    let isPrimary: Bool
    let haptic: NSHapticFeedbackManager.FeedbackPattern
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(isPrimary ? QMXTheme.primaryText : QMXTheme.textPrimary)
                .frame(minWidth: 104)
                .padding(.vertical, 8)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(isPrimary ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(isPrimary ? .clear : QMXTheme.borderSubtle, lineWidth: 0.75)
                )
        }
        .buttonStyle(TactileButtonStyle(haptic: haptic))
        .tint(QMXTheme.accent)
    }
}
