import SwiftUI

/// Split Co-Builder Studio (Concept D) with Existing Workers Overview:
/// 1. Default landing: Smoked-glass Existing Workers Overview + Create New entry
/// 2. Studio mode: Left Conversational AI Co-Builder + Right Live 2x3 Spec Matrix
struct WorkersCenterView: View {
    @ObservedObject var brainClient: BrainClient
    @StateObject private var store: WorkersStore
    @State private var editingModule: WorkerModuleID? = nil
    @State private var hoveredModule: WorkerModuleID? = nil
    @State private var hoveredWorkerSlug: String? = nil
    @State private var csvDrafts: [String: String] = [:]
    @State private var pendingSwitchTarget: WorkerSwitchTarget? = nil
    @State private var showDeleteConfirm = false
    @State private var selectedProposal: WorkerProposal? = nil
    @State private var compactStudioPane: CompactStudioPane = .spec
    private let isPreviewMode: Bool

    private enum CompactStudioPane: String, CaseIterable, Hashable {
        case conversation = "对话"
        case spec = "规格"
    }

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
    init(brainClient: BrainClient, previewStore: WorkersStore) {
        self.brainClient = brainClient
        self.isPreviewMode = true
        _store = StateObject(wrappedValue: previewStore)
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
        .sheet(item: $editingModule) { module in
            moduleEditorSheet(module)
        }
        .sheet(item: $selectedProposal) { proposal in
            WorkerProposalDiffSheet(
                proposal: proposal,
                isMutating: store.mutatingProposalIDs.contains(proposal.id),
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
                subtitle: "选择已有专职代理进入对话协作工作室，或随时新建一位专属代理。",
                statusText: "共 \(store.items.count) 位 · \(enabledCount) 位在岗"
            ) {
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
                    Label("新建专职代理", systemImage: "plus")
                }
                .buttonStyle(.qmxProminent)
            }
        } content: {
            VStack(spacing: 0) {
                HStack(spacing: QMXSpacing.ms) {
                    QMXSegmentedControl(
                        options: WorkersStore.ScopeFilter.allCases.map { ($0, $0.rawValue) },
                        selection: $store.scopeFilter
                    )
                    Spacer()
                    QMXSearchField(text: $store.searchQuery, placeholder: "搜索名称、能力包或 @别名…")
                }
                .padding(.horizontal, QMXSpacing.pageInset)
                .padding(.bottom, 14)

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
                        LazyVGrid(
                            columns: [
                                GridItem(.flexible(minimum: 300), spacing: 14),
                                GridItem(.flexible(minimum: 300), spacing: 14),
                            ],
                            spacing: 14
                        ) {
                            ForEach(store.filteredItems) { item in
                                overviewWorkerCard(item)
                            }
                            newWorkerEntryCard
                        }
                        .padding(.horizontal, QMXSpacing.pageInset)
                        .padding(.vertical, 20)
                    }
                    .scrollIndicators(.hidden)
                }
            }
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
                        .foregroundStyle(isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isHovered ? QMXTheme.driveGlassControlActive : QMXTheme.quickEntryKeycapFill)
                        )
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
        QMXCardContainer(isDashed: true, action: {
            store.openBlankCustom()
        }) {
            VStack(spacing: QMXSpacing.sm) {
                ZStack {
                    Circle()
                        .fill(QMXTheme.accentSoft)
                        .frame(width: 40, height: 40)
                    Image(systemName: "wand.and.stars")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.accent)
                }
                Text("新建专职代理")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("用一句话描述职责，在对话工作室中生成 6 模块规格并隔离试跑")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 260)
            }
            .frame(maxWidth: .infinity, minHeight: 158)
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
                let isWide = geometry.size.width >= 920
                if isWide {
                    HStack(spacing: 0) {
                        coBuilderChatPane(isWide: true)
                            .frame(width: 392)
                            .background(QMXTheme.driveListGlassSurface)

                        Rectangle()
                            .fill(QMXTheme.driveListDivider)
                            .frame(width: 1)

                        liveSpecPane(isCompact: false)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else {
                    VStack(spacing: 0) {
                        HStack(spacing: QMXSpacing.ms) {
                            Button {
                                requestSwitch(.overview)
                            } label: {
                                Image(systemName: "chevron.left")
                            }
                            .buttonStyle(.qmxIcon)
                            .accessibilityLabel("全部代理")
                            .help("返回已有专职代理总览")

                            QMXSegmentedControl(
                                options: CompactStudioPane.allCases.map { ($0, $0.rawValue) },
                                selection: $compactStudioPane
                            )
                            Spacer()
                        }
                        .padding(.horizontal, QMXSpacing.md)
                        .padding(.vertical, QMXSpacing.sm)
                        .background(QMXTheme.listSurface)
                        .overlay(alignment: .bottom) {
                            Rectangle().fill(QMXTheme.driveListDivider).frame(height: 0.75)
                        }

                        if compactStudioPane == .conversation {
                            coBuilderChatPane(isWide: false)
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                                .background(QMXTheme.driveListGlassSurface)
                        } else {
                            liveSpecPane(isCompact: true)
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                        }
                    }
                }
            }
        }
    }

    // MARK: - Left Pane: AI Co-Builder Chat + Inline Dry-Run

    private func coBuilderChatPane(isWide: Bool) -> some View {
        VStack(spacing: 0) {
            QMXPaneHeader {
                HStack(spacing: QMXSpacing.sm) {
                    Button {
                        requestSwitch(.overview)
                    } label: {
                        HStack(spacing: QMXSpacing.xs) {
                            Image(systemName: "chevron.left")
                                .font(QMXTypography.label)
                            Text("全部代理")
                                .font(QMXTypography.label)
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                    .help("返回已有专职代理总览")

                    Image(systemName: "sparkles")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.accent)
                    Text("代理架构师")
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                }
            } trailing: {
                Button {
                    requestSwitch(.newBlank)
                } label: {
                    Image(systemName: "plus")
                }
                .buttonStyle(.qmxIcon)
                .accessibilityLabel("新建专职代理")
                .help("新建专职代理")
            }

            // Chat Stream
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 14) {
                        if store.coBuildMessages.isEmpty {
                            coBuilderWelcomeCard(isWide: isWide)
                        } else {
                            ForEach(store.coBuildMessages) { msg in
                                coBuildBubble(msg)
                                    .id(msg.id)
                            }
                        }

                        if store.isDrafting || store.isDryRunning {
                            HStack(spacing: 8) {
                                QMXRingSpinner(size: 12, lineWidth: 1.75, color: QMXTheme.accent)
                                Text(store.isDryRunning ? "正在临时 Git Worktree 中隔离试跑…" : "正在更新 6 模块规格书…")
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
                    ? (isWide
                        ? "用一句话新建或修改右侧规格，输入 @ / 引用文档或表格…"
                        : "用一句话新建或修改规格页，输入 @ / 引用文档或表格…")
                    : "输入测试语句，或 @ 引用工作区表格在临时 Worktree 试跑…",
                isBusy: store.isDrafting || store.isDryRunning,
                busyStatusText: store.isDryRunning ? "正在临时 Git Worktree 中隔离试跑…" : "正在更新 6 模块规格书…",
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

    private func coBuilderWelcomeCard(isWide: Bool) -> some View {
        let workerName = store.editingSpec?.identity.name ?? "专职代理"
        return QMXCardContainer {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
            VStack(alignment: .leading, spacing: 5) {
                Text(store.isCreatingNew ? "描述你想打造的专职代理" : "正在协作调整「\(workerName)」")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(isWide
                    ? "直接说需求就能实时改写右侧 6 模块规格，或切到「隔离试跑」在临时 Git Worktree 验收效果。"
                    : "直接说需求就能实时改写规格页，或切到「隔离试跑」在临时 Git Worktree 验收效果。")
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
                modeLabel: msg.mode == .dryRun ? "⚗ 隔离试跑" : "✦ 构建指令",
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
                    FlowTagsRow(items: msg.changedModules.map { "\($0.indexLabel) \($0.title)" })
                }

                if let report = msg.dryRunReport {
                    inlineDryRunReportCard(report)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func inlineDryRunReportCard(_ report: WorkerDryRunReport) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            // Verifier Seal Banner
            HStack(spacing: 6) {
                Image(systemName: report.verifierPassed ? "checkmark.seal.fill" : "exclamationmark.triangle.fill")
                    .font(QMXTypography.caption)
                    .foregroundStyle(report.verifierPassed ? QMXTheme.success : QMXTheme.warning)
                Text(report.verifierPassed ? "确定性验收通过" : "验收未通过")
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

    private func liveSpecPane(isCompact: Bool) -> some View {
        let spec = store.editingSpec ?? WorkerSpec.blankCustom()
        let tint = spec.identity.swiftUIColor
        let stats = store.currentListItem?.stats ?? .empty

        return VStack(spacing: 0) {
            // Top Studio Header
            QMXPaneHeader {
                HStack(spacing: QMXSpacing.sm) {
                // Worker Switcher Dropdown
                Menu {
                    if !store.items.isEmpty {
                        Section("已配置的专职代理") {
                            ForEach(store.items) { item in
                                Button {
                                    requestSwitch(.existing(item))
                                } label: {
                                    let mark = item.slug == spec.slug ? "✓ " : ""
                                    let state = item.spec.identity.enabled ? "" : "（已停用）"
                                    Text("\(mark)\(item.spec.identity.name)\(state) · 7天 \(item.stats.runs7d)次")
                                }
                            }
                        }
                        Divider()
                    }
                    Button {
                        requestSwitch(.newBlank)
                    } label: {
                        Label("新建空白专职代理", systemImage: "plus")
                    }
                    Button {
                        Task { await store.reload(brainClient: brainClient) }
                    } label: {
                        Label("刷新代理列表与统计", systemImage: "arrow.clockwise")
                    }
                } label: {
                    HStack(spacing: 9) {
                        ZStack {
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(tint.opacity(0.16))
                                .frame(width: 28, height: 28)
                            Image(systemName: spec.identity.icon)
                                .font(QMXTypography.cardTitle)
                                .foregroundStyle(tint)
                        }

                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 5) {
                                Text(spec.identity.name)
                                    .font(QMXTypography.rowTitle)
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Image(systemName: "chevron.down")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                            Text(spec.identity.triggers.mentions.first ?? "@\(spec.slug)")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.driveGlassTrack)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.driveGlassBorder, lineWidth: 0.5)
                    )
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()

                // Origin & Dirty Pill
                Text(store.isCreatingNew ? "新草稿" : (spec.identity.builtin ? "内置" : "自定义"))
                    .font(QMXTypography.label)
                    .foregroundStyle(spec.identity.builtin ? QMXTheme.textSecondary : QMXTheme.accent)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(spec.identity.builtin ? QMXTheme.quickEntryKeycapFill : QMXTheme.accentSoft))

                if store.hasUnsavedChanges {
                    HStack(spacing: 4) {
                        Circle().fill(QMXTheme.warning).frame(width: 5.5, height: 5.5)
                        Text("未保存")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.warning)
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(QMXTheme.warningSoft))
                } else if !isCompact && stats.runs7d > 0 {
                    Text("7天 \(stats.runs7d)次 · \(stats.successRateLabel)")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Capsule().fill(QMXTheme.quickEntryKeycapFill))
                }

                }
            } trailing: {
                HStack(spacing: QMXSpacing.sm) {
                if !store.isCreatingNew {
                    Toggle("", isOn: Binding(
                        get: { spec.identity.enabled },
                        set: { newVal in
                            Task { await store.toggle(slug: spec.slug, enabled: newVal, brainClient: brainClient) }
                        }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .help(spec.identity.enabled ? "已启用，点击停用" : "已停用，点击启用")
                }

                if !store.isCreatingNew && !spec.identity.builtin {
                    Button {
                        showDeleteConfirm = true
                    } label: {
                        Image(systemName: "trash")
                    }
                    .buttonStyle(.qmxDestructive)
                    .disabled(store.isSaving)
                    .accessibilityLabel("删除此专职代理")
                    .help("删除此专职代理")
                }

                Button {
                    Task { await store.saveEditing(brainClient: brainClient) }
                } label: {
                    Text(store.isSaving ? "提交中…" : (store.isCreatingNew ? "发布并提交 Git" : "保存并提交 Git"))
                }
                .buttonStyle(.qmxProminent)
                .disabled(store.isSaving || !store.hasUnsavedChanges)
                .opacity((store.isSaving || !store.hasUnsavedChanges) ? 0.42 : 1.0)
                }
            }

            if !store.statusMessage.isEmpty {
                QMXInlineStatusBanner(
                    message: store.statusMessage,
                    isError: store.statusIsError,
                    onDismiss: { store.statusMessage = "" }
                )
                .padding(.horizontal, 22)
                .padding(.top, QMXSpacing.ms)
            }

            // Live 2x3 Spec Cards
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack {
                        Text("活规格说明书 · 6 模块")
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textSecondary)
                        Spacer()
                        if !isCompact {
                            Text("点击任意模块可直接微调")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }

                    LazyVGrid(
                        columns: isCompact
                            ? [GridItem(.flexible(minimum: 220), spacing: 14)]
                            : [
                                GridItem(.flexible(minimum: 220), spacing: 14),
                                GridItem(.flexible(minimum: 220), spacing: 14),
                            ],
                        spacing: 14
                    ) {
                        specTile(.identity, spec: spec) {
                            VStack(alignment: .leading, spacing: 8) {
                                Text(spec.identity.description.isEmpty ? "暂无职责描述，点击补充或直接告诉左侧架构师。" : spec.identity.description)
                                    .font(QMXTypography.body)
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .lineLimit(3)
                                    .lineSpacing(3)
                                HStack(spacing: 5) {
                                    Text(spec.slug)
                                        .font(QMXTypography.monoLabel)
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 2)
                                        .background(RoundedRectangle(cornerRadius: QMXTheme.keycapRadius).fill(QMXTheme.quickEntryKeycapFill))
                                    ForEach(spec.identity.triggers.mentions.prefix(2), id: \.self) { mention in
                                        Text(mention)
                                            .font(QMXTypography.monoLabel)
                                            .foregroundStyle(QMXTheme.accent)
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 2)
                                            .background(RoundedRectangle(cornerRadius: QMXTheme.keycapRadius).fill(QMXTheme.accentSoft))
                                    }
                                }
                            }
                        }

                        specTile(.model, spec: spec) {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack(spacing: 6) {
                                    specBadge(spec.model.effortLabel, fg: QMXTheme.textPrimary, bg: QMXTheme.quickEntryPillFill)
                                    specBadge("≤ \(spec.model.maxSteps) 步", fg: QMXTheme.textSecondary, bg: QMXTheme.quickEntryKeycapFill, mono: true)
                                    specBadge("返工 ≤ \(spec.model.maxReworks)", fg: QMXTheme.textSecondary, bg: QMXTheme.quickEntryKeycapFill, mono: true)
                                }
                                Text("超时上限 \(spec.model.maxWallSeconds)s · 成本上限 ¥\(String(format: "%.1f", spec.model.maxCostCny))")
                                    .font(QMXTypography.monoLabel)
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                        }

                        specTile(.mandate, spec: spec, badgeText: "Harness 强拦截", badgeColor: QMXTheme.warning) {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack(spacing: 6) {
                                    specBadge(
                                        spec.mandate.allowNetwork ? "允许联网" : "禁止联网",
                                        fg: spec.mandate.allowNetwork ? QMXTheme.success : QMXTheme.danger,
                                        bg: spec.mandate.allowNetwork ? QMXTheme.successSoft : QMXTheme.dangerSoft
                                    )
                                    specBadge(
                                        shellLabel(spec.mandate.shellPolicy),
                                        fg: spec.mandate.shellPolicy == "deny" ? QMXTheme.danger : QMXTheme.warning,
                                        bg: spec.mandate.shellPolicy == "deny" ? QMXTheme.dangerSoft : QMXTheme.warningSoft
                                    )
                                    specBadge(
                                        writePolicyLabel(spec.mandate.surfaceWritePolicy),
                                        fg: QMXTheme.accent,
                                        bg: QMXTheme.accentSoft
                                    )
                                }
                                Text("硬边界由代码层强制执行，不依赖模型提示词自觉。")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                        }

                        specTile(.tools, spec: spec, badgeText: "\(store.currentListItem?.resolvedTools.count ?? spec.tools.allowedPacks.count * 3) 工具", badgeColor: QMXTheme.textSecondary) {
                            VStack(alignment: .leading, spacing: 8) {
                                if spec.tools.allowedPacks.isEmpty {
                                    Text("未装配能力包")
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(QMXTheme.textTertiary)
                                } else {
                                    FlowTagsRow(items: spec.tools.allowedPacks.map(WorkerOptions.packLabel))
                                }
                                if !spec.tools.disableTools.isEmpty {
                                    Text("显式禁用：\(spec.tools.disableTools.joined(separator: ", "))")
                                        .font(QMXTypography.monoLabel)
                                        .foregroundStyle(QMXTheme.danger.opacity(0.85))
                                        .lineLimit(1)
                                }
                            }
                        }

                        specTile(.output, spec: spec, badgeText: surfaceLabel(spec.output.defaultSurface), badgeColor: QMXTheme.accent) {
                            Text(
                                spec.output.systemInstructions.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                    ? "暂无专职执行指令，点击编辑或直接对话补充。"
                                    : spec.output.systemInstructions
                            )
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(4)
                            .lineSpacing(3)
                        }

                        specTile(.verifier, spec: spec) {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack(spacing: 6) {
                                    specBadge(
                                        spec.verifier.checkFormulas ? "公式报错巡检" : "未开公式巡检",
                                        fg: spec.verifier.checkFormulas ? QMXTheme.success : QMXTheme.textTertiary,
                                        bg: spec.verifier.checkFormulas ? QMXTheme.successSoft : QMXTheme.quickEntryKeycapFill
                                    )
                                    specBadge(
                                        spec.verifier.requireSourceURLs ? "强制来源 URL" : "来源可选",
                                        fg: spec.verifier.requireSourceURLs ? QMXTheme.success : QMXTheme.textTertiary,
                                        bg: spec.verifier.requireSourceURLs ? QMXTheme.successSoft : QMXTheme.quickEntryKeycapFill
                                    )
                                }
                                let cols = spec.verifier.requiredColumns.isEmpty ? "无" : spec.verifier.requiredColumns.joined(separator: " · ")
                                let secs = spec.verifier.requireNonEmptySections.isEmpty ? "无" : spec.verifier.requireNonEmptySections.joined(separator: " · ")
                                Text("必填列：\(cols)   |   必填章节：\(secs)")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(2)
                            }
                        }
                    }
                }
                .padding(22)
            }
            .scrollIndicators(.hidden)
        }
    }

    private func specTile<Content: View>(
        _ module: WorkerModuleID,
        spec: WorkerSpec,
        badgeText: String? = nil,
        badgeColor: Color = QMXTheme.accent,
        @ViewBuilder content: () -> Content
    ) -> some View {
        let isFlashed = store.recentlyUpdatedModules.contains(module)
        let isHovered = hoveredModule == module
        return QMXCardContainer(isHighlighted: isHovered, isUpdated: isFlashed, action: {
            editingModule = module
        }) {
            VStack(alignment: .leading, spacing: 11) {
                HStack(spacing: 8) {
                    Text(module.indexLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(isFlashed ? QMXTheme.success : QMXTheme.accent)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                                .fill(isFlashed ? QMXTheme.successSoft : QMXTheme.accentSoft)
                        )

                    Text(module.title)
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)

                    Spacer(minLength: 4)

                    if isFlashed {
                        Text("刚更新")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.success)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(QMXTheme.successSoft))
                    } else if let badgeText {
                        Text(badgeText)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(badgeColor)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(badgeColor.opacity(0.13)))
                    } else {
                        Image(systemName: "slider.horizontal.3")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .opacity(isHovered ? 0.9 : 0.45)
                    }
                }

                content()
                    .frame(maxWidth: .infinity, alignment: .leading)

                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, minHeight: 104, alignment: .topLeading)
        }
        .onHover { inside in
            withAnimation(.easeOut(duration: 0.14)) {
                hoveredModule = inside ? module : (hoveredModule == module ? nil : hoveredModule)
            }
        }
    }

    // MARK: - Module Precision Quick-Editor Sheet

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
                    editingModule = nil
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
            .font(mono ? QMXTypography.bodyMono : QMXTypography.body)
            .foregroundStyle(fg)
            .padding(.horizontal, 7)
            .padding(.vertical, 3)
            .background(Capsule().fill(bg))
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
