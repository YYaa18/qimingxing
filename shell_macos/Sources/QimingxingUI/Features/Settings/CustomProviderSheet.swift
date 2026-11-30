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
                        .textFieldStyle(.roundedBorder)
                }

                fieldRow("协议") {
                    Picker("", selection: $protocolName) {
                        Text("OpenAI 兼容").tag("openai_compatible")
                        Text("Anthropic").tag("anthropic")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                }

                fieldRow("Base URL") {
                    TextField("https://example.com/v1", text: $baseURL)
                        .textFieldStyle(.roundedBorder)
                }

                fieldRow("API Key") {
                    SecureField("sk-…", text: $apiKey)
                        .textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("模型 ID")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField(
                        "每行一个，或逗号分隔",
                        text: $modelsText,
                        axis: .vertical
                    )
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(3...5)
                }

                Text("添加并点击设置页的「保存」后，可点「刷新模型」自动发现；上下文窗口和最大输出也能在「模型能力」里调整（默认 32K / 4K）。")
                    .font(.system(size: 10.5))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Spacer(minLength: 0)

            HStack(spacing: 8) {
                Text("Key 仅保存在本机 0600 数据库")
                    .font(.system(size: 10.5))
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
        .frame(width: 480, height: 440)
        .background(QMXTheme.window)
    }

    private func fieldRow<Content: View>(
        _ label: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(label)
                .font(.system(size: 11))
                .foregroundStyle(QMXTheme.textTertiary)
                .frame(width: 72, alignment: .leading)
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
