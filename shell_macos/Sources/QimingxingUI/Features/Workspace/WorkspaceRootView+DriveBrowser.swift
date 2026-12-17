import AppKit
import SwiftUI
import UniformTypeIdentifiers

enum DriveViewMode: String, CaseIterable, Identifiable {
    case grid
    case list

    var id: String { rawValue }
}

enum DriveSortMode: String, CaseIterable, Identifiable {
    case updatedDesc = "最近更新"
    case nameAsc = "名称 A→Z"

    var id: String { rawValue }
}

/// Search state is independent for every library, including subtabs of a space.
struct WorkspaceDriveSearchState {
    private var queries: [WorkspaceFilter: String] = [:]

    subscript(library: WorkspaceFilter) -> String {
        get { queries[library] ?? "" }
        set {
            if newValue.isEmpty {
                queries.removeValue(forKey: library)
            } else {
                queries[library] = newValue
            }
        }
    }
}

enum DriveFolderFilterPolicy {
    static func effectiveID(
        filter: WorkspaceFilter,
        storedID: String?,
        isValid: (String) -> Bool
    ) -> String? {
        guard filter != .journal,
              filter != .topics,
              let storedID,
              isValid(storedID)
        else { return nil }
        return storedID
    }
}

struct DriveCardFramePreferenceKey: PreferenceKey {
    static let defaultValue: [String: CGRect] = [:]
    static func reduce(value: inout [String: CGRect], nextValue: () -> [String: CGRect]) {
        value.merge(nextValue(), uniquingKeysWith: { _, new in new })
    }
}

/// Tactile document-card outline with a clean 45-degree folded top-right corner (Option B).
struct FoldedCornerCardShape: InsettableShape {
    var cornerRadius: CGFloat = 11
    var foldSize: CGFloat = 18
    var insetAmount: CGFloat = 0

    func inset(by amount: CGFloat) -> some InsettableShape {
        var copy = self
        copy.insetAmount += amount
        return copy
    }

    func path(in rect: CGRect) -> Path {
        let r = rect.insetBy(dx: insetAmount, dy: insetAmount)
        let cr = max(0, min(cornerRadius - insetAmount, min(r.width, r.height) / 2))
        let fold = max(0, min(foldSize - insetAmount * 0.5, min(r.width, r.height) / 2))

        var p = Path()
        p.move(to: CGPoint(x: r.minX + cr, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX - fold, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX, y: r.minY + fold))
        p.addLine(to: CGPoint(x: r.maxX, y: r.maxY - cr))
        p.addArc(
            center: CGPoint(x: r.maxX - cr, y: r.maxY - cr),
            radius: cr,
            startAngle: .degrees(0),
            endAngle: .degrees(90),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: r.minX + cr, y: r.maxY))
        p.addArc(
            center: CGPoint(x: r.minX + cr, y: r.maxY - cr),
            radius: cr,
            startAngle: .degrees(90),
            endAngle: .degrees(180),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: r.minX, y: r.minY + cr))
        p.addArc(
            center: CGPoint(x: r.minX + cr, y: r.minY + cr),
            radius: cr,
            startAngle: .degrees(180),
            endAngle: .degrees(270),
            clockwise: false
        )
        p.closeSubpath()
        return p
    }
}

/// Folded dog-ear paper flap nestled inside the top-right corner of FoldedCornerCardShape.
struct DogEarFlapShape: Shape {
    var foldSize: CGFloat = 18
    var innerRadius: CGFloat = 3

    func path(in rect: CGRect) -> Path {
        let f = min(foldSize, min(rect.width, rect.height))
        let ir = min(innerRadius, f / 3)
        var p = Path()
        p.move(to: CGPoint(x: rect.maxX - f, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX - f, y: rect.minY + f - ir))
        p.addQuadCurve(
            to: CGPoint(x: rect.maxX - f + ir, y: rect.minY + f),
            control: CGPoint(x: rect.maxX - f, y: rect.minY + f)
        )
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.minY + f))
        p.closeSubpath()
        return p
    }
}

/// Quiet precision surface backdrop for Drive spaces: neutral matte canvas bed
/// with whisper-quiet micro-crosshair texture (no heavy colored radial glow).
struct DriveBlueprintBackdrop: View {
    let accentColor: Color
    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        let isDark = colorScheme == .dark
        ZStack {
            QMXTheme.driveCanvasBed

            // Whisper-quiet top tonal tint so space identity stays restrained (90/8/2)
            LinearGradient(
                colors: [
                    accentColor.opacity(isDark ? 0.035 : 0.025),
                    Color.clear
                ],
                startPoint: .top,
                endPoint: UnitPoint(x: 0.5, y: 0.24)
            )

            Canvas { context, size in
                let step: CGFloat = 64
                let arm: CGFloat = 2.5

                var crossPath = Path()
                var cx: CGFloat = step
                while cx < size.width {
                    var cy: CGFloat = step
                    while cy < size.height {
                        crossPath.move(to: CGPoint(x: cx - arm, y: cy))
                        crossPath.addLine(to: CGPoint(x: cx + arm, y: cy))
                        crossPath.move(to: CGPoint(x: cx, y: cy - arm))
                        crossPath.addLine(to: CGPoint(x: cx, y: cy + arm))
                        cy += step
                    }
                    cx += step
                }
                context.stroke(
                    crossPath,
                    with: .color(QMXTheme.textPrimary.opacity(isDark ? 0.045 : 0.055)),
                    lineWidth: 0.75
                )
            }
        }
        .allowsHitTesting(false)
    }
}

extension WorkspaceRootView {
    // MARK: Drive Browser Space Helpers

    var activeDriveSpace: VirtualFolderSpace {
        switch filter.primarySpace {
        case .sheets: return .sheets
        case .conversations: return .conversations
        case .artifacts: return .artifacts
        default: return .docs
        }
    }

    var currentDriveFolderID: String? {
        get {
            let storedID: String?
            switch activeDriveSpace {
            case .sheets: storedID = currentSheetsFolderID
            case .conversations: storedID = currentConversationsFolderID
            case .artifacts: storedID = currentArtifactsFolderID
            case .docs: storedID = currentDocsFolderID
            }
            return DriveFolderFilterPolicy.effectiveID(
                filter: filter,
                storedID: storedID,
                isValid: { folderStore.folder(id: $0)?.space == activeDriveSpace }
            )
        }
        nonmutating set {
            switch activeDriveSpace {
            case .sheets: currentSheetsFolderID = newValue
            case .conversations: currentConversationsFolderID = newValue
            case .artifacts: currentArtifactsFolderID = newValue
            case .docs: currentDocsFolderID = newValue
            }
        }
    }

    var driveViewMode: DriveViewMode {
        DriveViewMode(rawValue: driveViewModeRaw) ?? .grid
    }

    var driveRootTitle: String {
        switch filter {
        case .sheets: return "全部表格"
        case .conversations: return "全部对话"
        case .tasks: return "后台任务"
        case .artifacts: return "全部产物"
        case .sources: return "来源库"
        case .journal: return "日记"
        case .topics: return "主题库"
        default: return "全部文档"
        }
    }

    var driveFileSectionTitle: String {
        switch filter {
        case .sheets: return "表格"
        case .conversations: return "对话"
        case .tasks: return "任务"
        case .artifacts: return "产物"
        case .sources: return "来源"
        case .journal: return "日记"
        case .topics: return "主题"
        default: return "文档"
        }
    }

    enum DriveFileKind: Equatable {
        case sheet
        case wiki
        case entry
    }

    struct DriveFileItem: Identifiable, Equatable {
        let path: String
        let title: String
        let subtitle: String
        let badge: String?
        let icon: String
        let updatedAt: Date?
        let defaultOrder: Int
        let kind: DriveFileKind
        let isPinned: Bool
        let isLocked: Bool
        var id: String { path }
    }

    var allDriveFilesInCurrentSpace: [DriveFileItem] {
        if filter == .sheets {
            return Array(store.sheetSummaries.enumerated()).map { idx, sheet in
                DriveFileItem(
                    path: sheet.path,
                    title: sheet.title,
                    subtitle: "\(sheet.rowCount) 行 · \(sheet.columnCount) 列",
                    badge: nil,
                    icon: "tablecells",
                    updatedAt: nil,
                    defaultOrder: idx,
                    kind: .sheet,
                    isPinned: folderStore.isItemPinned(sheet.path),
                    isLocked: folderStore.isItemLocked(sheet.path)
                )
            }
        }
        if filter.isDocumentBacked {
            return Array(store.wikiPages.enumerated()).map { idx, page in
                let snippet = page.summary.trimmingCharacters(in: .whitespacesAndNewlines)
                let subtitle = snippet.isEmpty ? page.originLabel : snippet
                return DriveFileItem(
                    path: page.path,
                    title: page.title.isEmpty ? page.path : page.title,
                    subtitle: subtitle,
                    badge: page.tags.first,
                    icon: filter.icon,
                    updatedAt: page.updatedAt,
                    defaultOrder: idx,
                    kind: .wiki,
                    isPinned: folderStore.isItemPinned(page.path),
                    isLocked: folderStore.isItemLocked(page.path) || page.isPrivate
                )
            }
        }
        return Array(entries(for: filter).enumerated()).map { idx, entry in
            let badge: String? = {
                switch entry {
                case .thread(let thread):
                    return thread.turns.count > 1 ? "\(thread.turns.count) 轮" : nil
                case .item(let item):
                    return item.kind == .task ? statusLabel(item.status) : item.originLabel
                }
            }()
            return DriveFileItem(
                path: entry.id,
                title: entryTitle(entry),
                subtitle: entrySubtitle(entry),
                badge: badge,
                icon: entryIcon(entry),
                updatedAt: entry.updatedAt,
                defaultOrder: idx,
                kind: .entry,
                isPinned: folderStore.isItemPinned(entry.id),
                isLocked: folderStore.isItemLocked(entry.id)
            )
        }
    }

    var driveSearch: String { driveSearchState[filter] }

    private func driveSearchBinding(for library: WorkspaceFilter) -> Binding<String> {
        // Capture the library value, not self.filter, for writes from outgoing views.
        Binding(
            get: { driveSearchState[library] },
            set: { driveSearchState[library] = $0 }
        )
    }

    var visibleDriveFolders: [VirtualFolder] {
        let needle = driveSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let base: [VirtualFolder]
        if needle.isEmpty {
            base = folderStore.childFolders(in: activeDriveSpace, parentID: currentDriveFolderID)
        } else {
            base = folderStore.allFolders(in: activeDriveSpace).filter {
                $0.name.lowercased().contains(needle)
            }
        }
        return sortFolders(base)
    }

    var visibleDriveFiles: [DriveFileItem] {
        let needle = driveSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let all = allDriveFilesInCurrentSpace
        let filtered: [DriveFileItem]
        if needle.isEmpty {
            let targetFolderID = currentDriveFolderID
            filtered = all.filter { item in
                folderStore.folderID(forItem: item.path) == targetFolderID
            }
        } else {
            filtered = all.filter { item in
                item.title.lowercased().contains(needle)
                    || item.subtitle.lowercased().contains(needle)
                    || item.path.lowercased().contains(needle)
            }
        }
        return sortFiles(filtered)
    }

    func sortFolders(_ folders: [VirtualFolder]) -> [VirtualFolder] {
        folders.sorted { lhs, rhs in
            if lhs.isPinned != rhs.isPinned { return lhs.isPinned }
            switch driveSortMode {
            case .updatedDesc:
                return lhs.updatedAt > rhs.updatedAt
            case .nameAsc:
                return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
            }
        }
    }

    func sortFiles(_ files: [DriveFileItem]) -> [DriveFileItem] {
        files.sorted { lhs, rhs in
            if lhs.isPinned != rhs.isPinned { return lhs.isPinned }
            switch driveSortMode {
            case .updatedDesc:
                if let lDate = lhs.updatedAt, let rDate = rhs.updatedAt {
                    return lDate > rDate
                }
                return lhs.defaultOrder < rhs.defaultOrder
            case .nameAsc:
                return lhs.title.localizedCaseInsensitiveCompare(rhs.title) == .orderedAscending
            }
        }
    }

    // MARK: Netdisk Browser Root View

    var driveBrowserView: some View {
        let validPaths = Set(allDriveFilesInCurrentSpace.map(\.path))
        let folders = visibleDriveFolders
        let files = visibleDriveFiles

        return ZStack {
            VStack(spacing: 0) {
                driveBrowserToolbar

                if filter == .sheets && !sheetTransferMessage.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: sheetTransferIsError ? "exclamationmark.triangle" : "checkmark.circle")
                            .font(.system(size: 11.5))
                        Text(sheetTransferMessage)
                            .font(.system(size: 12))
                            .lineLimit(2)
                        Spacer(minLength: 0)
                        Button {
                            sheetTransferMessage = ""
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 9.5, weight: .semibold))
                        }
                        .buttonStyle(.plain)
                    }
                    .foregroundStyle(sheetTransferIsError ? QMXTheme.warning : QMXTheme.success)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 7)
                    .background((sheetTransferIsError ? QMXTheme.warning : QMXTheme.success).opacity(0.08))
                }

                if (filter == .sheets && store.sheetLoading && store.sheetSummaries.isEmpty)
                    || (filter.isDocumentBacked && store.wikiLoading && store.wikiPages.isEmpty) {
                    VStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text("正在加载文件库…")
                            .font(.system(size: 12.5))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if folders.isEmpty && files.isEmpty {
                    driveEmptyState
                } else {
                    let listPageSize = 12
                    let totalListPages = max(1, (files.count + listPageSize - 1) / listPageSize)
                    let safeListPage = min(max(driveListPage, 1), totalListPages)
                    let pageStart = (safeListPage - 1) * listPageSize
                    let pageEnd = min(pageStart + listPageSize, files.count)
                    let pagedFiles: [DriveFileItem] = pageStart < pageEnd ? Array(files[pageStart..<pageEnd]) : []
                    let showPinnedPagination = driveViewMode == .list && !files.isEmpty && totalListPages > 1
                    let inspectedFile: DriveFileItem? = {
                        guard driveViewMode == .list,
                              selectedBrowserItemPaths.count <= 1,
                              let targetPath = selectedBrowserItemPath
                        else { return nil }
                        return files.first(where: { $0.path == targetPath })
                    }()

                    HStack(alignment: .top, spacing: 0) {
                    ZStack(alignment: .bottom) {

                    ScrollView {
                        ZStack(alignment: .topLeading) {
                            Color.clear
                                .contentShape(Rectangle())
                                .onTapGesture {
                                    clearDriveSelection()
                                }
                                .gesture(
                                    DragGesture(minimumDistance: 5, coordinateSpace: .named("driveCanvas"))
                                        .onChanged { value in
                                            if marqueeStartPoint == nil {
                                                marqueeStartPoint = value.startLocation
                                            }
                                            marqueeCurrentPoint = value.location
                                            updateMarqueeSelection()
                                        }
                                        .onEnded { _ in
                                            marqueeStartPoint = nil
                                            marqueeCurrentPoint = nil
                                        }
                                )

                            VStack(alignment: .leading, spacing: 20) {
                                    if !folders.isEmpty || driveViewMode == .grid {
                                        VStack(alignment: .leading, spacing: 10) {
                                            driveSectionHeader("文件夹", count: folders.count)
                                            if driveViewMode == .grid {
                                                LazyVGrid(
                                                    columns: [GridItem(.adaptive(minimum: 184, maximum: 240), spacing: 12)],
                                                    spacing: 12
                                                ) {
                                                    ForEach(folders) { folder in
                                                        driveFolderCard(folder, validItemPaths: validPaths)
                                                    }
                                                    driveNewFolderGhostCard
                                                }
                                            } else {
                                                driveUnifiedListContainer {
                                                    VStack(spacing: 0) {
                                                        ForEach(Array(folders.enumerated()), id: \.element.id) { idx, folder in
                                                            driveFolderRow(folder, validItemPaths: validPaths)
                                                            if idx < folders.count - 1 {
                                                                Rectangle()
                                                                    .fill(QMXTheme.driveListDivider)
                                                                    .frame(height: 0.75)
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }

                                    if (!folders.isEmpty || driveViewMode == .grid) && !files.isEmpty {
                                        driveBlueprintDivider
                                    }

                                    if !files.isEmpty {
                                        let disambiguationHints = DriveFileDisambiguator.distinctPathHints(
                                            for: files.map { (title: $0.title, path: $0.path) }
                                        )
                                        VStack(alignment: .leading, spacing: 12) {
                                            driveSectionHeader(driveFileSectionTitle, count: files.count)
                                            if driveViewMode == .grid {
                                                LazyVGrid(
                                                    columns: [GridItem(.adaptive(minimum: 162, maximum: 196), spacing: 16)],
                                                    spacing: 16
                                                ) {
                                                    ForEach(files) { file in
                                                        driveFileCard(file, disambiguationHint: disambiguationHints[file.path])
                                                    }
                                                }
                                            } else {
                                                driveUnifiedListContainer {
                                                    VStack(spacing: 0) {
                                                        ForEach(Array(pagedFiles.enumerated()), id: \.element.id) { idx, file in
                                                            driveFileRow(file, disambiguationHint: disambiguationHints[file.path])
                                                            if idx < pagedFiles.count - 1 {
                                                                Rectangle()
                                                                    .fill(QMXTheme.driveListDivider)
                                                                    .frame(height: 0.75)
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .topLeading)
                            .padding(.leading, 26)
                            .padding(.trailing, inspectedFile == nil ? 26 : 16)
                            .padding(.top, 22)
                            .padding(.bottom, (selectedBrowserItemPaths.count > 1 || showPinnedPagination) ? 78 : 28)
                            .frame(maxWidth: .infinity, minHeight: 520, alignment: .topLeading)

                            if let rect = currentMarqueeRect {
                                Rectangle()
                                    .fill(QMXTheme.accent.opacity(0.13))
                                    .overlay(
                                        Rectangle()
                                            .strokeBorder(QMXTheme.accent.opacity(0.75), lineWidth: 1)
                                    )
                                    .frame(width: rect.width, height: rect.height)
                                    .offset(x: rect.minX, y: rect.minY)
                                    .allowsHitTesting(false)
                            }
                        }
                        .coordinateSpace(name: "driveCanvas")
                        .onPreferenceChange(DriveCardFramePreferenceKey.self) { frames in
                            guard frames != driveCardFrames else { return }
                            driveCardFrames = frames
                        }
                    }
                    .id(drivePageTransitionKey)
                    .transition(drivePageTransition)

                    if selectedBrowserItemPaths.count > 1 {
                        driveBatchActionBar(files: files)
                            .padding(.bottom, 16)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    } else if showPinnedPagination {
                        driveListPaginationBar(
                            currentPage: safeListPage,
                            totalPages: totalListPages,
                            totalCount: files.count
                        )
                        .shadow(color: QMXTheme.cardShadow.opacity(1.2), radius: 10, y: 3)
                        .padding(.bottom, 16)
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .clipped()

                    if let inspectedFile {
                        ScrollView(.vertical, showsIndicators: false) {
                            driveQuickPreviewInspector(inspectedFile)
                                .padding(.top, 22)
                                .padding(.bottom, 24)
                                .padding(.leading, 6)
                                .padding(.trailing, 22)
                        }
                        .frame(width: 324)
                        .frame(maxHeight: .infinity, alignment: .top)
                        .clipped()
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                    }
                    }
                    .animation(reduceMotion ? nil : .qmxGlide, value: inspectedFile?.path)
                    .clipped()
                    .animation(
                        QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion),
                        value: drivePageTransitionKey
                    )
            }
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: filter.primarySpace)
        .onChange(of: filter) { _ in driveListPage = 1 }
        .onChange(of: driveSearch) { _ in driveListPage = 1 }
        .onChange(of: driveSortMode) { _ in driveListPage = 1 }
        .onChange(of: currentDocsFolderID) { _ in driveListPage = 1 }
        .onChange(of: currentSheetsFolderID) { _ in driveListPage = 1 }
        .onChange(of: currentConversationsFolderID) { _ in driveListPage = 1 }
        .onChange(of: currentArtifactsFolderID) { _ in driveListPage = 1 }
        .fileImporter(
            isPresented: $isImportingSheet,
            allowedContentTypes: driveSheetImportTypes,
            allowsMultipleSelection: false
        ) { result in
            if case .success(let urls) = result, let url = urls.first {
                Task { @MainActor in
                    await importSheetFromDriveBrowser(url)
                }
            }
        }
        .sheet(item: $renamingFolder) { target in
            VStack(alignment: .leading, spacing: 14) {
                Text("重命名文件夹")
                    .font(QMXTypography.rowTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                TextField("文件夹名称", text: $renameFolderText)
                    .textFieldStyle(.plain)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 10)
                    .frame(height: 32)
                    .qmxField()
                    .onSubmit {
                        folderStore.renameFolder(id: target.id, name: renameFolderText)
                        renamingFolder = nil
                    }
                HStack(spacing: 8) {
                    Spacer()
                    Button("取消") {
                        renamingFolder = nil
                    }
                    .buttonStyle(.qmxSecondary)
                    Button("保存") {
                        folderStore.renameFolder(id: target.id, name: renameFolderText)
                        renamingFolder = nil
                    }
                    .buttonStyle(.qmxProminent)
                    .keyboardShortcut(.defaultAction)
                }
            }
            .padding(20)
            .frame(width: 340)
            .background(QMXTheme.surface)
        }
    }

    private var driveSheetImportTypes: [UTType] {
        var types: [UTType] = [.commaSeparatedText, .plainText]
        for ext in ["xlsx", "xlsm"] {
            if let type = UTType(filenameExtension: ext), !types.contains(type) {
                types.append(type)
            }
        }
        return types
    }

    // MARK: Toolbar & Breadcrumbs (Option 3 Frosted Glow Switcher + Option B Glass Utility Island)

    private var driveSubTabsForCurrentSpace: [(label: String, target: WorkspaceFilter)] {
        switch filter.primarySpace {
        case .docs:
            return [("文档", .docs), ("日记", .journal), ("主题库", .topics)]
        case .conversations:
            return [("对话", .conversations), ("任务", .tasks)]
        case .artifacts:
            return [("产物", .artifacts), ("来源库", .sources)]
        default:
            return []
        }
    }

    var driveBrowserToolbar: some View {
        let crumbs = folderStore.breadcrumbs(for: currentDriveFolderID)
        let subTabs = driveSubTabsForCurrentSpace
        let searchText = driveSearchBinding(for: filter)

        return QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
            HStack(spacing: widthClass == .compact ? 8 : 10) {
            // Left: Unified 8pt segmented switcher at root, or breadcrumb track inside folders
            if crumbs.isEmpty && !subTabs.isEmpty {
                HStack(spacing: 2) {
                    ForEach(subTabs, id: \.target.id) { item in
                        driveFrostedSubTab(item.label, target: item.target, showCount: widthClass == .wide)
                    }
                }
                .padding(2)
                .qmxGlassCapsule(height: 30)
            } else {
                HStack(spacing: 4) {
                    Button {
                        drivePageForward = false
                        withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                            currentDriveFolderID = nil
                            selectedBrowserItemPath = nil
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: filter.icon)
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(filter.accentColor)
                            Text(driveRootTitle)
                                .font(.system(size: 13, weight: crumbs.isEmpty ? .semibold : .medium))
                                .foregroundStyle(crumbs.isEmpty ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                            if filter == .sheets, crumbs.isEmpty,
                               !searchText.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                let matches = visibleDriveFolders.count + visibleDriveFiles.count
                                Text("\(matches) 项匹配 · 共 \(countFor(.sheets))")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(matches == 0 ? QMXTheme.textSecondary : QMXTheme.accent)
                                    .monospacedDigit()
                            }
                        }
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(dropTargetFolderID == "__root__" ? QMXTheme.accentSoft : .clear)
                        )
                    }
                    .buttonStyle(.plain)
                    .onDrop(of: [.plainText], isTargeted: Binding(
                        get: { dropTargetFolderID == "__root__" },
                        set: { active in
                            dropTargetFolderID = active ? "__root__" : (dropTargetFolderID == "__root__" ? nil : dropTargetFolderID)
                        }
                    )) { providers in
                        handleDriveItemDrop(providers, intoFolderID: nil)
                    }

                    ForEach(Array(crumbs.enumerated()), id: \.element.id) { idx, folder in
                        let isLast = idx == crumbs.count - 1
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Button {
                            drivePageForward = false
                            withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                                currentDriveFolderID = folder.id
                                selectedBrowserItemPath = nil
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: folder.icon)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(folder.color.swiftUIColor)
                                Text(folder.name)
                                    .font(.system(size: 13, weight: isLast ? .semibold : .medium))
                                    .foregroundStyle(isLast ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                    .lineLimit(1)
                            }
                            .padding(.horizontal, 8)
                            .frame(height: 26)
                            .background(
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .fill(dropTargetFolderID == "crumb:\(folder.id)" ? QMXTheme.accentSoft : .clear)
                            )
                        }
                        .buttonStyle(.plain)
                        .onDrop(of: [.plainText], isTargeted: Binding(
                            get: { dropTargetFolderID == "crumb:\(folder.id)" },
                            set: { active in
                                let key = "crumb:\(folder.id)"
                                dropTargetFolderID = active ? key : (dropTargetFolderID == key ? nil : dropTargetFolderID)
                            }
                        )) { providers in
                            handleDriveItemDrop(providers, intoFolderID: folder.id)
                        }
                    }
                }
                .padding(.horizontal, 3)
                .padding(.vertical, 2)
                .qmxGlassCapsule(height: 30)
            }

            Spacer(minLength: 6)

            // Compact search popover sits beside the sort/view island when width < 440pt
            if widthClass == .compact {
                QMXAdaptiveSearchControl(
                    text: searchText,
                    placeholder: "搜索…",
                    widthClass: .compact
                )
            }

            // Right: Merged Precision Utility Bar (Search | Sort | Grid & List Toggle)
            HStack(spacing: 0) {
                if widthClass != .compact {
                    // Search
                    HStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                        TextField("搜索…", text: searchText)
                            .textFieldStyle(.plain)
                            .font(QMXTypography.body)
                            .foregroundStyle(QMXTheme.textPrimary)
                        if !searchText.wrappedValue.isEmpty {
                            Button {
                                searchText.wrappedValue = ""
                            } label: {
                                Image(systemName: "xmark.circle.fill")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textTertiary)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("清除搜索")
                            .help("清除搜索")
                        }
                    }
                    .padding(.leading, 10)
                    .padding(.trailing, 8)
                    .frame(width: widthClass == .wide ? 164 : 108, height: 30)

                    Rectangle()
                        .fill(QMXTheme.driveGlassDivider)
                        .frame(width: 0.75, height: 14)
                }

                // Sort dropdown
                QMXDropdownButton(
                    variant: .icon,
                    options: DriveSortMode.allCases.map { mode in
                        QMXDropdownOption(
                            id: mode.id,
                            title: mode.rawValue,
                            icon: mode == .updatedDesc ? "clock" : "textformat.abc",
                            isSelected: driveSortMode == mode
                        ) {
                            driveSortMode = mode
                        }
                    },
                    minMenuWidth: 164,
                    showChevron: false
                ) {
                    Image(systemName: "arrow.up.arrow.down")
                        .font(QMXTypography.label)
                }
                .help("排序方式：\(driveSortMode.rawValue)")

                Rectangle()
                    .fill(QMXTheme.driveGlassDivider)
                    .frame(width: 0.75, height: 14)

                // Grid / List Toggle
                QMXViewModeToggle(
                    options: [
                        (DriveViewMode.grid, "square.grid.2x2", "网格视图"),
                        (DriveViewMode.list, "list.bullet", "列表视图"),
                    ],
                    selection: Binding(
                        get: { driveViewMode },
                        set: { driveViewModeRaw = $0.rawValue }
                    )
                )
            }
            .qmxGlassCapsule(height: 30)

            // Far Right: Single Unified Primary CTA ("+ 新建") matching Today & Workers
            if filter.primarySpace == .artifacts {
                Button {
                    newFolderName = ""
                    newFolderColor = .blue
                    showNewFolderPopover = true
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "plus")
                            .font(QMXTypography.label)
                        if widthClass != .compact {
                            Text("新建文件夹")
                                .font(QMXTypography.label)
                        }
                    }
                }
                .buttonStyle(.qmxProminent)
                .popover(isPresented: $showNewFolderPopover, arrowEdge: .bottom) {
                    newFolderPopoverContent
                }
            } else {
                QMXDropdownButton(
                    variant: .prominent,
                    options: driveNewActionOptions,
                    minMenuWidth: 196
                ) {
                    HStack(spacing: 5) {
                        Image(systemName: "plus")
                            .font(QMXTypography.label)
                        if widthClass != .compact {
                            Text("新建")
                                .font(QMXTypography.label)
                        }
                    }
                }
                .popover(isPresented: $showNewFolderPopover, arrowEdge: .bottom) {
                    newFolderPopoverContent
                }
                .accessibilityLabel(filter == .sheets ? "新建表格或文件夹" : "新建文件或文件夹")
                .help(filter == .sheets ? "在当前目录新建表格或文件夹" : "在当前目录新建文件或文件夹")
            }
            }
        }
        .background(QMXTheme.surface)
        .overlay(alignment: .bottom) {
            Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
        }
        .zIndex(2)
    }

    private var drivePageTransitionKey: String {
        "\(filter.rawValue)|\(currentDriveFolderID ?? "root")|\(driveListPage)|\(driveViewModeRaw)"
    }

    private var drivePageTransition: AnyTransition {
        if reduceMotion {
            return .opacity
        }
        return .opacity.combined(with: .scale(scale: 0.992, anchor: .top))
    }

    private func driveFrostedSubTab(_ label: String, target: WorkspaceFilter, showCount: Bool = true) -> some View {
        let active = filter == target
        let accent = target.accentColor
        let count = countFor(target)
        let hoverKey = "subtab:\(target.rawValue)"
        let isHovered = hoveredDriveItemID == hoverKey

        return Button {
            guard filter != target else { return }
            let tabs = driveSubTabsForCurrentSpace
            let currentIdx = tabs.firstIndex(where: { $0.target == filter }) ?? 0
            let targetIdx = tabs.firstIndex(where: { $0.target == target }) ?? 0
            drivePageForward = targetIdx >= currentIdx
            withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                filter = target
                showDriveBrowser = true
            }
        } label: {
            HStack(spacing: 5) {
                if active {
                    Image(systemName: target.icon)
                        .font(QMXTypography.label)
                        .foregroundStyle(accent)
                }
                Text(label)
                    .font(QMXTypography.label)
                    .fontWeight(active ? .semibold : .medium)
                    .foregroundStyle(active ? QMXTheme.textPrimary : (isHovered ? QMXTheme.textPrimary.opacity(0.88) : QMXTheme.textSecondary))
                let isSearching = !driveSearch.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                if showCount && active && (count > 0 || isSearching) {
                    if isSearching {
                        let matchCount = visibleDriveFolders.count + visibleDriveFiles.count
                        Text("\(matchCount) 项匹配 · 共 \(count)")
                            .font(QMXTypography.caption)
                            .foregroundStyle(matchCount == 0 ? QMXTheme.textSecondary : QMXTheme.accent)
                            .monospacedDigit()
                    } else {
                        Text("\(count)")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                    }
                }
            }
            .padding(.horizontal, 11)
            .frame(height: 26)
            .background {
                if active {
                    Capsule(style: .continuous)
                        .fill(QMXTheme.driveGlassControlActive)
                        .shadow(color: QMXTheme.driveGlassActiveShadow, radius: 2, y: 0.75)
                        .matchedGeometryEffect(id: "driveActiveSubTab", in: driveToolbarNamespace)
                }
            }
            .contentShape(Capsule(style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
    }

    private var driveNewActionOptions: [QMXDropdownOption] {
        var opts: [QMXDropdownOption] = []
        if filter.primarySpace == .docs {
            opts.append(QMXDropdownOption(
                id: "new_doc",
                title: "新建文档",
                icon: "doc.badge.plus",
                iconColor: QMXTheme.spaceDocs,
                shortcut: "⌘N"
            ) {
                Task { @MainActor in await createDocInCurrentFolder() }
            })
        } else if filter == .sheets {
            opts.append(QMXDropdownOption(
                id: "new_sheet",
                title: "新建空白表格",
                icon: "tablecells",
                iconColor: QMXTheme.spaceSheets,
                shortcut: "⌘N"
            ) {
                Task { @MainActor in await createSheetInCurrentFolder() }
            })
            opts.append(QMXDropdownOption(
                id: "new_autonomous_task_sheet",
                title: "新建 AI 自主任务表",
                icon: "sparkles",
                iconColor: QMXTheme.accent
            ) {
                Task { @MainActor in await createAutonomousTaskSheetInCurrentFolder() }
            })
            opts.append(QMXDropdownOption(
                id: "import_sheet",
                title: "导入 CSV / XLSX…",
                icon: "square.and.arrow.down"
            ) {
                isImportingSheet = true
            })
        } else if filter.primarySpace == .conversations {
            opts.append(QMXDropdownOption(
                id: "new_chat",
                title: "发起新对话",
                icon: "bubble.left.and.text.bubble.right",
                iconColor: QMXTheme.spaceConversations
            ) {
                startNewWorkspaceConversation()
            })
        }

        opts.append(QMXDropdownOption(
            id: "new_folder",
            title: "新建文件夹",
            icon: "folder.badge.plus",
            isDividerBefore: !opts.isEmpty
        ) {
            newFolderName = ""
            newFolderColor = .blue
            showNewFolderPopover = true
        })

        if filter == .sheets {
            opts.append(QMXDropdownOption(
                id: "refresh_sheets",
                title: "刷新表格列表",
                icon: "arrow.clockwise"
            ) {
                Task { await store.loadSheetIndex() }
            })
        }
        return opts
    }

    private var newFolderPopoverContent: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("新建文件夹")
                .font(QMXTypography.rowTitle)
                .foregroundStyle(QMXTheme.textPrimary)

            TextField("输入文件夹名称，如「项目推进」", text: $newFolderName)
                .textFieldStyle(.plain)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textPrimary)
                .padding(.horizontal, 10)
                .frame(height: 32)
                .qmxField()
                .onSubmit { commitNewFolder() }

            HStack(spacing: 8) {
                Text("标识色")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                Spacer(minLength: 4)
                ForEach(FolderColorToken.allCases) { token in
                    Button {
                        newFolderColor = token
                    } label: {
                        Circle()
                            .fill(token.swiftUIColor)
                            .frame(width: 18, height: 18)
                            .overlay(
                                Circle()
                                    .strokeBorder(QMXTheme.textPrimary, lineWidth: newFolderColor == token ? 2 : 0)
                                    .padding(-2.5)
                            )
                    }
                    .buttonStyle(.plain)
                    .help(token.label)
                }
            }

            HStack(spacing: 8) {
                Spacer()
                Button("取消") {
                    showNewFolderPopover = false
                }
                .buttonStyle(.qmxSecondary)
                Button("创建") {
                    commitNewFolder()
                }
                .buttonStyle(.qmxProminent)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(16)
        .frame(width: 296)
        .background(QMXTheme.cardSurface)
    }

    private func commitNewFolder() {
        let name = newFolderName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        folderStore.createFolder(
            space: activeDriveSpace,
            name: name,
            parentID: currentDriveFolderID,
            color: newFolderColor
        )
        newFolderName = ""
        showNewFolderPopover = false
    }

    // MARK: Section Header & Empty State

    private func driveSectionHeader(_ title: String, count: Int) -> some View {
        HStack(spacing: 6) {
            Text(title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(QMXTheme.textSecondary)
            Text("\(count)")
                .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .padding(.horizontal, 5)
                .padding(.vertical, 1)
                .background(
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(QMXTheme.listSurface)
                )
            Spacer()
        }
    }

    private var driveEmptyState: some View {
        let searchText = driveSearchBinding(for: filter)
        let isSearching = !searchText.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let emptyTitle: String
        let emptyMessage: String
        let primaryAction: String
        if isSearching {
            emptyTitle = "没有匹配结果"
            emptyMessage = "试试更短的关键词，或清除搜索查看全部内容。"
            primaryAction = "清除搜索"
        } else if filter == .journal {
            emptyTitle = "还没有日记"
            emptyMessage = "启明星会根据有效对话与任务自动整理每日日记，无需手写。"
            primaryAction = "写今日日记"
        } else if filter == .topics {
            emptyTitle = "还没有主题"
            emptyMessage = "主题会从对话与任务中自动提炼、合并，无需手动创建。"
            primaryAction = "新建主题"
        } else if currentDriveFolderID == nil {
            emptyTitle = "暂无内容"
            emptyMessage = "创建虚拟文件夹整理你的资料，或直接新建文件。"
            primaryAction = filter == .sheets ? "新建表格" : filter.primarySpace == .conversations ? "发起新对话" : "新建文档"
        } else {
            emptyTitle = "此文件夹为空"
            emptyMessage = "把文件拖拽到文件夹卡片上，或直接在此新建。"
            primaryAction = filter == .sheets ? "新建表格" : filter.primarySpace == .conversations ? "发起新对话" : "新建文档"
        }
        return VStack(spacing: 12) {
            Image(systemName: currentDriveFolderID == nil ? "tray" : "folder")
                .font(.system(size: 32, weight: .light))
                .foregroundStyle(QMXTheme.textTertiary)
            Text(emptyTitle)
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
            Text(emptyMessage)
                .font(.system(size: 12.5))
                .foregroundStyle(QMXTheme.textSecondary)

            HStack(spacing: 8) {
                if isSearching {
                    Button("清除搜索") {
                        searchText.wrappedValue = ""
                    }
                    .buttonStyle(.qmxSecondary)
                } else {
                    if currentDriveFolderID != nil {
                        Button("返回上一级") {
                            if let current = folderStore.folder(id: currentDriveFolderID) {
                                currentDriveFolderID = current.parentID
                            } else {
                                currentDriveFolderID = nil
                            }
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                    if filter != .journal && filter != .topics {
                        Button("新建文件夹") {
                            newFolderName = ""
                            showNewFolderPopover = true
                        }
                        .buttonStyle(.qmxSecondary)
                    }
                    if filter.primarySpace != .artifacts {
                        Button(primaryAction) {
                            if filter == .journal {
                                Task { await createOrOpenTodayJournal() }
                            } else if filter == .sheets {
                                Task { @MainActor in await createSheetInCurrentFolder() }
                            } else if filter.primarySpace == .conversations {
                                startNewWorkspaceConversation()
                            } else {
                                Task { @MainActor in await createDocInCurrentFolder() }
                            }
                        }
                        .buttonStyle(.qmxProminent)
                    }
                }
            }
            .padding(.top, 4)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(32)
    }

    // MARK: Folder Cards & Rows

    private func driveFolderCard(_ folder: VirtualFolder, validItemPaths: Set<String>) -> some View {
        let count = folderStore.itemCount(in: folder.id, validItemPaths: validItemPaths)
        let isDropTarget = dropTargetFolderID == folder.id
        let hoverKey = "folder:\(folder.id)"
        let isHovered = hoveredDriveItemID == hoverKey

        return Button {
            drivePageForward = true
            withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                currentDriveFolderID = folder.id
                selectedBrowserItemPath = nil
            }
        } label: {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(folder.color.swiftUIColor.opacity(0.14))
                        .frame(width: 38, height: 38)
                    Image(systemName: folder.icon)
                        .font(.system(size: 17, weight: .semibold))
                        .foregroundStyle(folder.color.swiftUIColor)
                }

                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 4) {
                        Text(folder.name)
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                        if folder.isPinned {
                            Image(systemName: "pin.fill")
                                .font(.system(size: 9))
                                .foregroundStyle(QMXTheme.textSecondary)
                        }
                        if folder.permissions.locked || folder.permissions.readOnly {
                            Image(systemName: "lock.fill")
                                .font(.system(size: 9))
                                .foregroundStyle(QMXTheme.textSecondary)
                        }
                    }
                    Text("\(count) 项")
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }

                Spacer(minLength: 4)

                Image(systemName: "chevron.right")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .opacity(isHovered ? 0.9 : 0.28)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 12)
            .background(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(isDropTarget ? QMXTheme.accentSoft : (isHovered ? QMXTheme.cardSurfaceHover : QMXTheme.cardSurface))
                    .shadow(color: QMXTheme.cardShadow, radius: isHovered ? 7 : 3, y: isHovered ? 3 : 1)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .strokeBorder(
                        isDropTarget ? QMXTheme.accent : (isHovered ? QMXTheme.cardBorderHover : QMXTheme.cardBorder),
                        lineWidth: isDropTarget ? 1.5 : 0.75
                    )
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
        .onDrop(of: [.plainText], isTargeted: Binding(
            get: { dropTargetFolderID == folder.id },
            set: { active in
                dropTargetFolderID = active ? folder.id : (dropTargetFolderID == folder.id ? nil : dropTargetFolderID)
            }
        )) { providers in
            handleDriveItemDrop(providers, intoFolderID: folder.id)
        }
        .contextMenu {
            folderContextMenu(folder)
        }
    }

    private func driveFolderRow(_ folder: VirtualFolder, validItemPaths: Set<String>) -> some View {
        let count = folderStore.itemCount(in: folder.id, validItemPaths: validItemPaths)
        let isDropTarget = dropTargetFolderID == folder.id
        let hoverKey = "folderRow:\(folder.id)"
        let isHovered = hoveredDriveItemID == hoverKey
        let folderAccent = folder.color.swiftUIColor

        return Button {
            drivePageForward = true
            withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                currentDriveFolderID = folder.id
                clearDriveSelection()
            }
        } label: {
            HStack(spacing: 13) {
                Image(systemName: folder.icon)
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(isDropTarget ? folderAccent : folderAccent.opacity(isHovered ? 0.98 : 0.86))
                    .shadow(color: folderAccent.opacity(isDropTarget ? 0.55 : (isHovered ? 0.35 : 0.16)), radius: isDropTarget ? 6 : 4)
                    .frame(width: 20, alignment: .center)

                Text(folder.name)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                if folder.permissions.locked || folder.permissions.readOnly {
                    Image(systemName: "lock.fill")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.warning)
                }
                if folder.isPinned {
                    Image(systemName: "pin.fill")
                        .font(.system(size: 9.5))
                        .foregroundStyle(folderAccent)
                }
                Spacer(minLength: 12)
                Text("\(count) 项")
                    .font(.system(size: 11, weight: .medium, design: .monospaced))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .frame(height: 20)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.driveGlassTrack)
                    )
                Text(dateLabel(folder.updatedAt))
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .frame(width: 88, alignment: .trailing)
            }
            .padding(.horizontal, 16)
            .frame(height: 48)
            .background {
                if isDropTarget {
                    LinearGradient(
                        stops: [
                            .init(color: folderAccent.opacity(0.32), location: 0.0),
                            .init(color: folderAccent.opacity(0.14), location: 0.38),
                            .init(color: folderAccent.opacity(0.04), location: 0.74),
                            .init(color: Color.clear, location: 1.0),
                        ],
                        startPoint: .leading,
                        endPoint: .trailing
                    )
                } else if isHovered {
                    ZStack {
                        QMXTheme.driveListRowHover
                        LinearGradient(
                            colors: [folderAccent.opacity(0.09), Color.clear],
                            startPoint: .leading,
                            endPoint: UnitPoint(x: 0.45, y: 0.5)
                        )
                    }
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
        .onDrop(of: [.plainText], isTargeted: Binding(
            get: { dropTargetFolderID == folder.id },
            set: { active in
                dropTargetFolderID = active ? folder.id : (dropTargetFolderID == folder.id ? nil : dropTargetFolderID)
            }
        )) { providers in
            handleDriveItemDrop(providers, intoFolderID: folder.id)
        }
        .contextMenu {
            folderContextMenu(folder)
        }
    }

    @ViewBuilder
    private func folderContextMenu(_ folder: VirtualFolder) -> some View {
        let isLocked = folder.permissions.locked
        Button("打开文件夹") {
            currentDriveFolderID = folder.id
            clearDriveSelection()
        }
        Button(isLocked ? "解锁文件夹" : "锁定文件夹") {
            folderStore.toggleFolderLock(id: folder.id)
        }
        Button("重命名…") {
            renameFolderText = folder.name
            renamingFolder = folder
        }
        .disabled(isLocked)
        Menu("更改颜色") {
            ForEach(FolderColorToken.allCases) { token in
                Button {
                    folderStore.updateFolderColor(id: folder.id, color: token)
                } label: {
                    HStack {
                        Text(token.label)
                        if folder.color == token {
                            Image(systemName: "checkmark")
                        }
                    }
                }
            }
        }
        Button(folder.isPinned ? "取消置顶" : "置顶文件夹") {
            folderStore.toggleFolderPin(id: folder.id)
        }
        Divider()
        Button(isLocked ? "已锁定（请先解锁再删除）" : "删除文件夹（保留内部文件）", role: .destructive) {
            if currentDriveFolderID == folder.id {
                currentDriveFolderID = folder.parentID
            }
            folderStore.deleteFolder(id: folder.id)
        }
        .disabled(isLocked)
    }

    // MARK: File Cards & Rows (Single-Click Select, Double-Click Open in New Tab)

    private func driveFileKindPill(_ file: DriveFileItem) -> String? {
        let lowerTitle = file.title.lowercased()
        if lowerTitle.hasSuffix(".csv") { return "CSV" }
        if lowerTitle.hasSuffix(".xlsx") { return "XLSX" }
        if lowerTitle.hasSuffix(".pdf") { return "PDF" }
        if lowerTitle.hasSuffix(".json") { return "JSON" }
        if lowerTitle.hasSuffix(".md") { return "MD" }
        // C3: Avoid repeating "SHEET" / "DOC" pills inside single-kind spaces.
        switch file.kind {
        case .sheet:
            return filter == .sheets ? nil : "表格"
        case .wiki:
            if filter == .docs || filter == .journal { return nil }
            return "文档"
        case .entry:
            if filter == .tasks || filter == .conversations { return nil }
            return "文件"
        }
    }

    private func driveFileLocationHint(_ file: DriveFileItem) -> String? {
        let rawPath = file.path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawPath.isEmpty else { return nil }
        if rawPath.hasPrefix("task:") || rawPath.hasPrefix("task_") || rawPath.hasPrefix("thread:") { return nil }
        let url = URL(fileURLWithPath: rawPath)
        let parent = url.deletingLastPathComponent().lastPathComponent
        let leaf = url.lastPathComponent
        if !parent.isEmpty && parent != "/" && parent != "." && parent != "docs" && parent != "sheets" {
            return "\(parent)/\(leaf)"
        }
        return leaf.isEmpty || leaf == file.title ? nil : leaf
    }

    private func driveFileTimestamp(_ date: Date?) -> String {
        guard let date else { return "—" }
        let cal = Calendar.current
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "zh_CN")
        if cal.isDateInToday(date) {
            fmt.dateFormat = "今天 HH:mm"
        } else if cal.isDateInYesterday(date) {
            fmt.dateFormat = "昨天 HH:mm"
        } else {
            fmt.dateFormat = "MM-dd HH:mm"
        }
        return fmt.string(from: date)
    }

    private func cleanedDriveSubtitle(_ file: DriveFileItem) -> String {
        let raw = file.subtitle.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.isEmpty {
            return file.kind == .sheet ? "本地智能表" : "本地工作区文件"
        }
        if raw.hasPrefix("/Users/") || raw.hasPrefix("/var/") || raw.hasPrefix("/tmp/") {
            if let range = raw.range(of: "/Qimingxing/") {
                let rel = String(raw[range.upperBound...])
                return rel.isEmpty ? "本地工作区产物" : rel
            }
            let url = URL(fileURLWithPath: raw)
            let parent = url.deletingLastPathComponent().lastPathComponent
            return parent.isEmpty ? url.lastPathComponent : "\(parent)/\(url.lastPathComponent)"
        }
        return raw
    }

    private func isDriveItemSelected(_ path: String) -> Bool {
        selectedBrowserItemPaths.contains(path) || selectedBrowserItemPath == path
    }

    private func clearDriveSelection() {
        selectedBrowserItemPath = nil
        selectedBrowserItemPaths.removeAll()
    }

    private var currentMarqueeRect: CGRect? {
        guard let start = marqueeStartPoint, let current = marqueeCurrentPoint else { return nil }
        return CGRect(
            x: min(start.x, current.x),
            y: min(start.y, current.y),
            width: abs(current.x - start.x),
            height: abs(current.y - start.y)
        )
    }

    private func updateMarqueeSelection() {
        guard let rect = currentMarqueeRect else { return }
        var matched: Set<String> = []
        for (path, frame) in driveCardFrames {
            if rect.intersects(frame) {
                matched.insert(path)
            }
        }
        selectedBrowserItemPaths = matched
        selectedBrowserItemPath = matched.first
    }

    private func handleDriveFileTap(_ file: DriveFileItem) {
        let flags = NSEvent.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags.contains(.command) {
            if selectedBrowserItemPaths.contains(file.path) {
                selectedBrowserItemPaths.remove(file.path)
                if selectedBrowserItemPath == file.path {
                    selectedBrowserItemPath = selectedBrowserItemPaths.first
                }
            } else {
                selectedBrowserItemPaths.insert(file.path)
                selectedBrowserItemPath = file.path
            }
        } else if flags.contains(.shift), let anchor = selectedBrowserItemPath {
            let ordered = visibleDriveFiles.map(\.path)
            if let startIdx = ordered.firstIndex(of: anchor),
               let endIdx = ordered.firstIndex(of: file.path) {
                let low = min(startIdx, endIdx)
                let high = max(startIdx, endIdx)
                selectedBrowserItemPaths.formUnion(ordered[low...high])
            } else {
                selectedBrowserItemPaths = [file.path]
                selectedBrowserItemPath = file.path
            }
        } else {
            selectedBrowserItemPath = file.path
            selectedBrowserItemPaths = [file.path]
        }
    }

    private func driveDragPayload(for file: DriveFileItem) -> String {
        if selectedBrowserItemPaths.contains(file.path) && selectedBrowserItemPaths.count > 1 {
            return selectedBrowserItemPaths.sorted().joined(separator: "\n")
        }
        return file.path
    }

    private func driveBatchActionBar(files: [DriveFileItem]) -> some View {
        let selectedFiles = files.filter { selectedBrowserItemPaths.contains($0.path) }
        let selectedPaths = Set(selectedFiles.map(\.path))
        let allLocked = !selectedFiles.isEmpty && selectedFiles.allSatisfy(\.isLocked)
        let deletableFiles = selectedFiles.filter { !$0.isLocked }
        let allFolders = folderStore.allFolders(in: activeDriveSpace)

        return HStack(spacing: 10) {
            Text("已选 \(selectedFiles.count) 项")
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
                .monospacedDigit()

            Divider()
                .frame(height: 16)
                .opacity(0.5)

            QMXDropdownButton(
                variant: .secondary,
                options: [
                    QMXDropdownOption(
                        id: "root",
                        title: driveRootTitle,
                        icon: filter.icon
                    ) {
                        folderStore.assignItems(selectedPaths, toFolder: nil)
                        clearDriveSelection()
                    }
                ] + allFolders.enumerated().map { idx, folder in
                    let indent = String(repeating: "  ", count: folderStore.folderDepth(id: folder.id))
                    return QMXDropdownOption(
                        id: folder.id,
                        title: "\(indent)\(folder.name)",
                        icon: folder.icon,
                        iconColor: folder.color.swiftUIColor,
                        isDividerBefore: idx == 0
                    ) {
                        folderStore.assignItems(selectedPaths, toFolder: folder.id)
                        clearDriveSelection()
                    }
                },
                arrowEdge: .top,
                minMenuWidth: 180
            ) {
                HStack(spacing: 5) {
                    Image(systemName: "folder")
                        .font(QMXTypography.caption)
                    Text("移入文件夹")
                        .font(QMXTypography.label)
                }
            }

            Button {
                folderStore.setItemsLocked(selectedPaths, locked: !allLocked)
            } label: {
                Label(allLocked ? "解锁" : "锁定", systemImage: allLocked ? "lock.open" : "lock")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
            }
            .buttonStyle(.plain)

            Button {
                Task { @MainActor in await deleteDriveFiles(deletableFiles) }
            } label: {
                Label("删除", systemImage: "trash")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(deletableFiles.isEmpty ? QMXTheme.textTertiary : QMXTheme.danger)
            }
            .buttonStyle(.plain)
            .disabled(deletableFiles.isEmpty)
            .help(deletableFiles.isEmpty ? "所选项均已锁定，请先解锁" : "删除未锁定的 \(deletableFiles.count) 项")

            Divider()
                .frame(height: 16)
                .opacity(0.5)

            Button {
                clearDriveSelection()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 22, height: 22)
            }
            .buttonStyle(.plain)
            .help("取消多选")
        }
        .padding(.horizontal, 16)
        .frame(height: 40)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.cardSurface)
                .shadow(color: QMXTheme.cardShadow.opacity(1.8), radius: 14, y: 6)
        )
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(QMXTheme.activeTabBorder, lineWidth: 1)
        )
    }

    private var driveBlueprintDivider: some View {
        HStack(spacing: 8) {
            Text("+")
                .font(.system(size: 10, weight: .medium, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary.opacity(0.65))
            GeometryReader { geo in
                Path { p in
                    p.move(to: CGPoint(x: 0, y: geo.size.height / 2))
                    p.addLine(to: CGPoint(x: geo.size.width, y: geo.size.height / 2))
                }
                .stroke(
                    QMXTheme.textTertiary.opacity(0.28),
                    style: StrokeStyle(lineWidth: 0.75, dash: [4, 5])
                )
            }
            .frame(height: 10)
            Text("+")
                .font(.system(size: 10, weight: .medium, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary.opacity(0.65))
        }
        .padding(.vertical, 2)
        .allowsHitTesting(false)
    }

    private var driveNewFolderGhostCard: some View {
        let isDropTarget = dropTargetFolderID == "__new_folder_ghost__"
        let hoverKey = "ghost:newFolder"
        let isHovered = hoveredDriveItemID == hoverKey
        let accent = filter.accentColor

        return Button {
            newFolderName = ""
            newFolderColor = .blue
            showNewFolderPopover = true
        } label: {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(isDropTarget ? accent.opacity(0.18) : QMXTheme.surfaceRaised.opacity(0.55))
                        .frame(width: 34, height: 34)
                    Image(systemName: isDropTarget ? "folder.badge.plus" : "plus")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(isDropTarget || isHovered ? accent : QMXTheme.textSecondary)
                }

                VStack(alignment: .leading, spacing: 2) {
                    Text(isDropTarget ? "松手新建并归类" : "新建文件夹")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(isDropTarget || isHovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .lineLimit(1)
                    Text("点击新建或拖入文件")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }

                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 12)
            .frame(minHeight: 62)
            .background(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(isDropTarget ? accent.opacity(0.10) : (isHovered ? QMXTheme.cardSurface.opacity(0.6) : .clear))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .strokeBorder(
                        isDropTarget ? accent : (isHovered ? QMXTheme.cardBorderHover : QMXTheme.textTertiary.opacity(0.35)),
                        style: StrokeStyle(lineWidth: isDropTarget ? 1.5 : 1, dash: [5, 4])
                    )
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
        .onDrop(of: [.plainText], isTargeted: Binding(
            get: { dropTargetFolderID == "__new_folder_ghost__" },
            set: { active in
                dropTargetFolderID = active ? "__new_folder_ghost__" : (dropTargetFolderID == "__new_folder_ghost__" ? nil : dropTargetFolderID)
            }
        )) { providers in
            handleDropIntoNewFolder(providers)
        }
    }

    private func handleDropIntoNewFolder(_ providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first(where: { $0.canLoadObject(ofClass: NSString.self) }) else {
            return false
        }
        _ = provider.loadObject(ofClass: NSString.self) { object, _ in
            guard let raw = object as? String, !raw.isEmpty else { return }
            let paths = Set(
                raw.components(separatedBy: .newlines)
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
            )
            guard !paths.isEmpty else { return }
            Task { @MainActor in
                let created = folderStore.createFolder(
                    space: activeDriveSpace,
                    name: "新建文件夹",
                    parentID: currentDriveFolderID,
                    color: .blue
                )
                folderStore.assignItems(paths, toFolder: created.id)
                dropTargetFolderID = nil
                clearDriveSelection()
            }
        }
        return true
    }

    private func driveFileCard(_ file: DriveFileItem, disambiguationHint: String? = nil) -> some View {
        let isSelected = isDriveItemSelected(file.path)
        let hoverKey = "file:\(file.path)"
        let isHovered = hoveredDriveItemID == hoverKey
        let cleanSub = cleanedDriveSubtitle(file)
        let locationHint = disambiguationHint ?? driveFileLocationHint(file)
        let kindPill = driveFileKindPill(file)
        let accent = filter.accentColor
        let cardShape = RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: file.icon)
                    .font(QMXTypography.label)
                    .foregroundStyle(isSelected ? accent : QMXTheme.textSecondary)

                if let kindPill {
                    Text(kindPill)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 6)
                        .frame(height: 19)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.surfaceMuted)
                        )
                }

                if file.isLocked {
                    Image(systemName: "lock.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                        .help("已锁定 / 私密保护")
                }

                if file.isPinned {
                    Image(systemName: "pin.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(accent)
                }

                Spacer(minLength: 4)

                Text(driveFileTimestamp(file.updatedAt))
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
                    .lineLimit(1)
            }

            Text(file.title)
                .font(QMXTypography.cardTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)
                .truncationMode(.tail)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 2)

            Text(cleanSub)
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
                .lineLimit(2)
                .truncationMode(.tail)

            Spacer(minLength: 6)

            Rectangle()
                .fill(QMXTheme.hairline)
                .frame(height: 0.75)

            HStack(spacing: 6) {
                if let locationHint, (disambiguationHint != nil || !cleanSub.contains(locationHint)) {
                    Text(locationHint)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(disambiguationHint != nil ? QMXTheme.textPrimary : QMXTheme.textTertiary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                } else if let badge = file.badge, !badge.isEmpty {
                    Text(badge)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                } else {
                    Text(driveFileSectionTitle)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
                Spacer(minLength: 0)
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 13)
        .padding(.bottom, 12)
        .frame(height: 176)
        .background(
            cardShape
                .fill(isSelected ? QMXTheme.accentSoft.opacity(0.45) : (isHovered ? QMXTheme.cardSurfaceHover : QMXTheme.cardSurface))
        )
        .clipShape(cardShape)
        .overlay(
            cardShape
                .strokeBorder(
                    isSelected ? QMXTheme.accent : (isHovered ? QMXTheme.borderSubtle : QMXTheme.cardBorder),
                    lineWidth: isSelected ? 1.5 : 0.75
                )
        )
        .background(
            GeometryReader { geo in
                Color.clear.preference(
                    key: DriveCardFramePreferenceKey.self,
                    value: [file.path: geo.frame(in: .named("driveCanvas"))]
                )
            }
        )
        .contentShape(cardShape)
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
        .onTapGesture(count: 2) {
            openDriveFileInNewTab(file)
        }
        .onTapGesture(count: 1) {
            handleDriveFileTap(file)
        }
        .onDrag {
            NSItemProvider(object: driveDragPayload(for: file) as NSString)
        }
        .contextMenu {
            fileContextMenu(file)
        }
        .help("单击选择（⌘/⇧ 多选或空白处拉框），双击打开，拖拽入文件夹")
    }

    private func driveUnifiedListContainer<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        return content()
            .background(
                shape
                    .fill(QMXTheme.driveListGlassSurface)
                    .shadow(color: QMXTheme.cardShadow.opacity(0.85), radius: 10, y: 3)
            )
            .clipShape(shape)
            .overlay(
                shape
                    .strokeBorder(QMXTheme.driveListGlassBorder, lineWidth: 0.75)
            )
    }

    private func driveListPaginationBar(currentPage: Int, totalPages: Int, totalCount: Int) -> some View {
        HStack(spacing: 6) {
            Button {
                if currentPage > 1 {
                    drivePageForward = false
                    withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                        driveListPage = currentPage - 1
                    }
                }
            } label: {
                Image(systemName: "chevron.left")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(currentPage > 1 ? QMXTheme.textPrimary : QMXTheme.textTertiary.opacity(0.45))
                    .frame(width: 26, height: 26)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(currentPage <= 1)
            .help("上一页")

            Menu {
                ForEach(1...totalPages, id: \.self) { page in
                    Button {
                        drivePageForward = page >= currentPage
                        withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                            driveListPage = page
                        }
                    } label: {
                        HStack {
                            Text("第 \(page) 页")
                            if page == currentPage {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                }
            } label: {
                Text("\(currentPage) / \(totalPages)")
                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .monospacedDigit()
                    .padding(.horizontal, 8)
                    .frame(height: 24)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.driveGlassControlActive)
                    )
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("快速跳转页码")

            Button {
                if currentPage < totalPages {
                    drivePageForward = true
                    withAnimation(QMXMotion.animation(.qmxFlow, reduceMotion: reduceMotion)) {
                        driveListPage = currentPage + 1
                    }
                }
            } label: {
                Image(systemName: "chevron.right")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(currentPage < totalPages ? QMXTheme.textPrimary : QMXTheme.textTertiary.opacity(0.45))
                    .frame(width: 26, height: 26)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(currentPage >= totalPages)
            .help("下一页")

            Rectangle()
                .fill(QMXTheme.driveGlassDivider)
                .frame(width: 0.75, height: 12)
                .padding(.horizontal, 2)

            Text("共 \(totalCount) 项")
                .font(.system(size: 11.5, design: .monospaced))
                .foregroundStyle(QMXTheme.textSecondary)
                .monospacedDigit()
                .padding(.trailing, 6)
        }
        .padding(.horizontal, 6)
        .frame(height: 32)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.driveGlassTrack)
                .shadow(color: QMXTheme.cardShadow, radius: 8, y: 2)
        )
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(QMXTheme.driveGlassBorder, lineWidth: 0.75)
        )
        .frame(maxWidth: .infinity, alignment: .center)
    }

    private func driveQuickPreviewInspector(_ file: DriveFileItem) -> some View {
        let accent = filter.accentColor
        let kindPill = driveFileKindPill(file)
        let summary = cleanedDriveSubtitle(file)
        let allFolders = folderStore.allFolders(in: activeDriveSpace)
        let currentFolderName = folderStore.folder(id: folderStore.folderID(forItem: file.path))?.name
        let cardShape = RoundedRectangle(cornerRadius: 14, style: .continuous)

        return VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: file.icon)
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(accent)
                    Text("速览")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                Spacer()
                Button {
                    clearDriveSelection()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 22, height: 22)
                        .background(Circle().fill(QMXTheme.surfaceRaised.opacity(0.7)))
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .help("关闭速览")
            }

            Text(file.title)
                .font(.system(size: 15.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)

            HStack(spacing: 6) {
                if let kindPill {
                    Text(kindPill)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 7)
                        .frame(height: 20)
                        .background(
                            Capsule(style: .continuous)
                                .fill(QMXTheme.surfaceMuted)
                        )
                }

                if let badge = file.badge, !badge.isEmpty {
                    Text(badge)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 7)
                        .frame(height: 20)
                        .background(
                            Capsule(style: .continuous)
                                .fill(QMXTheme.surfaceRaised)
                        )
                }

                if file.isLocked {
                    Image(systemName: "lock.fill")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.warning)
                        .help("已锁定 / 私密保护")
                }

                if file.isPinned {
                    Image(systemName: "pin.fill")
                        .font(.system(size: 10))
                        .foregroundStyle(accent)
                        .help("已置顶")
                }

                Spacer(minLength: 0)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("内容摘要")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(QMXTheme.textTertiary)
                Text(summary)
                    .font(.system(size: 12.5))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineSpacing(4)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineLimit(8)
                    .textSelection(.enabled)
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(QMXTheme.listSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
            )

            VStack(alignment: .leading, spacing: 6) {
                if let updated = file.updatedAt {
                    HStack {
                        Text("更新时间")
                            .font(.system(size: 11.5))
                            .foregroundStyle(QMXTheme.textTertiary)
                        Spacer()
                        Text(dateLabel(updated))
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .monospacedDigit()
                    }
                }
                HStack {
                    Text("所在位置")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Spacer()
                    Text(currentFolderName ?? driveRootTitle)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(1)
                }
            }

            Divider().opacity(0.5)

            HStack(spacing: 8) {
                Button {
                    openDriveFileInNewTab(file)
                } label: {
                    Text("打开")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.primaryText)
                        .frame(maxWidth: .infinity)
                        .frame(height: 30)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(QMXTheme.primaryFill)
                        )
                }
                .buttonStyle(.plain)

                QMXDropdownButton(
                    variant: .secondary,
                    options: [
                        QMXDropdownOption(
                            id: "root",
                            title: driveRootTitle,
                            icon: filter.icon
                        ) {
                            folderStore.assignItems([file.path], toFolder: nil)
                        }
                    ] + allFolders.enumerated().map { idx, folder in
                        let indent = String(repeating: "  ", count: folderStore.folderDepth(id: folder.id))
                        return QMXDropdownOption(
                            id: folder.id,
                            title: "\(indent)\(folder.name)",
                            icon: folder.icon,
                            iconColor: folder.color.swiftUIColor,
                            isDividerBefore: idx == 0
                        ) {
                            folderStore.assignItems([file.path], toFolder: folder.id)
                        }
                    },
                    minMenuWidth: 180
                ) {
                    Text("移入文件夹")
                        .font(QMXTypography.label)
                }
            }

            HStack(spacing: 6) {
                Button {
                    folderStore.toggleItemPin(file.path)
                } label: {
                    Label(file.isPinned ? "取消置顶" : "置顶", systemImage: file.isPinned ? "pin.slash" : "pin")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)

                Spacer()

                Button {
                    folderStore.toggleItemLock(file.path)
                } label: {
                    Label(file.isLocked ? "解锁" : "锁定", systemImage: file.isLocked ? "lock.open" : "lock")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .buttonStyle(.plain)

                Spacer()

                Button {
                    if file.kind == .wiki {
                        pendingDeleteDoc = PendingDeleteDoc(path: file.path, title: file.title)
                    } else {
                        Task { @MainActor in await deleteDriveFiles([file]) }
                    }
                } label: {
                    Label("删除", systemImage: "trash")
                        .font(.system(size: 11.5))
                        .foregroundStyle(file.isLocked ? QMXTheme.textTertiary : QMXTheme.danger)
                }
                .buttonStyle(.plain)
                .disabled(file.isLocked)
            }
        }
        .padding(16)
        .frame(width: 296, alignment: .topLeading)
        .background(
            cardShape
                .fill(QMXTheme.cardSurface)
                .shadow(color: QMXTheme.cardShadow.opacity(1.3), radius: 14, y: 4)
        )
        .overlay(
            cardShape
                .strokeBorder(accent.opacity(0.28), lineWidth: 0.9)
        )
    }

    private func driveFileRow(_ file: DriveFileItem, disambiguationHint: String? = nil) -> some View {
        let isSelected = isDriveItemSelected(file.path)
        let hoverKey = "row:\(file.path)"
        let isHovered = hoveredDriveItemID == hoverKey
        let accent = filter.accentColor
        let kindPill = driveFileKindPill(file)
        let cleanSub = cleanedDriveSubtitle(file)
        let locationHint = disambiguationHint ?? driveFileLocationHint(file)
        let secondaryDetail: String = {
            if let disambiguationHint {
                return "\(disambiguationHint) · \(cleanSub)"
            }
            if let locationHint, !cleanSub.contains(locationHint) {
                return "\(cleanSub) · \(locationHint)"
            }
            return cleanSub
        }()

        return HStack(spacing: 12) {
            Image(systemName: file.icon)
                .font(QMXTypography.body)
                .foregroundStyle(isSelected ? accent : QMXTheme.textSecondary)
                .frame(width: 20, alignment: .center)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(file.title)
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                        .truncationMode(.tail)

                    if file.isLocked {
                        Image(systemName: "lock.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.warning)
                            .help("已锁定 / 私密保护")
                    }
                    if file.isPinned {
                        Image(systemName: "pin.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(accent)
                    }
                }
                Text(secondaryDetail)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            if let badge = file.badge, !badge.isEmpty {
                Text(badge)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .frame(height: 19)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.surfaceMuted)
                    )
                    .lineLimit(1)
                    .fixedSize()
            }

            if let kindPill {
                Text(kindPill)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 7)
                    .frame(height: 19)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.surfaceMuted)
                    )
                    .fixedSize()
            }

            Text(driveFileTimestamp(file.updatedAt))
                .font(QMXTypography.caption)
                .foregroundStyle(isSelected ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                .monospacedDigit()
                .frame(width: 96, alignment: .trailing)
                .fixedSize()
        }
        .padding(.horizontal, 16)
        .frame(height: 54)
        .background {
            if isSelected {
                LinearGradient(
                    stops: [
                        .init(color: accent.opacity(0.34), location: 0.0),
                        .init(color: accent.opacity(0.16), location: 0.36),
                        .init(color: accent.opacity(0.05), location: 0.72),
                        .init(color: Color.clear, location: 1.0),
                    ],
                    startPoint: .leading,
                    endPoint: .trailing
                )
            } else if isHovered {
                ZStack {
                    QMXTheme.driveListRowHover
                    LinearGradient(
                        colors: [accent.opacity(0.08), Color.clear],
                        startPoint: .leading,
                        endPoint: UnitPoint(x: 0.45, y: 0.5)
                    )
                }
            }
        }
        .background(
            GeometryReader { geo in
                Color.clear.preference(
                    key: DriveCardFramePreferenceKey.self,
                    value: [file.path: geo.frame(in: .named("driveCanvas"))]
                )
            }
        )
        .contentShape(Rectangle())
        .onHover { inside in
            hoveredDriveItemID = inside ? hoverKey : (hoveredDriveItemID == hoverKey ? nil : hoveredDriveItemID)
        }
        .onTapGesture(count: 2) {
            openDriveFileInNewTab(file)
        }
        .onTapGesture(count: 1) {
            handleDriveFileTap(file)
        }
        .onDrag {
            NSItemProvider(object: driveDragPayload(for: file) as NSString)
        }
        .contextMenu {
            fileContextMenu(file)
        }
        .help("单击右侧速览（⌘/⇧ 多选），双击打开，拖拽入文件夹")
    }

    @ViewBuilder
    private func fileContextMenu(_ file: DriveFileItem) -> some View {
        let isBatch = selectedBrowserItemPaths.contains(file.path) && selectedBrowserItemPaths.count > 1
        let targetFiles: [DriveFileItem] = isBatch
            ? visibleDriveFiles.filter { selectedBrowserItemPaths.contains($0.path) }
            : [file]
        let targetPaths = Set(targetFiles.map(\.path))
        let allLocked = !targetFiles.isEmpty && targetFiles.allSatisfy(\.isLocked)
        let deletableFiles = targetFiles.filter { !$0.isLocked }
        let allFolders = folderStore.allFolders(in: activeDriveSpace)
        let currentAssigned = isBatch ? nil : folderStore.folderID(forItem: file.path)

        if !isBatch {
            Button("在新标签页打开") {
                openDriveFileInNewTab(file)
            }
            Button(file.isPinned ? "取消置顶" : "置顶文件") {
                folderStore.toggleItemPin(file.path)
            }
        }

        Button(isBatch ? (allLocked ? "解锁已选 \(targetFiles.count) 项" : "锁定已选 \(targetFiles.count) 项") : (file.isLocked ? "解锁" : "锁定")) {
            if isBatch {
                folderStore.setItemsLocked(targetPaths, locked: !allLocked)
            } else {
                folderStore.toggleItemLock(file.path)
            }
        }

        Menu(isBatch ? "将已选 \(targetFiles.count) 项移动到文件夹" : "移动到文件夹") {
            Button {
                folderStore.assignItems(targetPaths, toFolder: nil)
                if isBatch { clearDriveSelection() }
            } label: {
                HStack {
                    Text(driveRootTitle)
                    if !isBatch && currentAssigned == nil {
                        Image(systemName: "checkmark")
                    }
                }
            }
            if !allFolders.isEmpty {
                Divider()
                ForEach(allFolders) { folder in
                    let indent = String(repeating: "  ", count: folderStore.folderDepth(id: folder.id))
                    Button {
                        folderStore.assignItems(targetPaths, toFolder: folder.id)
                        if isBatch { clearDriveSelection() }
                    } label: {
                        HStack {
                            Text("\(indent)\(folder.name)")
                            if !isBatch && currentAssigned == folder.id {
                                Image(systemName: "checkmark")
                            }
                        }
                    }
                }
            }
        }

        Divider()

        let deleteTitle: String = {
            if deletableFiles.isEmpty {
                return isBatch ? "已选项均已锁定（请先解锁）" : "已锁定（请先解锁再删除）"
            }
            if isBatch {
                return "删除已选 \(deletableFiles.count) 项"
            }
            return (file.kind == .sheet || file.kind == .wiki) ? "删除（移入回收站）" : "删除"
        }()

        Button(deleteTitle, role: .destructive) {
            if !isBatch && file.kind == .wiki {
                pendingDeleteDoc = PendingDeleteDoc(path: file.path, title: file.title)
            } else {
                Task { @MainActor in await deleteDriveFiles(deletableFiles) }
            }
        }
        .disabled(deletableFiles.isEmpty)
    }

    // MARK: Actions

    func openDriveFileInNewTab(_ file: DriveFileItem) {
        selectedBrowserItemPath = file.path
        selectedBrowserItemPaths = [file.path]
        showDriveBrowser = false
        selectedID = file.path
        switch file.kind {
        case .sheet:
            Task { await store.loadSheet(path: file.path) }
        case .wiki:
            Task { await store.openWikiPage(file.path) }
        case .entry:
            syncActiveTab()
        }
    }

    func handleDriveItemDrop(_ providers: [NSItemProvider], intoFolderID folderID: String?) -> Bool {
        guard let provider = providers.first(where: { $0.canLoadObject(ofClass: NSString.self) }) else {
            return false
        }
        _ = provider.loadObject(ofClass: NSString.self) { object, _ in
            guard let raw = object as? String, !raw.isEmpty else { return }
            let paths = Set(
                raw.components(separatedBy: .newlines)
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .filter { !$0.isEmpty }
            )
            guard !paths.isEmpty else { return }
            Task { @MainActor in
                folderStore.assignItems(paths, toFolder: folderID)
                dropTargetFolderID = nil
                if paths.count > 1 {
                    clearDriveSelection()
                }
            }
        }
        return true
    }

    @MainActor
    func deleteDriveFiles(_ files: [DriveFileItem]) async {
        let targets = files.filter { !$0.isLocked }
        guard !targets.isEmpty else { return }

        if targets.count == 1, let single = targets.first {
            if single.kind == .sheet {
                await deleteSheetFromDriveBrowser(single)
                return
            }
            if single.kind == .wiki {
                pendingDeleteDoc = PendingDeleteDoc(path: single.path, title: single.title)
                return
            }
        }

        let alert = NSAlert()
        alert.messageText = targets.count == 1
            ? "删除「\(targets[0].title)」？"
            : "删除选中的 \(targets.count) 项？"
        alert.informativeText = "文档与表格将安全移入回收站，对话与产物将从工作区列表中移除。"
        alert.addButton(withTitle: "删除")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        var entryItemIDsToRemove: Set<String> = []
        var hadSheetDelete = false
        let currentEntries = entries(for: filter)

        for file in targets {
            switch file.kind {
            case .sheet:
                let res = await brainClient.deleteSheet(path: file.path)
                if res.ok {
                    hadSheetDelete = true
                    folderStore.removeItemMetadata(file.path)
                    openTabs.removeAll { $0.selectionID == file.path }
                }
            case .wiki:
                let kind = filter.isDocumentBacked ? filter.wikiKind : "doc"
                let ok = await store.deleteWikiPage(path: file.path, kind: kind)
                if ok {
                    folderStore.removeItemMetadata(file.path)
                    openTabs.removeAll { $0.selectionID == file.path }
                }
            case .entry:
                if let matched = currentEntries.first(where: { $0.id == file.path }) {
                    switch matched {
                    case .item(let item):
                        entryItemIDsToRemove.insert(item.id)
                    case .thread(let thread):
                        for turn in thread.turns {
                            entryItemIDsToRemove.insert(turn.id)
                        }
                    }
                }
                folderStore.removeItemMetadata(file.path)
                openTabs.removeAll { $0.selectionID == file.path }
            }
        }

        if !entryItemIDsToRemove.isEmpty {
            store.removeWorkspaceItems(ids: entryItemIDsToRemove)
        }
        if hadSheetDelete {
            await store.loadSheetIndex()
        }
        clearDriveSelection()
    }

    @MainActor
    func createSheetInCurrentFolder() async {
        let targetFolderID = currentSheetsFolderID
        let result = await brainClient.createSheet(title: "未命名表格")
        guard result.ok else {
            sheetTransferMessage = result.message
            sheetTransferIsError = true
            return
        }
        if let targetFolderID {
            folderStore.assignItem(result.path, toFolder: targetFolderID)
        }
        await store.loadSheetIndex()
        showDriveBrowser = false
        selectedID = result.path
        await store.loadSheet(path: result.path)
    }

    @MainActor
    func createAutonomousTaskSheetInCurrentFolder() async {
        let targetFolderID = currentSheetsFolderID
        let result = await brainClient.createAutonomousTaskSheet(title: "AI 自主任务总控表")
        guard result.ok, !result.path.isEmpty else {
            sheetTransferMessage = result.message.isEmpty ? "创建自主任务表失败" : result.message
            sheetTransferIsError = true
            return
        }
        if let targetFolderID {
            folderStore.assignItem(result.path, toFolder: targetFolderID)
        }
        await store.loadSheetIndex()
        showDriveBrowser = false
        selectedID = result.path
        await store.loadSheet(path: result.path)
        syncActiveTab()
    }

    @MainActor
    func createDocInCurrentFolder() async {
        let targetFolderID = currentDocsFolderID
        let beforePaths = Set(store.wikiPages.map(\.path))
        await createNewWikiDocument()
        if let createdPath = store.wikiPage?.path, !beforePaths.contains(createdPath) {
            if let targetFolderID {
                folderStore.assignItem(createdPath, toFolder: targetFolderID)
            }
            showDriveBrowser = false
            selectedID = createdPath
        }
    }

    @MainActor
    func importSheetFromDriveBrowser(_ url: URL) async {
        sheetTransferMessage = "正在导入 \(url.lastPathComponent)…"
        sheetTransferIsError = false
        let result = await brainClient.importSheet(fileURL: url)
        guard result.ok else {
            sheetTransferMessage = result.message
            sheetTransferIsError = true
            return
        }
        if let targetFolderID = currentSheetsFolderID, !result.path.isEmpty {
            folderStore.assignItem(result.path, toFolder: targetFolderID)
        }
        await store.loadSheetIndex()
        if !result.path.isEmpty {
            showDriveBrowser = false
            selectedID = result.path
            await store.loadSheet(path: result.path)
        }
        sheetTransferMessage = ""
    }

    @MainActor
    func deleteSheetFromDriveBrowser(_ file: DriveFileItem) async {
        let alert = NSAlert()
        alert.messageText = "删除智能表「\(file.title)」？"
        alert.informativeText = "文件会移入 sheets/.trash，仍可在磁盘上手动恢复。"
        alert.addButton(withTitle: "删除")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let result = await brainClient.deleteSheet(path: file.path)
        guard result.ok else {
            sheetTransferMessage = result.message
            sheetTransferIsError = true
            return
        }
        folderStore.removeItemMetadata(file.path)
        openTabs.removeAll { $0.selectionID == file.path }
        await store.loadSheetIndex()
        if selectedID == file.path {
            selectedID = nil
            store.clearSheet()
            showDriveBrowser = true
        }
    }
}

/// Computes the shortest distinguishing path segment for same-name files (C3).
enum DriveFileDisambiguator {
    static func distinctPathHints(for files: [(title: String, path: String)]) -> [String: String] {
        let grouped = Dictionary(grouping: files) {
            $0.title.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        var hints: [String: String] = [:]
        for (_, group) in grouped where group.count > 1 {
            let splitPaths: [(path: String, parts: [String])] = group.map { item in
                let raw = item.path.trimmingCharacters(in: .whitespacesAndNewlines)
                let parts = raw.split(separator: "/").map(String.init).filter { !$0.isEmpty }
                return (raw, parts)
            }
            var commonPrefix = 0
            if let first = splitPaths.first?.parts {
                while commonPrefix < first.count
                        && splitPaths.allSatisfy({ $0.parts.count > commonPrefix && $0.parts[commonPrefix] == first[commonPrefix] }) {
                    commonPrefix += 1
                }
            }
            var commonSuffix = 0
            if let first = splitPaths.first?.parts {
                let firstRem = first.count - commonPrefix
                while commonSuffix < firstRem
                        && splitPaths.allSatisfy({ item in
                            let rem = item.parts.count - commonPrefix
                            return rem > commonSuffix
                                && item.parts[item.parts.count - 1 - commonSuffix] == first[first.count - 1 - commonSuffix]
                        }) {
                    commonSuffix += 1
                }
            }

            for item in splitPaths {
                let start = min(commonPrefix, item.parts.count)
                let end = max(start, item.parts.count - commonSuffix)
                let distinct = Array(item.parts[start..<end])
                if !distinct.isEmpty {
                    let segment = distinct.joined(separator: "/")
                    hints[item.path] = commonSuffix > 1 ? "\(segment) / …" : segment
                }
            }
        }
        return hints
    }
}
