import AppKit
import SwiftUI

/// Split Co-Builder Studio (Concept D) with Existing Workers Overview:
/// 1. Default landing: Smoked-glass Existing Workers Overview + Create New entry
/// 2. Studio mode: Left Conversational AI Co-Builder + Right Live 2x3 Spec Matrix
struct WorkersCenterView: View {
    @ObservedObject var brainClient: BrainClient
    @StateObject private var store: WorkersStore
    @State private var hoveredWorkerSlug: String? = nil
    @State private var csvDrafts: [String: String] = [:]
    @State private var pendingSwitchTarget: WorkerSwitchTarget? = nil
    @State private var showDeleteConfirm = false
    @State private var selectedProposal: WorkerProposal? = nil
    @State private var isInspectorVisible = true
    @State private var expandedModule: WorkerModuleID? = nil
    @State private var showInspectorSheet = false
    @State private var studioIsWide = false
    private let isPreviewMode: Bool

    private enum WorkerSwitchTarget: Equatable {
        case overview
        case existing(WorkerListItem)
        case newBlank
    }

    init(
        brainClient: BrainClient,
        previewItems: [WorkerListItem]? = nil
    ) {
        self.brainClient = brainClient
        self.isPreviewMode = previewItems != nil
        _store = StateObject(wrappedValue: WorkersStore(previewItems: previewItems))
    }

    /// Off-screen fixtures can preconfigure presentation state without reloading from the service.
    init(
        brainClient: BrainClient,
        previewStore: WorkersStore,
        previewInspectorVisible: Bool = true,
        previewExpandedModule: WorkerModuleID? = nil
    ) {
        self.brainClient = brainClient
        self.isPreviewMode = true
        _store = StateObject(wrappedValue: previewStore)
        _isInspectorVisible = State(initialValue: previewInspectorVisible)
        _expandedModule = State(initialValue: previewExpandedModule)
    }

    var body: some View {
        Group {
            if store.editingSpec != nil {
                QMXPageScaffold {
                    EmptyView()
                } content: {
                    splitStudioView
                        .transition(.opacity)
                }
            } else if store.isLoading && store.items.isEmpty {
                QMXPageScaffold {
                    EmptyView()
                } content: {
                    loadingState
                }
            } else {
                existingWorkersOverview
                    .transition(.opacity)
            }
        }
        .animation(.qmxSnap, value: store.editingSpec != nil)
        .onAppear {
            guard !isPreviewMode else { return }
            Task { await store.reload(brainClient: brainClient) }
        }
        .onChange(of: store.editingRevision) { _ in
            csvDrafts.removeAll()
        }
        .onChange(of: store.editingSpec) { spec in
            if let result = store.saveResult, spec != result.spec {
                store.saveResult = nil
            }
        }
        .sheet(item: $selectedProposal) { proposal in
            WorkerProposalDiffSheet(
                proposal: proposal,
                isMutating: store.mutatingProposalIDs.contains(proposal.id),
                regressionGate: store.regressionGateByProposal[proposal.id],
                isRunningGate: store.gatingProposalIDs.contains(proposal.id),
                actionErrorMessage: store.proposalErrorByID[proposal.id] ?? "",
                onRunRegressionGate: {
                    Task {
                        await store.previewRegressionGate(for: proposal, brainClient: brainClient)
                    }
                },
                onClose: { selectedProposal = nil },
                onAction: { action in
                    Task {
                        if let updated = await store.performProposalAction(
                            proposal,
                            action: action,
                            brainClient: brainClient
                        ) {
                            selectedProposal = updated
                        }
                    }
                }
            )
        }
        .task(id: store.editingSpec?.slug) {
            guard !isPreviewMode, let slug = store.editingSpec?.slug else { return }
            await store.loadProposals(slug: slug, brainClient: brainClient)
        }
        .alert(
            "放弃未保存的修改？",
            isPresented: Binding(
                get: { pendingSwitchTarget != nil },
                set: { if !$0 { pendingSwitchTarget = nil } }
            )
        ) {
            Button("取消", role: .cancel) { pendingSwitchTarget = nil }
            Button("放弃并离开", role: .destructive) {
                if let target = pendingSwitchTarget {
                    applySwitch(target)
                }
                pendingSwitchTarget = nil
            }
        } message: {
            Text("当前专职代理有尚未提交到 Git 的配置修改，离开后将会丢弃。")
        }
        .alert("删除该专职代理？", isPresented: $showDeleteConfirm) {
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) {
                Task { await store.deleteEditing(brainClient: brainClient) }
            }
        } message: {
            Text("删除操作会自动记录到工作区 Git 历史，内置代理不可删除。")
        }
    }

    // MARK: - Landing: Existing Workers Overview

    private var existingWorkersOverview: some View {
        let enabledCount = store.items.filter(\.spec.identity.enabled).count
        return QMXPageScaffold {
            QMXPageHeader(
                title: "专职代理",
                statusText: "共 \(store.items.count) 位 · \(enabledCount) 位在岗"
            ) {
                HStack(spacing: QMXSpacing.sm) {
                    Button {
                        Task { await store.reload(brainClient: brainClient) }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .buttonStyle(.qmxIcon)
                    .accessibilityLabel("刷新专职代理列表与统计")
                    .help("刷新专职代理列表与 7 天统计")

                    Button {
                        store.openBlankCustom()
                    } label: {
                        ViewThatFits(in: .horizontal) {
                            HStack(spacing: QMXSpacing.xs) {
                                Image(systemName: "plus")
                                    .font(QMXTypography.label)
                                Text("新建代理")
                                    .font(QMXTypography.label)
                            }
                            .foregroundStyle(QMXTheme.textPrimary)
                            .padding(.horizontal, QMXSpacing.ms)
                            .qmxGlassCapsule(height: 30)

                            Image(systemName: "plus")
                                .font(QMXTypography.label)
                                .foregroundStyle(QMXTheme.textPrimary)
                                .frame(width: 30, height: 30)
                                .qmxGlassCapsule(height: 30)
                        }
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("新建专职代理")
                    .help("新建专职代理")
                }
            }
        } content: {
            VStack(spacing: 0) {
                QMXResponsiveBar(
                    height: 46,
                    leadingBase: QMXSpacing.pageInset,
                    trailingPadding: QMXSpacing.pageInset,
                    appliesClearance: false
                ) { widthClass in
                    HStack(spacing: QMXSpacing.ms) {
                        QMXSegmentedControl(
                            options: WorkersStore.ScopeFilter.allCases.map { ($0, $0.rawValue) },
                            selection: $store.scopeFilter,
                            style: .toolbar
                        )
                        Spacer(minLength: QMXSpacing.sm)
                        QMXAdaptiveSearchControl(
                            text: $store.searchQuery,
                            placeholder: "搜索名称、能力包或 @别名…",
                            widthClass: widthClass,
                            wideWidth: 210,
                            mediumWidth: 132
                        )
                    }
                }
                .padding(.bottom, 6)

                if !store.statusMessage.isEmpty {
                    QMXInlineStatusBanner(
                        message: store.statusMessage,
                        isError: store.statusIsError,
                        onDismiss: { store.statusMessage = "" }
                    )
                    .padding(.horizontal, QMXSpacing.pageInset)
                    .padding(.bottom, QMXSpacing.ms)
                }

                Rectangle()
                    .fill(QMXTheme.driveListDivider)
                    .frame(height: 0.75)

                if store.items.isEmpty {
                    emptyOnboardingState
                } else if store.filteredItems.isEmpty {
                    QMXPageStateView(
                        style: .noResults,
                        title: "没有匹配的专职代理",
                        message: "试试清空筛选词，或点击右上角「新建专职代理」。"
                    )
                } else {
                    ScrollView {
                        ViewThatFits(in: .horizontal) {
                            workerOverviewGrid(columns: [
                                GridItem(.flexible(minimum: 300), spacing: 14),
                                GridItem(.flexible(minimum: 300), spacing: 14),
                            ])
                            workerOverviewGrid(columns: [
                                GridItem(.flexible(minimum: 300), spacing: 14),
                            ])
                        }
                        .padding(.horizontal, QMXSpacing.pageInset)
                        .padding(.vertical, 20)
                    }
                    .scrollIndicators(.hidden)
                }
            }
        }
    }

    private func workerOverviewGrid(columns: [GridItem]) -> some View {
        LazyVGrid(columns: columns, spacing: 14) {
            ForEach(store.filteredItems) { item in
                overviewWorkerCard(item)
            }
            newWorkerEntryCard
        }
    }

    private func overviewWorkerCard(_ item: WorkerListItem) -> some View {
        let ident = item.spec.identity
        let tint = ident.swiftUIColor
        let isHovered = hoveredWorkerSlug == item.slug
        return QMXCardContainer(
            action: { store.openWorkbench(for: item) },
            accessory: {
                AnyView(
                    Toggle("", isOn: Binding(
                        get: { ident.enabled },
                        set: { newVal in
                            Task { await store.toggle(slug: item.slug, enabled: newVal, brainClient: brainClient) }
                        }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .accessibilityLabel("\(ident.name)启用状态")
                )
            }
        ) {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                HStack(alignment: .top, spacing: 10) {
                    ZStack {
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .fill(tint.opacity(ident.enabled ? 0.16 : 0.08))
                            .frame(width: 38, height: 38)
                        Image(systemName: ident.icon)
                            .font(QMXTypography.icon)
                            .foregroundStyle(ident.enabled ? tint : QMXTheme.textTertiary)
                    }

                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text(ident.name)
                                .font(QMXTypography.rowTitle)
                                .foregroundStyle(ident.enabled ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                .lineLimit(1)
                            Text(ident.builtin ? "内置" : "自定义")
                                .font(QMXTypography.label)
                                .foregroundStyle(ident.builtin ? QMXTheme.textSecondary : QMXTheme.accent)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(
                                    Capsule().fill(ident.builtin ? QMXTheme.quickEntryKeycapFill : QMXTheme.accentSoft)
                                )
                        }
                        HStack(spacing: 6) {
                            Text(ident.triggers.mentions.first ?? "@\(item.slug)")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text("·")
                                .foregroundStyle(QMXTheme.borderSubtle)
                            Text(item.spec.model.effortLabel)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                    Spacer(minLength: 48)
                }

                Text(ident.description.isEmpty ? "暂无简介" : ident.description)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(2)
                    .lineSpacing(2.5)
                    .frame(maxWidth: .infinity, minHeight: 34, alignment: .topLeading)

                HStack(spacing: 5) {
                    specBadge(
                        shellLabel(item.spec.mandate.shellPolicy),
                        fg: item.spec.mandate.shellPolicy == "deny" ? QMXTheme.danger : QMXTheme.warning,
                        bg: item.spec.mandate.shellPolicy == "deny" ? QMXTheme.dangerSoft : QMXTheme.warningSoft
                    )
                    specBadge(
                        writePolicyLabel(item.spec.mandate.surfaceWritePolicy),
                        fg: QMXTheme.accent,
                        bg: QMXTheme.accentSoft
                    )
                    ForEach(Array(item.spec.tools.allowedPacks.prefix(2)), id: \.self) {
                        Text(WorkerOptions.packLabel($0))
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2.5)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                                    .fill(QMXTheme.quickEntryKeycapFill)
                            )
                    }
                    Spacer(minLength: 4)
                    Text("\(item.resolvedTools.count) 工具")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }

                Rectangle()
                    .fill(QMXTheme.driveListDivider)
                    .frame(height: 0.75)

                HStack(spacing: 14) {
                    overviewStat("7天运行", "\(item.stats.runs7d)次")
                    overviewStat("成功率", item.stats.successRateLabel)
                    overviewStat("均耗时", item.stats.avgDurationLabel)
                    Spacer()
                Text("进入工作室 →")
                    .font(QMXTypography.label)
                    .foregroundStyle(isHovered ? QMXTheme.accent : QMXTheme.textSecondary)
                }
            }
        }
        .opacity(ident.enabled ? 1.0 : 0.68)
        .accessibilityLabel("进入\(ident.name)工作室")
        .onHover { inside in
            withAnimation(.easeOut(duration: 0.14)) {
                hoveredWorkerSlug = inside ? item.slug : (hoveredWorkerSlug == item.slug ? nil : hoveredWorkerSlug)
            }
        }
    }

    private var newWorkerEntryCard: some View {
        QMXCardContainer(action: {
            store.openBlankCustom()
        }) {
            HStack(spacing: QMXSpacing.ms) {
                Image(systemName: "plus")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.accent)
                    .frame(width: 32, height: 32)
                    .background(Circle().fill(QMXTheme.accentSoft))
                VStack(alignment: .leading, spacing: 2) {
                    Text("新建专职代理")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("用一句话描述职责")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer()
                Image(systemName: "chevron.right")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .frame(maxWidth: .infinity, minHeight: 76)
        }
    }

    private func overviewStat(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(label)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            Text(value)
                .font(QMXTypography.monoValue)
                .foregroundStyle(QMXTheme.textPrimary)
                .monospacedDigit()
        }
    }

    // MARK: - Split Studio Shell

    private var splitStudioView: some View {
        VStack(spacing: 0) {
            studioToolbar
                .popover(isPresented: $showInspectorSheet, arrowEdge: .trailing) {
                    specInspector
                        .frame(width: 380, height: 560)
                }

            if let slug = store.editingSpec?.slug {
                WorkerProposalBanner(
                    proposals: store.proposals(for: slug),
                    isLoading: store.loadingProposalSlugs.contains(slug),
                    onSelect: { selectedProposal = $0 }
                )
                .padding(.horizontal, 16)
                .padding(.top, 10)
            }

            GeometryReader { geometry in
                let isWide = geometry.size.width >= 1040
                let inspectorWidth = min(max(geometry.size.width * 0.32, 320), 376)
                Group {
                    if isWide {
                        HStack(spacing: 0) {
                            coBuilderChatPane
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                                .background(QMXTheme.surface)

                            Rectangle()
                                .fill(QMXTheme.driveListDivider)
                                .frame(width: 1)

                            if isInspectorVisible {
                                specInspector
                                    .frame(width: inspectorWidth)
                                    .background(QMXTheme.listSurface)
                            } else {
                                inspectorRail
                                    .frame(width: 48)
                                    .background(QMXTheme.listSurface)
                            }
                        }
                    } else {
                        coBuilderChatPane
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                            .background(QMXTheme.surface)
                    }
                }
                .onAppear { studioIsWide = isWide }
                .onChange(of: geometry.size.width) { _ in studioIsWide = isWide }
            }
        }
    }

    // MARK: - Left Pane: AI Co-Builder Chat + Inline Dry-Run

    private var coBuilderChatPane: some View {
        VStack(spacing: 0) {
            // Chat Stream
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if store.coBuildMessages.isEmpty {
                            coBuilderWelcomeCard
                        } else {
                            ForEach(store.coBuildMessages) { msg in
                                coBuildBubble(msg)
                                    .id(msg.id)
                            }
                        }

                        if let saveResult = store.saveResult {
                            saveSuccessCard(saveResult)
                                .id("save_success")
                        }

                        if store.isDrafting || store.isDryRunning {
                            HStack(spacing: 8) {
                                QMXRingSpinner(size: 12, lineWidth: 1.75, color: QMXTheme.accent)
                                Text(store.isDryRunning ? "正在隔离试跑…" : "正在更新代理配置…")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textSecondary)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 9)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                                    .fill(QMXTheme.surfaceRaised.opacity(0.65))
                            )
                            .id("busy_indicator")
                        }
                    }
                    .padding(16)
                }
                .scrollIndicators(.hidden)
                .onChange(of: store.coBuildMessages.count) { _ in
                    if let last = store.coBuildMessages.last {
                        withAnimation(.easeOut(duration: 0.2)) {
                            proxy.scrollTo(last.id, anchor: .bottom)
                        }
                    }
                }
            }

            // Unified Floating Rounded Chat Composer (100% aligned with Conversation Thread)
            QMXChatComposer(
                brainClient: brainClient,
                text: $store.composerText,
                attachments: $store.composerAttachments,
                contextRefs: $store.composerContextRefs,
                placeholder: store.composerMode == .build
                    ? "用一句话新建或修改代理配置，输入 @ / 引用文档或表格…"
                    : "输入测试语句，或 @ 引用工作区表格在临时 Worktree 试跑…",
                isBusy: store.isDrafting || store.isDryRunning,
                submitIcon: store.composerMode == .build ? "arrow.up" : "play.fill",
                submitHelp: store.composerMode == .build ? "发送构建指令 (↵)" : "在临时 Worktree 试跑 (↵)",
                onSubmit: { submitComposer() }
            ) {
                Button {
                    withAnimation(.qmxSnap) {
                        store.composerMode = (store.composerMode == .build) ? .dryRun : .build
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: store.composerMode == .build ? "wand.and.stars" : "flask")
                            .font(QMXTypography.label)
                        Text(store.composerMode == .build ? "构建" : "试跑")
                            .font(QMXTypography.label)
                    }
                    .foregroundStyle(store.composerMode == .dryRun ? QMXTheme.success : QMXTheme.accent)
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        Capsule(style: .continuous)
                            .fill(store.composerMode == .dryRun ? QMXTheme.successSoft : QMXTheme.accentSoft)
                    )
                }
                .buttonStyle(.plain)
                .help("点击切换「构建与修改」与「隔离 Worktree 试跑」模式")
            }
            .padding(.horizontal, 12)
            .padding(.top, 6)
            .padding(.bottom, 12)
        }
    }

    private func saveSuccessCard(_ result: WorkersStore.WorkerSaveResult) -> some View {
        QMXCardContainer(isUpdated: true) {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                HStack(spacing: QMXSpacing.sm) {
                    Image(systemName: "checkmark.circle.fill")
                        .foregroundStyle(QMXTheme.success)
                    Text("「\(result.spec.identity.name)」已保存")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Spacer()
                    Text(result.alias)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.accent)
                        .textSelection(.enabled)
                }
                Text(result.spec.identity.enabled
                    ? "现在可以在任意对话中输入 \(result.alias)，把任务派给它。"
                    : "这个代理当前已停用，启用后 \(result.alias) 才会派发任务。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)

                HStack(spacing: QMXSpacing.sm) {
                    if result.spec.identity.enabled {
                        Button {
                            let example = "\(result.alias) 请用一条最小样例完成自检，并给出可核验的结论。"
                            NotificationCenter.default.post(
                                name: .qmxOpenQuickEntry,
                                object: QuickEntryLaunchPayload(
                                    prefillText: example,
                                    workerTest: true,
                                    targetWorkerSlug: result.spec.slug
                                )
                            )
                        } label: {
                            Label("打开快速入口试用", systemImage: "arrow.up.forward.app")
                        }
                        .buttonStyle(.qmxProminent)
                    } else {
                        Button {
                            Task { await store.toggle(slug: result.spec.slug, enabled: true, brainClient: brainClient) }
                        } label: {
                            Label("启用代理", systemImage: "play.fill")
                        }
                        .buttonStyle(.qmxProminent)
                    }

                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(
                            "\(result.alias) 请用一条最小样例完成自检，并给出可核验的结论。",
                            forType: .string
                        )
                    } label: {
                        Label("复制调用示例", systemImage: "doc.on.doc")
                    }
                    .buttonStyle(.qmxSecondary)

                    Button {
                        if studioIsWide {
                            isInspectorVisible = true
                        } else {
                            showInspectorSheet = true
                        }
                    } label: {
                        Text("查看配置")
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var coBuilderWelcomeCard: some View {
        let workerName = store.editingSpec?.identity.name ?? "专职代理"
        return QMXCardContainer {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            VStack(alignment: .leading, spacing: 5) {
                Text(store.isCreatingNew ? "描述你想打造的专职代理" : "正在协作调整「\(workerName)」")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("直接说需求即可更新代理配置；需要验证时切换到「隔离试跑」，不会修改真实资料。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineSpacing(3)
            }

            VStack(alignment: .leading, spacing: 6) {
                starterPromptChip(
                    title: "禁止 Shell 并改为仅提议 Diff",
                    icon: "shield.lefthalf.filled",
                    mode: .build
                )
                starterPromptChip(
                    title: "开启表格公式报错巡检并切为深度思考",
                    icon: "checkmark.seal",
                    mode: .build
                )
                starterPromptChip(
                    title: "用当前配置试跑一次简单核对任务",
                    icon: "flask",
                    mode: .dryRun
                )
            }
            }
        }
    }

    private func starterPromptChip(title: String, icon: String, mode: WorkerCoBuildMode) -> some View {
        Button {
            store.composerMode = mode
            Task {
                await store.sendCoBuildMessage(prompt: title, mode: mode, brainClient: brainClient)
            }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: icon)
                    .font(QMXTypography.caption)
                    .foregroundStyle(mode == .dryRun ? QMXTheme.success : QMXTheme.accent)
                    .frame(width: 16)
                Text(title)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer()
                Image(systemName: "arrow.up.right")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.quickEntryKeycapFill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private func coBuildBubble(_ msg: WorkerCoBuildMessage) -> some View {
        if msg.role == .user {
            QMXUserMessageBubble(
                modeIcon: msg.mode == .dryRun ? "flask" : "wand.and.stars",
                modeLabel: msg.mode == .dryRun ? "隔离试跑" : "构建指令",
                text: msg.text
            )
        } else {
            QMXCardContainer(isError: msg.isError) {
                VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                HStack(alignment: .top, spacing: 7) {
                    Image(systemName: msg.isError ? "exclamationmark.triangle.fill" : "sparkles")
                        .font(QMXTypography.caption)
                        .foregroundStyle(msg.isError ? QMXTheme.danger : QMXTheme.accent)
                        .padding(.top, 2)
                    Text(msg.text)
                        .font(QMXTypography.body)
                        .foregroundStyle(msg.isError ? QMXTheme.danger : QMXTheme.textPrimary)
                        .lineSpacing(3.5)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if !msg.changedModules.isEmpty {
                    QMXFlowLayout(spacing: 6, lineSpacing: 6) {
                        ForEach(msg.changedModules) { module in
                            Button {
                                expandedModule = module
                                if studioIsWide {
                                    isInspectorVisible = true
                                } else {
                                    showInspectorSheet = true
                                }
                            } label: {
                                HStack(spacing: 4) {
                                    Text(module.indexLabel)
                                    Text(module.title)
                                    Image(systemName: "chevron.right")
                                }
                                .font(QMXTypography.label)
                                .foregroundStyle(QMXTheme.accent)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 4)
                                .background(Capsule().fill(QMXTheme.accentSoft))
                            }
                            .buttonStyle(.plain)
                            .help("查看并修改\(module.title)")
                        }
                    }
                }

                if let report = msg.dryRunReport {
                    inlineDryRunReportCard(report, specSnapshot: msg.specSnapshot)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func inlineDryRunReportCard(
        _ report: WorkerDryRunReport,
        specSnapshot: WorkerSpec?
    ) -> some View {
        let isStale = specSnapshot != nil && specSnapshot != store.editingSpec
        return VStack(alignment: .leading, spacing: 9) {
            if isStale {
                HStack(spacing: 6) {
                    Image(systemName: "clock.badge.exclamationmark")
                        .foregroundStyle(QMXTheme.warning)
                    Text("试跑结果已过期：配置已变更，请重新试跑")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                    Spacer()
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius)
                        .fill(QMXTheme.warningSoft)
                )
            } else {
                HStack(spacing: 6) {
                    Image(systemName: report.verifierPassed ? "checkmark.seal.fill" : "exclamationmark.triangle.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(report.verifierPassed ? QMXTheme.success : QMXTheme.warning)
                    Text(report.verifierPassed ? "隔离试跑通过，尚未保存" : "隔离试跑未通过")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(report.verifierPassed ? QMXTheme.success : QMXTheme.warning)
                    Spacer()
                    Text(report.elapsedLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(report.verifierPassed ? QMXTheme.successSoft : QMXTheme.warningSoft)
                )
            }

            if !report.verifierIssues.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(report.verifierIssues, id: \.self) { issue in
                        Text("• \(issue)")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.warning)
                    }
                }
            }

            if !report.toolTrace.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("工具轨迹（\(report.toolTrace.count) 步）")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                    ForEach(report.toolTrace) { step in
                        HStack(spacing: 6) {
                            Circle()
                                .fill(step.status == "ok" ? QMXTheme.success : QMXTheme.warning)
                                .frame(width: 5, height: 5)
                            Text("#\(step.step) \(step.tool)")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textPrimary)
                            Spacer()
                            if step.elapsedMs > 0 {
                                Text("\(step.elapsedMs)ms")
                                    .font(QMXTypography.monoLabel)
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                        }
                    }
                }
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.quickEntryKeycapFill)
                )
            }

            if let diff = report.gitDiff, diff.hasChanges {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text("隔离 Git Diff")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer()
                        Text("+\(diff.totalInsertions)")
                            .font(QMXTypography.monoValue)
                            .foregroundStyle(QMXTheme.success)
                        Text("-\(diff.totalDeletions)")
                            .font(QMXTypography.monoValue)
                            .foregroundStyle(QMXTheme.danger)
                    }
                    ForEach(diff.files.prefix(5)) { file in
                        HStack(spacing: 6) {
                            Text(file.status)
                                .font(QMXTypography.monoValue)
                                .foregroundStyle(file.status == "A" ? QMXTheme.success : QMXTheme.accent)
                            Text(file.path)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textSecondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                }
                .padding(8)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.quickEntryKeycapFill)
                )
            }

            if !report.summary.isEmpty {
                Text(report.attributedSummary)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineSpacing(3)
                    .textSelection(.enabled)
            }
        }
    }

    // MARK: - Right Pane: Live 2x3 Specification Studio

    // MARK: - Studio Toolbar & Attribute Inspector

    private var studioToolbar: some View {
        ViewThatFits(in: .horizontal) {
            studioToolbarContent(compact: false)
            studioToolbarContent(compact: true)
        }
        .qmxTopBarLeadingClearance(base: 16)
        .padding(.trailing, 16)
        .frame(height: QMXTheme.topbarHeight)
        .background(QMXTheme.surface)
        .overlay(alignment: .bottom) {
            Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
        }
    }

    private func studioToolbarContent(compact: Bool) -> some View {
        HStack(spacing: compact ? 6 : 10) {
            Button {
                requestSwitch(.overview)
            } label: {
                if compact {
                    Image(systemName: "chevron.left")
                } else {
                    HStack(spacing: QMXSpacing.xs) {
                        Image(systemName: "chevron.left")
                        Text("全部代理")
                    }
                }
            }
            .font(QMXTypography.label)
            .foregroundStyle(QMXTheme.textSecondary)
            .buttonStyle(.plain)
            .help("返回已有专职代理总览")

            workerSwitcherMenu
                .frame(maxWidth: compact ? 132 : 220)

            if store.hasUnsavedChanges {
                Circle().fill(QMXTheme.warning).frame(width: 5, height: 5)
                if !compact {
                    Text("未保存")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                }
            }

            Spacer(minLength: 4)

            if !compact {
                if !store.isCreatingNew {
                    Toggle("", isOn: Binding(
                        get: { store.editingSpec?.identity.enabled ?? true },
                        set: { enabled in
                            guard let slug = store.editingSpec?.slug else { return }
                            Task { await store.toggle(slug: slug, enabled: enabled, brainClient: brainClient) }
                        }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .help("启用或停用此专职代理")
                }

                if !store.isCreatingNew && !(store.editingSpec?.identity.builtin ?? true) {
                    Button {
                        showDeleteConfirm = true
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.qmxDestructive)
                    .help("删除此专职代理")
                }
            }

            if compact && !store.isCreatingNew {
                Menu {
                    if let slug = store.editingSpec?.slug {
                        let enabled = store.editingSpec?.identity.enabled ?? true
                        Button(enabled ? "停用此代理" : "启用此代理") {
                            Task { await store.toggle(slug: slug, enabled: !enabled, brainClient: brainClient) }
                        }
                    }
                    if !(store.editingSpec?.identity.builtin ?? true) {
                        Divider()
                        Button("删除此专职代理", role: .destructive) {
                            showDeleteConfirm = true
                        }
                    }
                } label: {
                    Image(systemName: "ellipsis")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 28, height: 28)
                        .contentShape(Rectangle())
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .frame(width: 28, height: 28)
                .help("更多代理操作")
            }

            Button {
                if studioIsWide {
                    isInspectorVisible.toggle()
                } else {
                    showInspectorSheet = true
                }
            } label: {
                Image(systemName: "slider.horizontal.3")
            }
            .buttonStyle(.qmxIcon)
            .accessibilityLabel(studioIsWide ? "收起或展开代理属性" : "打开代理属性")
            .help("代理属性")

            Button {
                Task { await store.saveEditing(brainClient: brainClient) }
            } label: {
                Text(compact ? "保存" : "保存代理")
            }
            .buttonStyle(.qmxProminent)
            .disabled(store.isSaving || !store.hasUnsavedChanges)
            .opacity((store.isSaving || !store.hasUnsavedChanges) ? 0.42 : 1.0)
        }
    }

    private var workerSwitcherMenu: some View {
        Menu {
            if !store.items.isEmpty {
                Section("已配置的专职代理") {
                    ForEach(store.items) { item in
                        Button {
                            requestSwitch(.existing(item))
                        } label: {
                            let mark = item.slug == store.editingSpec?.slug ? "✓ " : ""
                            let state = item.spec.identity.enabled ? "" : "（已停用）"
                            Text("\(mark)\(item.spec.identity.name)\(state)")
                        }
                    }
                }
                Divider()
            }
            Button {
                requestSwitch(.newBlank)
            } label: {
                Label("新建专职代理", systemImage: "plus")
            }
        } label: {
            HStack(spacing: 6) {
                if let spec = store.editingSpec {
                    Image(systemName: spec.identity.icon)
                        .foregroundStyle(spec.identity.swiftUIColor)
                    Text(spec.identity.name)
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Image(systemName: "chevron.down")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 8)
            .frame(height: 30)
            .contentShape(Rectangle())
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
    }

    private var inspectorRail: some View {
        VStack(spacing: 6) {
            Button {
                isInspectorVisible = true
            } label: {
                Image(systemName: "sidebar.right")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.accent)
                    .frame(width: 32, height: 32)
            }
            .buttonStyle(.plain)
            .help("展开代理属性")
            Divider().padding(.vertical, 4)
            ForEach(WorkerModuleID.allCases) { module in
                Button {
                    expandedModule = module
                    isInspectorVisible = true
                } label: {
                    Text(module.indexLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(expandedModule == module ? QMXTheme.accent : QMXTheme.textTertiary)
                        .frame(width: 30, height: 30)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius)
                                .fill(expandedModule == module ? QMXTheme.accentSoft : Color.clear)
                        )
                }
                .buttonStyle(.plain)
                .help(module.title)
            }
            Spacer()
        }
        .padding(.vertical, 8)
    }

    private var specInspector: some View {
        VStack(spacing: 0) {
            HStack(spacing: QMXSpacing.sm) {
                Text("代理属性")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("按需展开修改")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                if studioIsWide {
                    Button {
                        isInspectorVisible = false
                    } label: {
                        Image(systemName: "xmark")
                    }
                    .buttonStyle(.qmxIcon)
                    .help("收起代理属性")
                } else {
                    Button("完成") {
                        showInspectorSheet = false
                    }
                    .buttonStyle(.qmxSecondary)
                }
            }
            .padding(.horizontal, 16)
            .frame(height: 44)
            .background(QMXTheme.listSurface)
            .overlay(alignment: .bottom) {
                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
            }

            ScrollView {
                VStack(spacing: 8) {
                    ForEach(WorkerModuleID.allCases) { module in
                        inspectorModuleRow(module)
                    }
                }
                .padding(12)
            }
        }
        .background(QMXTheme.listSurface)
    }

    private func inspectorModuleRow(_ module: WorkerModuleID) -> some View {
        let expanded = expandedModule == module
        return VStack(spacing: 0) {
            Button {
                withAnimation(.qmxSnap) {
                    expandedModule = expanded ? nil : module
                }
            } label: {
                HStack(spacing: QMXSpacing.sm) {
                    Text(module.indexLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.accent)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(module.title)
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textPrimary)
                        Text(moduleSummary(module))
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer(minLength: 4)
                    if store.recentlyUpdatedModules.contains(module) {
                        Circle().fill(QMXTheme.success).frame(width: 5, height: 5)
                    }
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, 10)
                .frame(minHeight: 52)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(expanded ? "已展开" : "已折叠")

            if expanded {
                Divider().opacity(0.6)
                moduleEditorContent(module, specBinding)
                    .padding(12)
            }
        }
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius)
                .fill(expanded ? QMXTheme.surface : QMXTheme.surfaceRaised.opacity(0.55))
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius)
                .strokeBorder(expanded ? QMXTheme.accent.opacity(0.35) : QMXTheme.hairline, lineWidth: 0.6)
        )
    }

    private var specBinding: Binding<WorkerSpec> {
        Binding(
            get: { store.editingSpec ?? WorkerSpec.blankCustom() },
            set: { store.editingSpec = $0 }
        )
    }

    private func moduleSummary(_ module: WorkerModuleID) -> String {
        let spec = store.editingSpec ?? WorkerSpec.blankCustom()
        switch module {
        case .identity:
            return spec.identity.description.isEmpty ? "设置职责与 @别名" : spec.identity.description
        case .model:
            return "\(spec.model.effortLabel) · 最多 \(spec.model.maxSteps) 步"
        case .mandate:
            return "\(spec.mandate.allowNetwork ? "允许联网" : "禁止联网") · \(shellLabel(spec.mandate.shellPolicy)) · \(writePolicyLabel(spec.mandate.surfaceWritePolicy))"
        case .tools:
            return spec.tools.allowedPacks.isEmpty ? "未装配能力包" : spec.tools.allowedPacks.prefix(3).map(WorkerOptions.packLabel).joined(separator: "、")
        case .output:
            return "\(surfaceLabel(spec.output.defaultSurface)) · \(spec.output.systemInstructions.isEmpty ? "暂无专属指令" : "已设置执行指令")"
        case .verifier:
            return "\(spec.verifier.acceptanceCriteria.count) 条验收标准 · \(spec.verifier.requireSourceURLs ? "要求来源" : "来源可选")"
        }
    }

    private func moduleEditorContent(_ module: WorkerModuleID, _ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            switch module {
            case .identity:
                editorIdentity(spec)
            case .model:
                editorModel(spec)
            case .mandate:
                editorMandate(spec)
            case .tools:
                editorTools(spec)
            case .output:
                editorOutput(spec)
            case .verifier:
                editorVerifier(spec)
            }
        }
    }

    private func moduleEditorSheet(_ module: WorkerModuleID) -> some View {
        let specBinding = Binding<WorkerSpec>(
            get: { store.editingSpec ?? WorkerSpec.blankCustom() },
            set: { store.editingSpec = $0 }
        )

        return QMXSheetScaffold(
            title: module.title,
            subtitle: module.subtitle,
            indexLabel: module.indexLabel,
            actions: {
                Button("完成") {
                    expandedModule = nil
                }
                .buttonStyle(.qmxProminent)
            },
            content: {
                VStack(alignment: .leading, spacing: QMXSpacing.md) {
                    switch module {
                    case .identity:
                        editorIdentity(specBinding)
                    case .model:
                        editorModel(specBinding)
                    case .mandate:
                        editorMandate(specBinding)
                    case .tools:
                        editorTools(specBinding)
                    case .output:
                        editorOutput(specBinding)
                    case .verifier:
                        editorVerifier(specBinding)
                    }
                }
            }
        )
    }

    private func editorIdentity(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                qmxInputField("显示名称", placeholder: "例如：财务发票核对员", text: spec.identity.name)
                qmxInputField("唯一标识 (slug)", placeholder: "lowercase_slug", text: spec.identity.slug, mono: true, disabled: !store.isCreatingNew)
            }
            qmxInputField("职责简介", placeholder: "一句话描述该专职代理擅长的工作", text: spec.identity.description)

            VStack(alignment: .leading, spacing: 6) {
                Text("图标").font(QMXTypography.label).foregroundStyle(QMXTheme.textSecondary)
                HStack(spacing: 6) {
                    ForEach(store.options.iconPresets.prefix(8), id: \.self) { sym in
                        let selected = spec.wrappedValue.identity.icon == sym
                        Button {
                            spec.wrappedValue.identity.icon = sym
                        } label: {
                            Image(systemName: sym)
                                .font(QMXTypography.body)
                                .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                                .frame(width: 30, height: 30)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(selected ? QMXTheme.accentSoft : QMXTheme.quickEntryKeycapFill)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            qmxInputField(
                "@ 触发别名（逗号分隔）",
                placeholder: "@发票核对, @invoice",
                text: csvBinding(spec.identity.triggers.mentions, key: "identity.mentions"),
                mono: true
            )
        }
    }

    private func editorModel(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            qmxSegmentedRow(
                label: "思考强度",
                options: [("off", "关闭"), ("low", "低"), ("medium", "中"), ("high", "高")],
                selection: spec.model.thinkingEffort
            )
            qmxStepperRow("最大执行步数", value: spec.model.maxSteps, range: 2...64, step: 2)
            qmxStepperRow("验收不通过最大返工次数", value: spec.model.maxReworks, range: 0...3, step: 1)
        }
    }

    private func editorMandate(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("允许联网访问").font(QMXTypography.label).foregroundStyle(QMXTheme.textPrimary)
                    Text("关闭后底层代码将完全阻断外网请求").font(QMXTypography.caption).foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer()
                Toggle("", isOn: spec.mandate.allowNetwork).labelsHidden().toggleStyle(.switch).controlSize(.small)
            }
            qmxSegmentedRow(
                label: "终端 Shell 策略",
                options: [("deny", "禁止"), ("safe_only", "仅安全命令"), ("confirm", "需审批")],
                selection: spec.mandate.shellPolicy
            )
            qmxSegmentedRow(
                label: "工作区写入策略",
                options: [("read_only", "只读"), ("propose_diff", "提议 Diff"), ("direct", "直接写入")],
                selection: spec.mandate.surfaceWritePolicy
            )
        }
    }

    private func editorTools(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("装配能力包（固定字典序以保护 KV Cache）")
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textSecondary)

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 135), spacing: 8)], spacing: 8) {
                ForEach(store.options.packs, id: \.self) { pack in
                    let active = spec.wrappedValue.tools.allowedPacks.contains(pack)
                    Button {
                        var packs = spec.wrappedValue.tools.allowedPacks
                        if active {
                            packs.removeAll { $0 == pack }
                        } else {
                            packs.append(pack)
                        }
                        spec.wrappedValue.tools.allowedPacks = packs
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: active ? "checkmark.circle.fill" : "circle")
                                .font(QMXTypography.caption)
                                .foregroundStyle(active ? QMXTheme.success : QMXTheme.textTertiary)
                            Text(WorkerOptions.packLabel(pack))
                                .font(QMXTypography.label)
                                .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(active ? QMXTheme.quickEntryPillFillActive : QMXTheme.quickEntryKeycapFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(active ? QMXTheme.borderSubtle : QMXTheme.hairline, lineWidth: 0.5)
                        )
                    }
                    .buttonStyle(.plain)
                }
            }

            qmxInputField(
                "显式禁用工具（逗号分隔）",
                placeholder: "shell_exec, web_image_search",
                text: csvBinding(spec.tools.disableTools, key: "tools.disabled"),
                mono: true
            )
        }
    }

    private func editorOutput(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            qmxSegmentedRow(
                label: "默认产出面",
                options: [
                    ("chat_report", "对话报告"),
                    ("live_doc", "活文档"),
                    ("live_sheet", "智能表"),
                    ("file_bundle", "产物包"),
                ],
                selection: spec.output.defaultSurface
            )

            VStack(alignment: .leading, spacing: 6) {
                Text("专职执行指令")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textSecondary)
                TextEditor(text: spec.output.systemInstructions)
                    .font(QMXTypography.bodyMono)
                    .scrollContentBackground(.hidden)
                    .padding(8)
                    .frame(minHeight: 160)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.quickEntryKeycapFill)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                    )
            }
        }
    }

    private func editorVerifier(_ spec: Binding<WorkerSpec>) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("强制包含真实来源 URL").font(QMXTypography.body).foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Toggle("", isOn: spec.verifier.requireSourceURLs).labelsHidden().toggleStyle(.switch).controlSize(.small)
            }
            HStack {
                Text("检查表格公式错误（#REF! / #DIV/0!）").font(QMXTypography.body).foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Toggle("", isOn: spec.verifier.checkFormulas).labelsHidden().toggleStyle(.switch).controlSize(.small)
            }
            qmxInputField(
                "必填章节（逗号分隔）",
                placeholder: "核对结论, 风险提示",
                text: csvBinding(spec.verifier.requireNonEmptySections, key: "verifier.sections")
            )
            qmxInputField(
                "必填表格列（逗号分隔）",
                placeholder: "日期, 金额, 发票号",
                text: csvBinding(spec.verifier.requiredColumns, key: "verifier.columns")
            )
        }
    }

    // MARK: - Precision Custom Form Controls

    private func qmxInputField(
        _ label: String,
        placeholder: String,
        text: Binding<String>,
        mono: Bool = false,
        disabled: Bool = false
    ) -> some View {
        QMXInputField(label: label, placeholder: placeholder, text: text, mono: mono, disabled: disabled)
    }

    private func qmxSegmentedRow(
        label: String,
        options: [(String, String)],
        selection: Binding<String>
    ) -> some View {
        HStack(spacing: QMXSpacing.ms) {
            Text(label)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            QMXSegmentedControl(options: options.map { ($0.0, $0.1) }, selection: selection)
        }
    }

    private func qmxStepperRow(
        _ label: String,
        value: Binding<Int>,
        range: ClosedRange<Int>,
        step: Int
    ) -> some View {
        QMXStepperRow(label: label, value: value, range: range, step: step)
    }

    // MARK: - Loading & Empty States

    private var loadingState: some View {
        QMXPageStateView(style: .loading, title: "正在加载专职代理工作室…")
    }

    private var emptyOnboardingState: some View {
        QMXPageStateView(
            style: store.statusIsError ? .error : .empty,
            title: store.statusIsError ? "专职代理加载失败" : "打造你的第一位专职代理",
            message: store.statusMessage.isEmpty ? nil : store.statusMessage,
            actionTitle: store.statusIsError ? "重新加载" : "立即对话新建",
            action: {
                if store.statusIsError {
                    Task { await store.reload(brainClient: brainClient) }
                } else {
                    store.openBlankCustom()
                }
            },
            secondaryActionTitle: store.statusIsError ? "立即对话新建" : "重新加载",
            secondaryAction: {
                if store.statusIsError {
                    store.openBlankCustom()
                } else {
                    Task { await store.reload(brainClient: brainClient) }
                }
            }
        )
    }

    // MARK: - Helpers

    private func submitComposer() {
        Task {
            await store.sendCoBuildMessage(brainClient: brainClient)
        }
    }

    private func requestSwitch(_ target: WorkerSwitchTarget) {
        if store.hasUnsavedChanges {
            pendingSwitchTarget = target
        } else {
            applySwitch(target)
        }
    }

    private func applySwitch(_ target: WorkerSwitchTarget) {
        switch target {
        case .overview:
            store.closeWorkbench()
        case .existing(let item):
            store.openWorkbench(for: item)
        case .newBlank:
            store.openBlankCustom()
        }
    }

    private func specBadge(_ text: String, fg: Color, bg: Color, mono: Bool = false) -> some View {
        Text(text)
            .font(mono ? QMXTypography.bodyMono : QMXTypography.caption)
            .foregroundStyle(fg)
            .lineLimit(1)
    }

    private func shellLabel(_ policy: String) -> String {
        switch policy {
        case "safe_only": return "Shell 仅安全命令"
        case "confirm": return "Shell 需审批"
        default: return "禁 Shell"
        }
    }

    private func writePolicyLabel(_ policy: String) -> String {
        switch policy {
        case "read_only": return "只读"
        case "direct": return "直接写入"
        default: return "提议 Diff"
        }
    }

    private func surfaceLabel(_ surface: String) -> String {
        switch surface {
        case "live_doc": return "活文档"
        case "live_sheet": return "智能表"
        case "file_bundle": return "产物包"
        default: return "对话报告"
        }
    }

    private func csvBinding(_ list: Binding<[String]>, key: String) -> Binding<String> {
        Binding(
            get: { csvDrafts[key] ?? list.wrappedValue.joined(separator: ", ") },
            set: { raw in
                csvDrafts[key] = raw
                list.wrappedValue = raw
                    .split(whereSeparator: { $0 == "," || $0 == "，" })
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
            }
        )
    }
}

private struct FlowTagsRow: View {
    let items: [String]

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 5) {
                ForEach(items, id: \.self) { label in
                    Text(label)
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 3)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                                .fill(QMXTheme.quickEntryKeycapFill)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                }
            }
        }
    }
}
