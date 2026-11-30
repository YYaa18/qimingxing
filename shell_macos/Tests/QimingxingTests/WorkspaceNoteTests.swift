import XCTest
@testable import QimingxingUI

@MainActor
final class WorkspaceNoteTests: XCTestCase {
    func testAddNoteCreatesWorkspaceNote() {
        let store = WorkspaceStore(previewItems: [])
        store.addNote(title: "圈选笔记", body: "内容", question: "问")

        XCTAssertEqual(store.items.first?.kind, .note)
        XCTAssertEqual(store.items.first?.title, "圈选笔记")
        XCTAssertEqual(store.items.first?.body, "内容")
        XCTAssertEqual(store.items.first?.prompt, "问")
    }
}
