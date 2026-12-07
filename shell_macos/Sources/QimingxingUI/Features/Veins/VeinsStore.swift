import Combine
import Foundation
import SwiftUI

@MainActor
final class VeinsStore: ObservableObject {
    @Published var maps: [VeinMap] = []
    @Published var openTabIDs: [String] = []
    /// `nil` means the fixed first tab (`☍ 脉络库`) is active; non-nil is an open VeinMap ID.
    @Published var activeTabID: String? = nil
    @Published var loadedMaps: [String: VeinMap] = [:]
    @Published var isLoading = false
    @Published var errorMessage: String = ""
    @Published var statusToast: String? = nil

    private let brainClient: BrainClient

    init(brainClient: BrainClient) {
        self.brainClient = brainClient
    }

    var activeMap: VeinMap? {
        guard let id = activeTabID else { return nil }
        return loadedMaps[id] ?? maps.first(where: { $0.id == id })
    }

    func showToast(_ message: String) {
        statusToast = message
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 2_600_000_000)
            if self?.statusToast == message {
                self?.statusToast = nil
            }
        }
    }

    func loadMaps() async {
        isLoading = true
        let list = await brainClient.fetchVeinsList()
        maps = list
        isLoading = false
    }

    func openMap(id: String) async {
        if !openTabIDs.contains(id) {
            openTabIDs.append(id)
            if openTabIDs.count > 8 {
                openTabIDs.removeFirst()
            }
        }
        activeTabID = id
        await refreshMap(id: id)
    }

    func refreshMap(id: String) async {
        let (detail, err) = await brainClient.fetchVeinMap(id: id)
        if let detail {
            applyUpdatedMap(detail)
        } else if !err.isEmpty {
            errorMessage = err
        }
    }

    func closeTab(id: String) {
        guard let idx = openTabIDs.firstIndex(of: id) else { return }
        openTabIDs.remove(at: idx)
        if activeTabID == id {
            if openTabIDs.isEmpty {
                activeTabID = nil
            } else {
                let nextIdx = min(idx, openTabIDs.count - 1)
                activeTabID = openTabIDs[nextIdx]
            }
        }
    }

    func createMap(
        title: String,
        desc: String,
        accent: VeinAccent,
        initialBranches: [[String: Any]] = []
    ) async -> VeinMap? {
        let (created, err) = await brainClient.createVeinMap(
            title: title,
            desc: desc,
            accent: accent,
            initialBranches: initialBranches
        )
        if let created {
            applyUpdatedMap(created)
            if !openTabIDs.contains(created.id) {
                openTabIDs.append(created.id)
            }
            activeTabID = created.id
            showToast("已新建脉络「\(created.title)」")
            return created
        } else {
            errorMessage = err
            return nil
        }
    }

    func updateMap(id: String, fields: [String: Any]) async {
        let (updated, err) = await brainClient.updateVeinMap(id: id, fields: fields)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已更新脉络")
        } else {
            errorMessage = err
        }
    }

    func deleteMap(id: String) async {
        let ok = await brainClient.deleteVeinMap(id: id)
        if ok {
            maps.removeAll { $0.id == id }
            loadedMaps.removeValue(forKey: id)
            closeTab(id: id)
            showToast("已删除脉络")
        }
    }

    func createBranch(
        mapId: String,
        title: String,
        tag: String,
        accent: VeinAccent,
        content: String = "",
        note: String = ""
    ) async {
        let payload: [String: Any] = [
            "node_role": "branch",
            "title": title,
            "tag": tag,
            "accent": accent.rawValue,
            "content": content,
            "note": note,
        ]
        let (updated, err) = await brainClient.createVeinNode(mapId: mapId, payload: payload)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已添加分支「\(title)」")
        } else {
            errorMessage = err
        }
    }

    func createLeaf(
        mapId: String,
        parentId: String,
        kind: VeinNodeKind,
        title: String,
        sub: String = "",
        content: String = "",
        note: String = ""
    ) async {
        let payload: [String: Any] = [
            "node_role": "leaf",
            "parent_id": parentId,
            "kind": kind.rawValue,
            "title": title,
            "sub": sub,
            "content": content,
            "note": note,
        ]
        let (updated, err) = await brainClient.createVeinNode(mapId: mapId, payload: payload)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已新建节点「\(title)」")
        } else {
            errorMessage = err
        }
    }

    func createSynthNode(
        mapId: String,
        title: String,
        content: String,
        note: String,
        sourceNodeIDs: [String]
    ) async {
        let payload: [String: Any] = [
            "node_role": "synth",
            "kind": "custom",
            "title": title,
            "sub": "跨分支组合 · \(sourceNodeIDs.count) 项来源",
            "content": content,
            "note": note,
            "source_node_ids": sourceNodeIDs,
        ]
        let (updated, err) = await brainClient.createVeinNode(mapId: mapId, payload: payload)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已组合跨分支节点「\(title)」")
        } else {
            errorMessage = err
        }
    }

    func createFloatNode(
        mapId: String,
        title: String = "空白节点",
        content: String = "",
        note: String = "",
        posX: Double,
        posY: Double
    ) async {
        let payload: [String: Any] = [
            "node_role": "float",
            "kind": "custom",
            "title": title,
            "content": content,
            "note": note,
            "pos_x": posX,
            "pos_y": posY,
        ]
        let (updated, err) = await brainClient.createVeinNode(mapId: mapId, payload: payload)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已创建自由空白节点")
        } else {
            errorMessage = err
        }
    }

    func updateNode(mapId: String, nodeId: String, fields: [String: Any], silent: Bool = false) async {
        let (updated, err) = await brainClient.updateVeinNode(mapId: mapId, nodeId: nodeId, fields: fields)
        if let updated {
            applyUpdatedMap(updated)
            if !silent {
                showToast("已保存节点变更")
            }
        } else {
            errorMessage = err
        }
    }

    func deleteNode(mapId: String, nodeId: String) async {
        let (updated, err) = await brainClient.deleteVeinNode(mapId: mapId, nodeId: nodeId)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已移除节点")
        } else {
            errorMessage = err
        }
    }

    func mountResources(mapId: String, parentId: String, items: [VeinLibraryItem]) async {
        guard !items.isEmpty else { return }
        let (updated, err) = await brainClient.mountVeinResources(
            mapId: mapId,
            parentId: parentId,
            items: items
        )
        if let updated {
            applyUpdatedMap(updated)
            showToast("已挂载 \(items.count) 项工作区资源")
        } else {
            errorMessage = err
        }
    }

    func setAllBranchesCollapsed(mapId: String, collapsed: Bool) async {
        let (updated, err) = await brainClient.setAllVeinBranchesCollapsed(
            mapId: mapId,
            collapsed: collapsed
        )
        if let updated {
            applyUpdatedMap(updated)
        } else {
            errorMessage = err
        }
    }

    func linkNodes(
        mapId: String,
        edgeType: VeinEdgeType = .floatLink,
        sourceNodeId: String,
        targetNodeId: String
    ) async {
        let (updated, err) = await brainClient.createVeinEdge(
            mapId: mapId,
            edgeType: edgeType,
            sourceNodeId: sourceNodeId,
            targetNodeId: targetNodeId
        )
        if let updated {
            applyUpdatedMap(updated)
            showToast("已建立节点关联")
        } else {
            errorMessage = err
        }
    }

    func deleteEdge(mapId: String, edgeId: String) async {
        let (updated, err) = await brainClient.deleteVeinEdge(mapId: mapId, edgeId: edgeId)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已解除关联")
        } else {
            errorMessage = err
        }
    }

    func clearNodeEdges(mapId: String, nodeId: String) async {
        let (updated, err) = await brainClient.clearVeinNodeEdges(mapId: mapId, nodeId: nodeId)
        if let updated {
            applyUpdatedMap(updated)
            showToast("已清空节点全部连线")
        } else {
            errorMessage = err
        }
    }

    func applyUpdatedMap(_ updated: VeinMap) {
        loadedMaps[updated.id] = updated
        if let idx = maps.firstIndex(where: { $0.id == updated.id }) {
            maps[idx] = updated
        } else {
            maps.insert(updated, at: 0)
        }
    }
}
