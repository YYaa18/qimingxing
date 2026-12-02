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
    @State private var expandedSkills: Set<String> = []
    @State private var highlightedSkillID: String?
    @State private var deleteTarget: SkillListItem?
    @State private var cancelTarget: ScheduledTaskListItem?
    @State private var busyIDs: Set<String> = []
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
        _tab = State(initialValue: previewTab)
        self.focusSkillID = focusSkillID
        previewMode = previewSnapshot != nil
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 2) {
                        ForEach([(0, "避坑与自学习"), (1, "外部领域技能"), (2, "定时任务")], id: \.0) { idx, label in
                            let selected = tab == idx
                            Button {
                                tab = idx
                            } label: {
                                Text(label)
                                    .font(.system(size: 12, weight: selected ? .medium : .regular))
                                    .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                    .padding(.horizontal, 14)
                                    .frame(height: 28)
                                    .background(
                                        RoundedRectangle(cornerRadius: 5, style: .continuous)
                                            .fill(selected ? QMXTheme.surface : .clear)
                                            .shadow(color: selected ? Color.black.opacity(0.06) : .clear, radius: 1.5, y: 0.5)
                                    )
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 5, style: .continuous)
                                            .strokeBorder(selected ? QMXTheme.borderSubtle : .clear, lineWidth: 0.75)
                                    )
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(3)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.listSurface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                    )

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
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.warning)
                    }
                    if !statusMessage.isEmpty {
                        Text(statusMessage)
                            .font(.system(size: 11))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .padding(24)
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
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(skill.isPitfall ? QMXTheme.warning : QMXTheme.accent)
                    .padding(.horizontal, 6)
                    .frame(height: 18)
                    .background(
                        Capsule().fill(
                            skill.isPitfall
                                ? QMXTheme.warning.opacity(0.12)
                                : QMXTheme.accentSoft
                        )
                    )
                Text(skill.name)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                if !skill.packTags.isEmpty {
                    Text(skill.packTags.joined(separator: " · "))
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                if !skill.enabled {
                    Text("已停用")
                        .font(.system(size: 9.5))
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
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineLimit(expanded ? nil : 2)
            }

            HStack(spacing: 8) {
                Text(skill.statsLabel)
                    .font(.system(size: 10, design: .monospaced))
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
                        .font(.system(size: 9, weight: .semibold))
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
                        .font(.system(size: 9.5, design: .monospaced))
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
        .padding(12)
        .qmxCard()
        .opacity(skill.enabled ? 1 : 0.65)
    }

    // MARK: - External skills

    private var externalSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("外部技能会经过来源分级（Tier A/B）、SHA-256 校验与双层安全扫描后安装。")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                refreshButton { await reloadSkills() }
            }
            .padding(.horizontal, 2)

            if snapshot.external.isEmpty {
                emptyCard(
                    icon: "shippingbox",
                    title: "尚无外部领域技能",
                    message: "在对话中让启明星用 skill_discover 发现、skill_install 安装（会弹出安全扫描与审批）；安装后可在这里启停、校验、重置心得或卸载。"
                )
            } else {
                ForEach(snapshot.external) { skill in
                    externalSkillCard(skill)
                }
            }
        }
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
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 5)
                        .frame(height: 16)
                        .background(Capsule().fill(QMXTheme.surfaceMuted))
                }
                Text(skill.isIntegrityOK ? "完整性正常" : "完整性异常")
                    .font(.system(size: 9, weight: .medium))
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
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 10) {
                Text(skill.statsLabel)
                if skill.reworks > 0 {
                    Text("返工 \(skill.reworks) 次")
                }
                if skill.avgSteps > 0 {
                    Text("平均 \(String(format: "%.1f", skill.avgSteps)) 步")
                }
                if let lastUsed = skill.lastUsedAt {
                    Text("最近 \(lastUsed.formatted(date: .abbreviated, time: .shortened))")
                }
            }
            .font(.system(size: 10, design: .monospaced))
            .foregroundStyle(QMXTheme.textTertiary)

            if skill.isQuarantined || !skill.integrityOK {
                Text("技能文件已被外部改动，已自动隔离")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(QMXTheme.danger)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(QMXTheme.danger.opacity(0.10))
                    )
            }
            if skill.hasSecurityRisk {
                Text(
                    "安全扫描：\(skill.securityRiskLevel)"
                    + (skill.securityFindingsCount > 0
                       ? " · \(skill.securityFindingsCount) 条发现"
                       : "")
                )
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(QMXTheme.warning)
            }
            if !skill.sourceURL.isEmpty, let url = URL(string: skill.sourceURL) {
                Button("来源：\(url.host ?? skill.sourceURL)") {
                    NSWorkspace.shared.open(url)
                }
                .buttonStyle(.plain)
                .font(.system(size: 10))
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
                Button("重置心得") {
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
                    .font(.system(size: 11))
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
                    .font(.system(size: 9.5))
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
            .font(.system(size: 10, design: .monospaced))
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
                .font(.system(size: 11))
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
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(QMXTheme.textTertiary)
            ForEach(Array(lines.prefix(8).enumerated()), id: \.offset) { index, line in
                HStack(alignment: .top, spacing: 5) {
                    Text("\(index + 1).")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(line)
                        .font(.system(size: 11))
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
            errorMessage = ""
        } else {
            errorMessage = "无法读取技能列表，请确认本地服务已连接。"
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
        tab = skillID.hasPrefix("ext_") ? 1 : 0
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
            statusMessage = "已重置「\(skill.name)」的伴生心得"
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
