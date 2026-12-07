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
    @State private var refCategoryFilter = "all"
    @State private var hoveredRefID: String? = nil
    @State private var refCandidates: [QuickEntryContextCandidate] = []
    @State private var isLoadingRefs = false
    @State private var isUploadingAttachment = false
    @State private var editorHeight: CGFloat = QMXChatComposerMetrics.minInputHeight
    @State private var isInputFocused = false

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
            return match.displayModelName
        }
        return brainClient.activeProfile.isEmpty ? "默认模型" : brainClient.activeProfile
    }

    private var filteredCandidates: [QuickEntryContextCandidate] {
        let needle = refQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return refCandidates.filter { candidate in
            if refCategoryFilter != "all" {
                switch refCategoryFilter {
                case "vein":
                    if candidate.kind != "vein" && candidate.kind != "vein_node" { return false }
                case "sheet":
                    if candidate.kind != "live_sheet" && candidate.kind != "sheet" { return false }
                case "doc":
                    if candidate.kind != "live_doc" && candidate.kind != "doc" { return false }
                case "topic":
                    if candidate.kind != "topic" { return false }
                default:
                    break
                }
            }
            guard !needle.isEmpty else { return true }
            return candidate.title.lowercased().contains(needle)
                || candidate.ref.lowercased().contains(needle)
                || candidate.subtitle.lowercased().contains(needle)
        }
    }

    private func categoryCount(_ key: String) -> Int {
        switch key {
        case "all": return refCandidates.count
        case "vein": return refCandidates.filter { $0.kind == "vein" || $0.kind == "vein_node" }.count
        case "sheet": return refCandidates.filter { $0.kind == "live_sheet" || $0.kind == "sheet" }.count
        case "doc": return refCandidates.filter { $0.kind == "live_doc" || $0.kind == "doc" }.count
        case "topic": return refCandidates.filter { $0.kind == "topic" }.count
        default: return 0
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
                        .padding(.bottom, 8)
                    }
                    Divider()
                        .opacity(0.45)
                        .padding(.horizontal, 12)
                }

                if let hint = contextHint, !hint.isEmpty {
                    Text(hint)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 16)
                        .padding(.top, 8)
                }

                // Industry-standard Auto-Growing Multi-line Input (IME-safe, Shift+Enter newline, Enter submit)
                QMXAutoGrowingComposerInput(
                    text: $text,
                    measuredHeight: $editorHeight,
                    isFocused: $isInputFocused,
                    placeholder: placeholder,
                    fontSize: 14,
                    minHeight: QMXChatComposerMetrics.minInputHeight,
                    maxHeight: QMXChatComposerMetrics.maxInputHeight,
                    onSubmit: {
                        if canSend { onSubmit() }
                    },
                    onPasteImage: { data in
                        uploadPastedImage(data)
                    }
                )
                .frame(maxWidth: .infinity)
                .frame(height: editorHeight)
                .padding(.horizontal, 14)
                .padding(.top, 11)
                .padding(.bottom, 8)
                .onChange(of: text) { newVal in
                    if newVal == "/" || newVal.hasSuffix(" /") || newVal == "@" || newVal.hasSuffix(" @") {
                        Task { await openRefPopover() }
                    }
                }

                ViewThatFits(in: .horizontal) {
                    toolbar(density: .regular)
                    toolbar(density: .compact)
                    toolbar(density: .minimal)
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 10)
            }
            .frame(maxWidth: .infinity)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                    .fill(QMXTheme.cardSurface)
                    .shadow(
                        color: isInputFocused
                            ? QMXTheme.accent.opacity(0.10)
                            : QMXTheme.cardShadow.opacity(0.95),
                        radius: isInputFocused ? 10 : 8,
                        y: 2
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                    .strokeBorder(
                        isInputFocused
                            ? QMXTheme.accent.opacity(0.50)
                            : QMXTheme.cardBorderHover.opacity(0.75),
                        lineWidth: isInputFocused ? 1.05 : 0.85
                    )
            )
            .animation(.easeOut(duration: 0.14), value: isInputFocused)

            HStack(spacing: 12) {
                Spacer(minLength: 0)
                composerKeyHint(keys: "⇧↩", label: "换行")
                composerKeyHint(keys: "↩", label: "发送")
            }
            .padding(.horizontal, 6)
            .padding(.top, -2)
        }
        .frame(maxWidth: .infinity)
    }

    private func composerKeyHint(keys: String, label: String) -> some View {
        HStack(spacing: 4) {
            Text(keys)
                .font(.system(size: 10, weight: .medium, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.horizontal, 5)
                .frame(height: 16)
                .background(
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(QMXTheme.surfaceRaised.opacity(0.85))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.6)
                )
            Text(label)
                .font(.system(size: 11, weight: .regular))
                .foregroundStyle(QMXTheme.textTertiary)
        }
    }

    private enum ToolbarDensity {
        case regular
        case compact
        case minimal
    }

    private func toolbar(density: ToolbarDensity) -> some View {
        let isCompact = density != .regular
        let isMinimal = density == .minimal
        return HStack(spacing: isCompact ? 5 : 8) {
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
            .help("附带本地文件（也支持直接粘贴截图）")

            Button {
                Task { await openRefPopover() }
            } label: {
                if isCompact {
                    ZStack(alignment: .topTrailing) {
                        Image(systemName: "at")
                            .font(QMXTypography.label)
                            .foregroundStyle(
                                (showRefPopover || !contextRefs.isEmpty)
                                    ? QMXTheme.accent
                                    : QMXTheme.textSecondary
                            )
                            .frame(width: 28, height: 28)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill((showRefPopover || !contextRefs.isEmpty) ? QMXTheme.accentSoft : Color.clear)
                            )
                        if !contextRefs.isEmpty {
                            Text("\(contextRefs.count)")
                                .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 3.5)
                                .frame(minWidth: 13, minHeight: 13, maxHeight: 13)
                                .background(Capsule().fill(QMXTheme.accent))
                                .offset(x: 2, y: -1)
                        }
                    }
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
            .help("引用工作区脉络、智能表、文档或主题（输入 @ 或 / 也可呼出）")

            leadingAccessory()

            Spacer(minLength: isCompact ? 4 : 8)

            if !brainClient.profiles.isEmpty {
                QMXDropdownButton(
                    variant: .secondary,
                    options: brainClient.profiles.map { profile in
                        QMXDropdownOption(
                            id: profile.name,
                            title: profile.displayModelName,
                            subtitle: nil,
                            icon: "sparkles",
                            isSelected: profile.name == brainClient.activeProfile
                        ) {
                            brainClient.setActiveProfile(profile.name)
                        }
                    },
                    arrowEdge: .top,
                    minMenuWidth: 184,
                    customTint: QMXTheme.textSecondary,
                    customFill: Color.clear
                ) {
                    Text(activeModelName)
                        .font(isCompact ? QMXTypography.caption : QMXTypography.label)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .fixedSize(horizontal: !isMinimal, vertical: true)
                .accessibilityLabel("选择模型：\(activeModelName)")
            } else if isCompact {
                Image(systemName: "cpu")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .frame(width: 28, height: 28)
            } else {
                Text(activeModelName)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            if !isMinimal {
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
            }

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
                .help("\(submitHelp) · ⇧↵ 换行")
            }
        }
    }

    // MARK: - Unified Workspace Reference Popover (Veins + Sheets + Docs + Topics)

    private var refPopoverContent: some View {
        let categories: [(key: String, label: String, icon: String)] = [
            ("all", "全部", "square.grid.2x2"),
            ("vein", "脉络", "point.3.connected.trianglepath.dotted"),
            ("sheet", "智能表", "tablecells"),
            ("doc", "活文档", "doc.text"),
            ("topic", "主题库", "books.vertical"),
        ]

        return VStack(alignment: .leading, spacing: 0) {
            // Header
            HStack(spacing: 8) {
                Image(systemName: "at.circle.fill")
                    .font(.system(size: 15))
                    .foregroundStyle(QMXTheme.accent)
                Text("工作区上下文")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text("已选 \(contextRefs.count) / 8")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(contextRefs.isEmpty ? QMXTheme.textTertiary : QMXTheme.accent)
                    .padding(.horizontal, 8)
                    .frame(height: 22)
                    .background(
                        Capsule(style: .continuous)
                            .fill(contextRefs.isEmpty ? QMXTheme.surfaceMuted.opacity(0.6) : QMXTheme.accentSoft)
                    )
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.55)

            // Search + Category Filter Tabs
            VStack(alignment: .leading, spacing: 9) {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 13))
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField("搜索脉络、智能表、活文档或主题…", text: $refQuery)
                        .textFieldStyle(.plain)
                        .font(.system(size: 13))
                        .foregroundStyle(QMXTheme.textPrimary)
                    if !refQuery.isEmpty {
                        Button {
                            refQuery = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 12.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 11)
                .frame(height: 34)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                        .fill(QMXTheme.quickEntryKeycapFill)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                        .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                )

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(categories, id: \.key) { cat in
                            let active = refCategoryFilter == cat.key
                            let count = categoryCount(cat.key)
                            Button {
                                refCategoryFilter = cat.key
                            } label: {
                                HStack(spacing: 5) {
                                    Text(cat.label)
                                        .font(.system(size: 12, weight: active ? .semibold : .medium))
                                    Text("\(count)")
                                        .font(.system(size: 10.5, design: .monospaced))
                                        .foregroundStyle(active ? QMXTheme.accent : QMXTheme.textTertiary)
                                }
                                .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                .padding(.horizontal, 10)
                                .frame(height: 26)
                                .background(
                                    Capsule(style: .continuous)
                                        .fill(active ? QMXTheme.accentSoft : QMXTheme.surfaceMuted.opacity(0.45))
                                )
                                .overlay(
                                    Capsule(style: .continuous)
                                        .strokeBorder(active ? QMXTheme.accent.opacity(0.45) : QMXTheme.hairline, lineWidth: 0.75)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            Divider().opacity(0.45)

            // Candidate List (fills explicit popover height cleanly)
            Group {
                if isLoadingRefs {
                    VStack(spacing: 10) {
                        QMXRingSpinner(size: 18, lineWidth: 2, color: QMXTheme.accent)
                        Text("正在加载工作区内容…")
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if filteredCandidates.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "magnifyingglass")
                            .font(.system(size: 20))
                            .foregroundStyle(QMXTheme.textTertiary.opacity(0.7))
                        Text("没有匹配的工作区内容")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(QMXTheme.textSecondary)
                        if !refQuery.isEmpty || refCategoryFilter != "all" {
                            Button("重置筛选") {
                                refQuery = ""
                                refCategoryFilter = "all"
                            }
                            .buttonStyle(.qmxSecondary)
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 4) {
                            ForEach(filteredCandidates.prefix(60)) { candidate in
                                let selected = contextRefs.contains { $0.id == candidate.id }
                                let hovered = hoveredRefID == candidate.id
                                let color = kindColor(candidate.kind)
                                Button {
                                    toggleCandidate(candidate)
                                } label: {
                                    HStack(spacing: 11) {
                                        Image(systemName: kindIcon(candidate.kind))
                                            .font(.system(size: 13, weight: .medium))
                                            .foregroundStyle(color)
                                            .frame(width: 28, height: 28)
                                            .background(
                                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                                    .fill(color.opacity(selected ? 0.2 : 0.12))
                                            )

                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(candidate.title)
                                                .font(.system(size: 13, weight: selected ? .semibold : .medium))
                                                .foregroundStyle(QMXTheme.textPrimary)
                                                .lineLimit(1)
                                            Text(candidate.subtitle)
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(QMXTheme.textTertiary)
                                                .lineLimit(1)
                                        }

                                        Spacer(minLength: 8)

                                        if selected {
                                            Image(systemName: "checkmark.circle.fill")
                                                .font(.system(size: 15))
                                                .foregroundStyle(color)
                                        } else if hovered {
                                            Text("引用")
                                                .font(.system(size: 11, weight: .medium))
                                                .foregroundStyle(QMXTheme.textSecondary)
                                                .padding(.horizontal, 8)
                                                .frame(height: 22)
                                                .background(
                                                    Capsule(style: .continuous)
                                                        .fill(QMXTheme.surfaceMuted)
                                                )
                                        }
                                    }
                                    .padding(.horizontal, 10)
                                    .frame(height: 48)
                                    .background(
                                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                                            .fill(
                                                selected
                                                    ? color.opacity(0.10)
                                                    : (hovered ? QMXTheme.quickEntryRowHover : .clear)
                                            )
                                    )
                                    .overlay(
                                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                                            .strokeBorder(selected ? color.opacity(0.35) : .clear, lineWidth: 0.85)
                                    )
                                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous))
                                }
                                .buttonStyle(.plain)
                                .onHover { inside in
                                    hoveredRefID = inside ? candidate.id : (hoveredRefID == candidate.id ? nil : hoveredRefID)
                                }
                            }
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }

            Divider().opacity(0.55)

            // Footer
            HStack(spacing: 8) {
                Text("点击多选挂载 · 最多引用 8 项")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                if !contextRefs.isEmpty {
                    Button("清空已选") {
                        contextRefs.removeAll()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Button("完成") {
                    showRefPopover = false
                }
                .buttonStyle(.qmxProminent)
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(QMXTheme.listSurface)
        }
        .frame(width: 440, height: 420)
        .background(QMXTheme.surface)
    }

    private func openRefPopover() async {
        refQuery = ""
        refCategoryFilter = "all"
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

    private func uploadPastedImage(_ pngData: Data) {
        let tempURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx-paste-\(UUID().uuidString.prefix(8)).png")
        do {
            try pngData.write(to: tempURL, options: .atomic)
        } catch {
            return
        }
        isUploadingAttachment = true
        Task { @MainActor in
            if let uploaded = await brainClient.uploadArtifact(fileURL: tempURL) {
                attachments.append(uploaded)
            }
            try? FileManager.default.removeItem(at: tempURL)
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

/// Unified chat message row shared by embedded AI co-builder drawers (Smart Sheets, Veins, etc.).
/// Uses the exact standard `QMXUserMessageBubble` and `StreamingAnswerContentView` components.
struct QMXStandardChatMessageRow: View {
    let entry: ChatEntry
    let isStreaming: Bool
    var modeIcon: String = "sparkles"
    var modeLabel: String = "我"
    var accentColor: Color = QMXTheme.accent
    var busyStatusText: String = "启明星正在思考与处理…"

    var body: some View {
        if entry.isUser {
            let meta = qmxExtractUserPromptMetadata(entry.text)
            let cleaned = qmxSanitizeDisplayMarkdown(meta.body)
            VStack(alignment: .trailing, spacing: 6) {
                if !meta.badges.isEmpty {
                    HStack(spacing: 5) {
                        Spacer(minLength: 36)
                        ForEach(meta.badges) { badge in
                            HStack(spacing: 4) {
                                Image(systemName: badge.icon)
                                    .font(QMXTypography.monoLabel)
                                Text(badge.label)
                                    .font(QMXTypography.monoLabel)
                            }
                            .foregroundStyle(accentColor)
                            .padding(.horizontal, 7)
                            .frame(height: 20)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(accentColor.opacity(0.12))
                            )
                        }
                    }
                }
                QMXUserMessageBubble(
                    modeIcon: modeIcon,
                    modeLabel: modeLabel,
                    text: cleaned.isEmpty ? entry.text : cleaned
                )
            }
        } else {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    Image(systemName: "sparkle")
                        .font(QMXTypography.caption)
                        .foregroundStyle(accentColor)
                    Text("启明星")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                    if isStreaming {
                        QMXRingSpinner(size: 10, lineWidth: 1.5, color: accentColor)
                    }
                }

                if entry.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && isStreaming {
                    HStack(spacing: 7) {
                        Text(busyStatusText)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    .padding(.vertical, 4)
                } else {
                    StreamingAnswerContentView(
                        text: entry.text,
                        fontSize: 13.5,
                        turnID: entry.turnId,
                        isServerStreaming: isStreaming,
                        tableMedia: entry.media
                    )
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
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

// MARK: - Auto-Growing Multi-Line Composer Input & Resizable Drawer Handle

enum QMXChatComposerMetrics {
    static let minInputHeight: CGFloat = 26
    static let maxInputHeight: CGFloat = 184

    static func clampedInputHeight(
        contentHeight: CGFloat,
        minHeight: CGFloat = minInputHeight,
        maxHeight: CGFloat = maxInputHeight
    ) -> CGFloat {
        guard contentHeight.isFinite else { return minHeight }
        return min(maxHeight, max(minHeight, ceil(contentHeight)))
    }

    static func clampedDrawerWidth(
        _ proposed: CGFloat,
        minWidth: CGFloat = 320,
        maxWidth: CGFloat = 640
    ) -> CGFloat {
        guard proposed.isFinite else { return minWidth }
        return min(maxWidth, max(minWidth, proposed))
    }
}

/// Industry-standard auto-growing multi-line text input for `QMXChatComposer`:
/// - Smoothly expands vertically from 1 line up to `maxHeight`, then scrolls internally
/// - Re-measures automatically on BOTH text edits AND container width resize (wrap/unwrap)
/// - IME-safe (`Enter` submits when not composing; `Shift+Enter` / `Option+Enter` inserts newline)
/// - Supports `⌘C/V/X/A/Z/⇧⌘Z` and clipboard image paste
struct QMXAutoGrowingComposerInput: NSViewRepresentable {
    @Binding var text: String
    @Binding var measuredHeight: CGFloat
    @Binding var isFocused: Bool
    let placeholder: String
    var fontSize: CGFloat = 14
    var minHeight: CGFloat = QMXChatComposerMetrics.minInputHeight
    var maxHeight: CGFloat = QMXChatComposerMetrics.maxInputHeight
    var onSubmit: () -> Void
    var onPasteImage: ((Data) -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.hasVerticalScroller = false
        scroll.hasHorizontalScroller = false
        scroll.autohidesScrollers = true
        scroll.verticalScrollElasticity = .automatic

        let tv = QMXComposerNSTextView()
        tv.delegate = context.coordinator
        tv.isRichText = false
        tv.importsGraphics = false
        tv.allowsUndo = true
        tv.drawsBackground = false
        tv.isEditable = true
        tv.isSelectable = true
        tv.isVerticallyResizable = true
        tv.isHorizontallyResizable = false
        tv.autoresizingMask = [.width]
        tv.font = NSFont.systemFont(ofSize: fontSize)
        tv.textColor = .labelColor
        tv.insertionPointColor = .controlAccentColor
        tv.textContainerInset = NSSize(width: 2, height: 3)
        tv.textContainer?.lineFragmentPadding = 2
        tv.textContainer?.widthTracksTextView = true
        tv.textContainer?.containerSize = NSSize(
            width: 0,
            height: CGFloat.greatestFiniteMagnitude
        )
        tv.minSize = NSSize(width: 0, height: minHeight)
        tv.maxSize = NSSize(
            width: CGFloat.greatestFiniteMagnitude,
            height: CGFloat.greatestFiniteMagnitude
        )
        tv.placeholderText = placeholder
        tv.onSubmit = onSubmit
        tv.onPasteImage = onPasteImage
        tv.onFocusChange = { [weak coordinator = context.coordinator] focused in
            coordinator?.handleFocusChange(focused)
        }
        tv.onLayoutWidthChange = { [weak coordinator = context.coordinator] in
            coordinator?.recalculateHeight()
        }
        tv.string = text

        scroll.documentView = tv
        context.coordinator.scrollView = scroll
        context.coordinator.textView = tv
        context.coordinator.recalculateHeight()
        return scroll
    }

    func updateNSView(_ nsView: NSScrollView, context: Context) {
        context.coordinator.parent = self
        guard let tv = context.coordinator.textView else { return }

        if tv.font?.pointSize != fontSize {
            tv.font = NSFont.systemFont(ofSize: fontSize)
        }
        if tv.placeholderText != placeholder {
            tv.placeholderText = placeholder
        }
        tv.onSubmit = onSubmit
        tv.onPasteImage = onPasteImage

        if !tv.hasMarkedText() && tv.string != text {
            tv.string = text
            tv.needsDisplay = true
        }

        let contentWidth = nsView.contentSize.width
        if contentWidth > 1, abs(tv.frame.width - contentWidth) > 0.5 {
            tv.frame.size.width = contentWidth
            tv.textContainer?.containerSize = NSSize(
                width: max(1, contentWidth - tv.textContainerInset.width * 2),
                height: CGFloat.greatestFiniteMagnitude
            )
        }
        context.coordinator.recalculateHeight()
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: QMXAutoGrowingComposerInput
        weak var scrollView: NSScrollView?
        weak var textView: QMXComposerNSTextView?
        private var lastReportedHeight: CGFloat = 0

        init(_ parent: QMXAutoGrowingComposerInput) {
            self.parent = parent
        }

        func textDidChange(_ notification: Notification) {
            guard let tv = textView else { return }
            tv.needsDisplay = true
            if !tv.hasMarkedText() && parent.text != tv.string {
                parent.text = tv.string
            }
            recalculateHeight()
            tv.scrollRangeToVisible(tv.selectedRange())
        }

        func handleFocusChange(_ focused: Bool) {
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                if self.parent.isFocused != focused {
                    self.parent.isFocused = focused
                }
            }
        }

        func recalculateHeight() {
            guard let tv = textView,
                  let layoutManager = tv.layoutManager,
                  let textContainer = tv.textContainer
            else { return }

            let availableWidth = scrollView?.contentSize.width ?? tv.bounds.width
            if availableWidth > 1 {
                let targetContainerWidth = max(1, availableWidth - tv.textContainerInset.width * 2)
                if abs(textContainer.containerSize.width - targetContainerWidth) > 0.5 {
                    textContainer.containerSize = NSSize(
                        width: targetContainerWidth,
                        height: CGFloat.greatestFiniteMagnitude
                    )
                }
            }

            layoutManager.ensureLayout(for: textContainer)
            var usedHeight = layoutManager.usedRect(for: textContainer).height
            let extraRect = layoutManager.extraLineFragmentRect
            if extraRect.height > 0 {
                usedHeight = max(usedHeight, extraRect.maxY)
            } else if tv.string.hasSuffix("\n") {
                let singleLine = layoutManager.defaultLineHeight(for: tv.font ?? NSFont.systemFont(ofSize: parent.fontSize))
                usedHeight += singleLine
            }
            let totalRawHeight = usedHeight + tv.textContainerInset.height * 2
            let clamped = QMXChatComposerMetrics.clampedInputHeight(
                contentHeight: totalRawHeight,
                minHeight: parent.minHeight,
                maxHeight: parent.maxHeight
            )
            let needsScroll = totalRawHeight > parent.maxHeight + 1
            if let scroll = scrollView, scroll.hasVerticalScroller != needsScroll {
                scroll.hasVerticalScroller = needsScroll
            }
            if abs(tv.minSize.height - clamped) > 0.5 {
                tv.minSize = NSSize(width: 0, height: clamped)
            }
            if abs(lastReportedHeight - clamped) > 0.5 {
                lastReportedHeight = clamped
                DispatchQueue.main.async { [weak self] in
                    guard let self else { return }
                    if abs(self.parent.measuredHeight - clamped) > 0.5 {
                        self.parent.measuredHeight = clamped
                    }
                }
            }
        }
    }
}

final class QMXComposerNSTextView: NSTextView {
    var onSubmit: (() -> Void)?
    var onPasteImage: ((Data) -> Void)?
    var onFocusChange: ((Bool) -> Void)?
    var onLayoutWidthChange: (() -> Void)?
    private var lastMeasuredWidth: CGFloat = 0

    var placeholderText: String = "" {
        didSet { needsDisplay = true }
    }

    override func becomeFirstResponder() -> Bool {
        let ok = super.becomeFirstResponder()
        if ok { onFocusChange?(true) }
        return ok
    }

    override func resignFirstResponder() -> Bool {
        let ok = super.resignFirstResponder()
        if ok { onFocusChange?(false) }
        return ok
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        if abs(newSize.width - lastMeasuredWidth) > 0.5 {
            lastMeasuredWidth = newSize.width
            onLayoutWidthChange?()
        }
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        guard flags.contains(.command),
              let key = event.charactersIgnoringModifiers?.lowercased()
        else {
            return super.performKeyEquivalent(with: event)
        }
        switch key {
        case "c":
            copy(nil)
            return true
        case "v":
            paste(nil)
            return true
        case "x":
            cut(nil)
            return true
        case "a":
            selectAll(nil)
            return true
        case "z":
            if flags.contains(.shift) {
                undoManager?.redo()
            } else {
                undoManager?.undo()
            }
            return true
        default:
            return super.performKeyEquivalent(with: event)
        }
    }

    override func paste(_ sender: Any?) {
        let pb = NSPasteboard.general
        let hasText = (pb.string(forType: .string)?.isEmpty == false)
        if !hasText,
           let onPasteImage,
           let image = NSImage(pasteboard: pb),
           let tiff = image.tiffRepresentation,
           let bitmap = NSBitmapImageRep(data: tiff),
           let png = bitmap.representation(using: .png, properties: [:]) {
            onPasteImage(png)
            return
        }
        super.paste(sender)
    }

    func insertLineBreakAndRefresh() {
        insertText("\n", replacementRange: selectedRange())
        scrollRangeToVisible(selectedRange())
        onLayoutWidthChange?()
        needsDisplay = true
    }

    override func doCommand(by selector: Selector) {
        if selector == #selector(NSResponder.insertNewlineIgnoringFieldEditor(_:))
            || selector == #selector(NSResponder.insertLineBreak(_:)) {
            insertLineBreakAndRefresh()
            return
        }
        super.doCommand(by: selector)
    }

    override func keyDown(with event: NSEvent) {
        if hasMarkedText() {
            super.keyDown(with: event)
            return
        }
        if event.keyCode == 36 || event.keyCode == 76 {
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if flags.contains(.shift) || flags.contains(.option) || flags.contains(.control) {
                insertLineBreakAndRefresh()
                return
            }
            onSubmit?()
            return
        }
        super.keyDown(with: event)
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        if string.isEmpty && !hasMarkedText() && !placeholderText.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: font ?? NSFont.systemFont(ofSize: 14),
                .foregroundColor: NSColor.placeholderTextColor,
            ]
            let padding = textContainer?.lineFragmentPadding ?? 0
            let origin = NSPoint(
                x: textContainerInset.width + padding,
                y: textContainerInset.height
            )
            let availableWidth = max(20, bounds.width - origin.x * 2)
            let rect = NSRect(x: origin.x, y: origin.y, width: availableWidth, height: bounds.height - origin.y)
            (placeholderText as NSString).draw(with: rect, options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine], attributes: attrs)
        }
    }
}

/// Interactive vertical edge drag handle allowing side chat drawers (Smart Sheets, Veins, etc.)
/// to be widened or narrowed smoothly, with double-click to reset to the default width.
struct QMXDrawerResizeHandle: View {
    @Binding var width: Double
    var defaultWidth: Double
    var minWidth: Double = 320
    var maxWidth: Double = 640

    @State private var isHovered = false
    @State private var dragStartWidth: Double? = nil

    var body: some View {
        ZStack {
            Rectangle()
                .fill(isHovered || dragStartWidth != nil ? QMXTheme.accent.opacity(0.65) : QMXTheme.hairline.opacity(0.65))
                .frame(width: isHovered || dragStartWidth != nil ? 2 : 0.75)
        }
        .frame(width: 7)
        .frame(maxHeight: .infinity)
        .contentShape(Rectangle())
        .onHover { hovering in
            isHovered = hovering
            if hovering {
                NSCursor.resizeLeftRight.push()
            } else {
                NSCursor.pop()
            }
        }
        .onTapGesture(count: 2) {
            withAnimation(.easeOut(duration: 0.16)) {
                width = defaultWidth
            }
        }
        .gesture(
            DragGesture(minimumDistance: 1, coordinateSpace: .global)
                .onChanged { value in
                    if dragStartWidth == nil {
                        dragStartWidth = width
                    }
                    let base = dragStartWidth ?? width
                    // Leading edge of right drawer: dragging left (negative translation) widens drawer
                    let proposed = CGFloat(base) - value.translation.width
                    width = Double(
                        QMXChatComposerMetrics.clampedDrawerWidth(
                            proposed,
                            minWidth: CGFloat(minWidth),
                            maxWidth: CGFloat(maxWidth)
                        )
                    )
                }
                .onEnded { _ in
                    dragStartWidth = nil
                }
        )
        .help("拖动调整对话框宽度 · 双击恢复默认宽度")
    }
}
