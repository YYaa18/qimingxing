import AppKit
import SwiftUI

struct ConnectorsSettingsPane: View {
    @ObservedObject var brainClient: BrainClient

    @State private var selectedTab: Int = 0
    @State private var connectors: [ConnectorCatalogItem] = []
    @State private var recipes: [TriggerRecipeItem] = []
    @State private var rules: [TriggerRuleItem] = []
    @State private var allowSendersDrafts: [String: String] = [:]
    @State private var expandedRuleId: String? = nil
    @State private var ruleEvents: [String: [TriggerAuditEventItem]] = [:]
    @State private var isLoading: Bool = false
    @State private var mutatingId: String? = nil
    @State private var feedbackMessage: String = ""
    @State private var feedbackIsError: Bool = false
    @State private var revealedWebhookSecret: (recipeTitle: String, secret: String)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            HStack(alignment: .center, spacing: QMXSpacing.ms) {
                QMXSegmentedControl(
                    options: [
                        (value: 0, title: "连接器目录 (\(connectors.count))"),
                        (value: 1, title: "快捷模板 (\(recipes.count))"),
                        (value: 2, title: "自动化规则 (\(rules.count))"),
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

            if let secretInfo = revealedWebhookSecret {
                webhookSecretBanner(title: secretInfo.recipeTitle, secret: secretInfo.secret)
            }

            if isLoading && connectors.isEmpty && recipes.isEmpty && rules.isEmpty {
                QMXPageStateView(
                    style: .loading,
                    title: "正在加载连接器、模板与自动化规则…"
                )
            } else if selectedTab == 0 {
                connectorsList
            } else if selectedTab == 1 {
                recipesList
            } else {
                rulesList
            }
        }
        .task {
            await reloadAll()
        }
    }

    private func webhookSecretBanner(title: String, secret: String) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(spacing: QMXSpacing.sm) {
                Image(systemName: "key.fill")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(QMXTheme.warning)
                Text("Webhook 验签密钥（仅展示一次）· \(title)")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer(minLength: QMXSpacing.sm)
                Button("复制密钥") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(secret, forType: .string)
                    feedbackIsError = false
                    feedbackMessage = "已复制 Webhook 验签密钥到剪贴板"
                }
                .buttonStyle(.qmxSecondary)
                Button("已保存，关闭") {
                    revealedWebhookSecret = nil
                }
                .buttonStyle(.qmxSecondary)
            }
            Text(secret)
                .font(QMXTypography.monoLabel)
                .foregroundStyle(QMXTheme.textPrimary)
                .textSelection(.enabled)
                .padding(QMXSpacing.sm)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius)
                        .fill(QMXTheme.surfaceRaised)
                )
            Text("请妥善保存该 HMAC-SHA256 密钥用于配置外部回调签名；关闭后无法再次查看明文。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
        }
        .padding(QMXSpacing.md)
        .qmxCard()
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
        let healthColor: Color = {
            switch item.healthStatus {
            case "ready": return QMXTheme.success
            case "needs_auth": return QMXTheme.warning
            case "error": return QMXTheme.danger
            default: return QMXTheme.textTertiary
            }
        }()

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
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
                        Text(item.healthLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(healthColor)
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
                    if !item.lastError.isEmpty {
                        Text(item.lastError)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.danger)
                            .lineLimit(2)
                    }
                }

                Spacer(minLength: QMXSpacing.sm)

                if item.requiresOAuth {
                    Button(item.hasOAuthToken ? "重新授权" : "OAuth 授权") {
                        Task {
                            mutatingId = item.connectorId
                            let outcome = await brainClient.authorizeConnector(connectorId: item.connectorId)
                            mutatingId = nil
                            feedbackIsError = !outcome.ok
                            feedbackMessage = outcome.message
                            if outcome.ok,
                               !outcome.authUrl.isEmpty,
                               let target = URL(string: outcome.authUrl),
                               let scheme = target.scheme?.lowercased(),
                               scheme == "http" || scheme == "https" {
                                NSWorkspace.shared.open(target)
                            }
                            await reloadAll()
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(mutatingId != nil)
                }

                Toggle(
                    "",
                    isOn: Binding(
                        get: { item.enabled },
                        set: { newVal in
                            Task {
                                mutatingId = item.connectorId
                                let (ok, msg) = await brainClient.toggleConnector(
                                    connectorId: item.connectorId,
                                    enabled: newVal
                                )
                                mutatingId = nil
                                feedbackIsError = !ok
                                feedbackMessage = msg
                                await reloadAll()
                            }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
                .disabled(mutatingId != nil)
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

    private var recipesList: some View {
        Group {
            if recipes.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "暂无内置快捷模板",
                    message: "请确认本地 Brain 服务已升级至包含 M2-C 模板路由的版本。"
                )
            } else {
                VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                    ForEach(recipes) { recipe in
                        recipeCard(recipe)
                    }
                }
            }
        }
    }

    private func recipeCard(_ recipe: TriggerRecipeItem) -> some View {
        let draftBinding = Binding<String>(
            get: { allowSendersDrafts[recipe.recipeId] ?? "" },
            set: { allowSendersDrafts[recipe.recipeId] = $0 }
        )
        let parsedSenders = TriggerRecipeItem.parseAllowSendersInput(draftBinding.wrappedValue)
        let needsSendersInput = recipe.requiresAllowSenders && !recipe.installed
        let canEnable = !needsSendersInput || !parsedSenders.isEmpty
        let statusColor: Color = {
            if recipe.enabled { return QMXTheme.success }
            if recipe.installed { return QMXTheme.warning }
            return QMXTheme.textTertiary
        }()

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .top, spacing: QMXSpacing.sm) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(recipe.title)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(recipe.statusLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(statusColor)
                        Text(recipe.trustTierBadge)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, QMXSpacing.sm)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(QMXTheme.surfaceRaised))
                    }
                    Text(recipe.description)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("\(recipe.connectorId) / \(recipe.eventType) → \(recipe.actionLabel)")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                Spacer(minLength: QMXSpacing.sm)

                if recipe.enabled {
                    Button("查看规则") {
                        selectedTab = 2
                    }
                    .buttonStyle(.qmxSecondary)
                } else {
                    Button(recipe.installed ? "恢复启用" : "一键启用") {
                        Task {
                            mutatingId = recipe.recipeId
                            var params: [String: Any] = [:]
                            if needsSendersInput {
                                params["allow_senders"] = parsedSenders
                            }
                            let outcome = await brainClient.enableTriggerRecipe(
                                recipeId: recipe.recipeId,
                                params: params
                            )
                            mutatingId = nil
                            feedbackIsError = !outcome.ok
                            feedbackMessage = outcome.message
                            if outcome.ok, let secret = outcome.webhookSecret, !secret.isEmpty {
                                revealedWebhookSecret = (recipe.title, secret)
                            }
                            await reloadAll()
                        }
                    }
                    .buttonStyle(QMXButtonStyle(variant: .prominent))
                    .disabled(mutatingId != nil || !canEnable)
                }
            }

            if needsSendersInput {
                VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                    TextField(
                        "必填：输入允许触发的发件人或域名（逗号分隔，如 @vip.com, boss@company.com）",
                        text: draftBinding
                    )
                    .textFieldStyle(.plain)
                    .font(QMXTypography.caption)
                    .padding(.horizontal, QMXSpacing.sm)
                    .padding(.vertical, 6)
                    .qmxField()
                    Text("安全限制（fail-closed）：邮件触发 Worker 必须配置发件人白名单，否则无法启用。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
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
                    message: "可在「快捷模板」一键启用预置场景，或在快速提问中通过 trigger_manage 创建。"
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
                        mutatingId = rule.triggerId
                        let next = rule.status == "active" ? "paused" : "active"
                        let (ok, msg) = await brainClient.updateTriggerStatus(
                            triggerId: rule.triggerId,
                            status: next
                        )
                        mutatingId = nil
                        feedbackIsError = !ok
                        feedbackMessage = msg
                        await reloadAll()
                    }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(mutatingId != nil)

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
                        mutatingId = rule.triggerId
                        let (ok, msg) = await brainClient.deleteTriggerRule(
                            triggerId: rule.triggerId
                        )
                        mutatingId = nil
                        feedbackIsError = !ok
                        feedbackMessage = msg
                        await reloadAll()
                    }
                }
                .buttonStyle(.qmxDestructive)
                .disabled(mutatingId != nil)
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
        async let fetchedRecipes = brainClient.fetchTriggerRecipes()
        async let fetchedRules = brainClient.fetchTriggerRules()
        connectors = await fetchedConnectors
        recipes = await fetchedRecipes
        rules = await fetchedRules
        isLoading = false
    }
}
