import SwiftUI

struct ConnectorsSettingsPane: View {
    @ObservedObject var brainClient: BrainClient

    @State private var selectedTab: Int = 0
    @State private var connectors: [ConnectorCatalogItem] = []
    @State private var rules: [TriggerRuleItem] = []
    @State private var expandedRuleId: String? = nil
    @State private var ruleEvents: [String: [TriggerAuditEventItem]] = [:]
    @State private var isLoading: Bool = false
    @State private var feedbackMessage: String = ""
    @State private var feedbackIsError: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            HStack(alignment: .center, spacing: QMXSpacing.ms) {
                QMXSegmentedControl(
                    options: [
                        (value: 0, title: "连接器目录 (\(connectors.count))"),
                        (value: 1, title: "自动化规则 (\(rules.count))"),
                    ],
                    selection: $selectedTab
                )
                Spacer(minLength: QMXSpacing.sm)
                Button("刷新") {
                    Task { await reloadAll() }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isLoading)
            }

            if !feedbackMessage.isEmpty {
                QMXInlineStatusBanner(
                    message: feedbackMessage,
                    isError: feedbackIsError,
                    onDismiss: { feedbackMessage = "" }
                )
            }

            if isLoading && connectors.isEmpty && rules.isEmpty {
                QMXPageStateView(
                    style: .loading,
                    title: "正在加载连接器与自动化规则…"
                )
            } else if selectedTab == 0 {
                connectorsList
            } else {
                rulesList
            }
        }
        .task {
            await reloadAll()
        }
    }

    private var connectorsList: some View {
        Group {
            if connectors.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "暂无可用连接器",
                    message: "请确认本地 Brain 服务已启动并完成初始化。"
                )
            } else {
                VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                    ForEach(connectors) { item in
                        connectorCard(item)
                    }
                }
            }
        }
    }

    private func connectorCard(_ item: ConnectorCatalogItem) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                Image(systemName: item.categoryIcon)
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(item.enabled ? QMXTheme.accent : QMXTheme.textTertiary)
                    .frame(width: 24, height: 24)

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(item.displayName)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(item.authLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, QMXSpacing.sm)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(QMXTheme.surfaceRaised))
                    }
                    Text(item.description)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                Spacer(minLength: QMXSpacing.sm)

                Toggle(
                    "",
                    isOn: Binding(
                        get: { item.enabled },
                        set: { newVal in
                            Task {
                                let (ok, msg) = await brainClient.toggleConnector(
                                    connectorId: item.connectorId,
                                    enabled: newVal
                                )
                                feedbackIsError = !ok
                                feedbackMessage = msg
                                await reloadAll()
                            }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
            }

            if !item.eventTypes.isEmpty || item.toolCount > 0 {
                HStack(spacing: QMXSpacing.ms) {
                    if !item.eventTypes.isEmpty {
                        Text("事件源：\(item.eventTypes.joined(separator: " · "))")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                    Spacer(minLength: QMXSpacing.xs)
                    if item.toolCount > 0 {
                        Text("\(item.toolCount) 项工具")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                    }
                }
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard()
    }

    private var rulesList: some View {
        Group {
            if rules.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "尚未创建自动化规则",
                    message: "在快速提问中直接告诉启明星“监听桌面收件箱新文件并提醒我”即可通过 trigger_manage 创建。"
                )
            } else {
                VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                    ForEach(rules) { rule in
                        ruleCard(rule)
                    }
                }
            }
        }
    }

    private func ruleCard(_ rule: TriggerRuleItem) -> some View {
        let isExpanded = expandedRuleId == rule.triggerId
        let statusColor: Color = {
            switch rule.status {
            case "active": return QMXTheme.success
            case "tripped": return QMXTheme.danger
            default: return QMXTheme.warning
            }
        }()

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 7, height: 7)

                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(rule.name)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(rule.statusLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(statusColor)
                    }
                    Text("\(rule.connectorId) / \(rule.eventType) → \(rule.actionLabel) · 冷却 \(rule.cooldownSec)s")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                Spacer(minLength: QMXSpacing.sm)

                Button(rule.status == "active" ? "暂停" : "恢复") {
                    Task {
                        let next = rule.status == "active" ? "paused" : "active"
                        let (ok, msg) = await brainClient.updateTriggerStatus(
                            triggerId: rule.triggerId,
                            status: next
                        )
                        feedbackIsError = !ok
                        feedbackMessage = msg
                        await reloadAll()
                    }
                }
                .buttonStyle(.qmxSecondary)

                Button(isExpanded ? "收起日志" : "日志") {
                    if isExpanded {
                        expandedRuleId = nil
                    } else {
                        expandedRuleId = rule.triggerId
                        Task {
                            ruleEvents[rule.triggerId] = await brainClient.fetchTriggerEvents(
                                triggerId: rule.triggerId,
                                limit: 10
                            )
                        }
                    }
                }
                .buttonStyle(.qmxSecondary)

                Button("删除") {
                    Task {
                        let (ok, msg) = await brainClient.deleteTriggerRule(
                            triggerId: rule.triggerId
                        )
                        feedbackIsError = !ok
                        feedbackMessage = msg
                        await reloadAll()
                    }
                }
                .buttonStyle(.qmxDestructive)
            }

            if rule.consecutiveRejections > 0 {
                Text("连续审批被拒 \(rule.consecutiveRejections)/3 次（达 3 次自动熔断暂停）")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.warning)
                    .monospacedDigit()
            }

            if isExpanded {
                Divider().opacity(0.6)
                let events = ruleEvents[rule.triggerId] ?? []
                if events.isEmpty {
                    Text("暂无触发审计记录。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.vertical, QMXSpacing.xs)
                } else {
                    VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                        ForEach(events) { ev in
                            HStack(spacing: QMXSpacing.sm) {
                                Text(ev.decision)
                                    .font(QMXTypography.monoLabel)
                                    .foregroundStyle(
                                        ev.decision == "dispatched"
                                            ? QMXTheme.success
                                            : (ev.decision == "blocked" ? QMXTheme.danger : QMXTheme.textSecondary)
                                    )
                                Text(ev.reason.isEmpty ? ev.trustTier : ev.reason)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .lineLimit(1)
                                Spacer(minLength: QMXSpacing.xs)
                                if !ev.linkedTaskId.isEmpty {
                                    Text(ev.linkedTaskId)
                                        .font(QMXTypography.monoLabel)
                                        .foregroundStyle(QMXTheme.textTertiary)
                                }
                            }
                        }
                    }
                    .padding(.top, QMXSpacing.xs)
                }
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard()
    }

    @MainActor
    private func reloadAll() async {
        guard !QMXTheme.isHeadlessDump else { return }
        isLoading = true
        async let fetchedConnectors = brainClient.fetchConnectors()
        async let fetchedRules = brainClient.fetchTriggerRules()
        connectors = await fetchedConnectors
        rules = await fetchedRules
        isLoading = false
    }
}
