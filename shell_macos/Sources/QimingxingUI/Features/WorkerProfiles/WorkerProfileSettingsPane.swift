import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct WorkerProfileSettingsPane: View {
    @ObservedObject var brainClient: BrainClient
    @ObservedObject var desktopActions: DesktopActions
    @StateObject private var model: WorkerProfileSettingsStore
    @State private var editorRequest: WorkerProfileEditorRequest?
    @State private var deleteTarget: WorkerProfileSummary?
    @State private var pendingImport: [String: Any]?
    @State private var pendingImportName = ""
    @State private var showImportOverwrite = false
    private let previewMode: Bool

    init(
        brainClient: BrainClient,
        desktopActions: DesktopActions,
        previewProfiles: [WorkerProfileSummary]? = nil,
        previewDetail: WorkerProfileDetail? = nil,
        previewConfig: WorkerProfileConfig? = nil,
        previewOptions: WorkerProfileOptions? = nil
    ) {
        self.brainClient = brainClient
        self.desktopActions = desktopActions
        _model = StateObject(
            wrappedValue: WorkerProfileSettingsStore(
                previewProfiles: previewProfiles,
                previewDetail: previewDetail,
                previewConfig: previewConfig,
                previewOptions: previewOptions
            )
        )
        previewMode = previewProfiles != nil
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                configCard
                if !model.invalidProfiles.isEmpty {
                    invalidProfilesCard
                }
                HStack(alignment: .top, spacing: 14) {
                    profileList
                        .frame(width: 195)
                    Divider().opacity(0.4)
                    detailPane
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                if !model.errorMessage.isEmpty {
                    Text(model.errorMessage)
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.warning)
                }
                if !model.statusMessage.isEmpty {
                    Text(model.statusMessage)
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.hidden)
        .task {
            guard !previewMode else { return }
            await model.load(brainClient: brainClient)
        }
        .sheet(item: $editorRequest) { request in
            WorkerProfileEditorSheet(
                request: request,
                options: model.options
            ) { profileId, name, description, components, isNew in
                await model.save(
                    profileId: profileId,
                    name: name,
                    description: description,
                    components: components,
                    isNew: isNew,
                    brainClient: brainClient
                )
            }
        }
        .alert("删除这个 WorkerProfile？", isPresented: deleteAlertBinding) {
            Button("删除", role: .destructive) {
                if let target = deleteTarget {
                    Task {
                        let result = await model.delete(
                            profileId: target.profileId,
                            brainClient: brainClient
                        )
                        if !result.0 { model.errorMessage = result.1 }
                    }
                }
            }
            Button("取消", role: .cancel) { deleteTarget = nil }
        } message: {
            Text("只删除本地配置目录，不会影响内置 Profile 或正在运行的任务。")
        }
        .confirmationDialog(
            "覆盖同名 WorkerProfile？",
            isPresented: $showImportOverwrite,
            titleVisibility: .visible
        ) {
            Button("覆盖", role: .destructive) {
                if let payload = pendingImport {
                    Task { await importPayload(payload) }
                }
            }
            Button("取消", role: .cancel) {
                pendingImport = nil
            }
        } message: {
            Text("导入会覆盖 \(pendingImportName)，当前文件不会保留备份。")
        }
    }

    private var configCard: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 10) {
                Toggle(
                    "启用 WorkerProfile",
                    isOn: Binding(
                        get: { model.config.enabled },
                        set: { enabled in
                            Task {
                                let result = await model.setEnabled(
                                    enabled, brainClient: brainClient
                                )
                                if !result.0 { model.errorMessage = result.1 }
                            }
                        }
                    )
                )
                .toggleStyle(.switch)
                .font(.system(size: 12))
                Spacer()
                Button("刷新") {
                    Task { await model.load(brainClient: brainClient) }
                }
                .buttonStyle(.qmxSecondary)
                Button("新建") {
                    editorRequest = WorkerProfileEditorRequest(
                        detail: nil,
                        suggestedId: ""
                    )
                }
                .buttonStyle(.qmxProminent)
            }
            HStack(spacing: 10) {
                Text("默认 Profile")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                Picker(
                    "",
                    selection: Binding(
                        get: { model.config.defaultProfileId },
                        set: { value in
                            Task {
                                let result = await model.setDefault(
                                    profileId: value, brainClient: brainClient
                                )
                                if !result.0 { model.errorMessage = result.1 }
                            }
                        }
                    )
                ) {
                    Text("无").tag("")
                    ForEach(model.profiles) { profile in
                        Text(profile.name).tag(profile.profileId)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: 220)
                Toggle(
                    "允许导入共享配置",
                    isOn: Binding(
                        get: { model.config.allowSharedImport },
                        set: { allowed in
                            Task {
                                let result = await model.setAllowSharedImport(
                                    allowed, brainClient: brainClient
                                )
                                if !result.0 { model.errorMessage = result.1 }
                            }
                        }
                    )
                )
                .toggleStyle(.switch)
                .font(.system(size: 11))
                Spacer()
                Button("打开目录") { openRootDir() }
                    .buttonStyle(.qmxSecondary)
                Button("导入") { chooseImport() }
                    .buttonStyle(.qmxSecondary)
                    .disabled(!model.config.allowSharedImport)
                    .help(
                        model.config.allowSharedImport
                            ? "导入经脱敏检查的 WorkerProfile JSON"
                            : "先打开「允许导入共享配置」"
                    )
            }
            if !model.config.rootDir.isEmpty {
                Text(model.config.rootDir)
                    .font(.system(size: 9.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Text("未指定 profile_id 的后台任务使用默认 Profile；修改会在下一个任务生效。")
                .font(.system(size: 10))
                .foregroundStyle(QMXTheme.textTertiary)
        }
        .padding(12)
        .qmxCard()
    }

    private var invalidProfilesCard: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("有 \(model.invalidProfiles.count) 个配置无法加载")
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(QMXTheme.warning)
            ForEach(model.invalidProfiles) { item in
                Text("\(item.profileId)：\(item.error)")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(QMXTheme.warning.opacity(0.10))
        )
    }

    private var profileList: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Profiles")
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(QMXTheme.textTertiary)
            if model.profiles.isEmpty {
                Text("暂无 Profile")
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.vertical, 8)
            } else {
                ForEach(model.profiles) { profile in
                    Button {
                        Task {
                            await model.select(
                                profile.profileId, brainClient: brainClient
                            )
                        }
                    } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 5) {
                                Text(profile.name)
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(QMXTheme.textPrimary)
                                    .lineLimit(1)
                                Spacer(minLength: 0)
                                if profile.isDefault {
                                    Text("默认")
                                        .font(.system(size: 8.5, weight: .semibold))
                                        .foregroundStyle(QMXTheme.accent)
                                }
                            }
                            HStack(spacing: 5) {
                                Text(profile.sourceLabel)
                                    .font(.system(size: 8.5))
                                    .foregroundStyle(
                                        profile.seed
                                            ? QMXTheme.textTertiary
                                            : QMXTheme.accent
                                    )
                                Text("v\(profile.version)")
                                    .font(.system(size: 8.5, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                Spacer(minLength: 0)
                                Text(profile.profileId)
                                    .font(.system(size: 8.5, design: .monospaced))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                            }
                            if !profile.domains.allowedPacks.isEmpty {
                                Text(profile.domains.allowedPacks.joined(separator: " · "))
                                    .font(.system(size: 8.5))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                            }
                        }
                        .padding(.horizontal, 9)
                        .padding(.vertical, 8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            RoundedRectangle(
                                cornerRadius: QMXTheme.controlRadius,
                                style: .continuous
                            )
                            .fill(
                                model.selectedId == profile.profileId
                                    ? QMXTheme.surfaceRaised
                                    : .clear
                            )
                        )
                        .overlay(
                            RoundedRectangle(
                                cornerRadius: QMXTheme.controlRadius,
                                style: .continuous
                            )
                            .strokeBorder(
                                model.selectedId == profile.profileId
                                    ? QMXTheme.hairline
                                    : .clear,
                                lineWidth: 0.5
                            )
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    @ViewBuilder
    private var detailPane: some View {
        if let detail = model.detail {
            detailView(detail)
        } else {
            VStack(spacing: 8) {
                Image(systemName: "person.crop.rectangle.stack")
                    .font(.system(size: 24))
                    .foregroundStyle(QMXTheme.textTertiary)
                Text("选择一个 WorkerProfile 查看运行约束")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            .frame(maxWidth: .infinity, minHeight: 220)
        }
    }

    private func detailView(_ detail: WorkerProfileDetail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(detail.name)
                            .font(.system(size: 17, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                        if detail.isDefault {
                            Text("默认")
                                .font(.system(size: 9, weight: .semibold))
                                .foregroundStyle(QMXTheme.accent)
                                .padding(.horizontal, 5)
                                .frame(height: 16)
                                .background(Capsule().fill(QMXTheme.accentSoft))
                        }
                    }
                    Text("\(detail.profileId) · v\(detail.version) · \(detail.seed ? "内置" : "本地")")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer(minLength: 6)
                Button("编辑") {
                    editorRequest = WorkerProfileEditorRequest(
                        detail: detail,
                        suggestedId: detail.profileId
                    )
                }
                .buttonStyle(.qmxSecondary)
                Button("导出") { export(detail) }
                    .buttonStyle(.qmxSecondary)
                if !detail.isDefault {
                    Button("设为默认") {
                        Task {
                            let result = await model.setDefault(
                                profileId: detail.profileId,
                                brainClient: brainClient
                            )
                            if !result.0 { model.errorMessage = result.1 }
                            await model.select(
                                detail.profileId, brainClient: brainClient
                            )
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                }
                if !detail.seed {
                    Button("删除", role: .destructive) {
                        deleteTarget = model.profiles.first {
                            $0.profileId == detail.profileId
                        }
                    }
                    .buttonStyle(.qmxDestructive)
                }
            }
            if !detail.description.isEmpty {
                Text(detail.description)
                    .font(.system(size: 11))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            WorkerProfileDomainCard(title: "Worker 提示", icon: "text.quote") {
                if detail.instructionsText.isEmpty {
                    inheritHint
                } else {
                    WorkerProfileReadonlyLines(lines: [detail.instructionsText])
                }
            }
            WorkerProfileDomainCard(title: "能力包与工具", icon: "shippingbox") {
                WorkerProfileReadonlyLines(lines: detail.packsLines)
            }
            WorkerProfileDomainCard(title: "Mandate", icon: "slider.horizontal.3") {
                WorkerProfileReadonlyLines(lines: detail.mandateLines)
            }
            WorkerProfileDomainCard(title: "技能可见性", icon: "square.grid.2x2") {
                WorkerProfileReadonlyLines(lines: detail.skillLines)
            }
            WorkerProfileDomainCard(title: "集成", icon: "puzzlepiece.extension") {
                WorkerProfileReadonlyLines(lines: detail.integrationLines)
            }
            WorkerProfileDomainCard(title: "验收条款", icon: "checkmark.seal") {
                WorkerProfileReadonlyLines(lines: detail.verifierLines)
            }
            DisclosureGroup("完整 components JSON") {
                Text(detail.componentsJSON)
                    .font(.system(size: 9.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 6)
            }
            .font(.system(size: 11))
            .foregroundStyle(QMXTheme.textSecondary)
        }
    }

    private var inheritHint: some View {
        Text("继承任务派发时的底座值")
            .font(.system(size: 10))
            .foregroundStyle(QMXTheme.textTertiary)
    }

    private var deleteAlertBinding: Binding<Bool> {
        Binding(
            get: { deleteTarget != nil },
            set: { if !$0 { deleteTarget = nil } }
        )
    }

    private func openRootDir() {
        let path = model.config.rootDir
        guard !path.isEmpty else {
            model.statusMessage = "尚未返回 Profile 目录"
            return
        }
        let result = desktopActions.revealPath(path)
        if !result.0 {
            model.statusMessage = "目录不存在：\(path)"
        }
    }

    private func export(_ detail: WorkerProfileDetail) {
        Task {
            let result = await model.export(
                profileId: detail.profileId, brainClient: brainClient
            )
            guard let payload = result.0 else {
                model.errorMessage = result.1
                return
            }
            let panel = NSSavePanel()
            panel.nameFieldStringValue = "\(detail.profileId).json"
            panel.allowedContentTypes = [.json]
            guard panel.runModal() == .OK, let url = panel.url else { return }
            do {
                let data = try JSONSerialization.data(
                    withJSONObject: payload,
                    options: [.prettyPrinted, .sortedKeys]
                )
                try data.write(to: url, options: .atomic)
                model.statusMessage = "已导出到 \(url.lastPathComponent)"
            } catch {
                model.errorMessage = "导出失败：\(error.localizedDescription)"
            }
        }
    }

    private func chooseImport() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            let data = try Data(contentsOf: url)
            guard let payload = try JSONSerialization.jsonObject(with: data)
                as? [String: Any] else {
                model.errorMessage = "导入文件必须是 JSON 对象"
                return
            }
            guard let profileId = payload["profile_id"] as? String,
                  !profileId.isEmpty else {
                model.errorMessage = "导入文件缺少 profile_id"
                return
            }
            if model.profiles.contains(where: { $0.profileId == profileId }) {
                pendingImport = payload
                pendingImportName = profileId
                showImportOverwrite = true
            } else {
                Task { await importPayload(payload) }
            }
        } catch {
            model.errorMessage = "读取导入文件失败：\(error.localizedDescription)"
        }
    }

    private func importPayload(_ payload: [String: Any]) async {
        let result = await model.importProfile(
            payload: payload, brainClient: brainClient
        )
        if !result.0 {
            model.errorMessage = result.1
        }
        pendingImport = nil
    }
}

private extension WorkerProfileDetail {
    var instructionsText: String {
        let domain = components["instructions"] as? [String: Any]
        return (domain?["append_worker_prompt"] as? String) ?? ""
    }

    var packsLines: [String] {
        guard let domain = components["packs_and_tools"] as? [String: Any] else {
            return ["继承任务派发时的能力包"]
        }
        var lines: [String] = []
        appendList(domain["allowed_packs"], label: "allowed_packs", to: &lines)
        appendList(domain["enable_tools"], label: "enable_tools", to: &lines)
        appendList(domain["disable_tools"], label: "disable_tools", to: &lines)
        if let narrowing = domain["argument_narrowing"] as? [String: Any] {
            lines.append("argument_narrowing: \(narrowing.keys.sorted().joined(separator: ", "))")
        }
        return lines.isEmpty ? ["继承任务派发时的能力包"] : lines
    }

    var mandateLines: [String] {
        guard let domain = components["mandate"] as? [String: Any] else {
            return ["继承任务派发时的 mandate"]
        }
        var lines: [String] = []
        for key in [
            "max_steps", "max_prompt_tokens_total", "max_wall_seconds",
            "browser_mode", "allowed_domains", "allow_downloads",
            "allow_private_browser", "max_page_actions",
            "require_approval_risks",
        ] {
            guard let value = domain[key] else { continue }
            lines.append("\(key): \(formatValue(value))")
        }
        return lines.isEmpty ? ["继承任务派发时的 mandate"] : lines
    }

    var skillLines: [String] {
        guard let domain = components["skills"] as? [String: Any] else {
            return ["inherit（自动召回）"]
        }
        var lines: [String] = []
        if let visibility = domain["visibility"] as? String {
            lines.append("visibility: \(visibility)")
        }
        appendList(domain["allowed_tags"], label: "allowed_tags", to: &lines)
        appendList(domain["pinned_skill_ids"], label: "pinned_skill_ids", to: &lines)
        return lines.isEmpty ? ["inherit（自动召回）"] : lines
    }

    var integrationLines: [String] {
        guard let domain = components["integrations"] as? [String: Any] else {
            return ["未挂载额外 MCP Server"]
        }
        var lines: [String] = []
        appendList(domain["mcp_servers"], label: "mcp_servers", to: &lines)
        return lines.isEmpty ? ["未挂载额外 MCP Server"] : lines
    }

    var verifierLines: [String] {
        guard let domain = components["verifier"] as? [String: Any] else {
            return ["继承 Plan / 基础验收条款"]
        }
        var lines: [String] = []
        appendList(domain["acceptance_criteria"], label: "acceptance_criteria", to: &lines)
        return lines.isEmpty ? ["继承 Plan / 基础验收条款"] : lines
    }

    func appendList(_ raw: Any?, label: String, to lines: inout [String]) {
        guard let raw else { return }
        if raw is NSNull {
            lines.append("\(label): reset")
        } else if let values = raw as? [String] {
            lines.append("\(label): \(values.isEmpty ? "[]" : values.joined(separator: ", "))")
        }
    }

    func formatValue(_ raw: Any) -> String {
        if raw is NSNull { return "reset" }
        if let values = raw as? [String] { return values.joined(separator: ", ") }
        if let value = raw as? Bool { return value ? "true" : "false" }
        return String(describing: raw)
    }
}
