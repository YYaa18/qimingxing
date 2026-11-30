import AppKit
import AVKit
import SwiftUI

struct MediaStripView: View {
    enum Mode {
        case compact
        case expanded
    }

    let media: [MediaItem]
    var mode: Mode = .compact
    var contextTitle: String = "媒体"

    @StateObject private var audio = MediaAudioPlayer()

    private var visible: [MediaItem] {
        mode == .compact ? Array(media.prefix(4)) : media
    }

    private var overflow: Int {
        max(0, media.count - visible.count)
    }

    var body: some View {
        if !media.isEmpty {
            Group {
                if mode == .compact {
                    compactStrip
                } else {
                    expandedList
                }
            }
            .onDisappear { audio.stop() }
            .onChange(of: media.map(\.mediaId)) { _ in audio.stop() }
        }
    }

    private var compactStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(visible) { item in
                    if item.kind == "audio" {
                        audioPill(item, expanded: false)
                    } else if item.kind == "file" {
                        fileDeliveryCard(item)
                    } else {
                        thumbnailTile(item)
                    }
                }
                if overflow > 0 {
                    Button {
                        let index = min(visible.count, max(0, media.count - 1))
                        openViewer(media[index])
                    } label: {
                        Text("+\(overflow)")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .frame(width: 44, height: 76)
                            .background(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .fill(QMXTheme.surfaceMuted.opacity(0.7))
                            )
                    }
                    .buttonStyle(.plain)
                    .help("在媒体预览中查看全部")
                }
            }
            .padding(.vertical, 4)
        }
        .frame(height: 84)
    }

    private var expandedList: some View {
        VStack(alignment: .leading, spacing: 10) {
            let images = media.filter { $0.kind == "image" }
            if !images.isEmpty {
                MediaWrapGridLayout(minTileWidth: 156, maxTileWidth: 220, spacing: 10) {
                    ForEach(images) { item in
                        VStack(alignment: .leading, spacing: 4) {
                            thumbnailTile(item, width: nil, height: 126)
                            if let caption = attributionCaption(item) {
                                Text(caption)
                                    .font(.system(size: 9))
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .help(caption)
                            }
                        }
                        .frame(minWidth: 0, maxWidth: .infinity, alignment: .topLeading)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            ForEach(media.filter { $0.kind == "audio" }) { item in
                audioPill(item, expanded: true)
            }
            ForEach(media.filter { $0.kind == "video" }) { item in
                videoPlayer(item)
            }
            ForEach(media.filter { $0.kind == "file" }) { item in
                fileRow(item)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func thumbnailTile(_ item: MediaItem, width: CGFloat? = 112, height: CGFloat = 76) -> some View {
        let doubleTap = TapGesture(count: 2).onEnded { quickLook(item) }
        let singleTap = TapGesture(count: 1).onEnded {
            NSHapticFeedbackManager.defaultPerformer.perform(.alignment, performanceTime: .now)
            openViewer(item)
        }
        let tileShape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        return tileShape
            .fill(QMXTheme.surfaceMuted)
            .frame(width: width, height: height)
            .frame(
                minWidth: width == nil ? 0 : nil,
                maxWidth: width == nil ? .infinity : nil
            )
            .overlay {
                MediaThumbnailView(media: item)
            }
            .overlay {
                if item.kind == "video" {
                    ZStack {
                        Image(systemName: "play.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(11)
                            .background(Circle().fill(Color.black.opacity(0.45)))
                        VStack {
                            Spacer()
                            HStack {
                                Spacer()
                                if item.durationSec > 0 {
                                    Text(durationLabel(item.durationSec))
                                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(.white)
                                        .padding(.horizontal, 5)
                                        .padding(.vertical, 2)
                                        .background(Capsule().fill(Color.black.opacity(0.55)))
                                }
                            }
                        }
                        .padding(6)
                    }
                }
            }
            .clipShape(tileShape)
            .overlay {
                tileShape.strokeBorder(QMXTheme.hairline.opacity(0.55), lineWidth: 0.5)
            }
            .overlay(alignment: .topTrailing) {
                if !QMXTheme.isHeadlessDump, let path = item.fileURL?.path, FileManager.default.fileExists(atPath: path) {
                    QMXDragOutHandle(payload: .file(path: path, suggestedName: item.title))
                        .frame(width: 22, height: 22)
                        .padding(4)
                }
            }
            .contentShape(tileShape)
            .gesture(ExclusiveGesture(doubleTap, singleTap))
            .help(attributionCaption(item) ?? item.title)
            .contextMenu {
                if let path = item.fileURL?.path {
                    Button("在媒体预览中查看") { openViewer(item) }
                    Button("快速预览") { _ = DesktopActions().quickLook(path) }
                    Button("复制文件") { _ = DesktopActions().copyFile(path) }
                    Button("在访达中显示") { _ = DesktopActions().revealPath(path) }
                }
                if !item.sourceURL.isEmpty, let url = URL(string: item.sourceURL),
                   let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                    Button("打开来源页面") { NSWorkspace.shared.open(url) }
                }
            }
    }

    private func fileDeliveryCard(_ item: MediaItem) -> some View {
        Button {
            NSHapticFeedbackManager.defaultPerformer.perform(.alignment, performanceTime: .now)
            openViewer(item)
        } label: {
            HStack(spacing: 9) {
                Image(nsImage: fileIcon(item))
                    .resizable()
                    .frame(width: 26, height: 26)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title.isEmpty ? "文件" : item.title)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(item.summaryBadge.isEmpty ? byteLabel(item.sizeBytes) : item.summaryBadge)
                        .font(.system(size: 9.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
                if !QMXTheme.isHeadlessDump {
                    if item.isMarkdownTable, !item.previewColumns.isEmpty {
                        QMXDragOutHandle(payload: .table(title: item.title, columns: item.previewColumns, rows: item.previewRows))
                            .frame(width: 22, height: 22)
                    } else if let path = item.fileURL?.path, FileManager.default.fileExists(atPath: path) {
                        QMXDragOutHandle(payload: .file(path: path, suggestedName: item.title))
                            .frame(width: 22, height: 22)
                    }
                }
                Image(systemName: "arrow.up.forward")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
            .padding(.horizontal, 10)
            .frame(width: 230, height: 56)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(QMXTheme.surfaceMuted.opacity(0.6))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
        .buttonStyle(.plain)
        .help(item.title)
        .contextMenu {
            if item.isMarkdownTable {
                Button("在媒体预览中查看") { openViewer(item) }
                Button("复制表格") {
                    _ = qmxCopyTableToPasteboard(
                        columns: item.previewColumns,
                        rows: item.previewRows
                    )
                }
            }
            if let path = item.fileURL?.path {
                Button("快速预览") { _ = DesktopActions().quickLook(path) }
                Button("在访达中显示") { _ = DesktopActions().revealPath(path) }
            }
        }
    }

    private func fileIcon(_ item: MediaItem) -> NSImage {
        if item.isMarkdownTable {
            return NSImage(systemSymbolName: "tablecells", accessibilityDescription: "表格")
                ?? NSImage(size: NSSize(width: 26, height: 26))
        }
        if let path = item.fileURL?.path, FileManager.default.fileExists(atPath: path) {
            return NSWorkspace.shared.icon(forFile: path)
        }
        return NSImage(systemSymbolName: "doc.fill", accessibilityDescription: "文件")
            ?? NSImage(size: NSSize(width: 26, height: 26))
    }

    private func byteLabel(_ size: Int) -> String {
        guard size > 0 else { return "本地文件" }
        return ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file)
    }

    private func quickLook(_ item: MediaItem) {
        guard let path = item.fileURL?.path else { return }
        _ = DesktopActions().quickLook(path)
    }

    private func openViewer(_ item: MediaItem) {
        MediaViewerLauncher.open(
            items: media,
            selectedID: item.mediaId,
            title: item.title.isEmpty ? "媒体预览" : item.title,
            contextLabel: contextTitle,
            prefersLargeWindow: item.isMarkdownTable
        )
    }

    private func audioPill(_ item: MediaItem, expanded: Bool) -> some View {
        HStack(spacing: 8) {
            Button {
                audio.toggle(item)
            } label: {
                Image(systemName: audio.isPlaying && audio.loadedID == item.mediaId ? "pause.fill" : "play.fill")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .frame(width: 24, height: 24)
                    .background(Circle().fill(QMXTheme.surfaceMuted))
            }
            .buttonStyle(.plain)

            VStack(alignment: .leading, spacing: 3) {
                if expanded {
                    Text(item.title)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
                if expanded {
                    Slider(
                        value: Binding(
                            get: { progress(item) },
                            set: { audio.seek(fraction: $0) }
                        ),
                        in: 0...1
                    )
                    .controlSize(.mini)
                    .tint(QMXTheme.accent)
                    .frame(height: 12)
                } else {
                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            Capsule().fill(QMXTheme.hairline).frame(height: 2)
                            Capsule()
                                .fill(QMXTheme.accent)
                                .frame(width: max(2, geo.size.width * progress(item)), height: 2)
                        }
                    }
                    .frame(height: 2)
                }
            }
            .contentShape(Rectangle())
            .onTapGesture { openViewer(item) }
            Text(timeLabel(item, expanded: expanded))
                .font(.system(size: 9, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
                .monospacedDigit()
            if expanded {
                Menu {
                    ForEach([0.75, 1.0, 1.25, 1.5, 2.0], id: \.self) { rate in
                        Button(String(format: "%gx", rate)) {
                            audio.setRate(Float(rate))
                        }
                    }
                } label: {
                    Text(String(format: "%gx", audio.playbackRate))
                        .font(.system(size: 9, weight: .semibold, design: .monospaced))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 28, height: 20)
                        .background(Capsule().fill(QMXTheme.surfaceMuted))
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
            }
        }
        .padding(.horizontal, 8)
        .frame(width: expanded ? nil : 210, height: 44)
        .frame(maxWidth: expanded ? .infinity : nil, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(QMXTheme.surfaceMuted.opacity(0.55))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    @ViewBuilder
    private func videoPlayer(_ item: MediaItem) -> some View {
        if QMXTheme.isHeadlessDump {
            thumbnailTile(item, width: nil, height: 240)
        } else if let url = item.fileURL {
            VideoPlayer(player: AVPlayer(url: url))
                .frame(height: 240)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func fileRow(_ item: MediaItem) -> some View {
        HStack(spacing: 8) {
            Image(systemName: item.isMarkdownTable ? "tablecells" : "doc")
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.system(size: 12))
                if !item.summaryBadge.isEmpty {
                    Text(item.summaryBadge)
                        .font(.system(size: 9.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            Spacer()
            if item.isMarkdownTable {
                Button("查看表格") { openViewer(item) }
                    .buttonStyle(.qmxSecondary)
            } else if let path = item.fileURL?.path {
                Button("快速预览") { _ = DesktopActions().quickLook(path) }
                    .buttonStyle(.qmxSecondary)
            }
        }
        .padding(10)
        .qmxCard(fill: QMXTheme.surfaceRaised)
    }

    private func progress(_ item: MediaItem) -> Double {
        guard audio.loadedID == item.mediaId, audio.duration > 0 else { return 0 }
        return min(1, max(0, audio.progress / audio.duration))
    }

    private func timeLabel(_ item: MediaItem, expanded: Bool) -> String {
        guard audio.loadedID == item.mediaId else {
            return expanded ? durationLabel(item.durationSec) : "0:00 / \(durationLabel(item.durationSec))"
        }
        return "\(durationLabel(audio.progress)) / \(durationLabel(max(audio.duration, item.durationSec)))"
    }

    private func attributionCaption(_ item: MediaItem) -> String? {
        let source = item.sourceTitle.isEmpty ? item.sourceURL : item.sourceTitle
        let license = item.license.isEmpty ? "" : " · \(item.license)"
        if source.isEmpty && license.isEmpty { return nil }
        return source + license
    }

    private func durationLabel(_ seconds: Double) -> String {
        guard seconds.isFinite, seconds > 0 else { return "0:00" }
        let total = Int(seconds.rounded())
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}

private struct MediaThumbnailView: View {
    let media: MediaItem
    @State private var image: NSImage?

    init(media: MediaItem) {
        self.media = media
        if QMXTheme.isHeadlessDump {
            _image = State(initialValue: MediaThumbnailCache.shared.synchronousThumbnail(for: media))
        }
    }

    var body: some View {
        Color.clear
            .overlay {
                if let image {
                    Image(nsImage: image)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                } else {
                    Image(systemName: placeholderSymbol)
                        .font(.system(size: 18, weight: .regular))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .clipped()
            .task(id: media.mediaId) {
                image = await MediaThumbnailCache.shared.thumbnail(for: media)
            }
    }

    private var placeholderSymbol: String {
        if media.isMarkdownTable { return "tablecells" }
        switch media.kind {
        case "video": return "film"
        case "audio": return "waveform"
        case "file": return "doc"
        default: return "photo"
        }
    }
}

/// Deterministic wrapping grid layout for expanded media tiles.
/// Computes exact column counts and pixel-aligned tile widths synchronously on every
/// resize pass so landscape/tall thumbnails never overlap or block window shrinking.
struct MediaWrapGridLayout: Layout {
    struct Metrics: Equatable {
        let columns: Int
        let tileWidth: CGFloat
    }

    var minTileWidth: CGFloat = 156
    var maxTileWidth: CGFloat = 220
    var spacing: CGFloat = 10

    static func metrics(
        for availableWidth: CGFloat,
        itemCount: Int,
        minTileWidth: CGFloat = 156,
        maxTileWidth: CGFloat = 220,
        spacing: CGFloat = 10
    ) -> Metrics {
        guard itemCount > 0, availableWidth.isFinite, availableWidth > 0 else {
            return Metrics(columns: 1, tileWidth: minTileWidth)
        }
        let maxColsFitting = max(1, Int(floor((availableWidth + spacing) / (minTileWidth + spacing))))
        let columns = min(maxColsFitting, itemCount)
        let rawWidth = (availableWidth - CGFloat(columns - 1) * spacing) / CGFloat(columns)
        let tileWidth = floor(min(maxTileWidth, max(1, min(availableWidth, rawWidth))))
        return Metrics(columns: columns, tileWidth: tileWidth)
    }

    func sizeThatFits(
        proposal: ProposedViewSize,
        subviews: Subviews,
        cache: inout ()
    ) -> CGSize {
        guard !subviews.isEmpty else { return .zero }
        if let proposedWidth = proposal.width, proposedWidth <= 0 {
            return .zero
        }
        let availableWidth: CGFloat
        if let proposedWidth = proposal.width, proposedWidth.isFinite, proposedWidth > 0 {
            availableWidth = proposedWidth
        } else {
            availableWidth = minTileWidth
        }
        let m = Self.metrics(
            for: availableWidth,
            itemCount: subviews.count,
            minTileWidth: minTileWidth,
            maxTileWidth: maxTileWidth,
            spacing: spacing
        )
        let cellProposal = ProposedViewSize(width: m.tileWidth, height: nil)
        let rowCount = Int(ceil(Double(subviews.count) / Double(m.columns)))
        var totalHeight: CGFloat = 0
        var maxRowWidth: CGFloat = 0

        for row in 0..<rowCount {
            let start = row * m.columns
            let end = min(subviews.count, start + m.columns)
            let countInRow = end - start
            var rowHeight: CGFloat = 0
            for idx in start..<end {
                let measured = subviews[idx].sizeThatFits(cellProposal)
                rowHeight = max(rowHeight, measured.height)
            }
            let rowWidth = CGFloat(countInRow) * m.tileWidth + CGFloat(max(0, countInRow - 1)) * spacing
            maxRowWidth = max(maxRowWidth, min(availableWidth, rowWidth))
            totalHeight += rowHeight
            if row > 0 {
                totalHeight += spacing
            }
        }
        return CGSize(width: maxRowWidth, height: totalHeight)
    }

    func placeSubviews(
        in bounds: CGRect,
        proposal: ProposedViewSize,
        subviews: Subviews,
        cache: inout ()
    ) {
        guard !subviews.isEmpty else { return }
        let widthForMetrics = bounds.width > 0 ? bounds.width : minTileWidth
        let m = Self.metrics(
            for: widthForMetrics,
            itemCount: subviews.count,
            minTileWidth: minTileWidth,
            maxTileWidth: maxTileWidth,
            spacing: spacing
        )
        let cellProposal = ProposedViewSize(width: m.tileWidth, height: nil)
        let rowCount = Int(ceil(Double(subviews.count) / Double(m.columns)))
        var y = bounds.minY

        for row in 0..<rowCount {
            let start = row * m.columns
            let end = min(subviews.count, start + m.columns)
            var rowHeight: CGFloat = 0
            var measuredHeights: [CGFloat] = []
            measuredHeights.reserveCapacity(end - start)
            for idx in start..<end {
                let measured = subviews[idx].sizeThatFits(cellProposal)
                measuredHeights.append(measured.height)
                rowHeight = max(rowHeight, measured.height)
            }
            for offset in 0..<(end - start) {
                let subview = subviews[start + offset]
                let x = bounds.minX + CGFloat(offset) * (m.tileWidth + spacing)
                subview.place(
                    at: CGPoint(x: x, y: y),
                    anchor: .topLeading,
                    proposal: ProposedViewSize(width: m.tileWidth, height: measuredHeights[offset])
                )
            }
            y += rowHeight + spacing
        }
    }
}
