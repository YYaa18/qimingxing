import Foundation
import SwiftUI

// MARK: - Extensible Virtual Folder Schema

enum VirtualFolderSpace: String, Codable, CaseIterable, Sendable {
    case docs
    case sheets
    case conversations
    case artifacts
}

enum FolderColorToken: String, Codable, CaseIterable, Identifiable, Sendable {
    case graphite
    case blue
    case green
    case amber
    case purple
    case rose

    var id: String { rawValue }

    var label: String {
        switch self {
        case .graphite: return "石墨灰"
        case .blue: return "晴空蓝"
        case .green: return "森野绿"
        case .amber: return "琥珀金"
        case .purple: return "星云紫"
        case .rose: return "珊瑚红"
        }
    }

    var swiftUIColor: Color {
        switch self {
        case .graphite: return QMXTheme.textSecondary
        case .blue: return Color(red: 0.23, green: 0.51, blue: 0.96)
        case .green: return Color(red: 0.13, green: 0.69, blue: 0.42)
        case .amber: return Color(red: 0.90, green: 0.58, blue: 0.12)
        case .purple: return Color(red: 0.58, green: 0.39, blue: 0.92)
        case .rose: return Color(red: 0.89, green: 0.31, blue: 0.38)
        }
    }
}

/// Reserved for folder-level access control and AI read/write boundaries.
struct FolderPermissions: Codable, Equatable, Sendable {
    var readOnly: Bool
    var aiReadable: Bool
    var aiWritable: Bool
    var locked: Bool

    init(
        readOnly: Bool = false,
        aiReadable: Bool = true,
        aiWritable: Bool = true,
        locked: Bool = false
    ) {
        self.readOnly = readOnly
        self.aiReadable = aiReadable
        self.aiWritable = aiWritable
        self.locked = locked
    }
}

struct VirtualFolder: Identifiable, Codable, Equatable, Sendable {
    var id: String
    var space: VirtualFolderSpace
    var name: String
    var parentID: String?
    var color: FolderColorToken
    var icon: String
    var isPinned: Bool
    var permissions: FolderPermissions
    var sortOrder: Int
    var createdAt: Date
    var updatedAt: Date

    init(
        id: String = UUID().uuidString,
        space: VirtualFolderSpace,
        name: String,
        parentID: String? = nil,
        color: FolderColorToken = .blue,
        icon: String = "folder.fill",
        isPinned: Bool = false,
        permissions: FolderPermissions = FolderPermissions(),
        sortOrder: Int = 0,
        createdAt: Date = Date(),
        updatedAt: Date = Date()
    ) {
        self.id = id
        self.space = space
        self.name = name
        self.parentID = parentID
        self.color = color
        self.icon = icon
        self.isPinned = isPinned
        self.permissions = permissions
        self.sortOrder = sortOrder
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }
}

struct VirtualFolderState: Codable, Equatable, Sendable {
    var version: Int = 1
    var folders: [VirtualFolder] = []
    /// Maps a document or sheet canonical path (e.g. `docs/foo.md`, `foo.qtable.json`) to a virtual folder ID.
    var itemFolderMap: [String: String] = [:]
    var pinnedItems: Set<String> = []
    var lockedItems: Set<String> = []

    init(
        version: Int = 1,
        folders: [VirtualFolder] = [],
        itemFolderMap: [String: String] = [:],
        pinnedItems: Set<String> = [],
        lockedItems: Set<String> = []
    ) {
        self.version = version
        self.folders = folders
        self.itemFolderMap = itemFolderMap
        self.pinnedItems = pinnedItems
        self.lockedItems = lockedItems
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = try c.decodeIfPresent(Int.self, forKey: .version) ?? 1
        folders = try c.decodeIfPresent([VirtualFolder].self, forKey: .folders) ?? []
        itemFolderMap = try c.decodeIfPresent([String: String].self, forKey: .itemFolderMap) ?? [:]
        pinnedItems = try c.decodeIfPresent(Set<String>.self, forKey: .pinnedItems) ?? []
        lockedItems = try c.decodeIfPresent(Set<String>.self, forKey: .lockedItems) ?? []
    }
}

// MARK: - Store

@MainActor
final class VirtualFolderStore: ObservableObject {
    static let shared = VirtualFolderStore()

    @Published private(set) var state: VirtualFolderState

    private let storageURL: URL

    init(storageURL: URL? = nil) {
        let resolvedURL = storageURL ?? Self.defaultStorageURL()
        self.storageURL = resolvedURL
        self.state = Self.loadState(from: resolvedURL)
    }

    static func defaultStorageURL() -> URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return base
            .appendingPathComponent("Qimingxing", isDirectory: true)
            .appendingPathComponent("virtual_folders.json")
    }

    // MARK: Queries

    func folder(id: String?) -> VirtualFolder? {
        guard let id else { return nil }
        return state.folders.first(where: { $0.id == id })
    }

    func childFolders(in space: VirtualFolderSpace, parentID: String?) -> [VirtualFolder] {
        state.folders
            .filter { $0.space == space && $0.parentID == parentID }
            .sorted { lhs, rhs in
                if lhs.isPinned != rhs.isPinned { return lhs.isPinned }
                if lhs.sortOrder != rhs.sortOrder { return lhs.sortOrder < rhs.sortOrder }
                return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
            }
    }

    func allFolders(in space: VirtualFolderSpace) -> [VirtualFolder] {
        var ordered: [VirtualFolder] = []
        var visited = Set<String>()

        func visit(parentID: String?) {
            for folder in childFolders(in: space, parentID: parentID) {
                guard !visited.contains(folder.id) else { continue }
                visited.insert(folder.id)
                ordered.append(folder)
                visit(parentID: folder.id)
            }
        }
        visit(parentID: nil)
        return ordered
    }

    func breadcrumbs(for folderID: String?) -> [VirtualFolder] {
        guard let folderID else { return [] }
        var chain: [VirtualFolder] = []
        var currentID: String? = folderID
        var visited = Set<String>()
        while let id = currentID, !visited.contains(id), let folder = folder(id: id) {
            visited.insert(id)
            chain.append(folder)
            currentID = folder.parentID
        }
        return chain.reversed()
    }

    func folderDepth(id: String) -> Int {
        max(0, breadcrumbs(for: id).count - 1)
    }

    func folderID(forItem path: String) -> String? {
        guard let id = state.itemFolderMap[path],
              state.folders.contains(where: { $0.id == id })
        else {
            return nil
        }
        return id
    }

    func isItemPinned(_ path: String) -> Bool {
        state.pinnedItems.contains(path)
    }

    func isItemLocked(_ path: String) -> Bool {
        state.lockedItems.contains(path)
    }

    /// Counts direct subfolders plus direct and nested items belonging to `folderID`.
    func itemCount(in folderID: String, validItemPaths: Set<String>) -> Int {
        let descendantIDs = collectSubtreeIDs(rootID: folderID)
        let directSubfolders = state.folders.filter { $0.parentID == folderID }.count
        let nestedItems = state.itemFolderMap.reduce(into: 0) { count, entry in
            if descendantIDs.contains(entry.value) && validItemPaths.contains(entry.key) {
                count += 1
            }
        }
        return directSubfolders + nestedItems
    }

    // MARK: Mutations

    @discardableResult
    func createFolder(
        space: VirtualFolderSpace,
        name rawName: String,
        parentID: String? = nil,
        color: FolderColorToken = .blue
    ) -> VirtualFolder {
        let clean = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        let finalName = clean.isEmpty ? "新建文件夹" : clean
        let validParentID: String? = {
            guard let parentID,
                  let parent = folder(id: parentID),
                  parent.space == space
            else { return nil }
            return parent.id
        }()
        let siblings = childFolders(in: space, parentID: validParentID)
        let nextOrder = (siblings.map(\.sortOrder).max() ?? -1) + 1
        let now = Date()
        let created = VirtualFolder(
            space: space,
            name: finalName,
            parentID: validParentID,
            color: color,
            sortOrder: nextOrder,
            createdAt: now,
            updatedAt: now
        )
        state.folders.append(created)
        persist()
        return created
    }

    func renameFolder(id: String, name rawName: String) {
        let clean = rawName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty,
              let idx = state.folders.firstIndex(where: { $0.id == id })
        else { return }
        state.folders[idx].name = clean
        state.folders[idx].updatedAt = Date()
        persist()
    }

    func updateFolderColor(id: String, color: FolderColorToken) {
        guard let idx = state.folders.firstIndex(where: { $0.id == id }) else { return }
        state.folders[idx].color = color
        state.folders[idx].updatedAt = Date()
        persist()
    }

    func updateFolderPermissions(id: String, permissions: FolderPermissions) {
        guard let idx = state.folders.firstIndex(where: { $0.id == id }) else { return }
        state.folders[idx].permissions = permissions
        state.folders[idx].updatedAt = Date()
        persist()
    }

    func toggleFolderPin(id: String) {
        guard let idx = state.folders.firstIndex(where: { $0.id == id }) else { return }
        state.folders[idx].isPinned.toggle()
        state.folders[idx].updatedAt = Date()
        persist()
    }

    func toggleFolderLock(id: String) {
        guard let idx = state.folders.firstIndex(where: { $0.id == id }) else { return }
        state.folders[idx].permissions.locked.toggle()
        state.folders[idx].updatedAt = Date()
        persist()
    }

    @discardableResult
    func moveFolder(id: String, toParentID targetParentID: String?) -> Bool {
        guard let idx = state.folders.firstIndex(where: { $0.id == id }) else { return false }
        let moving = state.folders[idx]
        if let targetParentID {
            guard let target = folder(id: targetParentID),
                  target.space == moving.space
            else { return false }
            let subtree = collectSubtreeIDs(rootID: id)
            guard !subtree.contains(targetParentID) else { return false }
        }
        state.folders[idx].parentID = targetParentID
        state.folders[idx].updatedAt = Date()
        persist()
        return true
    }

    /// Safely removes the virtual folder and promotes its child folders and items up one level.
    func deleteFolder(id: String) {
        guard let target = folder(id: id) else { return }
        let fallbackParentID = target.parentID
        for idx in state.folders.indices where state.folders[idx].parentID == id {
            state.folders[idx].parentID = fallbackParentID
            state.folders[idx].updatedAt = Date()
        }
        for (path, assignedID) in state.itemFolderMap where assignedID == id {
            if let fallbackParentID {
                state.itemFolderMap[path] = fallbackParentID
            } else {
                state.itemFolderMap.removeValue(forKey: path)
            }
        }
        state.folders.removeAll { $0.id == id }
        persist()
    }

    func assignItem(_ path: String, toFolder folderID: String?) {
        assignItems([path], toFolder: folderID)
    }

    func assignItems(_ paths: Set<String>, toFolder folderID: String?) {
        let validPaths = paths.filter { !$0.isEmpty }
        guard !validPaths.isEmpty else { return }
        if let folderID {
            guard state.folders.contains(where: { $0.id == folderID }) else { return }
            for path in validPaths {
                state.itemFolderMap[path] = folderID
            }
        } else {
            for path in validPaths {
                state.itemFolderMap.removeValue(forKey: path)
            }
        }
        persist()
    }

    func toggleItemPin(_ path: String) {
        guard !path.isEmpty else { return }
        if state.pinnedItems.contains(path) {
            state.pinnedItems.remove(path)
        } else {
            state.pinnedItems.insert(path)
        }
        persist()
    }

    func toggleItemLock(_ path: String) {
        guard !path.isEmpty else { return }
        if state.lockedItems.contains(path) {
            state.lockedItems.remove(path)
        } else {
            state.lockedItems.insert(path)
        }
        persist()
    }

    func setItemsLocked(_ paths: Set<String>, locked: Bool) {
        let validPaths = paths.filter { !$0.isEmpty }
        guard !validPaths.isEmpty else { return }
        if locked {
            state.lockedItems.formUnion(validPaths)
        } else {
            state.lockedItems.subtract(validPaths)
        }
        persist()
    }

    func removeItemMetadata(_ path: String) {
        let removedFolder = state.itemFolderMap.removeValue(forKey: path) != nil
        let removedPin = state.pinnedItems.remove(path) != nil
        let removedLock = state.lockedItems.remove(path) != nil
        if removedFolder || removedPin || removedLock {
            persist()
        }
    }

    // MARK: Helpers & Persistence

    private func collectSubtreeIDs(rootID: String) -> Set<String> {
        var result: Set<String> = [rootID]
        var queue: [String] = [rootID]
        while let current = queue.first {
            queue.removeFirst()
            for child in state.folders where child.parentID == current {
                if result.insert(child.id).inserted {
                    queue.append(child.id)
                }
            }
        }
        return result
    }

    private func persist() {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        encoder.dateEncodingStrategy = .iso8601
        guard let data = try? encoder.encode(state) else { return }
        let dir = storageURL.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try? data.write(to: storageURL, options: .atomic)
    }

    private static func loadState(from url: URL) -> VirtualFolderState {
        guard let data = try? Data(contentsOf: url) else {
            return VirtualFolderState()
        }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return (try? decoder.decode(VirtualFolderState.self, from: data)) ?? VirtualFolderState()
    }
}
