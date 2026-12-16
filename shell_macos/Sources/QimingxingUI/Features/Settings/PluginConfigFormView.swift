import AppKit
import SwiftUI

/// Native projection of the backend's controlled JSON Schema subset. Secret
/// inputs are transient SecureField state; stored values are only booleans.
struct PluginConfigFormView: View {
    @ObservedObject var draft: PluginConfigFormDraft
    var isSaving = false
    var onSave: (PluginConfigUpdate) -> Void
    var onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.md) {
            if draft.plugin.configSchema.hasUnsupportedFields {
                Label(
                    "此插件包含当前 macOS 表单不支持的字段类型；已有值会保留，未展示的字段不会被修改。",
                    systemImage: "info.circle"
                )
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            }

            ForEach(draft.plugin.configSchema.fields) { field in
                fieldControl(field)
            }

            if draft.plugin.configSchema.fields.isEmpty {
                Text("此插件没有可配置项。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            HStack(spacing: QMXSpacing.sm) {
                Button("保存配置", action: submit)
                    .buttonStyle(.qmxProminent)
                    .disabled(isSaving)
                Button("撤销更改", action: onCancel)
                    .buttonStyle(.qmxSecondary)
                    .disabled(isSaving || !draft.isDirty)
                Spacer(minLength: 0)
                if isSaving {
                    ProgressView().controlSize(.small)
                }
            }
        }
    }

    @ViewBuilder
    private func fieldControl(_ field: PluginSchemaField) -> some View {
        if field.isSecret {
            secretControl(field)
        } else {
            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                switch field.kind {
                case .boolean:
                    Toggle(isOn: Binding(
                        get: { draft.values[field.name]?.boolValue ?? false },
                        set: { draft.setValue(field, value: .boolean($0)) }
                    )) {
                        Text(fieldLabel(field))
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textPrimary)
                    }
                    .toggleStyle(.switch)
                case .enumeration(let choices):
                    Picker(fieldLabel(field), selection: Binding(
                        get: { draft.values[field.name]?.stringValue ?? "" },
                        set: {
                            if $0.isEmpty { draft.removeValue(field) }
                            else { draft.setValue(field, value: .string($0)) }
                        }
                    )) {
                        if !field.isRequired {
                            Text("未设置").tag("")
                        }
                        ForEach(choices, id: \.self) { choice in
                            Text(choice).tag(choice)
                        }
                    }
                    .pickerStyle(.menu)
                case .integer:
                    numberField(field, integer: true)
                case .number:
                    numberField(field, integer: false)
                case .string:
                    if field.isDirectoryPathField {
                        directoryField(field)
                    } else {
                        QMXInputField(
                            label: fieldLabel(field),
                            placeholder: field.defaultValue?.displayText ?? "未设置",
                            text: Binding(
                                get: { draft.values[field.name]?.stringValue ?? "" },
                                set: { draft.setValue(field, value: .string($0)) }
                            )
                        )
                    }
                case .unsupported:
                    EmptyView()
                }
                if !field.description.isEmpty {
                    Text(field.description)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let error = draft.errors[field.name] {
                    Text(errorMessage(error))
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.danger)
                }
            }
        }
    }

    private func directoryField(_ field: PluginSchemaField) -> some View {
        let currentPath = draft.values[field.name]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            HStack(alignment: .bottom, spacing: QMXSpacing.sm) {
                QMXInputField(
                    label: fieldLabel(field),
                    placeholder: field.defaultValue?.displayText ?? "请选择可访问目录",
                    text: Binding(
                        get: { draft.values[field.name]?.stringValue ?? "" },
                        set: { draft.setValue(field, value: .string($0)) }
                    ),
                    mono: true
                )
                Button("选择目录…") {
                    chooseDirectory(for: field)
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isSaving)
            }
            if !currentPath.isEmpty {
                let exists = FileManager.default.fileExists(atPath: (currentPath as NSString).expandingTildeInPath)
                Label(
                    exists
                        ? "预览访问范围：插件仅可读取 \(currentPath) 及其子目录"
                        : "当前路径不存在，请重新选择有效目录",
                    systemImage: exists ? "folder.badge.gearshape" : "exclamationmark.triangle"
                )
                .font(QMXTypography.caption)
                .foregroundStyle(exists ? QMXTheme.textSecondary : QMXTheme.warning)
                .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("未选择目录前，插件不会访问任何本地文件。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
    }

    private func chooseDirectory(for field: PluginSchemaField) {
        let panel = NSOpenPanel()
        panel.title = "选择插件可访问的目录"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.canCreateDirectories = true
        if let existing = draft.values[field.name]?.stringValue, !existing.isEmpty {
            panel.directoryURL = URL(fileURLWithPath: (existing as NSString).expandingTildeInPath)
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        draft.setValue(field, value: .string(url.path))
    }

    private func numberField(_ field: PluginSchemaField, integer: Bool) -> some View {
        QMXInputField(
            label: fieldLabel(field),
            placeholder: field.defaultValue?.displayText ?? (integer ? "整数" : "数字"),
            text: Binding(
                get: { draft.values[field.name]?.displayText ?? "" },
                set: { raw in
                    if integer, let value = Int(raw) {
                        draft.setValue(field, value: .integer(value))
                    } else if !integer, let value = Double(raw), value.isFinite {
                        draft.setValue(field, value: .number(value))
                    } else {
                        draft.setValue(field, value: .string(raw))
                    }
                }
            ),
            mono: true
        )
    }

    private func secretControl(_ field: PluginSchemaField) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            HStack(spacing: QMXSpacing.sm) {
                Text(fieldLabel(field))
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                if draft.storedSecrets.contains(field.name) {
                    Label("已安全存储", systemImage: "lock.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.success)
                } else if draft.clearSecrets.contains(field.name) {
                    Text("保存后清除")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                } else {
                    Text("未存储")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            SecureField("输入新值以替换", text: Binding(
                get: { draft.secretInputs[field.name] ?? "" },
                set: { draft.setSecret(field, input: $0) }
            ))
            .textFieldStyle(.plain)
            .font(QMXTypography.body)
            .foregroundStyle(QMXTheme.textPrimary)
            .padding(.horizontal, 10)
            .frame(height: 32)
            .qmxField()
            .accessibilityLabel("\(fieldLabel(field))，安全输入")
            if draft.storedSecrets.contains(field.name) || draft.clearSecrets.contains(field.name) {
                Button(draft.clearSecrets.contains(field.name) ? "取消清除" : "清除已存储值") {
                    if draft.clearSecrets.contains(field.name) {
                        draft.cancelSecretClear(field)
                    } else {
                        draft.clearStoredSecret(field)
                    }
                }
                .buttonStyle(.plain)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.accent)
            }
            Text("密钥仅写入系统安全存储，不会在列表或日志中显示。留空可保留已存储值。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
                .fixedSize(horizontal: false, vertical: true)
            if !field.description.isEmpty {
                Text(field.description)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            if let error = draft.errors[field.name] {
                Text(errorMessage(error))
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.danger)
            }
        }
    }

    private func fieldLabel(_ field: PluginSchemaField) -> String {
        field.label + (field.isRequired ? " *" : "")
    }

    private func errorMessage(_ error: PluginConfigFieldError) -> String {
        switch error {
        case .required: return "此字段为必填项。"
        case .invalidNumber: return "请输入有效数字。"
        case .outOfRange: return "数值超出允许范围。"
        case .invalidLength: return "文本长度超出允许范围。"
        case .invalidChoice: return "请选择允许的值。"
        }
    }

    private func submit() {
        guard let update = draft.validatedUpdate() else { return }
        onSave(update)
    }
}
