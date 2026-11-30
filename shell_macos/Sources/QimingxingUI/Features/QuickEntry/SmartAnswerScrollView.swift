import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

struct SmartAnswerScrollView: View {
    let text: String
    let fontSize: CGFloat
    let turnID: String
    let width: CGFloat
    let maxHeight: CGFloat
    var contentHeight: CGFloat = 0
    let isServerStreaming: Bool
    let isScrollable: Bool
    @ObservedObject var scrollController: SmartAutoScrollController
    var tableMedia: [MediaItem] = []
    var onContentHeightChange: (CGFloat) -> Void
    var onOpenTable: (Int, QMXMarkdownTable?) -> Void
    var onFinish: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if QMXTheme.isHeadlessDump {
                // Static headless snapshot renderers do not pump the RunLoop for
                // nested NSHostingView async frame updates.
                ScrollView {
                    answerContent
                        .background(
                            GeometryReader { geo in
                                Color.clear.preference(
                                    key: ChatAnswerHeightKey.self,
                                    value: geo.size.height
                                )
                            }
                        )
                }
                .scrollIndicators(isScrollable ? .visible : .hidden)
                .onPreferenceChange(ChatAnswerHeightKey.self) { height in
                    onContentHeightChange(height)
                }
            } else {
                QMXNativeAnswerScrollView(
                    width: width,
                    maxHeight: maxHeight,
                    turnID: turnID,
                    isScrollable: isScrollable,
                    controller: scrollController,
                    onContentHeightChange: onContentHeightChange,
                    contentSignature: contentSignature
                ) {
                    answerContent
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .frame(
            height: !isScrollable && contentHeight > 0
                ? min(contentHeight, maxHeight)
                : (isScrollable ? maxHeight : nil),
            alignment: .topLeading
        )
        .frame(maxHeight: isScrollable || contentHeight > 0 ? nil : .infinity, alignment: .topLeading)
        .overlay(alignment: .bottomTrailing) {
            if !scrollController.isPinnedToBottom && (isServerStreaming || scrollController.hasUnreadContentBelow) {
                Button {
                    scrollController.scrollToBottomAnimated()
                } label: {
                    Image(systemName: "arrow.down")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(QMXTheme.surfaceRaised))
                        .overlay(Circle().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
                        .shadow(color: .black.opacity(0.18), radius: 4, y: 2)
                }
                .buttonStyle(TactileButtonStyle(haptic: .alignment))
                .padding(.trailing, 14)
                .padding(.bottom, 12)
                .transition(reduceMotion ? .identity : .opacity)
                .help("回到底部")
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: scrollController.isPinnedToBottom)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: scrollController.hasUnreadContentBelow)
    }

    /// Cheap identity of the rendered answer. Used by the native scroll host to
    /// skip rebuilding its hosting view when a SwiftUI update changed nothing
    /// the answer view actually depends on.
    private var contentSignature: String {
        let media = tableMedia.map(\.mediaId).joined(separator: ",")
        return "\(turnID)|\(fontSize)|\(isServerStreaming)|\(text.count)|\(text.hashValue)|\(media)"
    }

    private var answerContent: some View {
        StreamingAnswerContentView(
            text: text,
            fontSize: fontSize,
            turnID: turnID,
            isServerStreaming: isServerStreaming,
            tableMedia: tableMedia,
            onOpenTable: onOpenTable,
            onRevealProgress: {
                scrollController.syncToBottomIfPinned()
            },
            onFinish: {
                scrollController.syncToBottomIfPinned()
                onFinish()
            }
        )
        .frame(width: width, alignment: .leading)
    }
}
