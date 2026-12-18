import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct PluginsSettingsPane: View {
    enum Section: Hashable {
        case installed
        case onlineStore
        case desktopControl
    }

    @ObservedObject var brainClient: BrainClient
    var onPrepareInstall: ((PluginPreparation) -> Void)? = nil
    var onCommitInstall: ((PluginPreparation) -> Void)? = nil
    var refreshTrigger: Int = 0
    var externalSection: Binding<Section>? = nil
    var previewPlugins: [PluginListItem]? = nil
    var previewStoreCatalog: PluginStoreCatalog? = nil
    var previewSection: Section? = nil
    var previewExpandedPluginId: String? = nil
    var previewCuaDriverManager: CuaDriverManager? = nil

    @StateObject private var store = PluginStoreCatalogModel()
    @State private var section: Section = .installed

    @State private var plugins: [PluginListItem] = []
    @State private var pluginCommands: [PluginCommandItem] = []
    @State private var isLoading = false
    @State private var loadError: PluginAPIError?
    @State private var actionError: PluginAPIError?
    @State private var feedbackMessage = ""
    @State private var busyPluginId: String?
    @State private var expandedPluginId: String?
    @State private var draft: PluginConfigFormDraft?
    @State private var isInstalling = false
    @State private var uninstallTarget: PluginListItem?
    @State private var tryOutDirectoryByPlugin: [String: String] = [:]
    @State private var isRefreshingStore = false
    @State private var busyStorePluginId: String?
    @State private var isPreparingStoreInstall = false
    @State private var storeSearchQuery = ""

    private var activeSection: Section {
        previewSection ?? externalSection?.wrappedValue ?? section
    }

    private var displayedPlugins: [PluginListItem] {
        previewPlugins ?? plugins
    }

    private var filteredStorePlugins: [PluginStorePlugin] {
        let all = previewStoreCatalog?.plugins ?? store.plugins
        let needle = storeSearchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else { return all }
        return all.filter { plugin in
            plugin.displayName.lowercased().contains(needle)
                || plugin.pluginId.lowercased().contains(needle)
                || plugin.summary.lowercased().contains(needle)
                || plugin.category.lowercased().contains(needle)
                || plugin.tags.contains { $0.lowercased().contains(needle) }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            QMXSegmentedControl(
                options: [
                    (value: Section.installed, title: "已安装"),
                    (value: Section.onlineStore, title: "在线商店"),
                    (value: Section.desktopControl, title: "桌面控制")
                ],
                selection: Binding(
                    get: { activeSection },
                    set: { newValue in
                        if let externalSection {
                            externalSection.wrappedValue = newValue
                        } else {
                            section = newValue
                        }
                    }
                )
            )

            switch activeSection {
            case .installed: installedSection
            case .onlineStore: onlineStoreSection
            case .desktopControl: CuaDriverSettingsView(manager: previewCuaDriverManager)
            }
        }
        .onAppear {
            if let previewExpandedPluginId, expandedPluginId == nil {
                expandedPluginId = previewExpandedPluginId
            }
            if let previewStoreCatalog, store.catalog == nil {
                store.receive(previewStoreCatalog)
            }
        }
        .task {
            guard previewPlugins == nil && previewStoreCatalog == nil else { return }
            await reloadPlugins()
        }
        .onChange(of: refreshTrigger) { _ in
            guard previewPlugins == nil && previewStoreCatalog == nil else { return }
            Task {
                await reloadPlugins()
                if store.catalog != nil { await reloadPluginStore() }
            }
        }
        .alert("卸载这个插件？", isPresented: uninstallBinding) {
            Button("卸载", role: .destructive) {
                if let plugin = uninstallTarget { Task { await uninstall(plugin) } }
            }
            Button("取消", role: .cancel) { uninstallTarget = nil }
        } message: {
            Text("会撤销插件能力、删除已存储密钥并移除本地插件文件。此操作无法撤销。")
        }
    }

    private var installedSection: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("已安装插件")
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
            feedbackBanners
            if displayedPlugins.contains(where: \.isQuarantined) {
                QMXInlineStatusBanner(
                    message: "有插件因完整性校验失败被隔离，其能力已撤销。可重载验证或回滚到上一代。",
                    isError: true
                ) { }
            } else if displayedPlugins.contains(where: \.isDegraded) {
                QMXInlineStatusBanner(
                    message: "有插件运行异常并被降级；可重载以重新校验并恢复。",
                    isError: true
                ) { }
            }

            if isLoading && displayedPlugins.isEmpty {
                QMXPageStateView(style: .loading, title: "正在加载插件…")
            } else if let loadError, displayedPlugins.isEmpty {
                QMXPageStateView(
                    style: .error,
                    title: "无法加载插件",
                    message: loadError.message,
                    actionTitle: "重试"
                ) {
                    Task { await reloadPlugins() }
                }
            } else if displayedPlugins.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "尚未安装插件",
                    message: "选择本地插件目录或 .zip 安装包。安装前会校验来源、权限、完整性与安全风险。",
                    actionTitle: "安装插件…"
                ) {
                    choosePluginPackage()
                }
            } else {
                ForEach(displayedPlugins) { plugin in
                    pluginCard(plugin)
                }
            }
        }
    }

    private var onlineStoreSection: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                VStack(alignment: .leading, spacing: 3) {
                    Text((previewStoreCatalog ?? store.catalog)?.store.displayTitle ?? "DSH 在线商店")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(storeMetadata)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                Spacer(minLength: QMXSpacing.sm)
                QMXSearchField(text: $storeSearchQuery, placeholder: "搜索插件名称、分类或标签…")
                    .frame(width: 220)
                Button(isRefreshingStore ? "刷新中…" : "刷新目录") {
                    Task { await reloadPluginStore(forceRefresh: true) }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isRefreshingStore || isPreparingStoreInstall)
            }
            feedbackBanners
            storeContent
        }
        .task(id: activeSection) {
            guard previewStoreCatalog == nil, activeSection == .onlineStore, store.catalog == nil else { return }
            await reloadPluginStore()
        }
    }

    private var feedbackBanners: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            if let actionError { conflictBanner(actionError) }
            if !feedbackMessage.isEmpty {
                QMXInlineStatusBanner(message: feedbackMessage, isError: false) {
                    feedbackMessage = ""
                }
            }
        }
    }

    private var storeMetadata: String {
        guard let catalog = previewStoreCatalog ?? store.catalog else { return "浏览经服务端校验的插件；下载与安装始终由本机 Brain 服务完成。" }
        var details = ["\(catalog.plugins.count) 个插件"]
        if !catalog.store.catalogRevision.isEmpty { details.append("目录 \(catalog.store.catalogRevision)") }
        if !catalog.store.publishedAt.isEmpty { details.append("发布于 \(catalog.store.publishedAt)") }
        if catalog.store.fromCache { details.append("缓存目录") }
        return details.joined(separator: " · ")
    }

    @ViewBuilder
    private var storeContent: some View {
        if let previewStoreCatalog {
            if previewStoreCatalog.plugins.isEmpty {
                QMXPageStateView(
                    style: .empty,
                    title: "在线商店暂无插件",
                    message: "目录已经是最新状态，可以稍后刷新。"
                )
            } else {
                filteredStoreListView
            }
        } else {
            switch store.phase {
            case .idle, .loading:
                if store.plugins.isEmpty {
                    QMXPageStateView(style: .loading, title: "正在加载在线商店…")
                } else {
                    filteredStoreListView
                }
            case .loaded:
                filteredStoreListView
            case .empty:
                QMXPageStateView(
                    style: .empty,
                    title: "在线商店暂无插件",
                    message: "目录已经是最新状态，可以稍后刷新。"
                )
            case .offline, .error:
                if store.plugins.isEmpty {
                    QMXPageStateView(
                        style: .error,
                        title: "无法加载在线商店",
                        message: storeErrorMessage,
                        actionTitle: "重试"
                    ) {
                        Task { await reloadPluginStore(forceRefresh: true) }
                    }
                } else {
                    QMXInlineStatusBanner(
                        message: "\(storeErrorMessage)；当前展示上次成功加载的目录。",
                        isError: true
                    ) { }
                    filteredStoreListView
                }
            }
        }
    }

    @ViewBuilder
    private var filteredStoreListView: some View {
        if filteredStorePlugins.isEmpty {
            QMXPageStateView(
                style: .noResults,
                title: "没有匹配的商店插件",
                message: "清空搜索关键词后可查看全部在线插件。",
                actionTitle: "清空搜索"
            ) {
                storeSearchQuery = ""
            }
        } else {
            storeList(filteredStorePlugins)
        }
    }

    private var storeErrorMessage: String {
        switch store.phase {
        case .offline(let message), .error(let message): return message
        default: return ""
        }
    }

    private func storeList(_ plugins: [PluginStorePlugin]) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            ForEach(plugins) { plugin in
                storeCard(plugin)
            }
        }
    }

    private func storeCard(_ plugin: PluginStorePlugin) -> some View {
        let busy = busyStorePluginId == plugin.pluginId
        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .top, spacing: QMXSpacing.sm) {
                Image(systemName: "shippingbox.fill")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(plugin.updateAvailable ? QMXTheme.warning : QMXTheme.accent)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(plugin.displayName)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(plugin.trustTierLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    Text(plugin.pluginId)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: QMXSpacing.sm)
                storeActionButton(plugin, busy: busy)
            }
            if !plugin.summary.isEmpty {
                Text(plugin.summary)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(alignment: .leading, spacing: 3) {
                if !plugin.source.upstreamLabel.isEmpty {
                    Text("DSH 上游  \(plugin.source.upstreamLabel)")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                Text("商店版本 \(plugin.version.isEmpty ? "未知" : plugin.version) · \(plugin.compatibilityLabel)")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                if let installedVersion = plugin.installedVersion, !installedVersion.isEmpty {
                    Text("已安装 \(installedVersion)\(plugin.updateAvailable ? " · 可更新" : "")")
                        .font(QMXTypography.caption)
                        .foregroundStyle(plugin.updateAvailable ? QMXTheme.warning : QMXTheme.success)
                }
                if !plugin.category.isEmpty || !plugin.license.isEmpty || !plugin.platforms.isEmpty {
                    Text([plugin.category, plugin.license, plugin.platforms.joined(separator: " / ")]
                        .filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                if !plugin.tags.isEmpty {
                    Text(plugin.tags.joined(separator: " · "))
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard(fill: QMXTheme.surface.opacity(0.6))
    }

    @ViewBuilder
    private func storeActionButton(_ plugin: PluginStorePlugin, busy: Bool) -> some View {
        switch plugin.installAction {
        case .installed:
            Label("已安装", systemImage: "checkmark.circle.fill")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.success)
                .accessibilityLabel("\(plugin.displayName) 已安装")
        case .install:
            Button(busy ? "准备中…" : "安装") { Task { await installFromStore(plugin) } }
                .buttonStyle(.qmxProminent)
                .disabled(busy || isPreparingStoreInstall)
                .accessibilityLabel("安装 \(plugin.displayName)")
        case .update:
            Button(busy ? "准备中…" : "更新") { Task { await installFromStore(plugin) } }
                .buttonStyle(.qmxProminent)
                .disabled(busy || isPreparingStoreInstall)
                .accessibilityLabel("更新 \(plugin.displayName)")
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
        let example = plugin.usageExample(commands: pluginCommands)
        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            // 首屏顶行：中文名称、状态、启用开关与详情入口（版本/哈希/ID 收进详情）
            HStack(alignment: .center, spacing: QMXSpacing.sm) {
                Image(systemName: "puzzlepiece.extension")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(plugin.isActive ? QMXTheme.accent : QMXTheme.textTertiary)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: QMXSpacing.sm) {
                        Text(plugin.displayName)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(plugin.statusLabel)
                            .font(QMXTypography.caption)
                            .foregroundStyle(statusColor(plugin))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(statusColor(plugin).opacity(0.12), in: Capsule())
                    }
                    Text(plugin.purposeText)
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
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
                    HStack(spacing: 4) {
                        Text(expanded ? "收起详情" : "详情")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(expanded ? "收起详情" : "展开详情")
            }

            // 首屏可访问范围
            HStack(spacing: 6) {
                Image(systemName: plugin.needsDirectoryConfiguration ? "folder.badge.questionmark" : "lock.shield")
                    .font(QMXTypography.caption)
                    .foregroundStyle(plugin.needsDirectoryConfiguration ? QMXTheme.warning : QMXTheme.textTertiary)
                Text("可访问范围：\(plugin.accessibleScopeSummary)")
                    .font(QMXTypography.caption)
                    .foregroundStyle(plugin.needsDirectoryConfiguration ? QMXTheme.warning : QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 4)
                if plugin.needsDirectoryConfiguration {
                    Button("选择目录…") {
                        openDirectoryConfig(for: plugin)
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(busy)
                }
            }

            // 首屏使用示例与快捷试用入口
            HStack(spacing: QMXSpacing.sm) {
                if let example {
                    HStack(spacing: 5) {
                        Text("示例")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text(example.display)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(QMXTheme.surfaceMuted.opacity(0.65), in: RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                    }
                } else if !plugin.contributesSummary.badges.isEmpty {
                    Text("提供能力：\(plugin.contributesSummary.badges.joined(separator: " · "))")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }

                Spacer(minLength: QMXSpacing.sm)

                if !plugin.enabled && !plugin.isQuarantined {
                    Button("启用以试用") {
                        Task { await setEnabled(plugin, enabled: true) }
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(busy || isInstalling)
                } else if plugin.isActive, !plugin.needsDirectoryConfiguration, let example {
                    if plugin.isFileSearchPlugin && plugin.primaryDirectoryField == nil {
                        Button("选择目录…") {
                            chooseTryOutDirectory(for: plugin)
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(busy)
                    }
                    Button("试用") {
                        if let dir = tryOutDirectoryByPlugin[plugin.pluginId], !dir.isEmpty {
                            let prefill = "请使用「\(plugin.displayName)」在目录 \(dir) 中搜索文件："
                            NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: prefill)
                        } else {
                            NotificationCenter.default.post(name: .qmxOpenQuickEntry, object: example.prefill)
                        }
                    }
                    .buttonStyle(.qmxProminent)
                    .disabled(busy)
                } else if plugin.isActive && plugin.hasConfigurableFields && !expanded {
                    Button("配置范围") {
                        openDirectoryConfig(for: plugin)
                    }
                    .buttonStyle(.qmxSecondary)
                    .disabled(busy)
                }
            }

            if let previewDir = tryOutDirectoryByPlugin[plugin.pluginId], !previewDir.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "folder.badge.gearshape")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.accent)
                    Text("试用目录预览：仅检索 \(previewDir)")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 4)
                    Button("清除") {
                        tryOutDirectoryByPlugin.removeValue(forKey: plugin.pluginId)
                    }
                    .buttonStyle(.plain)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                }
            }

            if plugin.isQuarantined || plugin.isDegraded || plugin.needsPermissionReconfirmation {
                Label(
                    plugin.needsPermissionReconfirmation
                        ? plugin.error
                        : (plugin.isQuarantined ? "完整性校验失败，插件已隔离。展开详情查看原因或回滚。" : "插件连续异常，已自动降级。展开详情查看日志并重载。"),
                    systemImage: plugin.isQuarantined ? "exclamationmark.shield.fill" : "exclamationmark.triangle.fill"
                )
                .font(QMXTypography.caption)
                .foregroundStyle(plugin.needsPermissionReconfirmation ? QMXTheme.warning : QMXTheme.danger)
                .fixedSize(horizontal: false, vertical: true)
            }

            // 详情区：配置、版本、哈希、日志与运维操作
            if expanded {
                Divider().opacity(0.5)

                if !plugin.hasConfigurableFields {
                    Text("此插件无需额外配置。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                } else if let current = draft, current.plugin.pluginId == plugin.pluginId {
                    PluginConfigFormView(draft: current, isSaving: busy) { update in
                        Task { await save(plugin, update: update) }
                    } onCancel: {
                        draft = nil
                    }
                } else {
                    Button(plugin.primaryDirectoryField != nil ? "编辑可访问目录与配置" : "编辑配置") {
                        draft = PluginConfigFormDraft(plugin: plugin)
                    }
                    .buttonStyle(.qmxSecondary)
                }

                VStack(alignment: .leading, spacing: 4) {
                    Text("技术详情")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textSecondary)
                    HStack(spacing: QMXSpacing.sm) {
                        Text("ID：\(plugin.pluginId)")
                        if !plugin.version.isEmpty { Text("版本：v\(plugin.version)") }
                        if plugin.revision > 0 { Text("修订：\(plugin.revision)") }
                        Text("等级：\(plugin.trustTierLabel)")
                    }
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    if !plugin.generationHash.isEmpty {
                        Text("校验哈希：\(plugin.generationHash.prefix(16))…")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    if !plugin.error.isEmpty {
                        Label("最近日志：\(plugin.error)", systemImage: "exclamationmark.triangle.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.danger)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.top, QMXSpacing.xs)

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
                .padding(.top, QMXSpacing.xs)
            }
        }
        .padding(QMXSpacing.md)
        .qmxCard(fill: plugin.isActive ? QMXTheme.listSurface : QMXTheme.surface.opacity(0.6))
    }

    private func openDirectoryConfig(for plugin: PluginListItem) {
        withAnimation(.easeOut(duration: 0.15)) {
            expandedPluginId = plugin.pluginId
            draft = PluginConfigFormDraft(plugin: plugin)
            actionError = nil
        }
    }

    private func chooseTryOutDirectory(for plugin: PluginListItem) {
        let panel = NSOpenPanel()
        panel.title = "选择试用检索目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        tryOutDirectoryByPlugin[plugin.pluginId] = url.path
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
            defer { try? FileManager.default.removeItem(at: importRoot) }
            try FileManager.default.createDirectory(at: importRoot, withIntermediateDirectories: true)
            let copiedURL = importRoot.appendingPathComponent(url.lastPathComponent)
            try FileManager.default.copyItem(at: url, to: copiedURL)
            let prepared = try await brainClient.preparePluginInstall(
                source: copiedURL.path,
                owner: NSUserName()
            )
            onPrepareInstall?(prepared)
            if let onCommitInstall {
                // Backend staging already captured an immutable copy during prepare,
                // so the temporary import directory is safely cleaned up on return.
                onCommitInstall(prepared)
            } else {
                guard prepared.trustTier == "declarative" else {
                    throw PluginAPIError(
                        statusCode: 0,
                        message: "此插件需要安装审批，当前审批界面不可用。"
                    )
                }
                let installed = try await brainClient.commitPluginInstall(prepared)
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

    private func installFromStore(_ plugin: PluginStorePlugin) async {
        isPreparingStoreInstall = true
        busyStorePluginId = plugin.pluginId
        actionError = nil
        feedbackMessage = ""
        defer {
            isPreparingStoreInstall = false
            busyStorePluginId = nil
        }
        do {
            let prepared = try await brainClient.preparePluginStoreInstall(plugin: plugin)
            onPrepareInstall?(prepared)
            if let onCommitInstall {
                onCommitInstall(prepared)
            } else {
                guard prepared.trustTier == "declarative" else {
                    throw PluginAPIError(
                        statusCode: 0,
                        message: "此插件需要安装审批，当前审批界面不可用。"
                    )
                }
                let installed = try await brainClient.commitPluginInstall(prepared)
                store.didCommit(installed)
                await reloadPlugins()
                feedbackMessage = "已安装 \(installed.displayName)"
            }
        } catch let error as PluginAPIError {
            actionError = error
        } catch {
            actionError = PluginAPIError(statusCode: 0, message: "在线商店安装失败，请稍后重试")
        }
    }

    private func reloadPluginStore(forceRefresh: Bool = false) async {
        isRefreshingStore = true
        store.beginLoading()
        defer { isRefreshingStore = false }
        do {
            store.receive(try forceRefresh
                ? await brainClient.refreshPluginStoreCatalog()
                : await brainClient.fetchPluginStoreCatalog())
        } catch {
            store.fail(error)
        }
    }

    private func reloadPlugins() async {
        isLoading = true
        defer { isLoading = false }
        do {
            async let fetchedPlugins = brainClient.fetchPlugins()
            async let fetchedCommands = brainClient.fetchPluginCommands()
            let (list, commands) = (try await fetchedPlugins, await fetchedCommands)
            plugins = list.sorted {
                $0.displayName.localizedStandardCompare($1.displayName) == .orderedAscending
            }
            pluginCommands = commands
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
