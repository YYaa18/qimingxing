import SwiftUI

struct WorkerProfileEditorRequest: Identifiable {
    let id = UUID()
    let detail: WorkerProfileDetail?
    let suggestedId: String
}

struct WorkerProfileEditorSheet: View {
    let request: WorkerProfileEditorRequest
    let options: WorkerProfileOptions
    let onSave: @MainActor (
        String, String, String, [String: Any], Bool
    ) async -> (Bool, String)

    @Environment(\.dismiss) private var dismiss
    @StateObject private var draft: WorkerProfileDraft
    @State private var advancedMode = false
    @State private var advancedJSON = ""
    @State private var errorMessage = ""
    @State private var saving = false

    init(
        request: WorkerProfileEditorRequest,
        options: WorkerProfileOptions,
        onSave: @escaping @MainActor (
            String, String, String, [String: Any], Bool
        ) async -> (Bool, String)
    ) {
        self.request = request
        self.options = options
        self.onSave = onSave
        if let detail = request.detail {
            _draft = StateObject(wrappedValue: WorkerProfileDraft(detail: detail))
        } else {
            _draft = StateObject(
                wrappedValue: WorkerProfileDraft(
                    newProfileId: request.suggestedId
                )
            )
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(draft.isNew ? "新建 WorkerProfile" : "编辑 WorkerProfile")
                        .font(.system(size: 17, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(draft.isNew
                         ? "保存后可在后台任务派发时通过 profile_id 使用"
                         : "修改会在下一个后台任务生效")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
            }
            .padding(.horizontal, 20)
            .padding(.top, 18)
            .padding(.bottom, 10)
            Divider().opacity(0.4)

            Form {
                Section("基本信息") {
                    TextField("Profile id（小写字母/数字/-/_）", text: $draft.profileId)
                        .disabled(!draft.isNew)
                        .font(.system(size: 12, design: .monospaced))
                    TextField("显示名称", text: $draft.name)
                    TextField("说明", text: $draft.description)
                }

                if advancedMode {
                    Section("高级 JSON（components）") {
                        TextEditor(text: $advancedJSON)
                            .font(.system(size: 10.5, design: .monospaced))
                            .frame(minHeight: 340)
                        Text("直接编辑完整 components；保存前会先经过后端静态校验。")
                            .font(.system(size: 10))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                } else {
                    Section("Worker 提示") {
                        TextEditor(text: $draft.instructions)
                            .font(.system(size: 11))
                            .frame(minHeight: 72)
                        Text("只追加执行约束，不覆写系统安全红线。")
                            .font(.system(size: 10))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }

                    Section("能力包与工具") {
                        WorkerProfileListOverride(
                            label: "allowed_packs",
                            state: $draft.allowedPacks,
                            suggestions: options.packs,
                            placeholder: "空数组表示 Worker 只能向用户澄清"
                        )
                        WorkerProfileListOverride(
                            label: "enable_tools",
                            state: $draft.enabledTools,
                            suggestions: options.tools
                        )
                        WorkerProfileListOverride(
                            label: "disable_tools",
                            state: $draft.disabledTools,
                            suggestions: arraySubtract(options.tools, draft.enabledTools.values)
                        )
                        VStack(alignment: .leading, spacing: 4) {
                            Text("argument_narrowing（JSON）")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                            TextEditor(text: $draft.argumentNarrowingJSON)
                                .font(.system(size: 10.5, design: .monospaced))
                                .frame(minHeight: 74)
                                .padding(4)
                                .background(
                                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                                        .fill(QMXTheme.surfaceMuted)
                                )
                        }
                    }

                    Section("Mandate") {
                        WorkerProfileIntOverrideRow(label: "max_steps", state: $draft.maxSteps)
                        WorkerProfileIntOverrideRow(
                            label: "max_prompt_tokens_total",
                            state: $draft.maxPromptTokens
                        )
                        WorkerProfileIntOverrideRow(
                            label: "max_wall_seconds",
                            state: $draft.maxWallSeconds
                        )
                        WorkerProfileIntOverrideRow(
                            label: "max_page_actions",
                            state: $draft.maxPageActions
                        )
                        WorkerProfileChoiceOverrideRow(
                            label: "browser_mode",
                            state: $draft.browserMode,
                            options: options.browserModes
                        )
                        WorkerProfileListOverride(
                            label: "allowed_domains",
                            state: $draft.allowedDomains,
                            suggestions: []
                        )
                        WorkerProfileListOverride(
                            label: "require_approval_risks",
                            state: $draft.requireApprovalRisks,
                            suggestions: ["high", "destructive"]
                        )
                        WorkerProfileBoolOverrideRow(
                            label: "allow_downloads",
                            state: $draft.allowDownloads
                        )
                        WorkerProfileBoolOverrideRow(
                            label: "allow_private_browser",
                            state: $draft.allowPrivateBrowser
                        )
                        Text("Profile 只能收紧派发时的授权；扩权会在任务启动时被拒绝。")
                            .font(.system(size: 10))
                            .foregroundStyle(QMXTheme.warning)
                    }

                    Section("技能可见性") {
                        WorkerProfileChoiceOverrideRow(
                            label: "visibility",
                            state: $draft.skillVisibility,
                            options: options.skillVisibilities
                        )
                        WorkerProfileListOverride(
                            label: "allowed_tags",
                            state: $draft.allowedSkillTags
                        )
                        WorkerProfileListOverride(
                            label: "pinned_skill_ids",
                            state: $draft.pinnedSkillIds
                        )
                        Text("pinned 的 evolution_mode 对象请用高级 JSON 编辑。")
                            .font(.system(size: 10))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }

                    Section("集成") {
                        WorkerProfileListOverride(
                            label: "mcp_servers",
                            state: $draft.mcpServers
                        )
                    }

                    Section("验收条款") {
                        HStack {
                            Text("acceptance_criteria")
                                .font(.system(size: 11))
                                .foregroundStyle(QMXTheme.textSecondary)
                            Spacer()
                            WorkerProfileModePicker(
                                mode: $draft.verifierCriteria.mode
                            )
                        }
                        if draft.verifierCriteria.mode == .value {
                            WorkerProfileMultilineListEditor(
                                title: "每行一条验收条款",
                                values: $draft.verifierCriteria.values
                            )
                        } else if draft.verifierCriteria.mode == .reset {
                            Text("显式重置为基础验收条款")
                                .font(.system(size: 10))
                                .foregroundStyle(QMXTheme.textTertiary)
                        } else {
                            Text("继承 Plan / 基础验收条款")
                                .font(.system(size: 10))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                    }
                }

                Section("编辑模式") {
                    Toggle("直接编辑完整 JSON", isOn: $advancedMode)
                        .onChange(of: advancedMode) { enabled in
                            if enabled {
                                advancedJSON = (try? draft.componentsJSON()) ?? "{}"
                            } else {
                                do {
                                    let object = try WorkerProfileDraft
                                        .parseComponentsJSON(advancedJSON)
                                    draft.applyComponents(object)
                                    errorMessage = ""
                                } catch {
                                    errorMessage = error.localizedDescription
                                    advancedMode = true
                                }
                            }
                        }
                    Text("表单覆盖常用字段；argument_narrowing 与完整结构可在高级 JSON 中编辑。")
                        .font(.system(size: 10))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)

            if !errorMessage.isEmpty {
                Text(errorMessage)
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.danger)
                    .padding(.horizontal, 20)
                    .padding(.bottom, 6)
            }

            Divider().opacity(0.4)
            HStack {
                if saving {
                    ProgressView().controlSize(.small)
                }
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
                Button(draft.isNew ? "创建" : "保存") {
                    Task { await save() }
                }
                .buttonStyle(.qmxProminent)
                .disabled(saving)
            }
            .padding(14)
        }
        .frame(width: 660, height: 760)
        .background(QMXTheme.window)
    }

    private func save() async {
        let profileId = draft.profileId.trimmingCharacters(in: .whitespaces)
        guard !profileId.isEmpty else {
            errorMessage = "Profile id 不能为空"
            return
        }
        guard profileId.range(
            of: "^[a-z0-9][a-z0-9_-]{0,79}$",
            options: .regularExpression
        ) != nil else {
            errorMessage = "Profile id 只能使用小写字母、数字、-、_"
            return
        }
        saving = true
        defer { saving = false }
        do {
            let components = advancedMode
                ? try WorkerProfileDraft.parseComponentsJSON(advancedJSON)
                : try draft.toComponents()
            let result = await onSave(
                profileId,
                draft.name,
                draft.description,
                components,
                draft.isNew
            )
            if result.0 {
                dismiss()
            } else {
                errorMessage = result.1
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func arraySubtract(_ source: [String], _ remove: [String]) -> [String] {
        let excluded = Set(remove)
        return source.filter { !excluded.contains($0) }
    }
}
