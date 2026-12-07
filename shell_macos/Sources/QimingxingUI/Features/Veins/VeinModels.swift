import AppKit
import Foundation
import SwiftUI

// MARK: - Core Enums

enum VeinAccent: String, Codable, CaseIterable, Identifiable, Sendable {
    case cyan
    case blue
    case green
    case amber
    case violet

    var id: String { rawValue }

    var label: String {
        switch self {
        case .cyan: return "青蓝"
        case .blue: return "晴空蓝"
        case .green: return "森野绿"
        case .amber: return "琥珀金"
        case .violet: return "星云紫"
        }
    }

    var color: Color {
        switch self {
        case .cyan: return QMXTheme.spaceVeins
        case .blue: return QMXTheme.spaceDocs
        case .green: return QMXTheme.spaceSheets
        case .amber: return QMXTheme.spaceToday
        case .violet: return QMXTheme.spaceConversations
        }
    }

    var softFill: Color {
        color.opacity(0.14)
    }

    var borderColor: Color {
        color.opacity(0.42)
    }
}

enum VeinStatus: String, Codable, CaseIterable, Identifiable, Sendable {
    case active
    case archived

    var id: String { rawValue }

    var label: String {
        switch self {
        case .active: return "进行中"
        case .archived: return "已归档"
        }
    }
}

enum VeinNodeRole: String, Codable, CaseIterable, Sendable {
    case branch
    case leaf
    case synth
    case float

    var badgeLabel: String {
        switch self {
        case .branch: return "分支节点"
        case .leaf: return "子节点"
        case .synth: return "跨分支组合"
        case .float: return "自由空白节点"
        }
    }
}

enum VeinNodeKind: String, Codable, CaseIterable, Identifiable, Sendable {
    case folder
    case sheet
    case doc
    case chat
    case file
    case req
    case custom

    var id: String { rawValue }

    var label: String {
        switch self {
        case .folder: return "文件夹"
        case .sheet: return "智能表"
        case .doc: return "活文档"
        case .chat: return "对话"
        case .file: return "附件"
        case .req: return "需求内容"
        case .custom: return "想法 / 要点"
        }
    }

    var icon: String {
        switch self {
        case .folder: return "folder.fill"
        case .sheet: return "tablecells"
        case .doc: return "doc.text"
        case .chat: return "bubble.left.and.bubble.right"
        case .file: return "paperclip"
        case .req: return "checklist"
        case .custom: return "lightbulb"
        }
    }

    var accentColor: Color {
        switch self {
        case .folder: return QMXTheme.spaceToday
        case .sheet: return QMXTheme.spaceSheets
        case .doc: return QMXTheme.spaceDocs
        case .chat: return QMXTheme.spaceConversations
        case .file: return QMXTheme.spaceArtifacts
        case .req: return QMXTheme.spaceVeins
        case .custom: return QMXTheme.spaceVeins
        }
    }

    var isWorkspaceResource: Bool {
        switch self {
        case .folder, .sheet, .doc, .chat, .file: return true
        case .req, .custom: return false
        }
    }
}

enum VeinEdgeType: String, Codable, Sendable {
    case synthLink = "synth_link"
    case floatLink = "float_link"
}

// MARK: - Domain Models

struct VeinResourceRef: Codable, Equatable, Hashable, Sendable {
    var type: String
    var id: String
    var path: String
}

struct VeinNode: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var mapId: String
    var nodeRole: VeinNodeRole
    var parentId: String?
    var kind: VeinNodeKind
    var resourceRef: VeinResourceRef?
    var title: String
    var sub: String
    var tag: String
    var accent: VeinAccent
    var content: String
    var note: String
    var collapsed: Bool
    var posX: Double?
    var posY: Double?
    var sortOrder: Int
    var createdAt: String
    var updatedAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case mapId = "map_id"
        case nodeRole = "node_role"
        case parentId = "parent_id"
        case kind
        case resourceRef = "resource_ref"
        case title
        case sub
        case tag
        case accent
        case content
        case note
        case collapsed
        case posX = "pos_x"
        case posY = "pos_y"
        case sortOrder = "sort_order"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        mapId = try c.decodeIfPresent(String.self, forKey: .mapId) ?? ""
        nodeRole = VeinNodeRole(rawValue: (try c.decodeIfPresent(String.self, forKey: .nodeRole)) ?? "leaf") ?? .leaf
        parentId = try c.decodeIfPresent(String.self, forKey: .parentId)
        kind = VeinNodeKind(rawValue: (try c.decodeIfPresent(String.self, forKey: .kind)) ?? "custom") ?? .custom
        resourceRef = try c.decodeIfPresent(VeinResourceRef.self, forKey: .resourceRef)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        sub = try c.decodeIfPresent(String.self, forKey: .sub) ?? ""
        tag = try c.decodeIfPresent(String.self, forKey: .tag) ?? ""
        accent = VeinAccent(rawValue: (try c.decodeIfPresent(String.self, forKey: .accent)) ?? "cyan") ?? .cyan
        content = try c.decodeIfPresent(String.self, forKey: .content) ?? ""
        note = try c.decodeIfPresent(String.self, forKey: .note) ?? ""
        collapsed = try c.decodeIfPresent(Bool.self, forKey: .collapsed) ?? false
        posX = try c.decodeIfPresent(Double.self, forKey: .posX)
        posY = try c.decodeIfPresent(Double.self, forKey: .posY)
        sortOrder = try c.decodeIfPresent(Int.self, forKey: .sortOrder) ?? 0
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
        updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt) ?? ""
    }

    init(
        id: String,
        mapId: String,
        nodeRole: VeinNodeRole,
        parentId: String? = nil,
        kind: VeinNodeKind = .custom,
        resourceRef: VeinResourceRef? = nil,
        title: String,
        sub: String = "",
        tag: String = "",
        accent: VeinAccent = .cyan,
        content: String = "",
        note: String = "",
        collapsed: Bool = false,
        posX: Double? = nil,
        posY: Double? = nil,
        sortOrder: Int = 0,
        createdAt: String = "",
        updatedAt: String = ""
    ) {
        self.id = id
        self.mapId = mapId
        self.nodeRole = nodeRole
        self.parentId = parentId
        self.kind = kind
        self.resourceRef = resourceRef
        self.title = title
        self.sub = sub
        self.tag = tag
        self.accent = accent
        self.content = content
        self.note = note
        self.collapsed = collapsed
        self.posX = posX
        self.posY = posY
        self.sortOrder = sortOrder
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    var hasContent: Bool {
        !content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var hasNote: Bool {
        !note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

struct VeinEdge: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var mapId: String
    var edgeType: VeinEdgeType
    var sourceNodeId: String
    var targetNodeId: String
    var label: String?
    var createdAt: String

    enum CodingKeys: String, CodingKey {
        case id
        case mapId = "map_id"
        case edgeType = "edge_type"
        case sourceNodeId = "source_node_id"
        case targetNodeId = "target_node_id"
        case label
        case createdAt = "created_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        mapId = try c.decodeIfPresent(String.self, forKey: .mapId) ?? ""
        let rawType = try c.decodeIfPresent(String.self, forKey: .edgeType) ?? "float_link"
        edgeType = VeinEdgeType(rawValue: rawType) ?? .floatLink
        sourceNodeId = try c.decodeIfPresent(String.self, forKey: .sourceNodeId) ?? ""
        targetNodeId = try c.decodeIfPresent(String.self, forKey: .targetNodeId) ?? ""
        label = try c.decodeIfPresent(String.self, forKey: .label)
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
    }

    init(
        id: String,
        mapId: String,
        edgeType: VeinEdgeType,
        sourceNodeId: String,
        targetNodeId: String,
        label: String? = nil,
        createdAt: String = ""
    ) {
        self.id = id
        self.mapId = mapId
        self.edgeType = edgeType
        self.sourceNodeId = sourceNodeId
        self.targetNodeId = targetNodeId
        self.label = label
        self.createdAt = createdAt
    }
}

struct VeinStats: Codable, Equatable, Sendable {
    var branchCount: Int = 0
    var folderCount: Int = 0
    var resourceCount: Int = 0
    var reqCount: Int = 0
    var synthCount: Int = 0
    var floatCount: Int = 0
    var nodeCount: Int = 0
    var edgeCount: Int = 0

    enum CodingKeys: String, CodingKey {
        case branchCount = "branch_count"
        case folderCount = "folder_count"
        case resourceCount = "resource_count"
        case reqCount = "req_count"
        case synthCount = "synth_count"
        case floatCount = "float_count"
        case nodeCount = "node_count"
        case edgeCount = "edge_count"
    }
}

struct VeinPreviewBranch: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var title: String
    var accent: VeinAccent
    var leafCount: Int
    var hasFolder: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case title
        case accent
        case leafCount = "leaf_count"
        case hasFolder = "has_folder"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        accent = VeinAccent(rawValue: (try c.decodeIfPresent(String.self, forKey: .accent)) ?? "cyan") ?? .cyan
        leafCount = try c.decodeIfPresent(Int.self, forKey: .leafCount) ?? 0
        hasFolder = try c.decodeIfPresent(Bool.self, forKey: .hasFolder) ?? false
    }

    init(id: String, title: String, accent: VeinAccent, leafCount: Int, hasFolder: Bool) {
        self.id = id
        self.title = title
        self.accent = accent
        self.leafCount = leafCount
        self.hasFolder = hasFolder
    }
}

struct VeinPreview: Codable, Equatable, Sendable {
    var branches: [VeinPreviewBranch] = []
    var synthCount: Int = 0
    var floatCount: Int = 0

    enum CodingKeys: String, CodingKey {
        case branches
        case synthCount = "synth_count"
        case floatCount = "float_count"
    }
}

struct VeinMap: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var title: String
    var desc: String
    var note: String
    var accent: VeinAccent
    var status: VeinStatus
    var createdAt: String
    var updatedAt: String
    var nodes: [VeinNode]
    var edges: [VeinEdge]
    var stats: VeinStats
    var preview: VeinPreview

    enum CodingKeys: String, CodingKey {
        case id, title, desc, note, accent, status
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case nodes, edges, stats, preview
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        desc = try c.decodeIfPresent(String.self, forKey: .desc) ?? ""
        note = try c.decodeIfPresent(String.self, forKey: .note) ?? ""
        accent = VeinAccent(rawValue: (try c.decodeIfPresent(String.self, forKey: .accent)) ?? "cyan") ?? .cyan
        status = VeinStatus(rawValue: (try c.decodeIfPresent(String.self, forKey: .status)) ?? "active") ?? .active
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
        updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt) ?? ""
        nodes = try c.decodeIfPresent([VeinNode].self, forKey: .nodes) ?? []
        edges = try c.decodeIfPresent([VeinEdge].self, forKey: .edges) ?? []
        stats = try c.decodeIfPresent(VeinStats.self, forKey: .stats) ?? VeinStats()
        preview = try c.decodeIfPresent(VeinPreview.self, forKey: .preview) ?? VeinPreview()
    }

    init(
        id: String,
        title: String,
        desc: String = "",
        note: String = "",
        accent: VeinAccent = .cyan,
        status: VeinStatus = .active,
        createdAt: String = "",
        updatedAt: String = "",
        nodes: [VeinNode] = [],
        edges: [VeinEdge] = [],
        stats: VeinStats = VeinStats(),
        preview: VeinPreview = VeinPreview()
    ) {
        self.id = id
        self.title = title
        self.desc = desc
        self.note = note
        self.accent = accent
        self.status = status
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.nodes = nodes
        self.edges = edges
        self.stats = stats
        self.preview = preview
    }

    var branches: [VeinNode] {
        nodes.filter { $0.nodeRole == .branch }
    }

    var synths: [VeinNode] {
        nodes.filter { $0.nodeRole == .synth }
    }

    var floats: [VeinNode] {
        nodes.filter { $0.nodeRole == .float }
    }

    func leaves(forBranch branchID: String) -> [VeinNode] {
        nodes.filter { $0.nodeRole == .leaf && $0.parentId == branchID }
    }

    var hasNote: Bool {
        !note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

struct VeinLibraryItem: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var kind: VeinNodeKind
    var title: String
    var path: String
    var sub: String
    var summary: String?
    var resourceRef: VeinResourceRef
    var mountedBranch: String?

    enum CodingKeys: String, CodingKey {
        case id, kind, title, path, sub, summary
        case resourceRef = "resource_ref"
        case mountedBranch = "mounted_branch"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = VeinNodeKind(rawValue: (try c.decodeIfPresent(String.self, forKey: .kind)) ?? "file") ?? .file
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        path = try c.decodeIfPresent(String.self, forKey: .path) ?? ""
        sub = try c.decodeIfPresent(String.self, forKey: .sub) ?? ""
        summary = try c.decodeIfPresent(String.self, forKey: .summary)
        resourceRef = try c.decodeIfPresent(VeinResourceRef.self, forKey: .resourceRef)
            ?? VeinResourceRef(type: kind.rawValue, id: id, path: path)
        mountedBranch = try c.decodeIfPresent(String.self, forKey: .mountedBranch)
    }

    init(
        id: String,
        kind: VeinNodeKind,
        title: String,
        path: String,
        sub: String = "",
        summary: String? = nil,
        resourceRef: VeinResourceRef,
        mountedBranch: String? = nil
    ) {
        self.id = id
        self.kind = kind
        self.title = title
        self.path = path
        self.sub = sub
        self.summary = summary
        self.resourceRef = resourceRef
        self.mountedBranch = mountedBranch
    }
}

struct VeinSearchHit: Identifiable, Codable, Equatable, Sendable {
    var entityType: String
    var mapId: String
    var mapTitle: String
    var nodeId: String?
    var nodeRole: String
    var kind: String
    var title: String
    var path: String
    var content: String
    var note: String

    var id: String { "\(entityType):\(mapId):\(nodeId ?? "root")" }

    enum CodingKeys: String, CodingKey {
        case entityType = "entity_type"
        case mapId = "map_id"
        case mapTitle = "map_title"
        case nodeId = "node_id"
        case nodeRole = "node_role"
        case kind, title, path, content, note
    }
}

// MARK: - Deterministic Canvas Auto-Layout Engine

struct VeinCanvasLayout: Equatable {
    static let rootNodeID = "__root__"

    var rootFrame: CGRect
    var nodeFrames: [String: CGRect]
    var contentBounds: CGRect

    static func compute(
        for map: VeinMap,
        dragOverrides: [String: CGPoint] = [:]
    ) -> VeinCanvasLayout {
        let rootWidth: CGFloat = 250
        let rootHeight: CGFloat = map.hasNote || !map.desc.isEmpty ? 128 : 96
        let branchWidth: CGFloat = 228
        let leafWidth: CGFloat = 248
        let synthWidth: CGFloat = 256
        let floatWidth: CGFloat = 236

        let colGap: CGFloat = 96
        let leafGapY: CGFloat = 16
        let branchGapY: CGFloat = 30

        let rootX: CGFloat = 72
        let branchX: CGFloat = rootX + rootWidth + colGap
        let leafX: CGFloat = branchX + branchWidth + colGap
        let synthX: CGFloat = leafX + leafWidth + colGap

        func estimatedHeight(for node: VeinNode) -> CGFloat {
            switch node.nodeRole {
            case .branch:
                var h: CGFloat = 74
                if node.hasContent || node.hasNote { h += 24 }
                return h
            case .leaf:
                var h: CGFloat = 62
                if !node.sub.isEmpty { h += 14 }
                if node.hasContent || node.hasNote { h += 24 }
                return h
            case .synth:
                var h: CGFloat = 88
                if node.hasContent { h += 20 }
                if node.hasNote { h += 20 }
                return h
            case .float:
                var h: CGFloat = 84
                if node.hasContent { h += 20 }
                if node.hasNote { h += 20 }
                return h
            }
        }

        var frames: [String: CGRect] = [:]
        var cursorY: CGFloat = 80
        let branches = map.branches

        var branchBlockCenters: [CGFloat] = []
        for branch in branches {
            let branchH = estimatedHeight(for: branch)
            let visibleLeaves = branch.collapsed ? [] : map.leaves(forBranch: branch.id)

            if visibleLeaves.isEmpty {
                let bRect = CGRect(x: branchX, y: cursorY, width: branchWidth, height: branchH)
                frames[branch.id] = bRect
                branchBlockCenters.append(bRect.midY)
                cursorY += branchH + branchGapY
            } else {
                let blockTop = cursorY
                var leafY = blockTop
                for leaf in visibleLeaves {
                    let lH = estimatedHeight(for: leaf)
                    frames[leaf.id] = CGRect(x: leafX, y: leafY, width: leafWidth, height: lH)
                    leafY += lH + leafGapY
                }
                let blockBottom = leafY - leafGapY
                let blockHeight = max(branchH, blockBottom - blockTop)
                let branchY = blockTop + (blockHeight - branchH) / 2
                let bRect = CGRect(x: branchX, y: branchY, width: branchWidth, height: branchH)
                frames[branch.id] = bRect
                branchBlockCenters.append(bRect.midY)
                cursorY = blockTop + blockHeight + branchGapY
            }
        }

        let rootMidY: CGFloat
        if let firstY = branchBlockCenters.first, let lastY = branchBlockCenters.last {
            rootMidY = (firstY + lastY) / 2
        } else {
            rootMidY = 260
        }
        let rootFrame = CGRect(
            x: rootX,
            y: max(60, rootMidY - rootHeight / 2),
            width: rootWidth,
            height: rootHeight
        )

        // Position cross-branch synth nodes in column 4 aligned to mean Y of their source nodes
        let synths = map.synths
        var synthCursorY: CGFloat = 90
        for synth in synths {
            let sH = estimatedHeight(for: synth)
            let sourceIDs = map.edges
                .filter { $0.edgeType == .synthLink && $0.targetNodeId == synth.id }
                .map(\.sourceNodeId)
            let sourceMidYs = sourceIDs.compactMap { frames[$0]?.midY }
            let targetY: CGFloat
            if !sourceMidYs.isEmpty {
                let mean = sourceMidYs.reduce(0, +) / CGFloat(sourceMidYs.count)
                targetY = max(synthCursorY, mean - sH / 2)
            } else {
                targetY = synthCursorY
            }
            frames[synth.id] = CGRect(x: synthX, y: targetY, width: synthWidth, height: sH)
            synthCursorY = targetY + sH + 26
        }

        // Position floating blank nodes at persisted (posX, posY) or drag override
        let defaultFloatBaseX = (synths.isEmpty ? leafX + leafWidth : synthX + synthWidth) + 84
        for (idx, flt) in map.floats.enumerated() {
            let fH = estimatedHeight(for: flt)
            let origin: CGPoint
            if let drag = dragOverrides[flt.id] {
                origin = drag
            } else if let px = flt.posX, let py = flt.posY {
                origin = CGPoint(x: CGFloat(px), y: CGFloat(py))
            } else {
                origin = CGPoint(x: defaultFloatBaseX, y: 110 + CGFloat(idx) * 140)
            }
            frames[flt.id] = CGRect(x: origin.x, y: origin.y, width: floatWidth, height: fH)
        }

        var bounds = rootFrame
        for rect in frames.values {
            bounds = bounds.union(rect)
        }
        bounds = bounds.insetBy(dx: -160, dy: -140)
        return VeinCanvasLayout(
            rootFrame: rootFrame,
            nodeFrames: frames,
            contentBounds: bounds
        )
    }
}
