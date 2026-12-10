import AppKit
import SwiftUI

struct VeinCanvasView: View {
    @ObservedObject var store: VeinsStore
    @ObservedObject var brainClient: BrainClient
    let map: VeinMap
    var onBackToLibrary: () -> Void
    var onOpenEditor: (VeinNodeEditorMode) -> Void
    var onOpenResourcePicker: (VeinNode) -> Void

    // Viewport pan & zoom
    @State private var panOffset: CGSize = .zero
    @State private var lastPanOffset: CGSize = .zero
    @State private var zoomScale: CGFloat = 1.0
    @State private var lastCanvasCursorPoint: CGPoint = CGPoint(x: 680, y: 240)

    // Interaction states
    @State private var focusedNodeID: String? = nil
    @State private var hoveredNodeID: String? = nil
    @State private var isMultiSelectMode: Bool = false
    @State private var selectedNodeIDs: Set<String> = []

    // Floating node drag overrides (live Bezier redraw)
    @State private var floatDragOverrides: [String: CGPoint] = [:]
    @State private var floatDragStartOrigin: CGPoint? = nil

    // Port drag-to-connect state
    @State private var connectingSourceID: String? = nil
    @State private var connectingCurrentPoint: CGPoint = .zero
    @State private var connectingHoverTargetID: String? = nil

    // Right collapsible chat drawer state
    @State private var isChatDrawerOpen: Bool = false
    @AppStorage("qmx.veins.chatDrawerWidth") private var chatDrawerWidth: Double = 368
    @State private var chatInputText: String = ""
    @State private var chatAttachments: [StagedAttachment] = []
    @State private var chatContextRefs: [QuickEntryContextRef] = []
    @State private var chatSelectedSkillIDs: [String] = []
    @State private var drawerTurnIDs: [String] = []
    @State private var pendingRefreshTurnID: String? = nil

    private var layout: VeinCanvasLayout {
        VeinCanvasLayout.compute(for: map, dragOverrides: floatDragOverrides)
    }

    private var nodesById: [String: VeinNode] {
        Dictionary(uniqueKeysWithValues: map.nodes.map { ($0.id, $0) })
    }

    private var allBranchesCollapsed: Bool {
        !map.branches.isEmpty && map.branches.allSatisfy(\.collapsed)
    }

    private var drawerMessages: [ChatEntry] {
        let turnSet = Set(drawerTurnIDs)
        guard !turnSet.isEmpty else { return [] }
        return brainClient.messages.filter { turnSet.contains($0.turnId) }
    }

    var body: some View {
        VStack(spacing: 0) {
            canvasTopBar
            Divider().opacity(0.45)

            GeometryReader { proxy in
                let maxDrawerWidth = min(640.0, max(320.0, Double(proxy.size.width) * 0.62))
                let effectiveDrawerWidth = CGFloat(
                    QMXChatComposerMetrics.clampedDrawerWidth(
                        CGFloat(chatDrawerWidth),
                        minWidth: 320,
                        maxWidth: CGFloat(maxDrawerWidth)
                    )
                )
                HStack(spacing: 0) {
                    canvasStage
                        .frame(maxWidth: .infinity, maxHeight: .infinity)

                    if isChatDrawerOpen {
                        QMXDrawerResizeHandle(
                            width: $chatDrawerWidth,
                            defaultWidth: 368,
                            minWidth: 320,
                            maxWidth: maxDrawerWidth
                        )
                        veinChatDrawer
                            .frame(width: effectiveDrawerWidth)
                            .transition(.move(edge: .trailing).combined(with: .opacity))
                    }
                }
            }
        }
        .onChange(of: map.id) { _ in
            // Reset node context chips & multi-select when switching vein tabs
            resetTransientStateForTabSwitch()
        }
        .onChange(of: brainClient.isGenerating) { generating in
            if !generating, let pending = pendingRefreshTurnID {
                pendingRefreshTurnID = nil
                if drawerTurnIDs.contains(pending) {
                    Task { await store.refreshMap(id: map.id) }
                }
            }
        }
        .onExitCommand {
            if connectingSourceID != nil {
                connectingSourceID = nil
                connectingHoverTargetID = nil
            } else if isMultiSelectMode {
                exitMultiSelect()
            }
        }
    }

    // MARK: Minimal Top Bar (Section 2.2)

    private var canvasTopBar: some View {
        HStack(spacing: 12) {
            HStack(spacing: 8) {
                Circle()
                    .fill(map.accent.color)
                    .frame(width: 8, height: 8)
                Text(map.title)
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                if map.status == .archived {
                    Text("已归档")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .padding(.horizontal, 6)
                        .frame(height: 18)
                        .background(Capsule().fill(QMXTheme.surfaceMuted))
                }
            }

            Text("右键节点挂载/编辑 · 右键空白处建自由节点 · 悬停端口拖拽连线 · ⌘+单击多选")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
                .lineLimit(1)

            Spacer(minLength: 8)

            // Compact zoom & reset control
            HStack(spacing: 2) {
                Button {
                    zoomScale = max(0.55, zoomScale - 0.1)
                } label: {
                    Image(systemName: "minus")
                        .font(QMXTypography.monoLabel)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.plain)
                .foregroundStyle(QMXTheme.textSecondary)

                Button {
                    resetViewport()
                } label: {
                    Text("\(Int(round(zoomScale * 100)))%")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 42, height: 22)
                }
                .buttonStyle(.plain)
                .help("重置画布视角")

                Button {
                    zoomScale = min(1.8, zoomScale + 0.1)
                } label: {
                    Image(systemName: "plus")
                        .font(QMXTypography.monoLabel)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.plain)
                .foregroundStyle(QMXTheme.textSecondary)
            }
            .padding(.horizontal, 4)
            .frame(height: 26)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.surfaceMuted.opacity(0.55))
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
            )

            Button {
                withAnimation(.easeOut(duration: 0.18)) {
                    isChatDrawerOpen.toggle()
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "sparkles")
                        .font(QMXTypography.caption)
                    Text("对话栏")
                        .font(QMXTypography.caption)
                }
                .foregroundStyle(isChatDrawerOpen ? QMXTheme.spaceVeins : QMXTheme.textPrimary)
                .padding(.horizontal, 10)
                .frame(height: 28)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(isChatDrawerOpen ? QMXTheme.spaceVeins.opacity(0.16) : QMXTheme.surfaceMuted.opacity(0.55))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .strokeBorder(isChatDrawerOpen ? QMXTheme.spaceVeins.opacity(0.55) : QMXTheme.hairline, lineWidth: 0.75)
                )
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 16)
        .frame(height: QMXTheme.topbarHeight)
    }

    // MARK: Spatial Canvas Stage

    private var canvasStage: some View {
        GeometryReader { geo in
            ZStack(alignment: .bottom) {
                // Blueprint dot-grid background with subtle cyan & violet ambient glows
                canvasBackground(size: geo.size)
                    .contentShape(Rectangle())
                    .onContinuousHover(coordinateSpace: .local) { phase in
                        if case .active(let loc) = phase {
                            lastCanvasCursorPoint = screenToCanvas(loc)
                        }
                    }
                    .gesture(
                        DragGesture(minimumDistance: 4)
                            .onChanged { value in
                                panOffset = CGSize(
                                    width: lastPanOffset.width + value.translation.width,
                                    height: lastPanOffset.height + value.translation.height
                                )
                            }
                            .onEnded { _ in
                                lastPanOffset = panOffset
                            }
                    )
                    .simultaneousGesture(
                        MagnificationGesture()
                            .onChanged { mag in
                                zoomScale = min(1.8, max(0.55, mag))
                            }
                    )
                    .onTapGesture {
                        focusedNodeID = nil
                    }
                    .contextMenu {
                        blankCanvasContextMenu
                    }

                // Transformed spatial world layer (edges + nodes)
                ZStack(alignment: .topLeading) {
                    edgesCanvasLayer
                        .allowsHitTesting(false)

                    // Root Node
                    rootNodeCard
                        .frame(width: layout.rootFrame.width, height: layout.rootFrame.height)
                        .position(x: layout.rootFrame.midX, y: layout.rootFrame.midY)

                    // Branches, Leaves, Synths & Floats
                    ForEach(visibleNodes) { node in
                        if let rect = layout.nodeFrames[node.id] {
                            nodeCardView(node, frame: rect)
                                .frame(width: rect.width, height: rect.height)
                                .position(x: rect.midX, y: rect.midY)
                        }
                    }
                }
                .frame(
                    width: max(geo.size.width * 2, layout.contentBounds.maxX + 400),
                    height: max(geo.size.height * 2, layout.contentBounds.maxY + 400),
                    alignment: .topLeading
                )
                .scaleEffect(zoomScale, anchor: .topLeading)
                .offset(panOffset)

                // Empty branch onboarding hint when user creates a brand-new blank vein
                if map.branches.isEmpty && map.floats.isEmpty {
                    emptyCanvasHintBanner
                        .padding(.bottom, 26)
                }

                // On-demand Multi-Select Floating Action Bar (Section 4.2)
                if isMultiSelectMode {
                    multiSelectActionBar
                        .padding(.bottom, 22)
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            .clipped()
        }
    }

    private var visibleNodes: [VeinNode] {
        let collapsedBranchIDs = Set(map.branches.filter(\.collapsed).map(\.id))
        return map.nodes.filter { node in
            if node.nodeRole == .leaf, let pid = node.parentId, collapsedBranchIDs.contains(pid) {
                return false
            }
            return true
        }
    }

    private func screenToCanvas(_ point: CGPoint) -> CGPoint {
        CGPoint(
            x: (point.x - panOffset.width) / max(zoomScale, 0.1),
            y: (point.y - panOffset.height) / max(zoomScale, 0.1)
        )
    }

    private func canvasBackground(size: CGSize) -> some View {
        Canvas { ctx, sz in
            ctx.fill(Path(CGRect(origin: .zero, size: sz)), with: .color(QMXTheme.surface))

            // Subtle ambient radial glows (cyan top-left, violet top-right)
            let glow1 = CGRect(x: -sz.width * 0.1, y: -sz.height * 0.25, width: sz.width * 0.75, height: sz.height * 0.65)
            ctx.fill(
                Path(ellipseIn: glow1),
                with: .radialGradient(
                    Gradient(colors: [QMXTheme.spaceVeins.opacity(0.08), .clear]),
                    center: CGPoint(x: glow1.midX, y: glow1.midY),
                    startRadius: 10,
                    endRadius: glow1.width * 0.55
                )
            )

            let glow2 = CGRect(x: sz.width * 0.45, y: -sz.height * 0.15, width: sz.width * 0.65, height: sz.height * 0.6)
            ctx.fill(
                Path(ellipseIn: glow2),
                with: .radialGradient(
                    Gradient(colors: [QMXTheme.spaceConversations.opacity(0.06), .clear]),
                    center: CGPoint(x: glow2.midX, y: glow2.midY),
                    startRadius: 10,
                    endRadius: glow2.width * 0.5
                )
            )

            // Crisp architectural blueprint dot grid
            let step = max(18, 32 * zoomScale)
            let offsetX = panOffset.width.truncatingRemainder(dividingBy: step)
            let offsetY = panOffset.height.truncatingRemainder(dividingBy: step)
            let dotColor = QMXTheme.textTertiary.opacity(0.15)
            var x = offsetX
            while x < sz.width {
                var y = offsetY
                while y < sz.height {
                    ctx.fill(Path(ellipseIn: CGRect(x: x, y: y, width: 1.5, height: 1.5)), with: .color(dotColor))
                    y += step
                }
                x += step
            }
        }
    }

    // MARK: Bezier Edges Layer

    private var edgesCanvasLayer: some View {
        Canvas { ctx, _ in
            let currentLayout = layout
            let rootRight = CGPoint(x: currentLayout.rootFrame.maxX, y: currentLayout.rootFrame.midY)

            // 1. Root -> Branch curves
            for branch in map.branches {
                guard let bRect = currentLayout.nodeFrames[branch.id] else { continue }
                let bLeft = CGPoint(x: bRect.minX, y: bRect.midY)
                let isHighlight = focusedNodeID == branch.id || focusedNodeID == VeinCanvasLayout.rootNodeID
                strokeBezier(
                    &ctx,
                    from: rootRight,
                    to: bLeft,
                    color: isHighlight ? branch.accent.color.opacity(0.85) : branch.accent.color.opacity(0.42),
                    lineWidth: isHighlight ? 2.2 : 1.5,
                    dashed: false
                )

                // 2. Branch -> Visible Leaf curves
                if !branch.collapsed {
                    let bRight = CGPoint(x: bRect.maxX, y: bRect.midY)
                    for leaf in map.leaves(forBranch: branch.id) {
                        guard let lRect = currentLayout.nodeFrames[leaf.id] else { continue }
                        let lLeft = CGPoint(x: lRect.minX, y: lRect.midY)
                        let leafHi = focusedNodeID == leaf.id || focusedNodeID == branch.id
                        strokeBezier(
                            &ctx,
                            from: bRight,
                            to: lLeft,
                            color: leafHi ? branch.accent.color.opacity(0.82) : QMXTheme.textTertiary.opacity(0.28),
                            lineWidth: leafHi ? 2.0 : 1.3,
                            dashed: false
                        )
                    }
                }
            }

            // 3. Explicit VeinEdges (synth_link purple dashed, float_link cyan dashed)
            for edge in map.edges {
                guard let sRect = currentLayout.nodeFrames[edge.sourceNodeId],
                      let tRect = currentLayout.nodeFrames[edge.targetNodeId] else {
                    continue
                }
                let (fromPt, toPt) = smartEdgeAnchors(from: sRect, to: tRect)
                let isSynth = edge.edgeType == .synthLink
                let edgeColor = isSynth
                    ? QMXTheme.spaceConversations.opacity(0.76)
                    : QMXTheme.spaceVeins.opacity(0.76)
                strokeBezier(
                    &ctx,
                    from: fromPt,
                    to: toPt,
                    color: edgeColor,
                    lineWidth: 1.75,
                    dashed: true
                )
            }

            // 4. Live drag-to-connect Bezier preview line
            if let srcID = connectingSourceID, let sRect = currentLayout.nodeFrames[srcID] {
                let startPt = connectingCurrentPoint.x >= sRect.midX
                    ? CGPoint(x: sRect.maxX, y: sRect.midY)
                    : CGPoint(x: sRect.minX, y: sRect.midY)
                strokeBezier(
                    &ctx,
                    from: startPt,
                    to: connectingCurrentPoint,
                    color: QMXTheme.spaceVeins,
                    lineWidth: 2.2,
                    dashed: true
                )
            }
        }
    }

    private func smartEdgeAnchors(from a: CGRect, to b: CGRect) -> (CGPoint, CGPoint) {
        if b.midX >= a.midX {
            return (CGPoint(x: a.maxX, y: a.midY), CGPoint(x: b.minX, y: b.midY))
        } else {
            return (CGPoint(x: a.minX, y: a.midY), CGPoint(x: b.maxX, y: b.midY))
        }
    }

    private func strokeBezier(
        _ ctx: inout GraphicsContext,
        from p0: CGPoint,
        to p1: CGPoint,
        color: Color,
        lineWidth: CGFloat,
        dashed: Bool
    ) {
        let dx = max(36, abs(p1.x - p0.x) * 0.48)
        let dir: CGFloat = p1.x >= p0.x ? 1 : -1
        var path = Path()
        path.move(to: p0)
        path.addCurve(
            to: p1,
            control1: CGPoint(x: p0.x + dx * dir, y: p0.y),
            control2: CGPoint(x: p1.x - dx * dir, y: p1.y)
        )
        let style = dashed
            ? StrokeStyle(lineWidth: lineWidth, lineCap: .round, dash: [6, 4])
            : StrokeStyle(lineWidth: lineWidth, lineCap: .round)
        ctx.stroke(path, with: .color(color), style: style)
    }

    // MARK: Root Node Card

    private var rootNodeCard: some View {
        let isFocused = focusedNodeID == VeinCanvasLayout.rootNodeID
        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Image(systemName: "point.3.connected.trianglepath.dotted")
                    .font(QMXTypography.caption)
                    .foregroundStyle(map.accent.color)
                Text("脉络根节点")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(map.accent.color)
                Spacer()
                Text("\(map.branches.count) 分支")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            Text(map.title)
                .font(QMXTypography.cardTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)

            if !map.desc.isEmpty {
                Text(map.desc)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(2)
            }

            if map.hasNote {
                noteMicroBadge(map.note)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous)
                .strokeBorder(
                    LinearGradient(
                        colors: [map.accent.color, QMXTheme.spaceConversations.opacity(0.75)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: isFocused ? 2.0 : 1.35
                )
        )
        .shadow(color: map.accent.color.opacity(isFocused ? 0.24 : 0.12), radius: isFocused ? 14 : 8, y: 3)
        .contentShape(RoundedRectangle(cornerRadius: QMXTheme.commandRadius, style: .continuous))
        .onTapGesture(count: 2) {
            onOpenEditor(.editRoot(map))
        }
        .onTapGesture {
            focusedNodeID = VeinCanvasLayout.rootNodeID
        }
        .contextMenu {
            Button("✎ 编辑根节点与备注…") {
                onOpenEditor(.editRoot(map))
            }
            Button("＋ 添加下级分支节点") {
                onOpenEditor(.createBranch)
            }
            Divider()
            Button("✦ 围绕此脉络展开对话") {
                openChatWithRoot()
            }
        }
    }

    // MARK: Node Card Dispatcher

    @ViewBuilder
    private func nodeCardView(_ node: VeinNode, frame: CGRect) -> some View {
        let isSelected = selectedNodeIDs.contains(node.id)
        let isFocused = focusedNodeID == node.id
        let isHovered = hoveredNodeID == node.id
        let isConnectTarget = connectingHoverTargetID == node.id

        ZStack {
            Group {
                switch node.nodeRole {
                case .branch:
                    branchCardBody(node)
                case .leaf:
                    leafCardBody(node)
                case .synth:
                    synthCardBody(node)
                case .float:
                    floatCardBody(node)
                }
            }
            .padding(11)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(nodeCardBackground(node, isSelected: isSelected, isHovered: isHovered))
            .overlay(nodeCardBorder(node, isSelected: isSelected, isFocused: isFocused, isConnectTarget: isConnectTarget))
            .shadow(
                color: (isConnectTarget ? QMXTheme.spaceVeins : QMXTheme.cardShadow).opacity(isFocused || isConnectTarget ? 0.45 : 0.22),
                radius: isFocused || isConnectTarget ? 10 : 4,
                y: 2
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
            .onHover { inside in
                hoveredNodeID = inside ? node.id : (hoveredNodeID == node.id ? nil : hoveredNodeID)
            }
            .onTapGesture(count: 2) {
                onOpenEditor(.editNode(node))
            }
            .onTapGesture {
                handleNodeClick(node)
            }
            .simultaneousGesture(
                node.nodeRole == .float ? floatDragGesture(for: node, frame: frame) : nil
            )
            .contextMenu {
                nodeContextMenu(for: node)
            }

            // On-demand Multi-Select checkbox overlay (hidden by default!)
            if isMultiSelectMode {
                VStack {
                    HStack {
                        Spacer()
                        Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                            .font(QMXTypography.body)
                            .foregroundStyle(isSelected ? QMXTheme.spaceVeins : QMXTheme.textTertiary)
                            .background(Circle().fill(QMXTheme.surface).padding(2))
                    }
                    Spacer()
                }
                .padding(7)
                .allowsHitTesting(false)
            }

            // Hover Connector Ports (Obsidian Canvas / Miro drag-to-connect)
            if isHovered || connectingSourceID == node.id {
                connectorPortsOverlay(for: node, frame: frame)
            }
        }
    }

    private func branchCardBody(_ node: VeinNode) -> some View {
        let leafCount = map.leaves(forBranch: node.id).count
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Circle()
                    .fill(node.accent.color)
                    .frame(width: 7, height: 7)
                if !node.tag.isEmpty {
                    Text(node.tag)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(node.accent.color)
                        .padding(.horizontal, 6)
                        .frame(height: 17)
                        .background(Capsule().fill(node.accent.softFill))
                }
                Spacer(minLength: 4)
                // Dedicated collapse/expand button (does not trigger double-click editor!)
                Button {
                    Task {
                        await store.updateNode(
                            mapId: map.id,
                            nodeId: node.id,
                            fields: ["collapsed": !node.collapsed],
                            silent: true
                        )
                    }
                } label: {
                    HStack(spacing: 3) {
                        Text("\(leafCount)")
                            .font(QMXTypography.monoLabel)
                        Image(systemName: node.collapsed ? "chevron.right" : "chevron.down")
                            .font(QMXTypography.monoLabel)
                    }
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 6)
                    .frame(height: 20)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .fill(QMXTheme.surfaceMuted.opacity(0.65))
                    )
                }
                .buttonStyle(.plain)
                .help(node.collapsed ? "展开下级子节点" : "折叠下级子节点")
            }

            Text(node.title)
                .font(QMXTypography.body.weight(.medium))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)

            if node.hasContent || node.hasNote {
                nodeMicroBadges(node)
            }
        }
    }

    private func leafCardBody(_ node: VeinNode) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 7) {
                Image(systemName: node.kind.icon)
                    .font(QMXTypography.caption)
                    .foregroundStyle(node.kind.accentColor)
                    .frame(width: 20, height: 20)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .fill(node.kind.accentColor.opacity(0.15))
                    )
                Text(node.title)
                    .font(QMXTypography.body.weight(.medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: 2)
                Text(node.kind.label)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            if !node.sub.isEmpty {
                Text(node.sub)
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
            }

            if node.hasContent || node.hasNote {
                nodeMicroBadges(node)
            }
        }
    }

    private func synthCardBody(_ node: VeinNode) -> some View {
        let incomingEdges = map.edges.filter { $0.targetNodeId == node.id || $0.sourceNodeId == node.id }
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceConversations)
                Text("跨分支组合")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.spaceConversations)
                Spacer()
                Text("\(incomingEdges.count) 关联")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            Text(node.title)
                .font(QMXTypography.body.weight(.medium))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)

            if node.hasContent || node.hasNote {
                nodeMicroBadges(node)
            }
        }
    }

    private func floatCardBody(_ node: VeinNode) -> some View {
        let linkedEdges = map.edges.filter { $0.sourceNodeId == node.id || $0.targetNodeId == node.id }
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "circle.dashed")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Text("自由空白节点")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Spacer()
                Image(systemName: "arrow.up.and.down.and.arrow.left.and.right")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .help("按住卡片可自由拖拽位置")
            }

            Text(node.title)
                .font(QMXTypography.body.weight(.medium))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(2)

            if !linkedEdges.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) {
                        ForEach(linkedEdges) { edge in
                            let otherID = edge.sourceNodeId == node.id ? edge.targetNodeId : edge.sourceNodeId
                            if let other = nodesById[otherID] {
                                HStack(spacing: 3) {
                                    Text(other.title)
                                        .font(QMXTypography.monoLabel)
                                        .foregroundStyle(QMXTheme.spaceVeins)
                                        .lineLimit(1)
                                    Button {
                                        Task { await store.deleteEdge(mapId: map.id, edgeId: edge.id) }
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(QMXTypography.monoLabel)
                                            .foregroundStyle(QMXTheme.textTertiary)
                                    }
                                    .buttonStyle(.plain)
                                    .help("解除与「\(other.title)」的关联")
                                }
                                .padding(.horizontal, 6)
                                .frame(height: 18)
                                .background(
                                    Capsule().fill(QMXTheme.spaceVeins.opacity(0.14))
                                )
                            }
                        }
                    }
                }
            }

            if node.hasContent || node.hasNote {
                nodeMicroBadges(node)
            }
        }
    }

    private func nodeMicroBadges(_ node: VeinNode) -> some View {
        HStack(spacing: 6) {
            if node.hasContent {
                Text("¶ 正文")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .padding(.horizontal, 6)
                    .frame(height: 18)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                            .fill(QMXTheme.surfaceMuted.opacity(0.75))
                    )
                    .help(node.content)
            }
            if node.hasNote {
                noteMicroBadge(node.note)
            }
            Spacer(minLength: 0)
        }
    }

    private func noteMicroBadge(_ text: String) -> some View {
        HStack(spacing: 3) {
            Image(systemName: "text.bubble.fill")
                .font(QMXTypography.monoLabel)
            Text(text)
                .font(QMXTypography.monoLabel)
                .lineLimit(1)
        }
        .foregroundStyle(QMXTheme.spaceToday)
        .padding(.horizontal, 6)
        .frame(height: 18)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                .fill(QMXTheme.spaceToday.opacity(0.13))
        )
        .help(text)
    }

    @ViewBuilder
    private func nodeCardBackground(_ node: VeinNode, isSelected: Bool, isHovered: Bool) -> some View {
        let shape = RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
        if isSelected {
            shape.fill(QMXTheme.spaceVeins.opacity(0.16))
        } else {
            switch node.nodeRole {
            case .synth:
                shape.fill(QMXTheme.spaceConversations.opacity(isHovered ? 0.16 : 0.10))
            case .float:
                shape.fill(QMXTheme.cardSurface.opacity(isHovered ? 0.96 : 0.84))
            case .leaf where node.kind == .folder:
                shape.fill(QMXTheme.spaceToday.opacity(isHovered ? 0.14 : 0.09))
            case .leaf where !node.kind.isWorkspaceResource:
                shape.fill(QMXTheme.spaceVeins.opacity(isHovered ? 0.13 : 0.08))
            default:
                shape.fill(isHovered ? QMXTheme.cardSurfaceHover : QMXTheme.cardSurface)
            }
        }
    }

    @ViewBuilder
    private func nodeCardBorder(
        _ node: VeinNode,
        isSelected: Bool,
        isFocused: Bool,
        isConnectTarget: Bool
    ) -> some View {
        let shape = RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
        if isConnectTarget {
            shape.strokeBorder(QMXTheme.spaceVeins, lineWidth: 2.2)
        } else if isSelected {
            shape.strokeBorder(QMXTheme.spaceVeins, lineWidth: 1.8)
        } else if node.nodeRole == .float {
            shape.strokeBorder(
                QMXTheme.spaceVeins.opacity(isFocused ? 0.85 : 0.55),
                style: StrokeStyle(lineWidth: isFocused ? 1.6 : 1.2, dash: [5, 4])
            )
        } else if node.nodeRole == .synth {
            shape.strokeBorder(
                QMXTheme.spaceConversations.opacity(isFocused ? 0.85 : 0.5),
                lineWidth: isFocused ? 1.6 : 1.15
            )
        } else if node.nodeRole == .leaf && node.kind == .folder {
            shape.strokeBorder(
                QMXTheme.spaceToday.opacity(isFocused ? 0.78 : 0.42),
                lineWidth: isFocused ? 1.5 : 1.0
            )
        } else {
            shape.strokeBorder(
                isFocused ? node.accent.color.opacity(0.8) : QMXTheme.hairline,
                lineWidth: isFocused ? 1.5 : 0.85
            )
        }
    }

    // MARK: Connector Ports & Drag Gestures (Phase 2)

    private func connectorPortsOverlay(for node: VeinNode, frame: CGRect) -> some View {
        HStack {
            connectorPortDot(for: node, frame: frame, isRight: false)
                .offset(x: -5)
            Spacer()
            connectorPortDot(for: node, frame: frame, isRight: true)
                .offset(x: 5)
        }
    }

    private func connectorPortDot(for node: VeinNode, frame: CGRect, isRight: Bool) -> some View {
        Circle()
            .fill(QMXTheme.spaceVeins)
            .frame(width: 10, height: 10)
            .overlay(Circle().strokeBorder(QMXTheme.surface, lineWidth: 1.5))
            .shadow(color: QMXTheme.spaceVeins.opacity(0.45), radius: 3)
            .help("按住并拖拽到另一节点以建立连线")
            .gesture(
                DragGesture(minimumDistance: 2)
                    .onChanged { value in
                        connectingSourceID = node.id
                        let anchorX = isRight ? frame.maxX : frame.minX
                        let anchorY = frame.midY
                        let pt = CGPoint(
                            x: anchorX + value.translation.width,
                            y: anchorY + value.translation.height
                        )
                        connectingCurrentPoint = pt
                        connectingHoverTargetID = hitTestNodeID(at: pt, excluding: node.id)
                    }
                    .onEnded { value in
                        let anchorX = isRight ? frame.maxX : frame.minX
                        let anchorY = frame.midY
                        let pt = CGPoint(
                            x: anchorX + value.translation.width,
                            y: anchorY + value.translation.height
                        )
                        if let targetID = hitTestNodeID(at: pt, excluding: node.id) {
                            let edgeType: VeinEdgeType = (node.nodeRole == .synth || nodesById[targetID]?.nodeRole == .synth)
                                ? .synthLink
                                : .floatLink
                            Task {
                                await store.linkNodes(
                                    mapId: map.id,
                                    edgeType: edgeType,
                                    sourceNodeId: node.id,
                                    targetNodeId: targetID
                                )
                            }
                        }
                        connectingSourceID = nil
                        connectingHoverTargetID = nil
                    }
            )
    }

    private func hitTestNodeID(at point: CGPoint, excluding sourceID: String) -> String? {
        for (nid, rect) in layout.nodeFrames where nid != sourceID {
            if rect.insetBy(dx: -12, dy: -12).contains(point) {
                return nid
            }
        }
        return nil
    }

    private func floatDragGesture(for node: VeinNode, frame: CGRect) -> some Gesture {
        DragGesture(minimumDistance: 4)
            .onChanged { value in
                if floatDragStartOrigin == nil {
                    floatDragStartOrigin = frame.origin
                }
                guard let start = floatDragStartOrigin else { return }
                floatDragOverrides[node.id] = CGPoint(
                    x: start.x + value.translation.width,
                    y: start.y + value.translation.height
                )
            }
            .onEnded { _ in
                if let finalOrigin = floatDragOverrides[node.id] {
                    Task {
                        await store.updateNode(
                            mapId: map.id,
                            nodeId: node.id,
                            fields: ["pos_x": Double(finalOrigin.x), "pos_y": Double(finalOrigin.y)],
                            silent: true
                        )
                        floatDragOverrides.removeValue(forKey: node.id)
                    }
                }
                floatDragStartOrigin = nil
            }
    }

    // MARK: Strict Context Menus (Section 4.1)

    @ViewBuilder
    private func nodeContextMenu(for node: VeinNode) -> some View {
        switch node.nodeRole {
        case .branch:
            Button("✎ 编辑分支内容与备注…") {
                onOpenEditor(.editNode(node))
            }
            Button("📎 引用工作区资源到此分支…") {
                onOpenResourcePicker(node)
            }
            Button("＋ 在此分支下新建内容 / 需求节点…") {
                onOpenEditor(.createContentLeaf(parentBranchID: node.id, parentBranchTitle: node.title))
            }
            floatLinkMenuItems(for: node)
            Divider()
            Button("✦ 围绕此分支展开对话") {
                openChatWithNodes([node])
            }
            Button(isMultiSelectMode && selectedNodeIDs.contains(node.id) ? "☐ 取消多选此节点" : "☑ 选中并进入多选模式") {
                toggleMultiSelect(node.id)
            }
            Divider()
            Button("✕ 删除此分支及子节点", role: .destructive) {
                Task { await store.deleteNode(mapId: map.id, nodeId: node.id) }
            }

        case .leaf:
            Button("✎ 编辑节点内容与备注…") {
                onOpenEditor(.editNode(node))
            }
            floatLinkMenuItems(for: node)
            Divider()
            Button("✦ 围绕此节点展开对话") {
                openChatWithNodes([node])
            }
            Button(isMultiSelectMode && selectedNodeIDs.contains(node.id) ? "☐ 取消多选此节点" : "☑ 选中并进入多选模式") {
                toggleMultiSelect(node.id)
            }
            Divider()
            Button("✕ 从脉络移除此节点", role: .destructive) {
                Task { await store.deleteNode(mapId: map.id, nodeId: node.id) }
            }

        case .synth:
            Button("✎ 编辑节点内容与备注…") {
                onOpenEditor(.editNode(node))
            }
            floatLinkMenuItems(for: node)
            Divider()
            Button("✦ 围绕此节点展开对话") {
                openChatWithNodes([node])
            }
            Button(isMultiSelectMode && selectedNodeIDs.contains(node.id) ? "☐ 取消多选此节点" : "☑ 选中并进入多选模式") {
                toggleMultiSelect(node.id)
            }
            Divider()
            Button("✕ 删除此组合节点", role: .destructive) {
                Task { await store.deleteNode(mapId: map.id, nodeId: node.id) }
            }

        case .float:
            let hasEdges = map.edges.contains { $0.sourceNodeId == node.id || $0.targetNodeId == node.id }
            Button("✎ 编辑节点内容与备注…") {
                onOpenEditor(.editNode(node))
            }
            Divider()
            Button("✦ 围绕此节点展开对话") {
                openChatWithNodes([node])
            }
            Button(isMultiSelectMode && selectedNodeIDs.contains(node.id) ? "☐ 取消多选此节点" : "☑ 选中并进入多选模式") {
                toggleMultiSelect(node.id)
            }
            if hasEdges {
                Button("⊘ 清空此节点的全部连线") {
                    Task { await store.clearNodeEdges(mapId: map.id, nodeId: node.id) }
                }
            }
            Divider()
            Button("✕ 删除此空白节点", role: .destructive) {
                Task { await store.deleteNode(mapId: map.id, nodeId: node.id) }
            }
        }
    }

    @ViewBuilder
    private func floatLinkMenuItems(for node: VeinNode) -> some View {
        if !map.floats.isEmpty {
            Divider()
            ForEach(map.floats) { flt in
                let existingEdge = map.edges.first {
                    ($0.sourceNodeId == node.id && $0.targetNodeId == flt.id)
                        || ($0.sourceNodeId == flt.id && $0.targetNodeId == node.id)
                }
                if let edge = existingEdge {
                    Button("⊘ 取消关联空白节点「\(flt.title)」") {
                        Task { await store.deleteEdge(mapId: map.id, edgeId: edge.id) }
                    }
                } else {
                    Button("☍ 关联到空白节点「\(flt.title)」") {
                        Task {
                            await store.linkNodes(
                                mapId: map.id,
                                edgeType: .floatLink,
                                sourceNodeId: node.id,
                                targetNodeId: flt.id
                            )
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var blankCanvasContextMenu: some View {
        Button("◌ 在此处创建空白节点") {
            let pt = lastCanvasCursorPoint
            Task {
                await store.createFloatNode(
                    mapId: map.id,
                    title: "空白节点",
                    posX: Double(max(60, pt.x - 110)),
                    posY: Double(max(60, pt.y - 42))
                )
            }
        }
        Button(isMultiSelectMode ? "☑ 退出多选模式 (Esc)" : "☑ 进入多选模式 (⌘+单击)") {
            if isMultiSelectMode {
                exitMultiSelect()
            } else {
                isMultiSelectMode = true
            }
        }
        Divider()
        Button(allBranchesCollapsed ? "⊞ 展开全部分支" : "⊟ 折叠全部分支") {
            Task {
                await store.setAllBranchesCollapsed(mapId: map.id, collapsed: !allBranchesCollapsed)
            }
        }
        .disabled(map.branches.isEmpty)
        Button("◎ 重置画布视角") {
            resetViewport()
        }
        Button(isChatDrawerOpen ? "✦ 收起对话栏" : "✦ 打开对话栏") {
            withAnimation(.easeOut(duration: 0.18)) {
                isChatDrawerOpen.toggle()
            }
        }
        Divider()
        Button("‹ 返回脉络库") {
            onBackToLibrary()
        }
    }

    // MARK: Multi-Select Helpers & Floating Bar

    private func handleNodeClick(_ node: VeinNode) {
        let flags = NSEvent.modifierFlags
        let multiModifier = flags.contains(.command) || flags.contains(.shift)
        if multiModifier || isMultiSelectMode {
            isMultiSelectMode = true
            if selectedNodeIDs.contains(node.id) {
                selectedNodeIDs.remove(node.id)
            } else {
                selectedNodeIDs.insert(node.id)
            }
        } else {
            focusedNodeID = node.id
        }
    }

    private func toggleMultiSelect(_ nodeID: String) {
        isMultiSelectMode = true
        if selectedNodeIDs.contains(nodeID) {
            selectedNodeIDs.remove(nodeID)
        } else {
            selectedNodeIDs.insert(nodeID)
        }
    }

    private func exitMultiSelect() {
        withAnimation(.easeOut(duration: 0.15)) {
            isMultiSelectMode = false
            selectedNodeIDs.removeAll()
        }
    }

    private var multiSelectActionBar: some View {
        let selectedNodes = map.nodes.filter { selectedNodeIDs.contains($0.id) }
        return HStack(spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: "checkmark.circle.fill")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Text("已选 \(selectedNodes.count) 项")
                    .font(QMXTypography.body.weight(.medium))
                    .foregroundStyle(QMXTheme.textPrimary)
            }

            Divider().frame(height: 16).opacity(0.5)

            Button {
                onOpenEditor(
                    .createSynth(
                        sourceNodeIDs: selectedNodes.map(\.id),
                        sourceTitles: selectedNodes.map(\.title)
                    )
                )
                exitMultiSelect()
            } label: {
                Label("组合为跨分支节点", systemImage: "sparkles")
            }
            .buttonStyle(.qmxProminent)
            .disabled(selectedNodes.count < 2)

            Button {
                openChatWithNodes(selectedNodes)
                exitMultiSelect()
            } label: {
                Label("带着已选节点提问", systemImage: "bubble.left.and.bubble.right")
            }
            .buttonStyle(.qmxSecondary)
            .disabled(selectedNodes.isEmpty)

            Button("退出多选") {
                exitMultiSelect()
            }
            .buttonStyle(.qmxSecondary)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(QMXTheme.spaceVeins.opacity(0.45), lineWidth: 1)
        )
        .shadow(color: QMXTheme.cardShadow.opacity(0.6), radius: 14, y: 4)
    }

    private var emptyCanvasHintBanner: some View {
        HStack(spacing: 10) {
            Image(systemName: "cursorarrow.click.2")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.spaceVeins)
            Text("右键根节点添加分支，然后挂载工作区文件夹、活文档、智能表或需求要点。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
            Button("＋ 添加首个分支") {
                onOpenEditor(.createBranch)
            }
            .buttonStyle(.qmxProminent)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.surface)
        )
        .overlay(
            Capsule(style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
        .shadow(color: QMXTheme.cardShadow.opacity(0.4), radius: 10, y: 3)
    }

    // MARK: Right Collapsible Chat Drawer (Phase 3 - QMXChatComposer)

    private var veinChatDrawer: some View {
        VStack(spacing: 0) {
            // Drawer Header
            HStack(spacing: 8) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Text("脉络对话")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                if !drawerTurnIDs.isEmpty {
                    Button("清空") {
                        drawerTurnIDs.removeAll()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Button {
                    withAnimation(.easeOut(duration: 0.18)) {
                        isChatDrawerOpen = false
                    }
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
            }
            .padding(.horizontal, 14)
            .frame(height: 44)

            Divider().opacity(0.45)

            // Messages Stream or Quick Prompts
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        if drawerMessages.isEmpty {
                            veinDrawerEmptyPrompts
                        } else {
                            ForEach(drawerMessages) { msg in
                                veinDrawerMessageBubble(msg)
                                    .id(msg.id)
                            }
                        }
                    }
                    .padding(14)
                }
                .onChange(of: drawerMessages.last?.text) { _ in
                    if let last = drawerMessages.last {
                        proxy.scrollTo(last.id, anchor: .bottom)
                    }
                }
            }

            Divider().opacity(0.45)

            // Unified QMXChatComposer with @node chips
            QMXChatComposer(
                brainClient: brainClient,
                text: $chatInputText,
                attachments: $chatAttachments,
                contextRefs: $chatContextRefs,
                selectedSkillIDs: $chatSelectedSkillIDs,
                placeholder: "围绕脉络提问；@ 引用资料，/ 使用技能…",
                isBusy: brainClient.isGenerating,
                busyStatusText: brainClient.toolStatusText.isEmpty ? "正在分析并同步脉络…" : brainClient.toolStatusText,
                accessibilityIDPrefix: "qmx.veinChat",
                onSubmit: submitVeinChat,
                onCancel: {
                    brainClient.cancelActiveTurn(reason: "user_cancelled")
                }
            )
            .padding(12)
        }
        .background(QMXTheme.surface)
    }

    private var veinDrawerEmptyPrompts: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("可直接自然语言维护画布节点，或基于挂载的资源与备注深入问答。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)

            let prompts = [
                "梳理当前脉络中所有节点的备注与潜在风险",
                "帮我新增一个「行动与待办」分支并列出关键事项",
                "基于已有分支生成一条跨分支组合总结节点",
            ]
            ForEach(prompts, id: \.self) { prompt in
                Button {
                    chatInputText = prompt
                    submitVeinChat()
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "arrow.up.right.circle")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.spaceVeins)
                        Text(prompt)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .multilineTextAlignment(.leading)
                        Spacer()
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                            .fill(QMXTheme.surfaceMuted.opacity(0.45))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                    )
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func veinDrawerMessageBubble(_ msg: ChatEntry) -> some View {
        let isStreaming = !msg.isUser && brainClient.isGenerating && msg.turnId == brainClient.currentTurnId
        return QMXStandardChatMessageRow(
            entry: msg,
            isStreaming: isStreaming,
            modeIcon: "point.3.connected.trianglepath.dotted",
            modeLabel: "我",
            accentColor: QMXTheme.spaceVeins,
            busyStatusText: brainClient.toolStatusText.isEmpty ? "正在分析并同步脉络…" : brainClient.toolStatusText
        )
    }

    private func openChatWithRoot() {
        let rootRef = QuickEntryContextRef(
            kind: "vein",
            ref: map.id,
            title: map.title,
            subtitle: "脉络根节点",
            revision: nil,
            viewId: nil,
            mode: "explicit"
        )
        if !chatContextRefs.contains(where: { $0.id == rootRef.id }) {
            chatContextRefs.append(rootRef)
        }
        withAnimation(.easeOut(duration: 0.18)) {
            isChatDrawerOpen = true
        }
    }

    private func openChatWithNodes(_ nodes: [VeinNode]) {
        for node in nodes {
            let ref = QuickEntryContextRef(
                kind: "vein_node",
                ref: "\(map.id):\(node.id)",
                title: node.title,
                subtitle: node.nodeRole.badgeLabel,
                revision: nil,
                viewId: nil,
                mode: "explicit"
            )
            if !chatContextRefs.contains(where: { $0.id == ref.id }) && chatContextRefs.count < 8 {
                chatContextRefs.append(ref)
            }
        }
        withAnimation(.easeOut(duration: 0.18)) {
            isChatDrawerOpen = true
        }
    }

    private func submitVeinChat() {
        let trimmed = chatInputText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !chatAttachments.isEmpty || !chatSelectedSkillIDs.isEmpty else { return }

        // Always include the active Vein map ref so the model has full topology + map_id for mutate_vein_node
        var refsPayload = chatContextRefs.map(\.payload)
        let hasMapRef = chatContextRefs.contains { $0.kind == "vein" && $0.ref == map.id }
        if !hasMapRef {
            refsPayload.insert(
                [
                    "kind": "vein",
                    "ref": map.id,
                    "mode": "explicit",
                ],
                at: 0
            )
        }

        let stagedAttachments = chatAttachments
        let stagedSkills = chatSelectedSkillIDs
        chatInputText = ""
        chatAttachments.removeAll()
        chatSelectedSkillIDs = []

        let veinThreadId = ConversationThreadID.surfaceThreadID(
            surface: "vein",
            scopeID: map.id
        )
        if let turnId = brainClient.sendText(
            trimmed,
            attachments: stagedAttachments,
            contextRefs: refsPayload,
            skillIDs: stagedSkills,
            threadId: veinThreadId
        ) {
            drawerTurnIDs.append(turnId)
            pendingRefreshTurnID = turnId
        }
    }

    private func resetViewport() {
        withAnimation(.easeOut(duration: 0.18)) {
            panOffset = .zero
            lastPanOffset = .zero
            zoomScale = 1.0
        }
    }

    private func resetTransientStateForTabSwitch() {
        panOffset = .zero
        lastPanOffset = .zero
        zoomScale = 1.0
        focusedNodeID = nil
        isMultiSelectMode = false
        selectedNodeIDs.removeAll()
        floatDragOverrides.removeAll()
        connectingSourceID = nil
        connectingHoverTargetID = nil
        chatContextRefs.removeAll()
        chatSelectedSkillIDs = []
        drawerTurnIDs.removeAll()
    }
}
