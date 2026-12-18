import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

struct StreamingAnswerContentView: View {
    let text: String
    let fontSize: CGFloat
    let turnID: String
    let isServerStreaming: Bool
    var settledOnly: Bool = false
    var tableMedia: [MediaItem] = []
    var tableActionLabel: String = "媒体区"
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void = { _, _ in }
    var onRevealProgress: () -> Void = {}
    var onFinish: () -> Void = {}

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @StateObject private var revealer = AdaptiveStreamRevealer()
    @State private var tailOpacity: Double = 1.0

    private var codeFontSize: CGFloat {
        max(12, (fontSize * 0.72).rounded())
    }

    private var bypassRevealer: Bool {
        settledOnly || QMXTheme.isHeadlessDump || reduceMotion
    }

    private var activeRawText: String {
        if bypassRevealer {
            return text
        }
        return revealer.revealedText
    }

    private var isFullyFinished: Bool {
        if bypassRevealer {
            return !isServerStreaming
        }
        return !isServerStreaming && !revealer.isRevealing && revealer.revealedCount >= revealer.totalCharacterCount
    }

    var body: some View {
        let sanitizedText = qmxSanitizeDisplayMarkdown(activeRawText)
        let parsed = StreamingBlockParser.parse(
            sanitizedText,
            turnId: turnID,
            isFinished: isFullyFinished
        )

        VStack(alignment: .leading, spacing: 12) {
            if !parsed.settled.isEmpty {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(parsed.settled.enumerated()), id: \.element.id) { idx, block in
                        let prevText = idx > 0 ? precedingText(for: parsed.settled[idx - 1]) : nil
                        blockView(block, isTail: false, precedingText: prevText)
                    }
                }
                .textSelection(.enabled)
            }

            if let tail = parsed.activeTail {
                let prevText = parsed.settled.last.flatMap(precedingText(for:))
                blockView(tail, isTail: true, precedingText: prevText)
                    .opacity(tailOpacity)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onAppear {
            guard !settledOnly else { return }
            revealer.reset(turnId: turnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: turnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: turnID)
            }
        }
        .onChange(of: turnID) { newTurnID in
            guard !settledOnly else { return }
            revealer.reset(turnId: newTurnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: newTurnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: newTurnID)
            }
        }
        .onChange(of: text) { newText in
            guard !settledOnly else { return }
            if revealer.activeTurnId != turnID {
                revealer.reset(turnId: turnID, onFinish: onFinish)
            }
            revealer.updateFullText(newText, turnId: turnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: turnID)
            }
            if reduceMotion || QMXTheme.isHeadlessDump {
                onRevealProgress()
                if !isServerStreaming {
                    onFinish()
                }
            }
        }
        .onChange(of: isServerStreaming) { streaming in
            guard !settledOnly else { return }
            if !streaming {
                revealer.markServerTurnEnded(turnId: turnID)
                if reduceMotion || QMXTheme.isHeadlessDump {
                    onFinish()
                }
            }
        }
        .onChange(of: revealer.revealedText) { _ in
            guard !settledOnly else { return }
            if !reduceMotion && !QMXTheme.isHeadlessDump {
                tailOpacity = 0.92
                withAnimation(.easeOut(duration: 0.08)) {
                    tailOpacity = 1.0
                }
            }
            onRevealProgress()
        }
        .onDisappear {
            revealer.stop()
        }
    }

    private func precedingText(for block: MarkdownBlock) -> String? {
        switch block.kind {
        case .paragraph(let content): return content
        case .heading(_, let title): return title
        default: return nil
        }
    }

    @ViewBuilder
    private func blockView(_ block: MarkdownBlock, isTail: Bool, precedingText: String? = nil) -> some View {
        switch block.kind {
        case .paragraph(let content):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(content) : content
            if !display.isEmpty {
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 4.5,
                    weight: .regular,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .heading(let level, let title):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(title) : title
            let headingSize: CGFloat = level <= 1 ? fontSize + 3 : (level == 2 ? fontSize + 1.5 : fontSize)
            InlineMarkdownText(
                text: display,
                fontSize: headingSize,
                lineSpacing: 4,
                weight: .semibold,
                selectable: !isTail || !isServerStreaming
            )
            .foregroundStyle(QMXTheme.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)

        case .divider:
            Divider().accessibilityHidden(true)

        case .listItem(let prefix, let itemText):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(itemText) : itemText
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let checked = block.checked {
                    Image(systemName: checked ? "checkmark.square" : "square")
                        .accessibilityLabel(checked ? "已完成" : "待办")
                        .foregroundStyle(QMXTheme.textSecondary)
                } else {
                    Text(prefix)
                        .font(.system(size: fontSize, weight: .regular))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 4.5,
                    weight: .regular,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.leading, CGFloat(block.indent) * fontSize / 2)

        case .blockquote(let quote):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(quote) : quote
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 1)
                    .fill(QMXTheme.hairline.opacity(1.8))
                    .frame(width: 2.5)
                InlineMarkdownText(
                    text: display,
                    fontSize: fontSize,
                    lineSpacing: 4.5,
                    weight: .regular,
                    selectable: !isTail || !isServerStreaming
                )
                .foregroundStyle(QMXTheme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

        case .codeBlock(let language, let code, let isClosed):
            QMXRichCodeFenceView(
                language: language,
                code: code,
                codeFontSize: codeFontSize,
                isClosed: isClosed,
                selectable: !isTail || !isServerStreaming
            )

        case .inlineTable(
            let tableIndex,
            let title,
            let headers,
            let rows,
            let totalRowCount,
            let isStreaming,
            let isTruncated,
            let rawMarkdown
        ):
            let parsed = QMXMarkdownTables.scan(rawMarkdown).first
            let openAction: () -> Void = {
                let fallback = parsed ?? QMXMarkdownTable(
                    id: tableIndex,
                    startLine: 0,
                    endLine: 0,
                    raw: rawMarkdown,
                    title: title,
                    columns: headers,
                    rows: rows,
                    totalRows: totalRowCount,
                    totalColumns: headers.count
                )
                onOpenTable(tableIndex, fallback)
            }
            let effectiveTitle = qmxTableTitleDuplicatesPreceding(title, precedingText: precedingText)
                ? ""
                : title
            InlineMarkdownTableView(
                title: effectiveTitle,
                headers: headers,
                rows: rows,
                totalRowCount: totalRowCount,
                isStreaming: isStreaming,
                isTruncated: isTruncated,
                fontSize: fontSize,
                selectable: !isTail || !isServerStreaming,
                onOpen: openAction
            )

        case .tableNotice(
            let tableIndex,
            let title,
            let colCount,
            let rowCount,
            let isStreaming,
            let rawMarkdown
        ):
            let media = tableMedia.indices.contains(tableIndex) ? tableMedia[tableIndex] : nil
            let parsed = QMXMarkdownTables.scan(rawMarkdown).first ?? media.flatMap { item in
                guard !item.previewColumns.isEmpty else { return nil }
                return QMXMarkdownTable(
                    id: tableIndex,
                    startLine: 0,
                    endLine: 0,
                    raw: rawMarkdown,
                    title: title,
                    columns: item.previewColumns,
                    rows: item.previewRows,
                    totalRows: max(rowCount, item.previewRows.count),
                    totalColumns: max(colCount, item.previewColumns.count)
                )
            }
            let columns = parsed?.columns.joined(separator: " · ") ?? ""
            QMXTableNotice(
                title: precedingText == title && !columns.isEmpty ? columns : title,
                colCount: colCount,
                rowCount: rowCount,
                isStreaming: isStreaming,
                rawMarkdown: rawMarkdown,
                media: media,
                onOpen: (media != nil || !isStreaming) ? { onOpenTable(tableIndex, parsed) } : nil,
                actionLabel: tableActionLabel
            )
        }
    }
}

struct StreamingCodeBlockCard: View {
    let language: String
    let code: String
    let codeFontSize: CGFloat
    let isClosed: Bool
    let selectable: Bool
    @State private var copied = false
    @Environment(\.colorScheme) private var colorScheme

    private var codeSurfaceFill: Color {
        colorScheme == .dark
            ? Color(red: 0x11 / 255.0, green: 0x12 / 255.0, blue: 0x16 / 255.0)
            : Color(red: 0xF7 / 255.0, green: 0xF8 / 255.0, blue: 0xFA / 255.0)
    }

    private var codeHeaderFill: Color {
        colorScheme == .dark ? Color.white.opacity(0.035) : Color.black.opacity(0.025)
    }

    var body: some View {
        let highlighted = QMXCodeSyntaxHighlighter.highlight(
            code,
            language: language,
            isDark: colorScheme == .dark
        )
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text(QMXCodeSyntaxHighlighter.displayLanguageName(language))
                    .font(.system(size: 11, weight: .medium, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer(minLength: 0)
                if isClosed, !code.isEmpty, !QMXTheme.isHeadlessDump {
                    QMXDragOutHandle(payload: .code(language: language, code: code))
                        .frame(width: 22, height: 22)
                }
                if !code.isEmpty {
                    Button {
                        let pb = NSPasteboard.general
                        pb.clearContents()
                        pb.setString(code, forType: .string)
                        copied = true
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                            copied = false
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: copied ? "checkmark" : "doc.on.doc")
                                .font(.system(size: 10.5))
                            Text(copied ? "已复制" : "复制")
                                .font(.system(size: 11, weight: .medium))
                        }
                        .foregroundStyle(copied ? QMXTheme.success : QMXTheme.textSecondary)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 3)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                                .fill(copied ? QMXTheme.successSoft : Color.clear)
                        )
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(codeHeaderFill)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(height: 0.5)
            }

            Text(highlighted)
                .font(.system(size: codeFontSize, design: .monospaced))
                .lineSpacing(3.5)
                .modifier(QMXTextSelectable(enabled: selectable))
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 14)
                .padding(.vertical, 12)
        }
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(codeSurfaceFill)
        )
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
    }
}

// MARK: - Native composer (IME-safe)
