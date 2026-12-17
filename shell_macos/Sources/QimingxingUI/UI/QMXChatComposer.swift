import AppKit
import SwiftUI

/// Unified floating rounded chat composer shared across all conversation surfaces
/// (Main Conversation Threads, Worker Co-Builder Studio, and any future chat panels).
/// Guarantees identical visual chrome AND full context capabilities:
/// - Local file attachments (`+` picker)
/// - Workspace context references (`引用` button or typing `@`)
/// - Skill invocations (`/` button or typing `/`)
/// - Live model selector (`brainClient.activeProfile`)
/// - Voice input trigger (`mic`)
/// - Circular monochrome Send / Stop button
struct QMXChatComposer<LeadingAccessory: View>: View {
    @ObservedObject var brainClient: BrainClient
    @Binding var text: String
    @Binding var attachments: [StagedAttachment]
    @Binding var contextRefs: [QuickEntryContextRef]
    @Binding var selectedSkillIDs: [String]
    let placeholder: String
    var isBusy: Bool = false
    var busyStatusText: String? = nil
    var contextHint: String? = nil
    var submitIcon: String = "arrow.up"
    var submitHelp: String = "发送 (↵)"
    var accessibilityIDPrefix: String = "qmx.chatComposer"
    var onSubmit: () -> Void
    var onCancel: (() -> Void)? = nil
    @ViewBuilder var leadingAccessory: () -> LeadingAccessory

    @State private var showRefPopover = false
    @State private var refQuery = ""
    @State private var refCategoryFilter = "all"
    @State private var hoveredRefID: String? = nil
    @State private var refSelectedIndex = 0
    @Environment(\.qmxBackgroundInputLocked) private var backgroundInputLocked
    @State private var refCandidates: [QuickEntryContextCandidate] = []
    @State private var isLoadingRefs = false
    @State private var isUploadingAttachment = false
    @State private var editorHeight: CGFloat = QMXChatComposerMetrics.minInputHeight
    @State private var isInputFocused = false
    @State private var focusRequestToken = UUID()
    @State private var showSkillPopover = false
    @State private var skillQuery = ""
    @State private var skillCandidates: [DiscoverableSkill] = []
    @State private var pluginCommands: [PluginCommandItem] = []
    @State private var skillSelectedIndex = 0
    @State private var isLoadingSkills = false
    @State private var skillsLoadError: String? = nil
    @FocusState private var isSkillSearchFocused: Bool
    @State private var activePaletteMode: ComposerPaletteMode?
    @State private var activePaletteTrigger: ComposerPaletteTrigger?
    @State private var dismissedPaletteToken: String? = nil
    @State private var keepPopoverOpenOnTriggerRemoval = false
    @State private var paletteKeyMonitor: Any?
    @State private var isAttachHovered = false
    @State private var isRefHovered = false
    @State private var isSkillHovered = false
    @State private var isMicHovered = false

    private var hasInput: Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !attachments.isEmpty
            || !contextRefs.isEmpty
            || !selectedSkillIDs.isEmpty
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
        ComposerPaletteModel.displayedResources(refCandidates, query: refQuery, category: refCategoryFilter)
    }

    private var filteredSkills: [DiscoverableSkill] {
        ComposerPaletteModel.skills(skillCandidates, query: skillQuery)
    }

    private var orderedSkills: [DiscoverableSkill] {
        ComposerPaletteModel.orderedSkills(filteredSkills)
    }

    private var filteredBuiltinCommands: [PluginCommandItem] {
        ComposerPaletteModel.builtinCommands(pluginCommands, query: skillQuery)
    }

    private var filteredPluginCommands: [PluginCommandItem] {
        ComposerPaletteModel.pluginCommands(pluginCommands, query: skillQuery)
    }

    private var orderedPaletteItems: [ComposerPaletteItem] {
        filteredBuiltinCommands.map { .quickCommand($0) }
            + filteredPluginCommands.map { .quickCommand($0) }
            + orderedSkills.map { .skill($0) }
    }

    private enum ComposerPaletteItem: Equatable {
        case quickCommand(PluginCommandItem)
        case skill(DiscoverableSkill)

        var id: String {
            switch self {
            case let .quickCommand(command): return "command:\(command.id)"
            case let .skill(skill): return "skill:\(skill.skillId)"
            }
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
                // Unified context strip: workspace @ refs + staged file attachments + / skills
                if !contextRefs.isEmpty || !attachments.isEmpty || !selectedSkillIDs.isEmpty || isUploadingAttachment {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(selectedSkillIDs, id: \.self) { skillID in
                                HStack(spacing: 5) {
                                    Image(systemName: "sparkles")
                                        .font(.system(size: 10.5))
                                        .foregroundStyle(QMXTheme.accent)
                                    Text("/ \(skillName(for: skillID))")
                                        .font(.system(size: 12))
                                        .foregroundStyle(QMXTheme.textPrimary)
                                        .lineLimit(1)
                                    Button {
                                        selectedSkillIDs.removeAll { $0 == skillID }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 9, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    }
                                    .buttonStyle(.plain)
                                    .help("移除技能 \(skillName(for: skillID))")
                                }
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(QMXTheme.accentSoft)
                                )
                            }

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
                    focusToken: focusRequestToken,
                    placeholder: placeholder,
                    isInputLocked: backgroundInputLocked,
                    accessibilityLabel: "输入消息",
                    accessibilityIdentifier: "\(accessibilityIDPrefix).input",
                    fontSize: 14,
                    minHeight: QMXChatComposerMetrics.minInputHeight,
                    maxHeight: QMXChatComposerMetrics.maxInputHeight,
                    onSubmit: {
                        if canSend { onSubmit() }
                    },
                    onKeyCommand: { key in
                        handlePaletteKey(key)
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
                .onChange(of: text) { newValue in
                    updatePalette(for: newValue)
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
        .onAppear {
            focusRequestToken = UUID()
        }
        .onChange(of: showRefPopover) { presented in
            if !presented { focusRequestToken = UUID() }
        }
        .onChange(of: showSkillPopover) { presented in
            if !presented { focusRequestToken = UUID() }
        }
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
        let refActive = showRefPopover || !contextRefs.isEmpty
        let skillActive = showSkillPopover || !selectedSkillIDs.isEmpty
        return HStack(spacing: isCompact ? 4 : 6) {
            Button {
                pickLocalAttachment()
            } label: {
                Image(systemName: "plus")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(
                        !attachments.isEmpty
                            ? QMXTheme.accent
                            : (isAttachHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                    )
                    .frame(width: 28, height: 28)
                    .background(
                        Circle()
                            .fill(
                                !attachments.isEmpty
                                    ? QMXTheme.accentSoft
                                    : (isAttachHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                            )
                    )
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .onHover { inside in
                withAnimation(.easeOut(duration: 0.14)) { isAttachHovered = inside }
            }
            .help("附带本地文件（也支持直接粘贴截图）")
            .accessibilityLabel("添加附件")
            .accessibilityIdentifier("\(accessibilityIDPrefix).attach")

            Button {
                Task { await openRefPopover() }
            } label: {
                if isCompact {
                    ZStack(alignment: .topTrailing) {
                        Image(systemName: "at")
                            .font(QMXTypography.label)
                            .foregroundStyle(
                                refActive
                                    ? QMXTheme.accent
                                    : (isRefHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                            )
                            .frame(width: 28, height: 28)
                            .background(
                                Circle()
                                    .fill(
                                        refActive
                                            ? QMXTheme.accentSoft
                                            : (isRefHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                                    )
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
                    .contentShape(Circle())
                } else {
                    HStack(spacing: 4) {
                        Image(systemName: "at")
                            .font(QMXTypography.label)
                            .foregroundStyle(refActive ? QMXTheme.accent : (isRefHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary))
                        Text(contextRefs.isEmpty ? "引用" : "引用 \(contextRefs.count)")
                            .font(QMXTypography.label)
                            .foregroundStyle(refActive ? QMXTheme.textPrimary : (isRefHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary))
                    }
                    .padding(.horizontal, 9)
                    .frame(height: 28)
                    .background(
                        Capsule(style: .continuous)
                            .fill(
                                refActive
                                    ? QMXTheme.accentSoft
                                    : (isRefHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                            )
                    )
                    .contentShape(Capsule(style: .continuous))
                }
            }
            .buttonStyle(.plain)
            .onHover { inside in
                withAnimation(.easeOut(duration: 0.14)) { isRefHovered = inside }
            }
            .popover(isPresented: $showRefPopover, arrowEdge: .top) {
                refPopoverContent
            }
            .help("引用工作区脉络、智能表、文档或主题（输入 @ 也可呼出）")
            .accessibilityLabel("引用工作区内容")
            .accessibilityIdentifier("\(accessibilityIDPrefix).references")

            Button {
                Task { await openSkillPopover() }
            } label: {
                if isCompact {
                    ZStack(alignment: .topTrailing) {
                        Text("/")
                            .font(.system(size: 13, weight: .semibold, design: .rounded))
                            .foregroundStyle(
                                skillActive
                                    ? QMXTheme.accent
                                    : (isSkillHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                            )
                            .frame(width: 28, height: 28)
                            .background(
                                Circle()
                                    .fill(
                                        skillActive
                                            ? QMXTheme.accentSoft
                                            : (isSkillHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                                    )
                            )
                        if !selectedSkillIDs.isEmpty {
                            Text("\(selectedSkillIDs.count)")
                                .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 3.5)
                                .frame(minWidth: 13, minHeight: 13, maxHeight: 13)
                                .background(Capsule().fill(QMXTheme.accent))
                                .offset(x: 2, y: -1)
                        }
                    }
                    .contentShape(Circle())
                } else {
                    HStack(spacing: 4) {
                        Text("/")
                            .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                            .foregroundStyle(skillActive ? QMXTheme.accent : (isSkillHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary))
                        Text(selectedSkillIDs.isEmpty ? "技能" : "技能 \(selectedSkillIDs.count)")
                            .font(QMXTypography.label)
                            .foregroundStyle(skillActive ? QMXTheme.textPrimary : (isSkillHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary))
                    }
                    .padding(.horizontal, 9)
                    .frame(height: 28)
                    .background(
                        Capsule(style: .continuous)
                            .fill(
                                skillActive
                                    ? QMXTheme.accentSoft
                                    : (isSkillHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                            )
                    )
                    .contentShape(Capsule(style: .continuous))
                }
            }
            .buttonStyle(.plain)
            .onHover { inside in
                withAnimation(.easeOut(duration: 0.14)) { isSkillHovered = inside }
            }
            .popover(isPresented: $showSkillPopover, arrowEdge: .top) {
                skillPopoverContent
            }
            .help("选择可用技能（输入 / 也可呼出）")
            .accessibilityLabel("选择技能")
            .accessibilityIdentifier("\(accessibilityIDPrefix).skills")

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
                    customFill: Color.clear,
                    showBorder: false,
                    useCapsule: true,
                    hoverFill: QMXTheme.sidebarHoverRow,
                    onDismiss: {
                        focusRequestToken = UUID()
                    }
                ) {
                    Text(activeModelName)
                        .font(isCompact ? QMXTypography.caption : QMXTypography.label)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .fixedSize(horizontal: !isMinimal, vertical: true)
                .accessibilityLabel("选择模型：\(activeModelName)")
                .accessibilityIdentifier("\(accessibilityIDPrefix).model")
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
                        .foregroundStyle(isMicHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .frame(width: 28, height: 28)
                        .background(
                            Circle()
                                .fill(isMicHovered ? QMXTheme.sidebarHoverRow : Color.clear)
                        )
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    withAnimation(.easeOut(duration: 0.14)) { isMicHovered = inside }
                }
                .help("语音输入")
                .accessibilityLabel("语音输入")
                .accessibilityIdentifier("\(accessibilityIDPrefix).voice")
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
                .accessibilityLabel("停止生成")
                .accessibilityIdentifier("\(accessibilityIDPrefix).stop")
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
                .accessibilityLabel(submitHelp)
                .accessibilityIdentifier("\(accessibilityIDPrefix).send")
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
                        .onChange(of: refQuery) { _ in refSelectedIndex = 0 }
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
                                refSelectedIndex = 0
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
                    ScrollViewReader { proxy in
                        ScrollView {
                            LazyVStack(alignment: .leading, spacing: 4) {
                                ForEach(Array(filteredCandidates.enumerated()), id: \.element.id) { index, candidate in
                                    let selected = contextRefs.contains { $0.id == candidate.id }
                                    let atLimit = !selected && contextRefs.count >= 8
                                    let hovered = hoveredRefID == candidate.id || index == refSelectedIndex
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
                                            } else if atLimit {
                                                Text("已达上限")
                                                    .font(.system(size: 11))
                                                    .foregroundStyle(QMXTheme.textTertiary)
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
                                        .opacity(atLimit ? 0.55 : 1.0)
                                        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous))
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(atLimit)
                                    .id(candidate.id)
                                    .onHover { inside in
                                        hoveredRefID = inside ? candidate.id : (hoveredRefID == candidate.id ? nil : hoveredRefID)
                                    }
                                }
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .onChange(of: refSelectedIndex) { nextIndex in
                            guard filteredCandidates.indices.contains(nextIndex) else { return }
                            proxy.scrollTo(filteredCandidates[nextIndex].id, anchor: .center)
                        }
                    }
                }
            }

            Divider().opacity(0.55)

            // Footer
            HStack(spacing: 8) {
                Text(contextRefs.count >= 8 ? "已达 8 项引用上限，移除后可再选" : "点击多选挂载 · 最多引用 8 项")
                    .font(.system(size: 11.5))
                    .foregroundStyle(contextRefs.count >= 8 ? QMXTheme.warning : QMXTheme.textTertiary)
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
        .onAppear { installPaletteKeyMonitor() }
        .onDisappear { removePaletteKeyMonitor() }
    }

    private func installPaletteKeyMonitor() {
        removePaletteKeyMonitor()
        paletteKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard showRefPopover || showSkillPopover else { return event }
            let activeInputClient = (event.window ?? NSApp.keyWindow)?.firstResponder as? NSTextInputClient
            let hasMarkedText = activeInputClient?.hasMarkedText() == true
            guard ComposerPaletteModel.shouldHandlePaletteKeyEvent(
                hasMarkedText: hasMarkedText,
                modifiers: event.modifierFlags
            ) else {
                return event
            }
            let key: ComposerPaletteKey?
            switch event.keyCode {
            case 126: key = .up
            case 125: key = .down
            case 53: key = .escape
            case 36, 76: key = .enter
            default: key = nil
            }
            guard let key, handlePaletteKey(key) else { return event }
            return nil
        }
    }

    private func removePaletteKeyMonitor() {
        if let monitor = paletteKeyMonitor {
            NSEvent.removeMonitor(monitor)
            paletteKeyMonitor = nil
        }
    }

    // MARK: - Skill Invocation Popover

    private var skillPopoverContent: some View {
        let builtins = filteredBuiltinCommands
        let groups = ComposerPaletteModel.skillGroups(filteredSkills)
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "sparkles")
                    .font(.system(size: 15))
                    .foregroundStyle(QMXTheme.accent)
                Text("命令与技能")
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button {
                    Task { await openSkillPopover(forceRefresh: true) }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)
                .help("刷新命令与技能列表")
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.55)

            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField("搜索内置命令、插件指令或技能（如 插件 /plugins）…", text: $skillQuery)
                    .textFieldStyle(.plain)
                    .font(.system(size: 13))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .focused($isSkillSearchFocused)
                    .onChange(of: skillQuery) { _ in skillSelectedIndex = 0 }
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
            .padding(.horizontal, 14)
            .padding(.vertical, 10)

            Divider().opacity(0.45)

            Group {
                if isLoadingSkills {
                    VStack(spacing: 10) {
                        QMXRingSpinner(size: 18, lineWidth: 2, color: QMXTheme.accent)
                        Text("正在加载命令与技能…")
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textSecondary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if builtins.isEmpty && groups.isEmpty && filteredPluginCommands.isEmpty {
                    if let errorMessage = skillsLoadError {
                        VStack(spacing: 10) {
                            Image(systemName: "exclamationmark.triangle")
                                .font(.system(size: 20))
                                .foregroundStyle(QMXTheme.danger)
                            Text(errorMessage)
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(QMXTheme.danger)
                                .multilineTextAlignment(.center)
                            Button("重试刷新") {
                                Task { await openSkillPopover(forceRefresh: true) }
                            }
                            .buttonStyle(.qmxSecondary)
                        }
                        .padding(.horizontal, 20)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        VStack(spacing: 8) {
                            Image(systemName: "sparkles.magnifyingglass")
                                .font(.system(size: 20))
                                .foregroundStyle(QMXTheme.textTertiary.opacity(0.7))
                            Text("没有匹配的内置命令、插件指令或技能")
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else {
                    VStack(alignment: .leading, spacing: 0) {
                        if let errorMessage = skillsLoadError {
                            HStack(spacing: 6) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .font(.system(size: 11))
                                    .foregroundStyle(QMXTheme.warning)
                                Text(errorMessage)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(QMXTheme.textSecondary)
                                    .lineLimit(1)
                                Spacer(minLength: 4)
                                Button("重试") {
                                    Task { await openSkillPopover(forceRefresh: true) }
                                }
                                .buttonStyle(.plain)
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(QMXTheme.accent)
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 6)
                            .background(QMXTheme.warning.opacity(0.08))
                        }
                        ScrollViewReader { proxy in
                            ScrollView {
                                LazyVStack(alignment: .leading, spacing: 4) {
                                    if !builtins.isEmpty {
                                        Text(ComposerPaletteModel.builtinCommandGroupTitle)
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textSecondary)
                                            .padding(.horizontal, 10)
                                            .padding(.top, 6)
                                        ForEach(builtins) { command in
                                            pluginCommandRow(command)
                                                .id("command:\(command.id)")
                                        }
                                    }
                                    if !filteredPluginCommands.isEmpty {
                                        Text(ComposerPaletteModel.pluginCommandGroupTitle)
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundStyle(QMXTheme.accent)
                                            .padding(.horizontal, 10)
                                            .padding(.top, 6)
                                        ForEach(filteredPluginCommands) { command in
                                            pluginCommandRow(command)
                                                .id("command:\(command.id)")
                                        }
                                    }
                                    ForEach(groups, id: \.source) { group in
                                        Text(group.source)
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundStyle(QMXTheme.textTertiary)
                                            .padding(.horizontal, 10)
                                            .padding(.top, 6)
                                        ForEach(group.items) { skill in
                                            skillCandidateRow(skill)
                                                .id(skill.skillId)
                                        }
                                    }
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                            }
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                            .onChange(of: skillSelectedIndex) { nextIndex in
                                guard orderedPaletteItems.indices.contains(nextIndex) else { return }
                                proxy.scrollTo(orderedPaletteItems[nextIndex].id, anchor: .center)
                            }
                        }
                    }
                }
            }

            Divider().opacity(0.55)
            HStack(spacing: 8) {
                Text("↑↓ 选择 · ↵ 使用 · Esc 收起")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                if !selectedSkillIDs.isEmpty {
                    Button("清空") { selectedSkillIDs.removeAll() }
                        .buttonStyle(.qmxSecondary)
                }
                Button("完成") {
                    showSkillPopover = false
                    focusRequestToken = UUID()
                }
                .buttonStyle(.qmxProminent)
            }
            .padding(.horizontal, 14)
            .frame(height: 42)
            .background(QMXTheme.listSurface)
        }
        .frame(width: 420, height: 420)
        .background(QMXTheme.surface)
        .onAppear {
            installPaletteKeyMonitor()
            if activePaletteTrigger == nil {
                DispatchQueue.main.async {
                    isSkillSearchFocused = true
                }
            }
        }
        .onDisappear {
            isSkillSearchFocused = false
            removePaletteKeyMonitor()
        }
    }

    private func pluginCommandRow(_ command: PluginCommandItem) -> some View {
        let highlighted = orderedPaletteItems.indices.contains(skillSelectedIndex)
            && orderedPaletteItems[skillSelectedIndex] == .quickCommand(command)
        return Button {
            acceptPluginCommand(command)
        } label: {
            HStack(spacing: 10) {
                Image(systemName: command.core ? "terminal" : "bolt.fill")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(command.core ? QMXTheme.accent : QMXTheme.warning)
                    .frame(width: 26, height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: 7)
                            .fill((command.core ? QMXTheme.accent : QMXTheme.warning).opacity(0.12))
                    )
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 5) {
                        Text(command.invocationText)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        Text(command.core ? "内置" : "0-Token")
                            .font(.system(size: 10))
                            .foregroundStyle(command.core ? QMXTheme.textSecondary : QMXTheme.success)
                    }
                    Text(command.description.isEmpty
                         ? (command.core ? "系统内置命令" : "来自插件 \(command.pluginId ?? "")")
                         : command.description)
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                }
                Spacer(minLength: 6)
                if !command.inputHint.isEmpty {
                    Text(command.inputHint)
                        .font(.system(size: 10.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .frame(maxWidth: 90)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 44)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                    .fill(highlighted ? QMXTheme.quickEntryRowHover : .clear)
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(command.invocationText)，\(command.description)，\(command.core ? "系统内置命令" : "即时执行快捷指令")")
        .accessibilityHint(command.inputHint.isEmpty ? "插入指令" : "需要输入：\(command.inputHint)")
    }

    private func skillCandidateRow(_ skill: DiscoverableSkill) -> some View {
        let selected = selectedSkillIDs.contains(skill.skillId)
        let highlighted = orderedPaletteItems.indices.contains(skillSelectedIndex)
            && orderedPaletteItems[skillSelectedIndex] == .skill(skill)
        return Button {
            toggleSkill(skill)
        } label: {
            HStack(spacing: 10) {
                Image(systemName: "sparkles")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                    .frame(width: 26, height: 26)
                    .background(RoundedRectangle(cornerRadius: 7).fill(QMXTheme.accentSoft))
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 5) {
                        Text(skill.name)
                            .font(.system(size: 13, weight: selected ? .semibold : .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        if skill.readOnly {
                            Text("只读")
                                .font(.system(size: 10))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                    Text(skill.displayDescription)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 6)
                if selected {
                    Image(systemName: "checkmark.circle.fill")
                        .foregroundStyle(QMXTheme.accent)
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 44)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                    .fill(selected ? QMXTheme.accentSoft : (highlighted ? QMXTheme.quickEntryRowHover : .clear))
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous))
        }
        .buttonStyle(.plain)
    }

    private func skillName(for skillID: String) -> String {
        skillCandidates.first { $0.skillId == skillID }?.name ?? skillID
    }

    private func openSkillPopover(forceRefresh: Bool = false) async {
        activePaletteMode = .skillInvocation
        showRefPopover = false
        let trigger = ComposerPaletteModel.trigger(in: text, mode: .skillInvocation)
        activePaletteTrigger = trigger
        skillQuery = trigger?.query ?? ""
        skillSelectedIndex = 0
        showSkillPopover = true
        if forceRefresh || (skillCandidates.isEmpty && pluginCommands.isEmpty) || skillsLoadError != nil {
            await loadSkills(forceRefresh: forceRefresh)
        }
    }

    private func loadSkills(forceRefresh: Bool = false) async {
        if !forceRefresh && (!skillCandidates.isEmpty || !pluginCommands.isEmpty) && skillsLoadError == nil { return }
        isLoadingSkills = true
        skillsLoadError = nil
        defer { isLoadingSkills = false }
        async let skillsResult = brainClient.fetchDiscoverableSkillsResult(forceRefresh: forceRefresh)
        async let commandsResult = brainClient.fetchPluginCommandsResult()
        let (skills, commands) = await (skillsResult, commandsResult)

        var failures: [String] = []
        switch skills {
        case let .success(items):
            skillCandidates = items
        case .failure:
            failures.append("技能列表")
        }
        switch commands {
        case let .success(items):
            pluginCommands = items
        case .failure:
            failures.append("命令列表")
        }
        if !failures.isEmpty {
            skillsLoadError = "刷新\(failures.joined(separator: "与"))失败，请检查本地服务连接后重试"
        }
    }

    private func updatePalette(for value: String) {
        if keepPopoverOpenOnTriggerRemoval {
            keepPopoverOpenOnTriggerRemoval = false
            activePaletteTrigger = nil
            return
        }
        guard let trigger = ComposerPaletteModel.activeTrigger(in: value) else {
            dismissedPaletteToken = nil
            if showRefPopover || showSkillPopover {
                showRefPopover = false
                showSkillPopover = false
                activePaletteMode = nil
                activePaletteTrigger = nil
            }
            return
        }
        if dismissedPaletteToken == trigger.rawToken {
            return
        }
        dismissedPaletteToken = nil
        switch trigger.mode {
        case .resourceMention:
            activePaletteMode = .resourceMention
            activePaletteTrigger = trigger
            refQuery = trigger.query
            refSelectedIndex = 0
            showSkillPopover = false
            if !showRefPopover {
                showRefPopover = true
                Task { await loadResourceCandidates() }
            }
        case .skillInvocation:
            activePaletteMode = .skillInvocation
            activePaletteTrigger = trigger
            skillQuery = trigger.query
            skillSelectedIndex = 0
            showRefPopover = false
            if !showSkillPopover {
                showSkillPopover = true
                Task { await loadSkills() }
            }
        }
    }

    private func handlePaletteKey(_ key: ComposerPaletteKey) -> Bool {
        let isResources = showRefPopover && activePaletteMode == .resourceMention
        let isSkills = showSkillPopover && activePaletteMode == .skillInvocation
        guard isResources || isSkills else { return false }
        let count = isResources ? filteredCandidates.count : orderedPaletteItems.count
        switch key {
        case .up, .down:
            let index = isResources ? refSelectedIndex : skillSelectedIndex
            let next = ComposerPaletteModel.movedHighlight(index, delta: key == .up ? -1 : 1, count: count)
            if isResources { refSelectedIndex = next }
            else { skillSelectedIndex = next }
            return true
        case .enter:
            if isResources {
                if count > 0 { toggleCandidate(filteredCandidates[min(refSelectedIndex, count - 1)]) }
            } else if count > 0 {
                switch orderedPaletteItems[min(skillSelectedIndex, count - 1)] {
                case let .quickCommand(command): acceptPluginCommand(command)
                case let .skill(skill): toggleSkill(skill)
                }
            }
            return true
        case .escape:
            if let trigger = activePaletteTrigger {
                dismissedPaletteToken = trigger.rawToken
            }
            showRefPopover = false
            showSkillPopover = false
            activePaletteMode = nil
            activePaletteTrigger = nil
            focusRequestToken = UUID()
            return true
        }
    }

    private func removeActiveTrigger(keepOpen: Bool = true) {
        guard let trigger = activePaletteTrigger,
              let range = Range(trigger.range, in: text),
              String(text[range]) == trigger.rawToken else {
            activePaletteTrigger = nil
            return
        }
        keepPopoverOpenOnTriggerRemoval = keepOpen
        text.removeSubrange(range)
        activePaletteTrigger = nil
    }

    private func toggleSkill(_ skill: DiscoverableSkill) {
        removeActiveTrigger(keepOpen: true)
        if let index = selectedSkillIDs.firstIndex(of: skill.skillId) {
            selectedSkillIDs.remove(at: index)
        } else {
            selectedSkillIDs.append(skill.skillId)
        }
    }

    private func acceptPluginCommand(_ command: PluginCommandItem) {
        let insertion = command.invocationText + " "
        if let trigger = activePaletteTrigger,
           let range = Range(trigger.range, in: text),
           String(text[range]) == trigger.rawToken {
            text.replaceSubrange(range, with: insertion)
        } else if text.isEmpty {
            text = insertion
        } else {
            text += (text.last?.isWhitespace == true ? "" : " ") + insertion
        }
        activePaletteTrigger = nil
        activePaletteMode = nil
        showSkillPopover = false
        dismissedPaletteToken = nil
        focusRequestToken = UUID()
    }

    private func acceptHighlightedSkill() {
        guard orderedSkills.indices.contains(skillSelectedIndex) else { return }
        toggleSkill(orderedSkills[skillSelectedIndex])
    }

    private func loadResourceCandidates() async {
        isLoadingRefs = true
        defer { isLoadingRefs = false }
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
    }

    private func openRefPopover() async {
        activePaletteMode = .resourceMention
        showSkillPopover = false
        let trigger = ComposerPaletteModel.trigger(in: text, mode: .resourceMention)
        activePaletteTrigger = trigger
        refQuery = trigger?.query ?? ""
        refCategoryFilter = "all"
        refSelectedIndex = 0
        showRefPopover = true
        await loadResourceCandidates()
    }

    private func toggleCandidate(_ candidate: QuickEntryContextCandidate) {
        if let idx = contextRefs.firstIndex(where: { $0.id == candidate.id }) {
            removeActiveTrigger(keepOpen: true)
            contextRefs.remove(at: idx)
        } else if contextRefs.count < 8 {
            removeActiveTrigger(keepOpen: true)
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

    @State private var inspectingTable: QMXMarkdownTable? = nil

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
                        tableMedia: entry.media,
                        tableActionLabel: "查看表格",
                        onOpenTable: { _, table in
                            if let table, !table.columns.isEmpty {
                                inspectingTable = table
                            } else if let scanned = QMXMarkdownTables.scan(entry.text).first {
                                inspectingTable = scanned
                            }
                        }
                    )
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .sheet(item: $inspectingTable) { table in
                QMXMarkdownTablePreviewSheet(table: table)
            }
        }
    }
}

private struct QMXMarkdownTablePreviewSheet: View {
    let table: QMXMarkdownTable
    @Environment(\.dismiss) private var dismiss
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "tablecells")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                VStack(alignment: .leading, spacing: 1) {
                    Text(table.title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(table.summary)
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer()
                Button {
                    if qmxCopyTableToPasteboard(columns: table.columns, rows: table.rows) {
                        copied = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                            copied = false
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 11))
                        Text(copied ? "已复制" : "复制表格")
                            .font(.system(size: 12, weight: .medium))
                    }
                }
                .buttonStyle(.qmxSecondary)

                Button("关闭") {
                    dismiss()
                }
                .buttonStyle(.qmxProminent)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.6)

            ScrollView([.horizontal, .vertical]) {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 0) {
                    GridRow {
                        ForEach(Array(table.columns.enumerated()), id: \.offset) { _, col in
                            Text(col)
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .padding(.vertical, 9)
                                .frame(minWidth: 80, alignment: .leading)
                        }
                    }
                    .overlay(alignment: .bottom) {
                        Rectangle().fill(QMXTheme.borderSubtle).frame(height: 0.75)
                    }

                    ForEach(Array(table.rows.enumerated()), id: \.offset) { rowIdx, row in
                        GridRow {
                            ForEach(Array(table.columns.indices), id: \.self) { colIdx in
                                let value = colIdx < row.count ? row[colIdx] : ""
                                Text(value)
                                    .font(.system(size: 12.5))
                                    .foregroundStyle(colIdx == 0 ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                    .padding(.vertical, 8)
                                    .frame(minWidth: 80, alignment: .leading)
                                    .textSelection(.enabled)
                            }
                        }
                        .overlay(alignment: .bottom) {
                            if rowIdx + 1 < table.rows.count {
                                Rectangle().fill(QMXTheme.hairline).frame(height: 0.5)
                            }
                        }
                    }
                }
                .padding(16)
            }
            .background(QMXTheme.surface)
        }
        .frame(minWidth: 540, idealWidth: 720, minHeight: 320, idealHeight: 460)
    }
}

extension QMXChatComposer where LeadingAccessory == EmptyView {
    init(
        brainClient: BrainClient,
        text: Binding<String>,
        attachments: Binding<[StagedAttachment]>,
        contextRefs: Binding<[QuickEntryContextRef]>,
        selectedSkillIDs: Binding<[String]>,
        placeholder: String,
        isBusy: Bool = false,
        busyStatusText: String? = nil,
        contextHint: String? = nil,
        submitIcon: String = "arrow.up",
        submitHelp: String = "发送 (↵)",
        accessibilityIDPrefix: String = "qmx.chatComposer",
        onSubmit: @escaping () -> Void,
        onCancel: (() -> Void)? = nil
    ) {
        self.brainClient = brainClient
        self._text = text
        self._attachments = attachments
        self._contextRefs = contextRefs
        self._selectedSkillIDs = selectedSkillIDs
        self.placeholder = placeholder
        self.isBusy = isBusy
        self.busyStatusText = busyStatusText
        self.contextHint = contextHint
        self.submitIcon = submitIcon
        self.submitHelp = submitHelp
        self.accessibilityIDPrefix = accessibilityIDPrefix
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

struct QMXComposerMeasurementSignature: Equatable {
    let text: String
    let width: CGFloat
    let fontSize: CGFloat

    static func make(text: String, width: CGFloat, fontSize: CGFloat) -> Self {
        Self(
            text: text,
            width: width.rounded(),
            fontSize: fontSize.rounded()
        )
    }
}

/// Industry-standard auto-growing multi-line text input for `QMXChatComposer`:
/// - Smoothly expands vertically from 1 line up to `maxHeight`, then scrolls internally
/// - Re-measures automatically on BOTH text edits AND container width resize (wrap/unwrap)
/// - IME-safe (`Enter` submits when not composing; `Shift+Enter` / `Option+Enter` inserts newline)
/// - Supports `⌘C/V/X/A/Z/⇧⌘Z` and clipboard image paste
enum ComposerPaletteKey {
    case up, down, enter, escape
}

struct QMXAutoGrowingComposerInput: NSViewRepresentable {
    @Binding var text: String
    @Binding var measuredHeight: CGFloat
    @Binding var isFocused: Bool
    let focusToken: UUID
    let placeholder: String
    var isInputLocked: Bool = false
    var accessibilityLabel: String = "输入消息"
    var accessibilityIdentifier: String = "qmx.chatComposer.input"
    var fontSize: CGFloat = 14
    var minHeight: CGFloat = QMXChatComposerMetrics.minInputHeight
    var maxHeight: CGFloat = QMXChatComposerMetrics.maxInputHeight
    var onSubmit: () -> Void
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)? = nil
    var onPasteImage: ((Data) -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = QMXComposerScrollView()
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
        tv.isInputLocked = isInputLocked
        tv.setAccessibilityRole(.textArea)
        tv.setAccessibilityLabel(accessibilityLabel)
        tv.setAccessibilityIdentifier(accessibilityIdentifier)
        tv.setAccessibilityPlaceholderValue(placeholder)
        tv.onSubmit = onSubmit
        tv.onKeyCommand = onKeyCommand
        tv.onPasteImage = onPasteImage
        tv.onFocusChange = { [weak coordinator = context.coordinator] focused in
            coordinator?.handleFocusChange(focused)
        }
        tv.onLayoutWidthChange = { [weak coordinator = context.coordinator] in
            coordinator?.scheduleRecalculation()
        }
        tv.string = text

        scroll.documentView = tv
        scroll.onDidMoveToWindow = { [weak coordinator = context.coordinator] in
            coordinator?.consumeFocusTokenIfNeeded(focusToken)
        }
        context.coordinator.scrollView = scroll
        context.coordinator.textView = tv
        context.coordinator.scheduleRecalculation()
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
        if tv.isInputLocked != isInputLocked {
            tv.isInputLocked = isInputLocked
        }
        tv.setAccessibilityLabel(accessibilityLabel)
        tv.setAccessibilityIdentifier(accessibilityIdentifier)
        tv.setAccessibilityPlaceholderValue(placeholder)
        tv.onSubmit = onSubmit
        tv.onKeyCommand = onKeyCommand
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
        context.coordinator.scheduleRecalculation()
        context.coordinator.consumeFocusTokenIfNeeded(focusToken)
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: QMXAutoGrowingComposerInput
        weak var scrollView: NSScrollView?
        weak var textView: QMXComposerNSTextView?
        private var lastReportedHeight: CGFloat = 0
        private var lastMeasurementSignature: QMXComposerMeasurementSignature?
        private var recalculationScheduled = false
        private var lastFocusToken: UUID?

        init(_ parent: QMXAutoGrowingComposerInput) {
            self.parent = parent
        }

        func consumeFocusTokenIfNeeded(_ token: UUID) {
            guard token != lastFocusToken else { return }
            DispatchQueue.main.async { [weak self] in
                guard let self,
                      let textView = self.textView,
                      let window = textView.window else { return }
                window.makeFirstResponder(textView)
                self.lastFocusToken = token
            }
        }

        func textDidChange(_ notification: Notification) {
            guard let tv = textView else { return }
            tv.needsDisplay = true
            if !tv.hasMarkedText() && parent.text != tv.string {
                parent.text = tv.string
            }
            scheduleRecalculation()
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

        /// Coalesces text/layout notifications into one measurement per run loop.
        /// Measuring synchronously from updateNSView used to invalidate layout,
        /// which re-ran updateNSView and scheduled another measurement.
        func scheduleRecalculation() {
            guard !recalculationScheduled else { return }
            recalculationScheduled = true
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.recalculationScheduled = false
                self.recalculateHeight()
            }
        }

        func recalculateHeight() {
            guard let tv = textView,
                  let layoutManager = tv.layoutManager,
                  let textContainer = tv.textContainer
            else { return }

            let availableWidth = scrollView?.contentSize.width ?? tv.bounds.width
            let signature = QMXComposerMeasurementSignature.make(
                text: tv.string,
                width: availableWidth,
                fontSize: parent.fontSize
            )
            guard signature != lastMeasurementSignature else { return }
            lastMeasurementSignature = signature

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

final class QMXComposerScrollView: NSScrollView {
    var onDidMoveToWindow: (() -> Void)?

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        onDidMoveToWindow?()
    }
}

final class QMXComposerNSTextView: NSTextView {
    var onSubmit: (() -> Void)?
    var onKeyCommand: ((ComposerPaletteKey) -> Bool)?
    var onPasteImage: ((Data) -> Void)?
    var onFocusChange: ((Bool) -> Void)?
    var onLayoutWidthChange: (() -> Void)?
    private var lastMeasuredWidth: CGFloat = 0
    /// When true (e.g. Workspace ⌘K overlay is open), block focus, key equivalents, and paste
    /// so the modal search field is the sole input target.
    var isInputLocked: Bool = false {
        didSet {
            isEditable = !isInputLocked
            if isInputLocked, window?.firstResponder === self {
                window?.makeFirstResponder(nil)
            }
        }
    }

    var placeholderText: String = "" {
        didSet { needsDisplay = true }
    }

    override func becomeFirstResponder() -> Bool {
        guard !isInputLocked else { return false }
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
        guard !isInputLocked, window?.firstResponder === self else {
            return false
        }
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

    override func insertText(_ string: Any, replacementRange: NSRange) {
        guard !isInputLocked else { return }
        super.insertText(string, replacementRange: replacementRange)
    }

    override func paste(_ sender: Any?) {
        guard !isInputLocked, window?.firstResponder === self else { return }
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

    override func pasteAsPlainText(_ sender: Any?) {
        guard !isInputLocked, window?.firstResponder === self else { return }
        super.pasteAsPlainText(sender)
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
        guard !isInputLocked else { return }
        if hasMarkedText() {
            super.keyDown(with: event)
            return
        }
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.intersection([.shift, .option, .control, .command]).isEmpty {
            let key: ComposerPaletteKey?
            switch event.keyCode {
            case 126: key = .up
            case 125: key = .down
            case 53: key = .escape
            case 36, 76: key = .enter
            default: key = nil
            }
            if let key, onKeyCommand?(key) == true { return }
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
