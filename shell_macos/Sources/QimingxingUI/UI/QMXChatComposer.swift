import AppKit
import SwiftUI

/// Unified floating rounded chat composer shared across all conversation surfaces
/// (Main Conversation Threads, Worker Co-Builder Studio, and any future chat panels).
/// Guarantees identical visual chrome AND full context capabilities:
/// - Local file attachments (`+` picker)
/// - Workspace context references (`引用` button or typing `@` / `/` for Smart Sheets, Live Docs & Topics)
/// - Live model selector (`brainClient.activeProfile`)
/// - Voice input trigger (`mic`)
/// - Circular monochrome Send / Stop button
struct QMXChatComposer<LeadingAccessory: View>: View {
    @ObservedObject var brainClient: BrainClient
    @Binding var text: String
    @Binding var attachments: [StagedAttachment]
    @Binding var contextRefs: [QuickEntryContextRef]
    let placeholder: String
    var isBusy: Bool = false
    var busyStatusText: String? = nil
    var contextHint: String? = nil
    var submitIcon: String = "arrow.up"
    var submitHelp: String = "发送 (↵)"
    var onSubmit: () -> Void
    var onCancel: (() -> Void)? = nil
    @ViewBuilder var leadingAccessory: () -> LeadingAccessory

    @State private var showRefPopover = false
    @State private var refQuery = ""
    @State private var refCandidates: [QuickEntryContextCandidate] = []
    @State private var isLoadingRefs = false
    @State private var isUploadingAttachment = false

    private var hasInput: Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
            || !contextRefs.isEmpty
    }

    private var canSend: Bool {
        hasInput && !isBusy && !isUploadingAttachment
    }

    private var activeModelName: String {
        if let match = brainClient.profiles.first(where: { $0.name == brainClient.activeProfile }) {
            return match.label.isEmpty ? match.name : match.label
        }
        return brainClient.activeProfile.isEmpty ? "默认模型" : brainClient.activeProfile
    }

    private var compactModelName: String {
        let name = activeModelName
        return name.count > 10 ? String(name.prefix(9)) + "…" : name
    }

    private var filteredCandidates: [QuickEntryContextCandidate] {
        let needle = refQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else { return refCandidates }
        return refCandidates.filter {
            $0.title.lowercased().contains(needle)
                || $0.ref.lowercased().contains(needle)
                || $0.subtitle.lowercased().contains(needle)
        }
    }

    var body: some View {
        VStack(spacing: 8) {
            if isBusy, let status = busyStatusText, !status.isEmpty {
                HStack(spacing: 7) {
                    QMXRingSpinner(size: 11, lineWidth: 1.75, color: QMXTheme.accent)
                    Text(status)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
                .padding(.horizontal, 12)
                .frame(height: 26)
                .background(
                    Capsule(style: .continuous)
                        .fill(QMXTheme.surfaceRaised)
                )
                .overlay(
                    Capsule(style: .continuous)
                        .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                )
                .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            VStack(spacing: 0) {
                // Unified context strip: workspace @ refs + staged file attachments
                if !contextRefs.isEmpty || !attachments.isEmpty || isUploadingAttachment {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(contextRefs) { ref in
                                HStack(spacing: 5) {
                                    Image(systemName: kindIcon(ref.kind))
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(kindColor(ref.kind))
                                    Text("@ \(ref.displayLabel)")
                                        .font(.system(size: 12))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Button {
                                        contextRefs.removeAll { $0.id == ref.id }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 9, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    }
                                    .buttonStyle(.plain)
                                }
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(QMXTheme.quickEntryPillFill)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                                )
                            }

                            ForEach(attachments) { att in
                                HStack(spacing: 5) {
                                    Image(systemName: "paperclip")
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(QMXTheme.accent)
                                    Text(att.filename)
                                        .font(.system(size: 12, design: .monospaced))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Button {
                                        attachments.removeAll { $0.id == att.id }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 9, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    }
                                    .buttonStyle(.plain)
                                }
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(QMXTheme.accentSoft)
                                )
                            }

                            if isUploadingAttachment {
                                HStack(spacing: 5) {
                                    ProgressView().controlSize(.mini).scaleEffect(0.75)
                                    Text("上传中…")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(QMXTheme.textTertiary)
                                }
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(QMXTheme.quickEntryKeycapFill)
                                )
                            }
                        }
                        .padding(.horizontal, 14)
                        .padding(.top, 10)
                    }
                }

                if let hint = contextHint, !hint.isEmpty {
                    Text(hint)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .padding(.horizontal, 16)
                        .padding(.top, 8)
                }

                // Multiline Input
                TextField(placeholder, text: $text, axis: .vertical)
                    .textFieldStyle(.plain)
                    .font(.system(size: 14.5))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1...7)
                    .padding(.horizontal, 16)
                    .padding(.top, 13)
                    .padding(.bottom, 10)
                    .onChange(of: text) { newVal in
                        if newVal == "/" || newVal.hasSuffix(" /") || newVal == "@" || newVal.hasSuffix(" @") {
                            Task { await openRefPopover() }
                        }
                    }
                    .onSubmit {
                        if canSend { onSubmit() }
                    }

                ViewThatFits(in: .horizontal) {
                    toolbar(compact: false)
                    toolbar(compact: true)
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 10)
            }
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                    .fill(QMXTheme.cardSurface)
                    .shadow(color: QMXTheme.cardShadow.opacity(0.95), radius: 8, y: 2)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                    .strokeBorder(QMXTheme.cardBorderHover.opacity(0.75), lineWidth: 0.85)
            )
        }
    }

    private func toolbar(compact: Bool) -> some View {
        HStack(spacing: compact ? 6 : 8) {
            Button {
                pickLocalAttachment()
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(attachments.isEmpty ? QMXTheme.textSecondary : QMXTheme.accent)
                    .frame(width: 28, height: 28)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(attachments.isEmpty ? Color.clear : QMXTheme.accentSoft)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            }
            .buttonStyle(.plain)
            .help("附带本地文件")

            Button {
                Task { await openRefPopover() }
            } label: {
                if compact {
                    Image(systemName: "at")
                        .font(QMXTypography.label)
                        .foregroundStyle(
                            (showRefPopover || !contextRefs.isEmpty)
                                ? QMXTheme.textPrimary
                                : QMXTheme.textSecondary
                        )
                        .frame(width: 28, height: 28)
                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                } else {
                    HStack(spacing: 4) {
                        Image(systemName: "at")
                            .font(QMXTypography.label)
                        Text(contextRefs.isEmpty ? "引用" : "引用 \(contextRefs.count)")
                            .font(QMXTypography.label)
                    }
                    .foregroundStyle(
                        (showRefPopover || !contextRefs.isEmpty)
                            ? QMXTheme.textPrimary
                            : QMXTheme.textSecondary
                    )
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(
                                (showRefPopover || !contextRefs.isEmpty)
                                    ? QMXTheme.quickEntryPillFillActive
                                    : QMXTheme.surfaceRaised.opacity(0.7)
                            )
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                }
            }
            .buttonStyle(.plain)
            .popover(isPresented: $showRefPopover, arrowEdge: .top) {
                refPopoverContent
            }
            .help("引用工作区智能表、文档或主题（输入 @ 或 / 也可呼出）")

            leadingAccessory()

            Spacer(minLength: compact ? 4 : 8)

            if !brainClient.profiles.isEmpty {
                QMXDropdownButton(
                    variant: .secondary,
                    options: brainClient.profiles.map { profile in
                        let label = profile.label.isEmpty ? profile.name : profile.label
                        return QMXDropdownOption(
                            id: profile.name,
                            title: label,
                            subtitle: profile.model.isEmpty || profile.model == label ? nil : profile.model,
                            icon: "cpu",
                            isSelected: profile.name == brainClient.activeProfile
                        ) {
                            brainClient.setActiveProfile(profile.name)
                        }
                    },
                    arrowEdge: .top,
                    minMenuWidth: 204,
                    customTint: QMXTheme.textSecondary,
                    customFill: Color.clear
                ) {
                    Text(compact ? compactModelName : activeModelName)
                        .font(compact ? QMXTypography.caption : QMXTypography.label)
                        .lineLimit(1)
                }
                .accessibilityLabel("选择模型：\(activeModelName)")
            } else if compact {
                Image(systemName: "cpu")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 28, height: 28)
            } else {
                Text(activeModelName)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            Button {
                NotificationCenter.default.post(name: .qmxToggleWalkieTalkie, object: nil)
            } label: {
                Image(systemName: "mic")
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 28, height: 28)
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            }
            .buttonStyle(.plain)
            .help("语音输入")

            if isBusy, let onCancel {
                Button(action: onCancel) {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(QMXTheme.danger)
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.dangerSoft)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(QMXTheme.danger.opacity(0.35), lineWidth: 0.75)
                        )
                }
                .buttonStyle(.plain)
                .help("停止生成")
            } else {
                Button(action: onSubmit) {
                    Image(systemName: submitIcon)
                        .font(.system(size: 11.5, weight: .bold))
                        .foregroundStyle(canSend ? QMXTheme.primaryText : QMXTheme.textTertiary)
                        .frame(width: 28, height: 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(canSend ? QMXTheme.primaryFill : QMXTheme.surfaceRaised)
                        )
                }
                .buttonStyle(.plain)
                .disabled(!canSend)
                .help(submitHelp)
            }
        }
    }

    // MARK: - Unified Workspace Reference Popover (Sheets + Docs + Topics)

    private var refPopoverContent: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("@ 工作区上下文")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text("已选 \(contextRefs.count)/8")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.6)

            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("搜索脉络、智能表、文档或主题…", text: $refQuery)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textPrimary)
            }
            .padding(.horizontal, 9)
            .frame(height: 28)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(QMXTheme.quickEntryKeycapFill)
            )
            .padding(.horizontal, 10)
            .padding(.vertical, 7)

            if isLoadingRefs {
                HStack {
                    Spacer()
                    ProgressView().controlSize(.small).padding(.vertical, 20)
                    Spacer()
                }
            } else if filteredCandidates.isEmpty {
                Text("没有匹配的工作区内容")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(16)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(filteredCandidates.prefix(20)) { candidate in
                            let selected = contextRefs.contains { $0.id == candidate.id }
                            Button {
                                toggleCandidate(candidate)
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: kindIcon(candidate.kind))
                                        .font(.system(size: 12))
                                        .foregroundStyle(selected ? kindColor(candidate.kind) : QMXTheme.textTertiary)
                                        .frame(width: 16)
                                    Text(candidate.title)
                                        .font(.system(size: 12.5, weight: selected ? .semibold : .regular))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Text(candidate.subtitle)
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(QMXTheme.textTertiary)
                                        .lineLimit(1)
                                    Spacer(minLength: 4)
                                    if selected {
                                        Image(systemName: "checkmark")
                                            .font(.system(size: 10.5, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textPrimary)
                                    }
                                }
                                .padding(.horizontal, 9)
                                .frame(height: 32)
                                .background(
                                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                                        .fill(selected ? QMXTheme.quickEntryRowSelected : .clear)
                                )
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 6)
                    .padding(.bottom, 8)
                }
                .frame(maxHeight: 240)
            }
        }
        .frame(width: 340)
        .background(QMXTheme.surface)
    }

    private func openRefPopover() async {
        refQuery = ""
        isLoadingRefs = true
        showRefPopover = true
        async let veins = brainClient.fetchVeinsList()
        async let sheets = brainClient.fetchSheetIndex()
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        let (veinItems, sheetItems, docItems, topicItems) = await (veins, sheets, docs, topics)
        refCandidates =
            veinItems.map { item in
                QuickEntryContextCandidate(
                    kind: "vein",
                    ref: item.id,
                    title: item.title,
                    subtitle: "脉络 · \(item.stats.branchCount) 分支 · \(item.stats.nodeCount) 节点",
                    revision: nil
                )
            }
            + sheetItems.map { item in
                QuickEntryContextCandidate(
                    kind: "live_sheet",
                    ref: item.path,
                    title: item.title,
                    subtitle: "智能表 · \(item.rowCount) 行",
                    revision: item.revision
                )
            }
            + docItems.map { item in
                QuickEntryContextCandidate(
                    kind: "live_doc",
                    ref: item.path,
                    title: item.title,
                    subtitle: "文档 · \(item.originLabel)",
                    revision: nil
                )
            }
            + topicItems.map { item in
                QuickEntryContextCandidate(
                    kind: "topic",
                    ref: item.path,
                    title: item.title,
                    subtitle: "主题库 · \(item.linkCount) 双链",
                    revision: nil
                )
            }
        isLoadingRefs = false
    }

    private func toggleCandidate(_ candidate: QuickEntryContextCandidate) {
        // Strip trailing trigger character "/" or "@" if used to invoke picker
        if text.hasSuffix("/") || text.hasSuffix("@") {
            text.removeLast()
        }
        if let idx = contextRefs.firstIndex(where: { $0.id == candidate.id }) {
            contextRefs.remove(at: idx)
        } else if contextRefs.count < 8 {
            contextRefs.append(candidate.asRef)
        }
    }

    private func pickLocalAttachment() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls
        guard !urls.isEmpty else { return }
        isUploadingAttachment = true
        Task { @MainActor in
            for url in urls {
                if let uploaded = await brainClient.uploadArtifact(fileURL: url) {
                    attachments.append(uploaded)
                }
            }
            isUploadingAttachment = false
        }
    }

    private func kindIcon(_ kind: String) -> String {
        switch kind {
        case "vein", "vein_node": return "point.3.connected.trianglepath.dotted"
        case "live_sheet", "sheet": return "tablecells"
        case "live_doc", "doc": return "doc.text"
        case "topic": return "books.vertical"
        default: return "at"
        }
    }

    private func kindColor(_ kind: String) -> Color {
        switch kind {
        case "vein", "vein_node": return QMXTheme.spaceVeins
        case "live_sheet", "sheet": return QMXTheme.spaceSheets
        case "live_doc", "doc": return QMXTheme.spaceDocs
        case "topic": return QMXTheme.spaceConversations
        default: return QMXTheme.accent
        }
    }
}

extension QMXChatComposer where LeadingAccessory == EmptyView {
    init(
        brainClient: BrainClient,
        text: Binding<String>,
        attachments: Binding<[StagedAttachment]>,
        contextRefs: Binding<[QuickEntryContextRef]>,
        placeholder: String,
        isBusy: Bool = false,
        busyStatusText: String? = nil,
        contextHint: String? = nil,
        submitIcon: String = "arrow.up",
        submitHelp: String = "发送 (↵)",
        onSubmit: @escaping () -> Void,
        onCancel: (() -> Void)? = nil
    ) {
        self.brainClient = brainClient
        self._text = text
        self._attachments = attachments
        self._contextRefs = contextRefs
        self.placeholder = placeholder
        self.isBusy = isBusy
        self.busyStatusText = busyStatusText
        self.contextHint = contextHint
        self.submitIcon = submitIcon
        self.submitHelp = submitHelp
        self.onSubmit = onSubmit
        self.onCancel = onCancel
        self.leadingAccessory = { EmptyView() }
    }
}
