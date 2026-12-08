import SwiftUI

struct VeinsCenterView: View {
    @ObservedObject var store: VeinsStore
    @ObservedObject var brainClient: BrainClient
    @Binding var externalActiveMapID: String?

    @State private var editorMode: VeinNodeEditorMode? = nil
    @State private var resourcePickerBranch: VeinNode? = nil
    @State private var hoveredTabID: String? = nil

    var body: some View {
        VStack(spacing: 0) {
            // Seamless Attached Browser-Style Multi-Tab Bar (Section 2.2)
            veinTabBar

            Divider().opacity(0.45)

            ZStack(alignment: .bottom) {
                if let activeID = store.activeTabID, let map = store.loadedMaps[activeID] ?? store.maps.first(where: { $0.id == activeID }) {
                    VeinCanvasView(
                        store: store,
                        brainClient: brainClient,
                        map: map,
                        onBackToLibrary: {
                            store.activeTabID = nil
                        },
                        onOpenEditor: { mode in
                            editorMode = mode
                        },
                        onOpenResourcePicker: { branch in
                            resourcePickerBranch = branch
                        }
                    )
                } else {
                    VeinsLibraryView(
                        store: store,
                        onOpenMap: { map in
                            Task { await store.openMap(id: map.id) }
                        },
                        onEditRoot: { map in
                            editorMode = .editRoot(map)
                        }
                    )
                }

                // Lightweight transient toast banner
                if let toast = store.statusToast, !toast.isEmpty {
                    HStack(spacing: 7) {
                        Image(systemName: "checkmark.circle.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.spaceVeins)
                        Text(toast)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textPrimary)
                    }
                    .padding(.horizontal, 14)
                    .frame(height: 30)
                    .background(
                        Capsule(style: .continuous)
                            .fill(QMXTheme.surface)
                    )
                    .overlay(
                        Capsule(style: .continuous)
                            .strokeBorder(QMXTheme.spaceVeins.opacity(0.4), lineWidth: 0.85)
                    )
                    .shadow(color: QMXTheme.cardShadow.opacity(0.45), radius: 10, y: 3)
                    .padding(.bottom, 18)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            .environment(\.qmxTopLeadingClearance, 0)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(QMXTheme.surface)
        .task {
            await store.loadMaps()
            if let extID = externalActiveMapID, !extID.isEmpty {
                await store.openMap(id: extID)
            }
        }
        .onChange(of: store.activeTabID) { newID in
            if externalActiveMapID != newID {
                externalActiveMapID = newID
            }
        }
        .onChange(of: externalActiveMapID) { newExt in
            if store.activeTabID != newExt {
                if let id = newExt, !id.isEmpty {
                    Task { await store.openMap(id: id) }
                } else {
                    store.activeTabID = nil
                }
            }
        }
        .sheet(item: $editorMode) { mode in
            let currentBranches = store.activeMap?.branches ?? []
            VeinNodeEditorSheet(mode: mode, branches: currentBranches) { result in
                handleEditorSave(mode: mode, result: result)
            }
        }
        .sheet(item: $resourcePickerBranch) { branch in
            if let mapId = store.activeMap?.id {
                VeinResourcePickerSheet(
                    brainClient: brainClient,
                    mapId: mapId,
                    targetBranch: branch
                ) { selected in
                    Task {
                        await store.mountResources(
                            mapId: mapId,
                            parentId: branch.id,
                            items: selected
                        )
                    }
                }
            }
        }
    }

    // MARK: Multi-Tab Bar

    private var veinTabBar: some View {
        let libraryActive = store.activeTabID == nil
        let libraryHovered = hoveredTabID == "__library__"

        return HStack(alignment: .bottom, spacing: 4) {
            // Fixed First Tab: ☍ 脉络库 (pinned outside ScrollView so tabs never scroll under traffic lights)
            Button {
                store.activeTabID = nil
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "point.3.connected.trianglepath.dotted")
                        .font(QMXTypography.caption)
                        .foregroundStyle(libraryActive ? QMXTheme.spaceVeins : QMXTheme.textSecondary)
                    Text("脉络库")
                        .font(QMXTypography.body)
                        .fontWeight(libraryActive ? .semibold : .regular)
                        .foregroundStyle(libraryActive ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                }
                .padding(.horizontal, 12)
                .frame(height: libraryActive ? 34 : 28)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                        .fill(libraryActive ? QMXTheme.surface : (libraryHovered ? QMXTheme.tabHoverFill : .clear))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                        .strokeBorder(libraryActive ? QMXTheme.hairline : .clear, lineWidth: 0.75)
                )
            }
            .buttonStyle(.plain)
            .padding(.bottom, libraryActive ? 0 : 4)
            .onHover { inside in
                hoveredTabID = inside ? "__library__" : (hoveredTabID == "__library__" ? nil : hoveredTabID)
            }
            .qmxTopBarLeadingClearance(base: 12)

            if !store.openTabIDs.isEmpty {
                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(width: 1, height: 15)
                    .padding(.bottom, 10)
                    .padding(.horizontal, 2)
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .bottom, spacing: 4) {
                    // Dynamic Open Vein Canvas Tabs
                    ForEach(store.openTabIDs, id: \.self) { tabID in
                        let isActive = store.activeTabID == tabID
                        let isHovered = hoveredTabID == tabID
                        let mapObj = store.loadedMaps[tabID] ?? store.maps.first(where: { $0.id == tabID })
                        let title = mapObj?.title ?? "脉络"
                        let accent = mapObj?.accent.color ?? QMXTheme.spaceVeins

                        HStack(spacing: 6) {
                            Button {
                                Task { await store.openMap(id: tabID) }
                            } label: {
                                HStack(spacing: 6) {
                                    Circle()
                                        .fill(accent)
                                        .frame(width: 6.5, height: 6.5)
                                    Text(title)
                                        .font(QMXTypography.body)
                                        .fontWeight(isActive ? .semibold : .regular)
                                        .foregroundStyle(isActive ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                        .lineLimit(1)
                                        .frame(maxWidth: 168, alignment: .leading)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)

                            Button {
                                store.closeTab(id: tabID)
                            } label: {
                                Image(systemName: "xmark")
                                    .font(QMXTypography.monoLabel)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .frame(width: 16, height: 16)
                                    .background(Circle().fill(isHovered ? QMXTheme.tabHoverFill : .clear))
                            }
                            .buttonStyle(.plain)
                            .opacity(isActive || isHovered ? 0.9 : 0)
                            .help("关闭此脉络标签页")
                        }
                        .padding(.leading, 11)
                        .padding(.trailing, 7)
                        .frame(height: isActive ? 34 : 28)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .fill(isActive ? QMXTheme.surface : (isHovered ? QMXTheme.tabHoverFill : .clear))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .strokeBorder(isActive ? QMXTheme.hairline : .clear, lineWidth: 0.75)
                        )
                        .padding(.bottom, isActive ? 0 : 4)
                        .onHover { inside in
                            hoveredTabID = inside ? tabID : (hoveredTabID == tabID ? nil : hoveredTabID)
                        }
                    }
                }
                .padding(.trailing, 12)
                .frame(height: QMXTheme.topbarHeight, alignment: .bottom)
            }
            .frame(height: QMXTheme.topbarHeight)
            .clipped()
        }
        .frame(height: QMXTheme.topbarHeight, alignment: .bottom)
        .background(QMXTheme.floatingSidebarFill)
    }

    // MARK: Editor Save Handler

    private func handleEditorSave(mode: VeinNodeEditorMode, result: VeinNodeEditorResult) {
        switch mode {
        case .editRoot(let map):
            Task {
                await store.updateMap(
                    id: map.id,
                    fields: [
                        "title": result.title,
                        "desc": result.desc,
                        "note": result.note,
                        "accent": result.accent.rawValue,
                        "status": result.status.rawValue,
                    ]
                )
            }

        case .editNode(let node):
            var fields: [String: Any] = [
                "title": result.title,
                "content": result.content,
                "note": result.note,
            ]
            if node.nodeRole == .branch {
                fields["tag"] = result.tag
                fields["accent"] = result.accent.rawValue
            } else if node.nodeRole == .leaf {
                if node.resourceRef == nil {
                    fields["kind"] = result.kind.rawValue
                }
                if let pid = result.parentId, !pid.isEmpty {
                    fields["parent_id"] = pid
                }
            }
            Task {
                await store.updateNode(mapId: node.mapId, nodeId: node.id, fields: fields)
            }

        case .createBranch:
            guard let mapId = store.activeMap?.id else { return }
            Task {
                await store.createBranch(
                    mapId: mapId,
                    title: result.title,
                    tag: result.tag,
                    accent: result.accent,
                    content: result.content,
                    note: result.note
                )
            }

        case .createContentLeaf(let defaultBranchID, _):
            guard let mapId = store.activeMap?.id else { return }
            let targetBranch = result.parentId ?? defaultBranchID
            Task {
                await store.createLeaf(
                    mapId: mapId,
                    parentId: targetBranch,
                    kind: result.kind,
                    title: result.title,
                    sub: result.kind == .req ? "需求内容" : "想法 / 要点",
                    content: result.content,
                    note: result.note
                )
            }

        case .createSynth(let sourceIDs, _):
            guard let mapId = store.activeMap?.id else { return }
            Task {
                await store.createSynthNode(
                    mapId: mapId,
                    title: result.title,
                    content: result.content,
                    note: result.note,
                    sourceNodeIDs: sourceIDs
                )
            }
        }
    }
}
