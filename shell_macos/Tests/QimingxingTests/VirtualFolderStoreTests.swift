import Foundation
import XCTest
@testable import QimingxingUI

@MainActor
final class VirtualFolderStoreTests: XCTestCase {
    private func makeTempStore() -> (VirtualFolderStore, URL) {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx-vfolders-\(UUID().uuidString)", isDirectory: true)
        let fileURL = dir.appendingPathComponent("virtual_folders.json")
        return (VirtualFolderStore(storageURL: fileURL), fileURL)
    }

    func testTopicAndJournalIgnoreStoredDocsFolder() {
        XCTAssertNil(
            DriveFolderFilterPolicy.effectiveID(
                filter: .topics,
                storedID: "docs-folder",
                isValid: { _ in true }
            )
        )
        XCTAssertNil(
            DriveFolderFilterPolicy.effectiveID(
                filter: .journal,
                storedID: "docs-folder",
                isValid: { _ in true }
            )
        )
    }

    func testDocsKeepsValidFolderAndInvalidFolderFallsBackToRoot() {
        XCTAssertEqual(
            DriveFolderFilterPolicy.effectiveID(
                filter: .docs,
                storedID: "docs-folder",
                isValid: { $0 == "docs-folder" }
            ),
            "docs-folder"
        )
        XCTAssertNil(
            DriveFolderFilterPolicy.effectiveID(
                filter: .docs,
                storedID: "deleted-folder",
                isValid: { $0 == "docs-folder" }
            )
        )
    }

    func testCreateNestBreadcrumbsAndPersistenceRoundTrip() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let root = store.createFolder(space: .sheets, name: "项目推进", color: .blue)
        let child = store.createFolder(space: .sheets, name: "Q4 验收", parentID: root.id, color: .green)
        store.assignItem("demo.qtable.json", toFolder: child.id)
        store.toggleItemPin("demo.qtable.json")

        let crumbs = store.breadcrumbs(for: child.id)
        XCTAssertEqual(crumbs.map(\.name), ["项目推进", "Q4 验收"])
        XCTAssertEqual(store.folderID(forItem: "demo.qtable.json"), child.id)
        XCTAssertTrue(store.isItemPinned("demo.qtable.json"))
        XCTAssertEqual(store.itemCount(in: root.id, validItemPaths: ["demo.qtable.json"]), 2)

        // Reload from disk to verify persistence
        let reloaded = VirtualFolderStore(storageURL: fileURL)
        XCTAssertEqual(reloaded.breadcrumbs(for: child.id).map(\.name), ["项目推进", "Q4 验收"])
        XCTAssertEqual(reloaded.folder(id: child.id)?.color, .green)
        XCTAssertEqual(reloaded.folderID(forItem: "demo.qtable.json"), child.id)
        XCTAssertTrue(reloaded.isItemPinned("demo.qtable.json"))
    }

    func testDeleteFolderSafelyPromotesChildrenAndItems() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let parent = store.createFolder(space: .docs, name: "工作")
        let mid = store.createFolder(space: .docs, name: "2026", parentID: parent.id)
        let leaf = store.createFolder(space: .docs, name: "周报", parentID: mid.id)
        store.assignItem("docs/plan.md", toFolder: mid.id)

        store.deleteFolder(id: mid.id)

        XCTAssertNil(store.folder(id: mid.id))
        XCTAssertEqual(store.folder(id: leaf.id)?.parentID, parent.id)
        XCTAssertEqual(store.folderID(forItem: "docs/plan.md"), parent.id)
    }

    func testMoveFolderPreventsCyclesAndSupportsColorAndPermissions() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let a = store.createFolder(space: .docs, name: "A")
        let b = store.createFolder(space: .docs, name: "B", parentID: a.id)

        XCTAssertFalse(store.moveFolder(id: a.id, toParentID: b.id))
        XCTAssertFalse(store.moveFolder(id: a.id, toParentID: a.id))
        XCTAssertTrue(store.moveFolder(id: b.id, toParentID: nil))
        XCTAssertNil(store.folder(id: b.id)?.parentID)

        store.updateFolderColor(id: a.id, color: .purple)
        store.updateFolderPermissions(
            id: a.id,
            permissions: FolderPermissions(readOnly: true, aiReadable: true, aiWritable: false, locked: true)
        )
        XCTAssertEqual(store.folder(id: a.id)?.color, .purple)
        XCTAssertEqual(store.folder(id: a.id)?.permissions.readOnly, true)
        XCTAssertEqual(store.folder(id: a.id)?.permissions.aiWritable, false)
    }

    func testConversationsAndArtifactsSpacesIsolateFolders() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let convFolder = store.createFolder(space: .conversations, name: "产品调研", color: .amber)
        let artFolder = store.createFolder(space: .artifacts, name: "导出报告", color: .rose)
        store.assignItem("thread-1", toFolder: convFolder.id)
        store.assignItem("artifact-1", toFolder: artFolder.id)

        XCTAssertEqual(store.childFolders(in: .conversations, parentID: nil).map(\.name), ["产品调研"])
        XCTAssertEqual(store.childFolders(in: .artifacts, parentID: nil).map(\.name), ["导出报告"])
        XCTAssertEqual(store.folderID(forItem: "thread-1"), convFolder.id)
        XCTAssertEqual(store.folderID(forItem: "artifact-1"), artFolder.id)
    }

    func testBatchAssignmentAndItemLocksPersistAcrossReload() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let folder = store.createFolder(space: .docs, name: "批量归类")
        store.assignItems(["docs/a.md", "docs/b.md"], toFolder: folder.id)
        store.setItemsLocked(["docs/a.md", "docs/b.md"], locked: true)

        XCTAssertEqual(store.folderID(forItem: "docs/a.md"), folder.id)
        XCTAssertEqual(store.folderID(forItem: "docs/b.md"), folder.id)
        XCTAssertTrue(store.isItemLocked("docs/a.md"))
        XCTAssertTrue(store.isItemLocked("docs/b.md"))

        let reloaded = VirtualFolderStore(storageURL: fileURL)
        XCTAssertTrue(reloaded.isItemLocked("docs/a.md"))
        XCTAssertTrue(reloaded.isItemLocked("docs/b.md"))
        reloaded.setItemsLocked(["docs/a.md", "docs/b.md"], locked: false)
        XCTAssertFalse(reloaded.isItemLocked("docs/a.md"))
        XCTAssertFalse(reloaded.isItemLocked("docs/b.md"))
    }

    func testFolderLockPersistsAndMetadataRemovalClearsItemLock() {
        let (store, fileURL) = makeTempStore()
        defer { try? FileManager.default.removeItem(at: fileURL.deletingLastPathComponent()) }

        let folder = store.createFolder(space: .sheets, name: "受保护目录")
        store.toggleFolderLock(id: folder.id)
        store.toggleItemLock("demo.qtable.json")

        let reloaded = VirtualFolderStore(storageURL: fileURL)
        XCTAssertEqual(reloaded.folder(id: folder.id)?.permissions.locked, true)
        XCTAssertTrue(reloaded.isItemLocked("demo.qtable.json"))
        reloaded.removeItemMetadata("demo.qtable.json")
        XCTAssertFalse(reloaded.isItemLocked("demo.qtable.json"))
    }
}
