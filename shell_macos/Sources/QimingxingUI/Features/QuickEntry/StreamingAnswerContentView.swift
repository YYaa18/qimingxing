import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

struct StreamingAnswerContentView: View {
    let text: String
    let fontSize: CGFloat
    let turnID: String
    let isServerStreaming: Bool
    var tableMedia: [MediaItem] = []
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void = { _, _ in }
    var onRevealProgress: () -> Void = {}
    var onFinish: () -> Void = {}

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @StateObject private var revealer = AdaptiveStreamRevealer()
    @State private var tailOpacity: Double = 1.0

    private var codeFontSize: CGFloat {
        max(12, (fontSize * 0.72).rounded())
    }

    private var activeRawText: String {
        if QMXTheme.isHeadlessDump || reduceMotion {
            return text
        }
        return revealer.revealedText
    }

    private var isFullyFinished: Bool {
        if QMXTheme.isHeadlessDump || reduceMotion {
            return !isServerStreaming
        }
        return !isServerStreaming && !revealer.isRevealing && revealer.revealedCount >= revealer.totalCharacterCount
    }

    var body: some View {
        let parsed = StreamingBlockParser.parse(
            activeRawText,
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
            revealer.reset(turnId: turnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: turnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: turnID)
            }
        }
        .onChange(of: turnID) { newTurnID in
            revealer.reset(turnId: newTurnID, onFinish: onFinish)
            revealer.updateFullText(text, turnId: newTurnID)
            if !isServerStreaming {
                revealer.markServerTurnEnded(turnId: newTurnID)
            }
        }
        .onChange(of: text) { newText in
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
            if !streaming {
                revealer.markServerTurnEnded(turnId: turnID)
                if reduceMotion || QMXTheme.isHeadlessDump {
                    onFinish()
                }
            }
        }
        .onChange(of: revealer.revealedText) { _ in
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

        case .listItem(let prefix, let itemText):
            let display = isTail ? StreamingMarkdownSanitizer.sanitizeInline(itemText) : itemText
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(prefix)
                    .font(.system(size: fontSize, weight: .regular))
                    .foregroundStyle(QMXTheme.textSecondary)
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
            let parsed = QMXMarkdownTables.scan(rawMarkdown).first
            QMXTableNotice(
                title: title,
                colCount: colCount,
                rowCount: rowCount,
                isStreaming: isStreaming,
                rawMarkdown: rawMarkdown,
                media: media,
                onOpen: (media != nil || !isStreaming) ? { onOpenTable(tableIndex, parsed) } : nil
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

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(language.isEmpty ? "code" : language)
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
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
                                .font(.system(size: 10))
                            Text(copied ? "已复制" : "复制")
                                .font(.system(size: 10.5, weight: .medium))
                        }
                        .foregroundStyle(copied ? QMXTheme.success : QMXTheme.textTertiary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
            Text(code.isEmpty ? " " : code)
                .font(.system(size: codeFontSize, design: .monospaced))
                .lineSpacing(2)
                .modifier(QMXTextSelectable(enabled: selectable))
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.primary.opacity(0.05))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }
}

// MARK: - Native composer (IME-safe)
