import AppKit
import ApplicationServices
import AVFoundation
import ServiceManagement
import Speech
import SwiftUI

struct CustomProviderSheet: View {
    @Environment(\.dismiss) private var dismiss
    let onAdd: (ProviderViewModel) -> Void

    @State private var label = ""
    @State private var protocolName = "openai_compatible"
    @State private var baseURL = ""
    @State private var apiKey = ""
    @State private var modelsText = ""

    private var canAdd: Bool {
        !label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
        !baseURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 8) {
                Text("添加自定义厂商")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.qmxIcon)
            }

            VStack(alignment: .leading, spacing: 12) {
                fieldRow("显示名称") {
                    TextField("例如 我的中转站", text: $label)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .qmxField()
                }

                fieldRow("协议") {
                    QMXSegmentedControl(
                        options: [
                            ("openai_compatible", "OpenAI 兼容"),
                            ("anthropic", "Anthropic"),
                        ],
                        selection: $protocolName,
                        style: .segmented
                    )
                }

                fieldRow("Base URL") {
                    TextField("https://example.com/v1", text: $baseURL)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .qmxField()
                }

                fieldRow("API Key") {
                    SecureField("sk-…", text: $apiKey)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .qmxField()
                }

                fieldRow("模型 ID", alignTop: true) {
                    ZStack(alignment: .topLeading) {
                        TextEditor(text: $modelsText)
                            .font(.system(size: 12, design: .monospaced))
                            .scrollContentBackground(.hidden)
                            .padding(6)
                            .frame(minHeight: 68, maxHeight: 88)
                            .background(
                                RoundedRectangle(cornerRadius: 6, style: .continuous)
                                    .fill(QMXTheme.field)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 6, style: .continuous)
                                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                            )
                        if modelsText.isEmpty {
                            Text("每行一个，或逗号分隔")
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textTertiary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                                .allowsHitTesting(false)
                        }
                    }
                }

                Text("添加后将自动保存，可在厂商卡片中点击「刷新模型」自动发现；上下文窗口与最大输出也能在「模型能力」里调整（默认 32K / 4K）。")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Spacer(minLength: 8)

            HStack(spacing: 8) {
                Text("Key 仅保存在本机私密存储")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
                Button("添加") { add() }
                    .buttonStyle(.qmxProminent)
                    .disabled(!canAdd)
            }
        }
        .padding(24)
        .frame(width: 480)
        .frame(minHeight: 460, maxHeight: .infinity, alignment: .top)
        .background(QMXTheme.window)
    }

    private func fieldRow<Content: View>(
        _ label: String,
        alignTop: Bool = false,
        @ViewBuilder content: () -> Content
    ) -> some View {
        HStack(alignment: alignTop ? .top : .firstTextBaseline, spacing: 10) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: 72, alignment: .leading)
                .padding(.top, alignTop ? 7 : 0)
            content()
        }
    }

    private func add() {
        let cleanLabel = label.trimmingCharacters(in: .whitespacesAndNewlines)
        let models = modelsText
            .split(whereSeparator: { $0 == "," || $0 == "\n" })
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        let caps = Dictionary(uniqueKeysWithValues: models.map { model in
            (model, ModelCapabilityViewModel(
                contextWindow: 32768,
                maxOutputTokens: 4096,
                supportsTools: true,
                supportsVision: false,
                supportsCache: false,
                supportsReasoning: false,
                source: "manual"
            ))
        })
        let provider = ProviderViewModel(
            name: "custom_\(UUID().uuidString.prefix(8).lowercased())",
            label: cleanLabel,
            protocolName: protocolName,
            baseURL: baseURL.trimmingCharacters(in: .whitespacesAndNewlines),
            authRequired: true,
            hasKey: !apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
            keyMasked: "",
            models: models,
            modelCapabilities: caps,
            draftApiKey: apiKey.trimmingCharacters(in: .whitespacesAndNewlines),
            isPersisted: false
        )
        onAdd(provider)
        dismiss()
    }
}
