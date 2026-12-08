import SwiftUI

enum VeinsLibraryDisplayMode: String, Hashable {
    case cards
    case list
}

enum VeinsStatusFilter: String, Hashable {
    case all
    case active
    case archived
}

struct VeinsLibraryView: View {
    @ObservedObject var store: VeinsStore
    var onOpenMap: (VeinMap) -> Void
    var onEditRoot: (VeinMap) -> Void

    @State private var statusFilter: VeinsStatusFilter = .all
    @State private var displayMode: VeinsLibraryDisplayMode = .cards
    @State private var searchQuery = ""
    @State private var hoveredMapID: String? = nil
    @State private var showCreateSheet = false
    @State private var pendingDeleteMap: VeinMap? = nil

    private var filteredMaps: [VeinMap] {
        let needle = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return store.maps.filter { map in
            if statusFilter == .active && map.status != .active { return false }
            if statusFilter == .archived && map.status != .archived { return false }
            guard !needle.isEmpty else { return true }
            if map.title.lowercased().contains(needle) || map.desc.lowercased().contains(needle) || map.note.lowercased().contains(needle) {
                return true
            }
            if map.preview.branches.contains(where: { $0.title.lowercased().contains(needle) }) {
                return true
            }
            if map.nodes.contains(where: {
                $0.title.lowercased().contains(needle)
                    || $0.content.lowercased().contains(needle)
                    || $0.note.lowercased().contains(needle)
            }) {
                return true
            }
            return false
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            libraryToolbar
            Divider().opacity(0.45)

            if store.isLoading && store.maps.isEmpty {
                Spacer()
                VStack(spacing: 10) {
                    QMXRingSpinner(size: 18, lineWidth: 2, color: QMXTheme.spaceVeins)
                    Text("正在加载脉络库…")
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                Spacer()
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        if filteredMaps.isEmpty && !searchQuery.isEmpty {
                            emptySearchState
                        } else if displayMode == .cards {
                            topologyCardsGrid
                        } else {
                            compactListSection
                        }
                    }
                    .padding(.horizontal, 24)
                    .padding(.vertical, 20)
                }
            }
        }
        .sheet(isPresented: $showCreateSheet) {
            VeinCreateSheet { title, desc, accent, starterBranches in
                Task {
                    _ = await store.createMap(
                        title: title,
                        desc: desc,
                        accent: accent,
                        initialBranches: starterBranches
                    )
                }
            }
        }
        .alert(
            "删除脉络？",
            isPresented: Binding(
                get: { pendingDeleteMap != nil },
                set: { if !$0 { pendingDeleteMap = nil } }
            ),
            presenting: pendingDeleteMap
        ) { target in
            Button("取消", role: .cancel) { pendingDeleteMap = nil }
            Button("确认删除", role: .destructive) {
                let id = target.id
                pendingDeleteMap = nil
                Task { await store.deleteMap(id: id) }
            }
        } message: { target in
            Text("将永久删除脉络「\(target.title)」及其所有节点、备注与关联连线（不会删除工作区原文件）。")
        }
    }

    // MARK: Toolbar

    private var libraryToolbar: some View {
        HStack(spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "point.3.connected.trianglepath.dotted")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Text("脉络库")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("\(filteredMaps.count)")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.spaceVeins)
                    .padding(.horizontal, 7)
                    .frame(height: 20)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.spaceVeins.opacity(0.14))
                    )
            }

            QMXSegmentedControl(
                options: [
                    (.all, "全部"),
                    (.active, "进行中"),
                    (.archived, "已归档"),
                ],
                selection: $statusFilter,
                style: .toolbar
            )

            Spacer(minLength: 8)

            // Right: Merged Precision Utility Bar aligned with Docs/Sheets (Search | Grid & List Toggle)
            HStack(spacing: 0) {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField("搜索根节点、分支、文件或备注…", text: $searchQuery)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textPrimary)
                    if !searchQuery.isEmpty {
                        Button {
                            searchQuery = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("清空搜索")
                    }
                }
                .padding(.leading, 11)
                .padding(.trailing, 8)
                .frame(width: 212, height: 30)

                Rectangle()
                    .fill(QMXTheme.driveGlassDivider)
                    .frame(width: 0.75, height: 14)

                QMXViewModeToggle(
                    options: [
                        (VeinsLibraryDisplayMode.cards, "square.grid.2x2", "拓扑卡片视图"),
                        (VeinsLibraryDisplayMode.list, "list.bullet", "精简列表视图"),
                    ],
                    selection: $displayMode
                )
            }
            .qmxGlassCapsule(height: 30)

            Button {
                showCreateSheet = true
            } label: {
                Label("新建脉络", systemImage: "plus")
            }
            .buttonStyle(.qmxProminent)
        }
        .padding(.horizontal, 20)
        .frame(height: 48)
    }

    // MARK: Topology Card Grid

    private var topologyCardsGrid: some View {
        let columns = [GridItem(.adaptive(minimum: 296, maximum: 360), spacing: 16)]
        return LazyVGrid(columns: columns, alignment: .leading, spacing: 16) {
            ForEach(filteredMaps) { map in
                topologyCard(map)
            }
            newVeinDashedCard
        }
    }

    private func topologyCard(_ map: VeinMap) -> some View {
        let hovered = hoveredMapID == map.id
        return Button {
            onOpenMap(map)
        } label: {
            VStack(alignment: .leading, spacing: 0) {
                // Mini topology preview canvas
                ZStack(alignment: .topTrailing) {
                    VeinMiniTopologyCanvas(map: map)
                        .frame(height: 112)
                        .frame(maxWidth: .infinity)
                        .background(
                            LinearGradient(
                                colors: [
                                    map.accent.color.opacity(0.08),
                                    QMXTheme.surfaceMuted.opacity(0.45),
                                ],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )

                    statusBadge(map.status)
                        .padding(10)
                }

                Divider().opacity(0.4)

                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(map.accent.color)
                            .frame(width: 7, height: 7)
                        Text(map.title)
                            .font(QMXTypography.cardTitle)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .lineLimit(1)
                    }

                    Text(map.desc.isEmpty ? "双击或点击进入画布，通过右键菜单挂载工作区资源与需求节点。" : map.desc)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(2)
                        .frame(minHeight: 30, alignment: .topLeading)

                    HStack(spacing: 8) {
                        statPill("\(map.stats.branchCount) 分支", color: map.accent.color)
                        if map.stats.folderCount > 0 {
                            statPill("\(map.stats.folderCount) 文件夹", color: QMXTheme.spaceToday)
                        }
                        if map.stats.resourceCount > 0 {
                            statPill("\(map.stats.resourceCount) 文件", color: QMXTheme.spaceDocs)
                        }
                        if map.stats.synthCount > 0 {
                            statPill("\(map.stats.synthCount) 组合", color: QMXTheme.spaceConversations)
                        }
                        Spacer(minLength: 2)
                        Text(shortUpdatedTime(map.updatedAt))
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
                .padding(14)
            }
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(hovered ? QMXTheme.cardSurfaceHover : QMXTheme.cardSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(
                        hovered ? map.accent.borderColor : QMXTheme.hairline,
                        lineWidth: hovered ? 1.2 : 0.75
                    )
            )
            .clipShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
            .shadow(color: QMXTheme.cardShadow.opacity(hovered ? 0.8 : 0.35), radius: hovered ? 12 : 4, y: hovered ? 4 : 1)
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredMapID = inside ? map.id : (hoveredMapID == map.id ? nil : hoveredMapID)
        }
        .contextMenu {
            mapContextMenu(map)
        }
    }

    private var newVeinDashedCard: some View {
        let hovered = hoveredMapID == "__new_vein__"
        return Button {
            showCreateSheet = true
        } label: {
            VStack(spacing: 10) {
                Image(systemName: "plus.circle")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(hovered ? QMXTheme.spaceVeins : QMXTheme.textTertiary)
                Text("新建脉络")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(hovered ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                Text("定义一个根节点主题，串联文件夹、活文档、智能表与需求要点")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 18)
            }
            .frame(maxWidth: .infinity)
            .frame(minHeight: 228)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill(hovered ? QMXTheme.spaceVeins.opacity(0.06) : QMXTheme.surfaceMuted.opacity(0.28))
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(
                        hovered ? QMXTheme.spaceVeins.opacity(0.65) : QMXTheme.borderSubtle,
                        style: StrokeStyle(lineWidth: 1.25, dash: [6, 5])
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { inside in
            hoveredMapID = inside ? "__new_vein__" : (hoveredMapID == "__new_vein__" ? nil : hoveredMapID)
        }
    }

    // MARK: Compact List View

    private var compactListSection: some View {
        VStack(spacing: 6) {
            ForEach(filteredMaps) { map in
                let hovered = hoveredMapID == map.id
                Button {
                    onOpenMap(map)
                } label: {
                    HStack(spacing: 12) {
                        Circle()
                            .fill(map.accent.color)
                            .frame(width: 8, height: 8)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(map.title)
                                .font(QMXTypography.body.weight(.medium))
                                .foregroundStyle(QMXTheme.textPrimary)
                                .lineLimit(1)
                            if !map.desc.isEmpty {
                                Text(map.desc)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 12)
                        HStack(spacing: 6) {
                            statPill("\(map.stats.branchCount) 分支", color: map.accent.color)
                            statPill("\(map.stats.folderCount + map.stats.resourceCount) 资源", color: QMXTheme.spaceDocs)
                            if map.stats.synthCount > 0 {
                                statPill("\(map.stats.synthCount) 组合", color: QMXTheme.spaceConversations)
                            }
                        }
                        statusBadge(map.status)
                        Text(shortUpdatedTime(map.updatedAt))
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 72, alignment: .trailing)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                            .fill(hovered ? QMXTheme.cardSurfaceHover : QMXTheme.driveListGlassSurface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous)
                            .strokeBorder(hovered ? map.accent.borderColor : QMXTheme.hairline, lineWidth: 0.75)
                    )
                    .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 2, style: .continuous))
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    hoveredMapID = inside ? map.id : (hoveredMapID == map.id ? nil : hoveredMapID)
                }
                .contextMenu {
                    mapContextMenu(map)
                }
            }
        }
    }

    @ViewBuilder
    private func mapContextMenu(_ map: VeinMap) -> some View {
        Button("打开脉络画布") { onOpenMap(map) }
        Button("编辑根节点与备注…") { onEditRoot(map) }
        Divider()
        Button(map.status == .active ? "归档此脉络" : "恢复为进行中") {
            let nextStatus: VeinStatus = map.status == .active ? .archived : .active
            Task { await store.updateMap(id: map.id, fields: ["status": nextStatus.rawValue]) }
        }
        Divider()
        Button("删除脉络", role: .destructive) { pendingDeleteMap = map }
    }

    private var emptySearchState: some View {
        VStack(spacing: 10) {
            Image(systemName: "magnifyingglass")
                .font(QMXTypography.sectionTitle)
                .foregroundStyle(QMXTheme.textTertiary)
            Text("没有匹配的脉络")
                .font(QMXTypography.cardTitle)
                .foregroundStyle(QMXTheme.textPrimary)
            Text("试试其他关键词，或新建一条脉络来整理这个专题。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            Button("清空搜索") { searchQuery = "" }
                .buttonStyle(.qmxSecondary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 64)
    }

    private func statusBadge(_ status: VeinStatus) -> some View {
        let color = status == .active ? QMXTheme.spaceSheets : QMXTheme.textTertiary
        return Text(status.label)
            .font(QMXTypography.monoLabel)
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .frame(height: 20)
            .background(
                Capsule(style: .continuous)
                    .fill(color.opacity(0.14))
            )
    }

    private func statPill(_ label: String, color: Color) -> some View {
        Text(label)
            .font(QMXTypography.monoLabel)
            .foregroundStyle(color)
            .padding(.horizontal, 6)
            .frame(height: 19)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                    .fill(color.opacity(0.12))
            )
    }

    private func shortUpdatedTime(_ iso: String) -> String {
        guard iso.count >= 16 else { return iso }
        let start = iso.index(iso.startIndex, offsetBy: 5)
        let end = iso.index(iso.startIndex, offsetBy: 16)
        return String(iso[start..<end]).replacingOccurrences(of: "T", with: " ")
    }
}

// MARK: - Mini Topology Canvas Preview

struct VeinMiniTopologyCanvas: View {
    let map: VeinMap

    var body: some View {
        Canvas { ctx, size in
            let w = size.width
            let h = size.height
            let rootPt = CGPoint(x: w * 0.14, y: h * 0.5)
            let branches = map.preview.branches
            let branchCount = max(branches.count, 1)

            // Draw subtle grid dots
            let dotColor = QMXTheme.textTertiary.opacity(0.14)
            var gx: CGFloat = 14
            while gx < w {
                var gy: CGFloat = 14
                while gy < h {
                    ctx.fill(Path(ellipseIn: CGRect(x: gx, y: gy, width: 1.5, height: 1.5)), with: .color(dotColor))
                    gy += 18
                }
                gx += 18
            }

            if branches.isEmpty {
                // Empty root preview
                drawNodeDot(&ctx, at: rootPt, radius: 7, color: map.accent.color, glow: true)
                let hintPt = CGPoint(x: w * 0.52, y: h * 0.5)
                var p = Path()
                p.move(to: rootPt)
                p.addLine(to: hintPt)
                ctx.stroke(p, with: .color(map.accent.color.opacity(0.35)), style: StrokeStyle(lineWidth: 1.2, dash: [4, 4]))
                drawNodeDot(&ctx, at: hintPt, radius: 5, color: QMXTheme.textTertiary.opacity(0.45), glow: false)
                return
            }

            var leafPoints: [CGPoint] = []
            for (idx, br) in branches.enumerated() {
                let frac = branchCount == 1 ? 0.5 : CGFloat(idx) / CGFloat(branchCount - 1)
                let by = h * (0.20 + frac * 0.60)
                let bPt = CGPoint(x: w * 0.44, y: by)

                var curve = Path()
                curve.move(to: rootPt)
                curve.addCurve(
                    to: bPt,
                    control1: CGPoint(x: rootPt.x + (bPt.x - rootPt.x) * 0.55, y: rootPt.y),
                    control2: CGPoint(x: rootPt.x + (bPt.x - rootPt.x) * 0.45, y: bPt.y)
                )
                ctx.stroke(curve, with: .color(br.accent.color.opacity(0.58)), lineWidth: 1.4)
                drawNodeDot(&ctx, at: bPt, radius: 4.5, color: br.accent.color, glow: false)

                let shownLeaves = min(max(br.leafCount, 0), 3)
                for lIdx in 0..<shownLeaves {
                    let spread = shownLeaves == 1 ? 0.0 : (CGFloat(lIdx) - CGFloat(shownLeaves - 1) / 2.0) * 11.0
                    let lPt = CGPoint(x: w * 0.72, y: max(12, min(h - 12, by + spread)))
                    leafPoints.append(lPt)
                    var lCurve = Path()
                    lCurve.move(to: bPt)
                    lCurve.addCurve(
                        to: lPt,
                        control1: CGPoint(x: bPt.x + 22, y: bPt.y),
                        control2: CGPoint(x: lPt.x - 22, y: lPt.y)
                    )
                    ctx.stroke(lCurve, with: .color(br.accent.color.opacity(0.36)), lineWidth: 1.0)
                    let leafColor = (lIdx == 0 && br.hasFolder) ? QMXTheme.spaceToday : br.accent.color.opacity(0.85)
                    drawNodeDot(&ctx, at: lPt, radius: 3, color: leafColor, glow: false)
                }
            }

            // Synth preview node (purple dashed edges)
            if map.preview.synthCount > 0 {
                let sPt = CGPoint(x: w * 0.90, y: h * 0.42)
                for src in leafPoints.prefix(2) {
                    var sPath = Path()
                    sPath.move(to: src)
                    sPath.addCurve(
                        to: sPt,
                        control1: CGPoint(x: src.x + 18, y: src.y),
                        control2: CGPoint(x: sPt.x - 18, y: sPt.y)
                    )
                    ctx.stroke(
                        sPath,
                        with: .color(QMXTheme.spaceConversations.opacity(0.7)),
                        style: StrokeStyle(lineWidth: 1.1, dash: [3, 3])
                    )
                }
                drawNodeDot(&ctx, at: sPt, radius: 4.5, color: QMXTheme.spaceConversations, glow: true)
            }

            // Float preview node (cyan dashed)
            if map.preview.floatCount > 0 {
                let fPt = CGPoint(x: w * 0.88, y: h * 0.76)
                drawNodeDot(&ctx, at: fPt, radius: 4, color: QMXTheme.spaceVeins, glow: false)
            }

            // Root node on top
            drawNodeDot(&ctx, at: rootPt, radius: 6.5, color: map.accent.color, glow: true)
        }
    }

    private func drawNodeDot(
        _ ctx: inout GraphicsContext,
        at point: CGPoint,
        radius: CGFloat,
        color: Color,
        glow: Bool
    ) {
        if glow {
            let glowRect = CGRect(x: point.x - radius * 2, y: point.y - radius * 2, width: radius * 4, height: radius * 4)
            ctx.fill(Path(ellipseIn: glowRect), with: .color(color.opacity(0.18)))
        }
        let rect = CGRect(x: point.x - radius, y: point.y - radius, width: radius * 2, height: radius * 2)
        ctx.fill(Path(ellipseIn: rect), with: .color(color))
    }
}

// MARK: - Create Vein Modal

struct VeinCreateSheet: View {
    var onCreate: (_ title: String, _ desc: String, _ accent: VeinAccent, _ starterBranches: [[String: Any]]) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var title = ""
    @State private var desc = ""
    @State private var accent: VeinAccent = .cyan
    @State private var starterBranchesText = ""

    private var canSubmit: Bool {
        !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "point.3.connected.trianglepath.dotted")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(accent.color)
                Text("新建脉络")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)

            Divider().opacity(0.5)

            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("根节点主题标题")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    QMXStyledTextField(
                        placeholder: "例如：Q4 业务收官与预算定盘、新产品发布会筹备",
                        text: $title,
                        font: QMXTypography.cardTitle,
                        height: 40,
                        accentColor: accent.color
                    )
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("核心目标与说明（可选）")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    QMXStyledTextField(
                        placeholder: "简述这条脉络要串联的专题范围与目标",
                        text: $desc,
                        icon: "text.alignleft",
                        height: 36,
                        accentColor: accent.color
                    )
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("初始分支（可选，逗号或换行分隔）")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    QMXStyledTextField(
                        placeholder: "例如：核心资料、需求约束、风险与待办",
                        text: $starterBranchesText,
                        icon: "point.topleft.down.curvedto.point.bottomright.up",
                        height: 36,
                        accentColor: accent.color
                    )
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("语义色标")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    HStack(spacing: 10) {
                        ForEach(VeinAccent.allCases) { item in
                            Button {
                                accent = item
                            } label: {
                                HStack(spacing: 6) {
                                    Circle()
                                        .fill(item.color)
                                        .frame(width: 10, height: 10)
                                    Text(item.label)
                                        .font(QMXTypography.caption)
                                        .foregroundStyle(accent == item ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                }
                                .padding(.horizontal, 10)
                                .frame(height: 28)
                                .background(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .fill(accent == item ? item.softFill : QMXTheme.surfaceMuted.opacity(0.45))
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                        .strokeBorder(accent == item ? item.borderColor : QMXTheme.hairline, lineWidth: accent == item ? 1.2 : 0.75)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(20)

            Divider().opacity(0.5)

            HStack {
                Text("创建后可在画布中右键节点挂载文件夹、活文档、智能表或需求要点")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
                    .keyboardShortcut(.cancelAction)
                Button("创建并进入画布") {
                    submit()
                }
                .buttonStyle(.qmxProminent)
                .disabled(!canSubmit)
                .keyboardShortcut(.return, modifiers: .command)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
        }
        .frame(width: 520)
        .background(QMXTheme.surface)
    }

    private func submit() {
        let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTitle.isEmpty else { return }
        let separators = CharacterSet(charactersIn: ",，、\n")
        let branchNames = starterBranchesText
            .components(separatedBy: separators)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        let accents = VeinAccent.allCases
        let starter: [[String: Any]] = branchNames.enumerated().map { idx, name in
            [
                "title": name,
                "accent": accents[idx % accents.count].rawValue,
            ]
        }
        onCreate(cleanTitle, desc.trimmingCharacters(in: .whitespacesAndNewlines), accent, starter)
        dismiss()
    }
}
