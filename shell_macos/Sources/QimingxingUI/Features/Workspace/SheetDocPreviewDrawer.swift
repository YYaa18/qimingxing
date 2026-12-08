import SwiftUI

/// Lightweight native slide-over LiveDoc preview drawer inside the Smart Table workspace.
/// Lets users inspect linked LiveDocs without leaving the current table context.
struct SheetDocPreviewDrawer: View {
    let docPath: String
    let brainClient: BrainClient
    let onOpenInDocs: (String) -> Void
    let onClose: () -> Void

    @State private var page: WikiPageDetail?
    @State private var isLoading = true
    @State private var errorText = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "doc.text")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.accent)
                Text(page?.title.isEmpty == false ? (page?.title ?? docPath) : displayName)
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                Button {
                    onOpenInDocs(page?.path ?? normalizedPath)
                } label: {
                    HStack(spacing: 3) {
                        Text("打开全文")
                        Image(systemName: "arrow.up.right")
                            .font(.system(size: 10, weight: .semibold))
                    }
                }
                .buttonStyle(.qmxSecondary)
                .help("在文档工作台打开并编辑此活文档")

                Button {
                    onClose()
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
                .keyboardShortcut(.escape, modifiers: [])
                .help("收起文档预览 (Esc)")
            }
            .padding(.horizontal, 14)
            .frame(height: 44)

            Divider().opacity(0.45)

            if isLoading {
                VStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                    Text("正在读取活文档…")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let page {
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        Text(page.path)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                        MarkdownMessageView(
                            text: page.markdown,
                            inlineMaxColumns: 4
                        )
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .scrollIndicators(.hidden)
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    Text(errorText.isEmpty ? "未找到活文档：\(normalizedPath)" : errorText)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    HStack(spacing: 8) {
                        Button("重试") {
                            Task { await loadPage() }
                        }
                        .buttonStyle(.qmxSecondary)
                        Button("前往文档工作台创建或查看") {
                            onOpenInDocs(normalizedPath)
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                }
                .padding(16)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .background(QMXTheme.surface)
        .overlay(alignment: .leading) {
            Rectangle().fill(QMXTheme.hairline).frame(width: 0.75)
        }
        .onExitCommand(perform: onClose)
        .task(id: docPath) {
            await loadPage()
        }
    }

    private var normalizedPath: String {
        Self.normalizeTarget(docPath)
    }

    private var displayName: String {
        (normalizedPath as NSString).lastPathComponent
            .replacingOccurrences(of: ".md", with: "")
    }

    @MainActor
    private func loadPage() async {
        isLoading = true
        errorText = ""
        page = nil
        let target = normalizedPath
        let fetched = await brainClient.fetchWikiPage(path: target)
        guard !Task.isCancelled, target == normalizedPath else { return }
        if let fetched {
            page = fetched
        } else {
            errorText = "无法读取活文档「\(target)」，可能尚未创建或路径已移动。"
        }
        isLoading = false
    }

    static func normalizeTarget(_ raw: String) -> String {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix("[[") && text.hasSuffix("]]") {
            text = String(text.dropFirst(2).dropLast(2))
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if let pipe = text.firstIndex(of: "|") {
            text = String(text[..<pipe]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if !text.hasSuffix(".md") {
            text = text.contains("/") ? "\(text).md" : "topics/\(text).md"
        }
        return text
    }
}
