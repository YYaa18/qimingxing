import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct PluginsSettingsPane: View {
    @ObservedObject var brainClient: BrainClient
    var onPrepareInstall: ((PluginPreparation) -> Void)? = nil
    var onCommitInstall: ((PluginPreparation) -> Void)? = nil
    var refreshTrigger: Int = 0

    @State private var plugins: [PluginListItem] = []
    @State private var isLoading = false
    @State private var loadError: PluginAPIError?
    @State private var actionError: PluginAPIError?
    @State private var feedbackMessage = ""
    @State private var busyPluginId: String?
    @State private var expandedPluginId: String?
    @State private var draft: PluginConfigFormDraft?
    @State private var isInstalling = false
    @State private var uninstallTarget: PluginListItem?

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("插件")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("安装、配置与管理本地插件；更改会热生效，无需重启。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                Spacer(minLength: QMXSpacing.sm)
                Button("刷新") { Task { await reloadPlugins() } }
                    .buttonStyle(.qmxSecondary)
                    .disabled(isLoading || busyPluginId != nil || isInstalling)
                Button("安装插件…") { choosePluginPackage() }
                    .buttonStyle(.qmxProminent)
                    .disabled(isInstalling)
            }

            if let actionError {
                conflictBanner(actionError)
            }
            if !feedbackMessage.isEmpty {
                QMXInlineStatusBanner(message: feedbackMessage, isError: false) {
                    feedbackMessage = ""
                }
            }
            if plugins.contains(where: \.isQuarantined) {
                QMXInlineStatusBanner(
                    message: "有插件因完整性校验失败被隔离，其能力已撤销。可重载验证或回滚到上一代。",
                    isError: true
                ) { }
            } else if plugins.contains(where: \.isDegraded) {
                QMXInlineStatusBanner(
                    message: "有插件运行异常并被降级；可重载以重新校验并恢复。",
                    isError: true
                ) { }
            }

            if isLoading && plugins.isEmpty {
                QMXPageStateView(style: .loading, title: "正在加载插件…")
            } else if let loadError, plugins.isEmpty {
                QMXPageStateView(
                    style: .error,
                    title: "无法加载插件",
                    message: loadError.message,
                    actionTitle: "重试"
                ) {
                    Task { await reloadPlugins() }
                }
            } else if plugins.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "尚未安装插件",
                    message: "选择本地插件目录或 .zip 安装包。安装前会校验来源、权限、完整性与安全风险。",
                    actionTitle: "安装插件…"
                ) {
                    choosePluginPackage()
                }
            } else {
                ForEach(plugins) { plugin in
                    pluginCard(plugin)
                }
            }
        }
        .task { await reloadPlugins() }
        .onChange(of: refreshTrigger) { _ in Task { await reloadPlugins() } }
        .alert("卸载这个插件？", isPresented: uninstallBinding) {
            Button("卸载", role: .destructive) {
                if let plugin = uninstallTarget { Task { await uninstall(plugin) } }
            }
            Button("取消", role: .cancel) { uninstallTarget = nil }
        } message: {
            Text("会撤销插件能力、删除已存储密钥并移除本地插件文件。此操作无法撤销。")
        }
    }

    private var uninstallBinding: Binding<Bool> {
        Binding(get: { uninstallTarget != nil }, set: { if !$0 { uninstallTarget = nil } })
    }

    @ViewBuilder
    private func conflictBanner(_ error: PluginAPIError) -> some View {
        QMXInlineStatusBanner(
            message: error.isConflict
                ? "插件配置已被其他窗口更新（版本冲突）。请刷新后基于最新版本重新编辑；当前更改未覆盖远端。\(error.message)"
                : error.message,
            isError: true
        ) {
            actionError = nil
        }
        if error.isConflict {
            Button("刷新最新版本") { Task { await reloadPlugins() } }
                .buttonStyle(.qmxSecondary)
        }
    }

    private func pluginCard(_ plugin: PluginListItem) -> some View {
        let expanded = expandedPluginId == plugin.pluginId
        let busy = busyPluginId == plugin.pluginId
        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                Image(systemName: "puzzlepiece.extension")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(plugin.isActive ? QMXTheme.accent : QMXTheme.textTertiary)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(plugin.displayName)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(plugin.trustTierLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        Text(plugin.statusLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(statusColor(plugin))
                    }
                    HStack(spacing: QMXSpacing.sm) {
                        Text(plugin.pluginId)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                        if !plugin.version.isEmpty { Text("v\(plugin.version)") }
                        if plugin.revision > 0 { Text("版本 \(plugin.revision)") }
                    }
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: QMXSpacing.sm)
                Toggle("", isOn: Binding(
                    get: { plugin.enabled },
                    set: { enabled in Task { await setEnabled(plugin, enabled: enabled) } }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .disabled(busy || plugin.isQuarantined || isInstalling)
                .accessibilityLabel(plugin.enabled ? "停用 \(plugin.displayName)" : "启用 \(plugin.displayName)")
                Button {
                    withAnimation(.easeOut(duration: 0.15)) {
                        expandedPluginId = expanded ? nil : plugin.pluginId
                        draft = nil
                        actionError = nil
                    }
                } label: {
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(expanded ? "收起配置" : "展开配置")
            }

            if plugin.isQuarantined || plugin.isDegraded || !plugin.error.isEmpty {
                Label(
                    plugin.error.isEmpty
                        ? (plugin.isQuarantined ? "完整性校验失败，插件已隔离。" : "插件连续异常，已自动降级。")
                        : plugin.error,
                    systemImage: plugin.isQuarantined ? "exclamationmark.shield.fill" : "exclamationmark.triangle.fill"
                )
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.danger)
                .fixedSize(horizontal: false, vertical: true)
            }

            if expanded {
                Divider().opacity(0.5)
                HStack(spacing: QMXSpacing.sm) {
                    Button("重新加载") { Task { await reload(plugin) } }
                        .buttonStyle(.qmxSecondary)
                        .disabled(busy)
                    Button("回滚上一代") { Task { await rollback(plugin) } }
                        .buttonStyle(.qmxSecondary)
                        .disabled(busy || !plugin.canRollback)
                    Spacer(minLength: 0)
                    Button("卸载", role: .destructive) { uninstallTarget = plugin }
                        .buttonStyle(.qmxDestructive)
                        .disabled(busy)
                }
                if let current = draft, current.plugin.pluginId == plugin.pluginId {
                    PluginConfigFormView(draft: current, isSaving: busy) { update in
                        Task { await save(plugin, update: update) }
                    } onCancel: {
                        draft = nil
                    }
                    .padding(.top, QMXSpacing.xs)
                } else {
                    Button("编辑配置") {
                        draft = PluginConfigFormDraft(plugin: plugin)
                    }
                    .buttonStyle(.qmxSecondary)
                    .padding(.top, QMXSpacing.xs)
                }
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard(fill: plugin.isActive ? QMXTheme.listSurface : QMXTheme.surface.opacity(0.6))
    }

    private func statusColor(_ plugin: PluginListItem) -> Color {
        if plugin.isQuarantined { return QMXTheme.danger }
        if plugin.isDegraded { return QMXTheme.warning }
        return plugin.isActive ? QMXTheme.success : QMXTheme.textTertiary
    }

    private func choosePluginPackage() {
        let panel = NSOpenPanel()
        panel.title = "选择插件目录或安装包"
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.folder, .zip]
        guard panel.runModal() == .OK, let url = panel.url else { return }
        Task { await installPackage(at: url) }
    }

    private func installPackage(at url: URL) async {
        isInstalling = true
        actionError = nil
        feedbackMessage = ""
        defer { isInstalling = false }
        let needsSecurityScope = url.startAccessingSecurityScopedResource()
        defer { if needsSecurityScope { url.stopAccessingSecurityScopedResource() } }
        do {
            let importRoot = FileManager.default.temporaryDirectory
                .appendingPathComponent("qmx-plugin-import-\(UUID().uuidString)", isDirectory: true)
            try FileManager.default.createDirectory(at: importRoot, withIntermediateDirectories: true)
            let copiedURL = importRoot.appendingPathComponent(url.lastPathComponent)
            try FileManager.default.copyItem(at: url, to: copiedURL)
            let prepared = try await brainClient.preparePluginInstall(
                source: copiedURL.path,
                owner: NSUserName()
            )
            onPrepareInstall?(prepared)
            if let onCommitInstall {
                // Approval surface owns the commit decision and consumes the
                // exact binding exposed by approvalPayload. The imported copy
                // remains available until the sheet completes.
                onCommitInstall(prepared)
            } else {
                guard prepared.trustTier == "declarative" else {
                    throw PluginAPIError(
                        statusCode: 0,
                        message: "此插件需要安装审批，当前审批界面不可用。"
                    )
                }
                let installed = try await brainClient.commitPluginInstall(prepared)
                try? FileManager.default.removeItem(at: importRoot)
                await reloadPlugins()
                expandedPluginId = installed.pluginId
                feedbackMessage = "已安装 \(installed.displayName)"
            }
        } catch let error as PluginAPIError {
            actionError = error
        } catch {
            actionError = PluginAPIError(statusCode: 0, message: "插件安装失败，请检查安装包后重试")
        }
    }

    private func reloadPlugins() async {
        isLoading = true
        defer { isLoading = false }
        do {
            plugins = try await brainClient.fetchPlugins().sorted {
                $0.displayName.localizedStandardCompare($1.displayName) == .orderedAscending
            }
            loadError = nil
            actionError = nil
        } catch let error as PluginAPIError {
            loadError = error
        } catch {
            loadError = PluginAPIError(statusCode: 0, message: "无法加载插件列表")
        }
    }

    private func setEnabled(_ plugin: PluginListItem, enabled: Bool) async {
        await perform(plugin) {
            let updated = try await brainClient.patchPlugin(
                pluginId: plugin.pluginId, expectedRevision: plugin.revision, enabled: enabled
            )
            feedbackMessage = enabled ? "已启用 \(updated.displayName)" : "已停用 \(updated.displayName)"
        }
    }

    private func save(_ plugin: PluginListItem, update: PluginConfigUpdate) async {
        await perform(plugin) {
            let updated = try await brainClient.patchPlugin(
                pluginId: plugin.pluginId,
                expectedRevision: plugin.revision,
                update: update
            )
            draft = nil
            feedbackMessage = "已保存 \(updated.displayName) 的配置"
        }
    }

    private func reload(_ plugin: PluginListItem) async {
        await perform(plugin) {
            let updated = try await brainClient.reloadPlugin(
                pluginId: plugin.pluginId, expectedRevision: plugin.revision
            )
            draft = nil
            feedbackMessage = updated.isQuarantined ? "校验失败，插件仍处于隔离状态" : "已重新加载 \(updated.displayName)"
        }
    }

    private func rollback(_ plugin: PluginListItem) async {
        await perform(plugin) {
            let updated = try await brainClient.rollbackPlugin(
                pluginId: plugin.pluginId, expectedRevision: plugin.revision
            )
            draft = nil
            feedbackMessage = "已回滚 \(updated.displayName)"
        }
    }

    private func uninstall(_ plugin: PluginListItem) async {
        uninstallTarget = nil
        await perform(plugin) {
            try await brainClient.uninstallPlugin(pluginId: plugin.pluginId, expectedRevision: plugin.revision)
            if expandedPluginId == plugin.pluginId { expandedPluginId = nil }
            draft = nil
            feedbackMessage = "已卸载 \(plugin.displayName)"
        }
    }

    private func perform(_ plugin: PluginListItem, _ operation: () async throws -> Void) async {
        busyPluginId = plugin.pluginId
        actionError = nil
        defer { busyPluginId = nil }
        do {
            try await operation()
            await reloadPlugins()
        } catch let error as PluginAPIError {
            actionError = error
        } catch {
            actionError = PluginAPIError(statusCode: 0, message: "操作失败，请稍后重试")
        }
    }
}
