import AppKit
import SwiftUI

struct SkillsSettingsPane: View {
    @ObservedObject var brainClient: BrainClient

    @State private var tab = 0
    @State private var snapshot = SkillsSnapshot()
    @State private var scheduledTasks: [ScheduledTaskListItem] = []
    @State private var loading = false
    @State private var errorMessage = ""
    @State private var statusMessage = ""
    @State private var autoLearn = true
    @State private var compatEnabled = true
    @State private var clientSearch = ""
    @State private var clientSourceFilter = "all"
    @State private var expandedSkills: Set<String> = []
    @State private var highlightedSkillID: String?
    @State private var deleteTarget: SkillListItem?
    @State private var cancelTarget: ScheduledTaskListItem?
    @State private var busyIDs: Set<String> = []
    @State private var compatBusy = false
    private let previewMode: Bool
    private let focusSkillID: Binding<String?>

    init(
        brainClient: BrainClient,
        previewSnapshot: SkillsSnapshot? = nil,
        previewTasks: [ScheduledTaskListItem] = [],
        previewTab: Int = 0,
        focusSkillID: Binding<String?> = .constant(nil)
    ) {
        self.brainClient = brainClient
        _snapshot = State(initialValue: previewSnapshot ?? SkillsSnapshot())
        _scheduledTasks = State(initialValue: previewTasks)
        _autoLearn = State(initialValue: previewSnapshot?.autoLearn ?? true)
        _compatEnabled = State(initialValue: previewSnapshot?.compatEnabled ?? true)
        _tab = State(initialValue: previewTab)
        self.focusSkillID = focusSkillID
        previewMode = previewSnapshot != nil
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("技能与自动化")
                            .font(.system(size: 18.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)

                        VStack(spacing: 0) {
                            HStack(spacing: 20) {
                                ForEach([(0, "避坑与自学习"), (1, "外部领域技能"), (2, "定时任务")], id: \.0) { idx, label in
                                    let selected = tab == idx
                                    Button {
                                        tab = idx
                                    } label: {
                                        VStack(spacing: 7) {
                                            Text(label)
                                                .font(.system(size: 13, weight: selected ? .medium : .regular))
                                                .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                            Rectangle()
                                                .fill(selected ? QMXTheme.accent : .clear)
                                                .frame(height: 1.5)
                                        }
                                        .fixedSize()
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                }
                                Spacer(minLength: 0)
                            }
                            Divider().opacity(0.65)
                        }
                    }

                    if loading && snapshot.items.isEmpty && scheduledTasks.isEmpty {
                        ProgressView()
                            .controlSize(.small)
                            .frame(maxWidth: .infinity, minHeight: 120)
                    } else {
                        switch tab {
                        case 1: externalSection
                        case 2: scheduledSection
                        default: learnedSection
                        }
                    }

                    if !errorMessage.isEmpty {
                        Text(errorMessage)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.warning)
                    }
                    if !statusMessage.isEmpty {
                        Text(statusMessage)
                            .font(.system(size: 12))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .padding(.horizontal, 32)
                .padding(.top, 26)
                .padding(.bottom, 40)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.hidden)
            .onChange(of: highlightedSkillID) { skillID in
                guard let skillID, !skillID.isEmpty else { return }
                withAnimation(.easeOut(duration: 0.2)) {
                    proxy.scrollTo(skillID, anchor: .center)
                }
            }
        }
        .onAppear {
            guard !previewMode else { return }
            Task {
                await reloadAll()
                await consumeFocusSkill()
            }
        }
        .onChange(of: focusSkillID.wrappedValue) { _ in
            guard !previewMode else { return }
            Task { await consumeFocusSkill() }
        }
        .alert(deleteAlertTitle, isPresented: deleteAlertBinding) {
            Button("删除", role: .destructive) {
                if let target = deleteTarget {
                    Task { await deleteSkill(target) }
                }
            }
            Button("取消", role: .cancel) { deleteTarget = nil }
        } message: {
            Text(deleteAlertMessage)
        }
        .confirmationDialog(
            "取消这个定时任务？",
            isPresented: cancelAlertBinding,
            titleVisibility: .visible
        ) {
            Button("取消任务", role: .destructive) {
                if let target = cancelTarget {
                    Task { await cancelScheduledTask(target) }
                }
            }
            Button("保留", role: .cancel) { cancelTarget = nil }
        } message: {
            Text("取消后不会再触发；历史执行记录仍会保留。")
        }
    }

    private var deleteAlertBinding: Binding<Bool> {
        Binding(
            get: { deleteTarget != nil },
            set: { if !$0 { deleteTarget = nil } }
        )
    }

    private var deleteAlertTitle: String {
        deleteTarget?.isExternal == true ? "卸载这个外部技能？" : "删除这条经验？"
    }

    private var deleteAlertMessage: String {
        deleteTarget?.isExternal == true
            ? "会删除本地外部技能包及其记忆映射，之后不会再出现在技能目录或召回中。"
            : "删除后不会再参与自动召回；已沉淀到 Wiki 的内容不受影响。"
    }

    private var cancelAlertBinding: Binding<Bool> {
        Binding(
            get: { cancelTarget != nil },
            set: { if !$0 { cancelTarget = nil } }
        )
    }

    // MARK: - Learned skills

    private var learnedSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                Toggle(
                    "任务完成后自动沉淀避坑经验",
                    isOn: Binding(
                        get: { autoLearn },
                        set: { newValue in
                            autoLearn = newValue
                            Task { await persistAutoLearn(newValue) }
                        }
                    )
                )
                .toggleStyle(.switch)
                .font(.system(size: 12))
                Spacer(minLength: 0)
                refreshButton { await reloadSkills() }
            }
            .padding(.horizontal, 2)

            if snapshot.items.isEmpty {
                emptyCard(
                    icon: "lightbulb",
                    title: "还没有沉淀经验",
                    message: "完成任务并通过验收后，启明星会自动学习可复用的经验与避坑项。"
                )
            } else {
                ForEach(snapshot.items) { skill in
                    skillCard(skill)
                        .id(skill.skillId)
                }
            }
        }
    }

    private func skillCard(_ skill: SkillListItem) -> some View {
        let expanded = expandedSkills.contains(skill.skillId)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 8) {
                Text(skill.typeLabel)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(skill.isPitfall ? QMXTheme.warning : QMXTheme.accent)
                    .padding(.horizontal, 7)
                    .frame(height: 20)
                    .background(
                        Capsule().fill(
                            skill.isPitfall
                                ? QMXTheme.warning.opacity(0.12)
                                : QMXTheme.accentSoft
                        )
                    )
                Text(skill.name)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                if !skill.packTags.isEmpty {
                    Text(skill.packTags.joined(separator: " · "))
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                if !skill.enabled {
                    Text("已停用")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Toggle(
                    "",
                    isOn: Binding(
                        get: { skill.enabled },
                        set: { newValue in
                            Task { await toggleSkill(skill, enabled: newValue) }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.mini)
                .disabled(busyIDs.contains(skill.skillId))
            }

            if !skill.triggerIntent.isEmpty {
                Text(skill.triggerIntent)
                    .font(.system(size: 12.5))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineLimit(expanded ? nil : 2)
            }

            HStack(spacing: 8) {
                Text(skill.statsLabel)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer(minLength: 0)
                Button {
                    if expanded {
                        expandedSkills.remove(skill.skillId)
                    } else {
                        expandedSkills.insert(skill.skillId)
                    }
                } label: {
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help(expanded ? "收起详情" : "展开详情")
            }

            if expanded {
                Divider().opacity(0.35)
                if !skill.prerequisites.isEmpty {
                    labeledLines("前置条件", lines: [skill.prerequisites])
                }
                if !skill.steps.isEmpty {
                    labeledLines("执行步骤", lines: skill.steps)
                }
                if !skill.antiPatterns.isEmpty {
                    labeledLines(
                        "避坑要点",
                        lines: skill.antiPatterns,
                        color: QMXTheme.warning
                    )
                }
                HStack {
                    Text("更新于 \(skill.updatedAt.formatted(date: .abbreviated, time: .shortened))")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Spacer()
                    Button("删除", role: .destructive) {
                        deleteTarget = skill
                    }
                    .buttonStyle(.qmxDestructive)
                }
                .padding(.top, 2)
            }
        }
        .padding(14)
        .qmxCard(fill: QMXTheme.listSurface)
        .opacity(skill.enabled ? 1 : 0.65)
    }

    // MARK: - External skills

    private var clientSourceTabs: [(id: String, label: String)] {
        let all = snapshot.clientSkills
        var counts: [String: Int] = [:]
        for skill in all {
            counts[skill.clientSourceDisplayName, default: 0] += 1
        }
        let preferred = ["Agent Skills", "Codex", "Claude Code", "Cursor", "Gemini", "ZCode", "自定义目录", "项目技能"]
        var tabs: [(id: String, label: String)] = [("all", "全部 \(all.count)")]
        for key in preferred where (counts[key] ?? 0) > 0 {
            tabs.append((key, "\(key) \(counts[key] ?? 0)"))
        }
        for key in counts.keys.sorted() where !preferred.contains(key) {
            tabs.append((key, "\(key) \(counts[key] ?? 0)"))
        }
        let disabledCount = all.filter(\.disabledByUser).count
        if disabledCount > 0 {
            tabs.append(("__disabled__", "已屏蔽 \(disabledCount)"))
        }
        let blockedCount = all.filter(\.securityBlocked).count
        if blockedCount > 0 {
            tabs.append(("__blocked__", "安全拦截 \(blockedCount)"))
        }
        return tabs
    }

    private var filteredClientSkills: [DiscoverableSkill] {
        let needle = clientSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return snapshot.clientSkills.filter { skill in
            let sourceMatch: Bool
            switch clientSourceFilter {
            case "all": sourceMatch = true
            case "__disabled__": sourceMatch = skill.disabledByUser
            case "__blocked__": sourceMatch = skill.securityBlocked
            default: sourceMatch = skill.clientSourceDisplayName == clientSourceFilter
            }
            guard sourceMatch else { return false }
            guard !needle.isEmpty else { return true }
            return skill.name.lowercased().contains(needle)
                || skill.skillId.lowercased().contains(needle)
                || skill.displayDescription.lowercased().contains(needle)
                || skill.clientSourceDisplayName.lowercased().contains(needle)
                || skill.path.lowercased().contains(needle)
        }
    }

    private var externalSection: some View {
        let availableCount = snapshot.clientSkills.filter {
            !$0.disabledByUser && !$0.securityBlocked && $0.userInvocable
        }.count
        let blockedCount = snapshot.clientSkills.filter(\.securityBlocked).count

        return VStack(alignment: .leading, spacing: 18) {
            // Section 1: Local coding-client discovered skills (read-only mirror + local toggle)
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Text("本机已发现的外部技能")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    if compatEnabled && !snapshot.clientSkills.isEmpty {
                        Text("可用 \(availableCount) / 共 \(snapshot.clientSkills.count)")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 7)
                            .frame(height: 20)
                            .background(Capsule(style: .continuous).fill(QMXTheme.driveGlassTrack))
                    }
                    if compatEnabled && blockedCount > 0 {
                        Text("\(blockedCount) 项安全拦截")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.warning)
                            .padding(.horizontal, 7)
                            .frame(height: 20)
                            .background(Capsule(style: .continuous).fill(QMXTheme.warningSoft))
                    }
                    Spacer(minLength: 8)
                    Toggle(
                        "扫描本机技能",
                        isOn: Binding(
                            get: { compatEnabled },
                            set: { newValue in
                                compatEnabled = newValue
                                Task { await persistCompatEnabled(newValue) }
                            }
                        )
                    )
                    .toggleStyle(.switch)
                    .controlSize(.mini)
                    .font(QMXTypography.caption)
                    .disabled(compatBusy)
                    refreshButton { await reloadSkills() }
                }
                .padding(.horizontal, 2)

                Text("只读扫描本机 .agents / .codex / .claude / .cursor 等目录，在对话框输入 / 即可显式引用；停用仅在启明星侧隐藏，不会修改外部源文件。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 2)

                if !compatEnabled {
                    emptyCard(
                        icon: "eye.slash",
                        title: "已关闭本机外部技能扫描",
                        message: "开启上方开关后，启明星会自动识别本机其他编程客户端安装的技能并在 / 面板中提供只读引用。"
                    )
                } else {
                    HStack(spacing: 10) {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 4) {
                                ForEach(clientSourceTabs, id: \.id) { item in
                                    let active = clientSourceFilter == item.id
                                    Button {
                                        clientSourceFilter = item.id
                                    } label: {
                                        Text(item.label)
                                            .font(QMXTypography.label)
                                            .fontWeight(active ? .semibold : .medium)
                                            .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                            .padding(.horizontal, 10)
                                            .frame(height: 26)
                                            .background(
                                                Capsule(style: .continuous)
                                                    .fill(active ? QMXTheme.driveGlassControlActive : .clear)
                                                    .shadow(
                                                        color: active ? QMXTheme.driveGlassActiveShadow : .clear,
                                                        radius: 2,
                                                        y: 0.75
                                                    )
                                            )
                                            .contentShape(Capsule(style: .continuous))
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(2)
                        }
                        .qmxGlassCapsule(height: 30)

                        QMXSearchField(
                            text: $clientSearch,
                            placeholder: "筛选技能名称或路径…",
                            width: 196
                        )
                    }

                    if snapshot.clientSkills.isEmpty {
                        emptyCard(
                            icon: "magnifyingglass",
                            title: "未扫描到本机外部技能",
                            message: "未在 ~/.agents/skills、~/.codex/skills、~/.claude/skills 等目录找到 SKILL.md，可在下方添加自定义只读目录。"
                        )
                    } else if filteredClientSkills.isEmpty {
                        emptyCard(
                            icon: "line.3.horizontal.decrease.circle",
                            title: "没有匹配的技能",
                            message: "尝试清空搜索词或切换来源筛选。"
                        )
                    } else {
                        LazyVStack(alignment: .leading, spacing: 8) {
                            ForEach(filteredClientSkills) { skill in
                                clientSkillCard(skill)
                                    .id(skill.skillId)
                            }
                        }
                    }

                    // Custom extra read-only scan roots
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 8) {
                            Text("自定义只读扫描目录")
                                .font(QMXTypography.label)
                                .foregroundStyle(QMXTheme.textSecondary)
                            Spacer()
                            Button {
                                pickExtraReadonlyRoot()
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "folder.badge.plus")
                                        .font(QMXTypography.caption)
                                    Text("添加目录")
                                        .font(QMXTypography.label)
                                }
                            }
                            .buttonStyle(.qmxSecondary)
                            .disabled(compatBusy)
                        }
                        if snapshot.compatExtraRoots.isEmpty {
                            Text("默认已扫描 ~/.agents/skills、~/.codex/skills、~/.claude/skills、~/.cursor/skills 等目录；如需额外团队目录可点击添加。")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                        } else {
                            VStack(alignment: .leading, spacing: 6) {
                                ForEach(snapshot.compatExtraRoots, id: \.self) { rootPath in
                                    HStack(spacing: 8) {
                                        Image(systemName: "folder")
                                            .font(QMXTypography.caption)
                                            .foregroundStyle(QMXTheme.textTertiary)
                                        Text(rootPath)
                                            .font(QMXTypography.monoLabel)
                                            .foregroundStyle(QMXTheme.textPrimary)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                        Spacer(minLength: 8)
                                        Button {
                                            revealPath(rootPath)
                                        } label: {
                                            Image(systemName: "arrow.up.right.square")
                                                .font(QMXTypography.caption)
                                        }
                                        .buttonStyle(.qmxIcon)
                                        .help("在访达中打开目录")
                                        Button {
                                            Task { await removeExtraReadonlyRoot(rootPath) }
                                        } label: {
                                            Image(systemName: "xmark")
                                                .font(.system(size: 10.5, weight: .semibold))
                                        }
                                        .buttonStyle(.qmxIcon)
                                        .disabled(compatBusy)
                                        .help("移除此扫描目录")
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                    .qmxCard(fill: QMXTheme.listSurface)
                                }
                            }
                        }
                    }
                    .padding(.top, 4)
                }
            }

            Divider().opacity(0.55)

            // Section 2: Qimingxing-managed external skill packages (ext_*)
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    Text("启明星托管外部技能")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    if !snapshot.external.isEmpty {
                        Text("\(snapshot.external.count)")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .padding(.horizontal, 7)
                            .frame(height: 20)
                            .background(Capsule(style: .continuous).fill(QMXTheme.driveGlassTrack))
                    }
                    Spacer(minLength: 8)
                }
                .padding(.horizontal, 2)

                if snapshot.external.isEmpty {
                    HStack(spacing: 10) {
                        Image(systemName: "shippingbox")
                            .font(.system(size: 14))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Text("尚未通过启明星托管安装外部技能包；安装前会自动检查来源可信度、完整性与风险，安装后可在此启停、校验或卸载。")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .qmxCard(fill: QMXTheme.surface.opacity(0.6))
                } else {
                    ForEach(snapshot.external) { skill in
                        externalSkillCard(skill)
                    }
                }
            }
        }
    }

    private func clientSkillCard(_ skill: DiscoverableSkill) -> some View {
        let isEnabled = !skill.disabledByUser
        let dotColor: Color = {
            if skill.securityBlocked { return QMXTheme.warning }
            if !isEnabled || !skill.userInvocable { return QMXTheme.textTertiary }
            return QMXTheme.success
        }()

        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 8) {
                Circle()
                    .fill(dotColor)
                    .frame(width: 7, height: 7)
                Text(skill.name)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Text(skill.clientSourceDisplayName)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .frame(height: 18)
                    .background(Capsule(style: .continuous).fill(QMXTheme.driveGlassTrack))
                if skill.securityBlocked {
                    Text("安全拦截")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 7)
                        .frame(height: 18)
                        .background(Capsule(style: .continuous).fill(QMXTheme.warningSoft))
                } else if skill.disabledByUser {
                    Text("已在启明星屏蔽")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: 8)
                if !skill.path.isEmpty {
                    Button {
                        revealPath(skill.path)
                    } label: {
                        Image(systemName: "folder")
                            .font(.system(size: 11.5))
                    }
                    .buttonStyle(.qmxIcon)
                    .help("在访达中定位 SKILL.md：\(skill.path)")
                }
                Toggle(
                    "",
                    isOn: Binding(
                        get: { isEnabled },
                        set: { newValue in
                            Task { await toggleClientSkill(skill, enabled: newValue) }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.mini)
                .disabled(compatBusy || busyIDs.contains(skill.skillId))
                .help(isEnabled ? "在启明星 / 面板中屏蔽此技能（不改写原文件）" : "恢复在启明星 / 面板中可见")
            }

            if !skill.displayDescription.isEmpty {
                Text(skill.displayDescription)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if skill.securityBlocked && !skill.securityReason.isEmpty {
                Text("拦截原因：\(skill.securityReason)")
                    .font(.system(size: 11.5))
                    .foregroundStyle(QMXTheme.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .qmxCard(fill: QMXTheme.listSurface)
        .opacity(isEnabled && !skill.securityBlocked ? 1 : 0.72)
    }

    private func revealPath(_ rawPath: String) {
        let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            statusMessage = "该项没有可定位的本地路径"
            return
        }
        let expanded = NSString(string: trimmed).expandingTildeInPath
        let url = URL(fileURLWithPath: expanded)
        guard FileManager.default.fileExists(atPath: url.path) else {
            statusMessage = "本地路径不存在：\(trimmed)"
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    private func externalSkillCard(_ skill: SkillListItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Circle()
                    .fill(externalStatusColor(skill))
                    .frame(width: 7, height: 7)
                Text(skill.name)
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(1)
                if !skill.sourceTier.isEmpty {
                    Text(skill.sourceTier.uppercased())
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 5)
                        .frame(height: 16)
                        .background(Capsule().fill(QMXTheme.surfaceMuted))
                }
                Text(skill.isIntegrityOK ? "完整性正常" : "完整性异常")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(
                        skill.isIntegrityOK ? QMXTheme.success : QMXTheme.danger
                    )
                Spacer(minLength: 8)
                Toggle(
                    "",
                    isOn: Binding(
                        get: { skill.enabled },
                        set: { newValue in
                            Task { await toggleSkill(skill, enabled: newValue) }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.mini)
                .disabled(busyIDs.contains(skill.skillId))
            }
            if !skill.detailText.isEmpty {
                Text(skill.detailText)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 10) {
                Text(skill.statsLabel)
                if skill.reworks > 0 {
                    Text("自动修正 \(skill.reworks) 次")
                }
                if skill.avgSteps > 0 {
                    Text("平均 \(String(format: "%.1f", skill.avgSteps)) 步")
                }
                if let lastUsed = skill.lastUsedAt {
                    Text("最近 \(lastUsed.formatted(date: .abbreviated, time: .shortened))")
                }
            }
            .font(QMXTypography.monoLabel)
            .foregroundStyle(QMXTheme.textTertiary)

            if skill.isQuarantined || !skill.integrityOK {
                Text("技能文件已被外部改动，已自动隔离")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.danger)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.danger.opacity(0.10))
                    )
            }
            if skill.hasSecurityRisk {
                Text(
                    "安全检查：\(skill.securityRiskLevel)"
                    + (skill.securityFindingsCount > 0
                       ? " · \(skill.securityFindingsCount) 条提醒"
                       : "")
                )
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.warning)
            }
            if !skill.sourceURL.isEmpty, let url = URL(string: skill.sourceURL) {
                Button("来源：\(url.host ?? skill.sourceURL)") {
                    NSWorkspace.shared.open(url)
                }
                .buttonStyle(.plain)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.accent)
            }
            if !skill.overlay.isEmpty {
                overlayDetails(skill.overlay)
            }
            HStack(spacing: 8) {
                if !skill.path.isEmpty {
                    Button("在访达中打开") { revealExternal(skill) }
                        .buttonStyle(.qmxSecondary)
                }
                Button("清空使用记录") {
                    Task { await resetExternalOverlay(skill) }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(busyIDs.contains(skill.skillId))
                Button("重新校验") {
                    Task { await revalidateExternalSkill(skill) }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(busyIDs.contains(skill.skillId))
                Spacer()
                Button("卸载", role: .destructive) {
                    deleteTarget = skill
                }
                .buttonStyle(.qmxDestructive)
                .disabled(busyIDs.contains(skill.skillId))
            }
        }
        .padding(12)
        .qmxCard()
    }

    private func revealExternal(_ skill: SkillListItem) {
        let path = skill.path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !path.isEmpty else {
            statusMessage = "该技能没有可定位的本地目录"
            return
        }
        let url = URL(fileURLWithPath: path)
        guard FileManager.default.fileExists(atPath: url.path) else {
            statusMessage = "技能目录不存在，请重新校验或卸载"
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    private func externalStatusColor(_ skill: SkillListItem) -> Color {
        if skill.isQuarantined { return QMXTheme.danger }
        if skill.enabled { return QMXTheme.success }
        return QMXTheme.textTertiary
    }

    @ViewBuilder
    private func overlayDetails(_ overlay: SkillOverlay) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if !overlay.whenToUse.isEmpty {
                labeledLines("适用边界", lines: overlay.whenToUse)
            }
            if !overlay.whenNotToUse.isEmpty {
                labeledLines("不适用", lines: overlay.whenNotToUse, color: QMXTheme.warning)
            }
            if !overlay.bestPractices.isEmpty {
                labeledLines("最佳实践", lines: overlay.bestPractices)
            }
            if !overlay.localPitfalls.isEmpty {
                labeledLines("本地避坑", lines: overlay.localPitfalls, color: QMXTheme.warning)
            }
        }
        .padding(.top, 2)
    }

    // MARK: - Scheduled tasks

    private var scheduledSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("定时提醒与摘要任务；取消后不再触发。")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                Spacer(minLength: 8)
                refreshButton { await reloadScheduledTasks() }
            }
            .padding(.horizontal, 2)

            if scheduledTasks.isEmpty {
                emptyCard(
                    icon: "calendar.badge.clock",
                    title: "没有定时任务",
                    message: "可在对话中让启明星创建提醒或定时摘要。"
                )
            } else {
                ForEach(scheduledTasks) { task in
                    scheduledTaskCard(task)
                }
            }
        }
    }

    private func scheduledTaskCard(_ task: ScheduledTaskListItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Circle()
                    .fill(
                        task.isActive
                            ? QMXTheme.success
                            : (task.status == "paused" ? QMXTheme.warning : QMXTheme.textTertiary)
                    )
                    .frame(width: 7, height: 7)
                Text(task.title)
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(2)
                Spacer(minLength: 8)
                Text(task.typeLabel)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 6)
                    .frame(height: 18)
                    .background(Capsule().fill(QMXTheme.surfaceMuted))
                Toggle(
                    "",
                    isOn: Binding(
                        get: { task.isActive },
                        set: { newValue in
                            Task { await toggleScheduledTask(task, enabled: newValue) }
                        }
                    )
                )
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.mini)
                .disabled(task.status == "cancelled" || busyIDs.contains(task.taskId))
            }
            HStack(spacing: 12) {
                Label(task.scheduleLabel, systemImage: "clock")
                if let next = task.nextRunAt {
                    Text("下次 \(next.formatted(date: .abbreviated, time: .shortened))")
                }
                if task.status == "cancelled" {
                    Text("已取消")
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .font(.system(size: 12, design: .monospaced))
            .foregroundStyle(QMXTheme.textTertiary)

            if task.status == "active" || task.status == "paused" {
                HStack {
                    Spacer()
                    Button("取消任务", role: .destructive) {
                        cancelTarget = task
                    }
                    .buttonStyle(.qmxDestructive)
                }
            }
        }
        .padding(12)
        .qmxCard()
    }

    // MARK: - Shared bits

    private func refreshButton(_ action: @escaping () async -> Void) -> some View {
        Button {
            Task { await action() }
        } label: {
            Image(systemName: "arrow.clockwise")
                .font(.system(size: 10.5, weight: .semibold))
        }
        .buttonStyle(.qmxIcon)
        .help("刷新")
    }

    private func emptyCard(icon: String, title: String, message: String) -> some View {
        VStack(spacing: 7) {
            Image(systemName: icon)
                .font(.system(size: 18, weight: .regular))
                .foregroundStyle(QMXTheme.textTertiary)
            Text(title)
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textSecondary)
            Text(message)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(20)
        .frame(maxWidth: .infinity)
        .qmxCard(fill: QMXTheme.surface.opacity(0.6))
    }

    @ViewBuilder
    private func labeledLines(
        _ title: String,
        lines: [String],
        color: Color = QMXTheme.textSecondary
    ) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textTertiary)
            ForEach(Array(lines.prefix(8).enumerated()), id: \.offset) { index, line in
                HStack(alignment: .top, spacing: 5) {
                    Text("\(index + 1).")
                        .font(.system(size: 12, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(line)
                        .font(.system(size: 12))
                        .foregroundStyle(color)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    // MARK: - Actions

    private func reloadAll() async {
        loading = true
        defer { loading = false }
        async let skills = brainClient.fetchSkills()
        async let scheduled = brainClient.fetchScheduledTasks()
        let (skillsResult, scheduledResult) = await (skills, scheduled)
        if let skillsResult {
            snapshot = skillsResult
            autoLearn = skillsResult.autoLearn
            compatEnabled = skillsResult.compatEnabled
            errorMessage = ""
        } else {
            errorMessage = "无法读取技能列表，请确认本地服务已连接。"
        }
        scheduledTasks = scheduledResult
    }

    private func reloadSkills() async {
        if let result = await brainClient.fetchSkills() {
            snapshot = result
            autoLearn = result.autoLearn
            compatEnabled = result.compatEnabled
            errorMessage = ""
        } else {
            errorMessage = "无法读取技能列表，请确认本地服务已连接。"
        }
    }

    private func persistCompatEnabled(_ enabled: Bool) async {
        compatBusy = true
        defer { compatBusy = false }
        let (ok, err) = await brainClient.saveCompatSkillsSettings(enabled: enabled)
        if ok {
            await reloadSkills()
            statusMessage = enabled ? "已开启本机外部技能扫描" : "已关闭本机外部技能扫描"
        } else {
            compatEnabled = !enabled
            statusMessage = err.isEmpty ? "保存失败，请稍后重试" : err
        }
    }

    private func toggleClientSkill(_ skill: DiscoverableSkill, enabled: Bool) async {
        busyIDs.insert(skill.skillId)
        defer { busyIDs.remove(skill.skillId) }
        var nextDisabled = Set(snapshot.compatDisabledIDs)
        if enabled {
            nextDisabled.remove(skill.skillId)
        } else {
            nextDisabled.insert(skill.skillId)
        }
        let sorted = nextDisabled.sorted()
        let (ok, err) = await brainClient.saveCompatSkillsSettings(disabledSkillIDs: sorted)
        if ok {
            await reloadSkills()
            statusMessage = enabled ? "已恢复「\(skill.name)」在 / 面板中可用" : "已在启明星侧屏蔽「\(skill.name)」"
        } else {
            statusMessage = err.isEmpty ? "保存失败，请稍后重试" : err
        }
    }

    private func pickExtraReadonlyRoot() {
        let panel = NSOpenPanel()
        panel.title = "选择只读外部技能目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        let path = url.path
        var next = snapshot.compatExtraRoots
        if !next.contains(path) {
            next.append(path)
        }
        Task {
            compatBusy = true
            defer { compatBusy = false }
            let (ok, err) = await brainClient.saveCompatSkillsSettings(extraReadonlyRoots: next)
            if ok {
                await reloadSkills()
                statusMessage = "已添加只读技能目录：\(url.lastPathComponent)"
            } else {
                statusMessage = err.isEmpty ? "添加目录失败" : err
            }
        }
    }

    private func removeExtraReadonlyRoot(_ rootPath: String) async {
        compatBusy = true
        defer { compatBusy = false }
        let next = snapshot.compatExtraRoots.filter { $0 != rootPath }
        let (ok, err) = await brainClient.saveCompatSkillsSettings(extraReadonlyRoots: next)
        if ok {
            await reloadSkills()
            statusMessage = "已移除自定义扫描目录"
        } else {
            statusMessage = err.isEmpty ? "移除目录失败" : err
        }
    }

    private func reloadScheduledTasks() async {
        scheduledTasks = await brainClient.fetchScheduledTasks()
    }

    private func consumeFocusSkill() async {
        guard let raw = focusSkillID.wrappedValue, !raw.isEmpty else { return }
        focusSkillID.wrappedValue = nil
        let skillID = raw.hasPrefix("skill:")
            ? String(raw.dropFirst("skill:".count))
            : raw
        tab = (skillID.hasPrefix("ext_") || skillID.hasPrefix("compat:")) ? 1 : 0
        await reloadSkills()
        expandedSkills.insert(skillID)
        highlightedSkillID = skillID
    }

    private func persistAutoLearn(_ enabled: Bool) async {
        if await brainClient.saveSkillAutoLearn(enabled) {
            statusMessage = enabled ? "已开启自动沉淀经验" : "已关闭自动沉淀经验"
        } else {
            autoLearn = !enabled
            statusMessage = "保存失败，请稍后重试"
        }
    }

    private func toggleSkill(_ skill: SkillListItem, enabled: Bool) async {
        busyIDs.insert(skill.skillId)
        defer { busyIDs.remove(skill.skillId) }
        let result = await brainClient.toggleSkill(
            skillId: skill.skillId, enabled: enabled
        )
        if result.0 {
            await reloadSkills()
        } else {
            statusMessage = result.1
        }
    }

    private func revalidateExternalSkill(_ skill: SkillListItem) async {
        busyIDs.insert(skill.skillId)
        defer { busyIDs.remove(skill.skillId) }
        let result = await brainClient.revalidateSkill(skillId: skill.skillId)
        if let updated = result.0 {
            await reloadSkills()
            statusMessage = updated.isQuarantined
                ? "校验失败，技能仍处于隔离状态"
                : "校验通过，技能已恢复可用"
        } else {
            statusMessage = result.1
        }
    }

    private func resetExternalOverlay(_ skill: SkillListItem) async {
        busyIDs.insert(skill.skillId)
        defer { busyIDs.remove(skill.skillId) }
        let result = await brainClient.resetSkillOverlay(skillId: skill.skillId)
        if result.0 != nil {
            await reloadSkills()
            statusMessage = "已清空「\(skill.name)」的使用记录"
        } else {
            statusMessage = result.1
        }
    }

    private func deleteSkill(_ skill: SkillListItem) async {
        busyIDs.insert(skill.skillId)
        defer {
            busyIDs.remove(skill.skillId)
            deleteTarget = nil
        }
        let result = await brainClient.deleteSkill(skillId: skill.skillId)
        if result.0 {
            expandedSkills.remove(skill.skillId)
            await reloadSkills()
            statusMessage = "已删除「\(skill.name)」"
        } else {
            statusMessage = result.1
        }
    }

    private func toggleScheduledTask(
        _ task: ScheduledTaskListItem,
        enabled: Bool
    ) async {
        busyIDs.insert(task.taskId)
        defer { busyIDs.remove(task.taskId) }
        if await brainClient.toggleScheduledTask(taskId: task.taskId, enabled: enabled) {
            await reloadScheduledTasks()
        } else {
            statusMessage = "更新定时任务状态失败"
        }
    }

    private func cancelScheduledTask(_ task: ScheduledTaskListItem) async {
        busyIDs.insert(task.taskId)
        defer {
            busyIDs.remove(task.taskId)
            cancelTarget = nil
        }
        if await brainClient.cancelScheduledTask(taskId: task.taskId) {
            await reloadScheduledTasks()
            statusMessage = "已取消「\(task.title)」"
        } else {
            statusMessage = "取消失败，请稍后重试"
        }
    }
}
