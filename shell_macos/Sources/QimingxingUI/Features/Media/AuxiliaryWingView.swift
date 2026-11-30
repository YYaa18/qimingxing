import AppKit
import AVKit
import PDFKit
import SwiftUI

struct AuxiliaryWingView: View {
    @ObservedObject var store: WorkspaceStore
    let desktopActions: DesktopActions
    @ObservedObject var inputState: QuickEntryInputState
    let onSplitWorkspace: () -> Void
    let onSplitMedia: () -> Void
    let onClose: () -> Void

    @ObservedObject private var viewer = MediaViewerModel.shared

    var body: some View {
        VStack(spacing: 0) {
            topBar
            Divider().opacity(0.45)

            if inputState.auxiliaryTab == .workspace {
                WorkspaceWingView(
                    store: store,
                    desktopActions: desktopActions,
                    onSplit: onSplitWorkspace,
                    onClose: onClose,
                    showsHeader: false
                )
            } else {
                MediaViewerContent(model: viewer, mode: .attached)
            }
        }
        .background(QMXTheme.surface.opacity(0.26))
    }

    private var topBar: some View {
        HStack(spacing: 6) {
            tabButton(.workspace)
            tabButton(.media)
            Spacer(minLength: 0)

            Button {
                if inputState.auxiliaryTab == .workspace {
                    onSplitWorkspace()
                } else {
                    onSplitMedia()
                }
            } label: {
                Image(systemName: "rectangle.split.2x1")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 26, height: 26)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.qmxIcon)
            .help(inputState.auxiliaryTab == .workspace ? "拆分工作区" : "拆分媒体预览")

            Button(action: onClose) {
                Image(systemName: "xmark")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 26, height: 26)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.qmxIcon)
            .help("收起辅助区")
        }
        .padding(.horizontal, 14)
        .frame(height: 50)
    }

    private func tabButton(_ tab: AuxiliaryWingTab) -> some View {
        let selected = inputState.auxiliaryTab == tab
        return Button {
            inputState.auxiliaryTab = tab
        } label: {
            HStack(spacing: 4) {
                Text(tab.label)
                if tab == .media, !viewer.pendingItems.isEmpty {
                    Circle()
                        .fill(QMXTheme.accent)
                        .frame(width: 5, height: 5)
                }
            }
            .font(.system(size: 11.5, weight: selected ? .medium : .regular))
            .foregroundStyle(selected ? QMXTheme.textPrimary : QMXTheme.textSecondary)
            .padding(.horizontal, 10)
            .frame(height: 26)
            .background(
                Capsule().fill(selected ? QMXTheme.surfaceRaised : Color.clear)
            )
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

func safeURL(_ raw: String) -> URL? {
    guard let url = URL(string: raw),
          let scheme = url.scheme?.lowercased(),
          scheme == "http" || scheme == "https" else { return nil }
    return url
}

func openMediaCacheDirectory(_ item: MediaItem) {
    if let path = item.fileURL?.path {
        let parent = URL(fileURLWithPath: path).deletingLastPathComponent()
        if FileManager.default.fileExists(atPath: parent.path) {
            NSWorkspace.shared.open(parent)
            return
        }
    }
    let fallback = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)
        .first?
        .appendingPathComponent("Qimingxing/data/media/image_search", isDirectory: true)
    if let fallback, FileManager.default.fileExists(atPath: fallback.path) {
        NSWorkspace.shared.open(fallback)
    }
}
