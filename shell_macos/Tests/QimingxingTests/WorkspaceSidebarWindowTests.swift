import AppKit
import XCTest
@testable import QimingxingUI

@MainActor
final class WorkspaceSidebarWindowTests: XCTestCase {
    func testNarrowWindowMarksSidebarForAutoCollapseWithoutMutatingManualState() {
        let state = WorkspaceSidebarState(isCollapsed: false)
        state.updateWindowWidth(1200)
        XCTAssertFalse(state.isNarrow)

        state.updateWindowWidth(WorkspaceSidebarState.narrowWindowThreshold - 1)
        XCTAssertTrue(state.isNarrow)
        XCTAssertFalse(state.isCollapsed)

        state.updateWindowWidth(1200)
        XCTAssertFalse(state.isNarrow)
        XCTAssertFalse(state.isCollapsed)
    }

    func testNativeToolbarSidebarButtonReopensCollapsedSidebar() throws {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "test",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let store = WorkspaceStore(previewItems: [])
        let controller = WorkspaceWindowController(store: store, brainClient: client)
        let sidebarState = controller.sidebarState
        sidebarState.setCollapsed(true)
        controller.show()

        let window = try XCTUnwrap(controller.workspaceWindow)
        window.makeKeyAndOrderFront(nil)
        settle(window)

        XCTAssertTrue(sidebarState.isCollapsed)
        let collapsedColor = try renderedSidebarRegionColor(in: window)
        let item = try XCTUnwrap(window.toolbar?.items.first {
            $0.itemIdentifier == WorkspaceWindowController.sidebarToggleIdentifier
        })
        let button = try XCTUnwrap(item.view as? NSButton)
        XCTAssertGreaterThan(button.frame.width, 0)
        XCTAssertGreaterThan(button.frame.height, 0)
        XCTAssertEqual(button.keyEquivalent, "s")
        XCTAssertEqual(button.keyEquivalentModifierMask, [.command, .option])

        button.performClick(nil)
        settle(window)
        XCTAssertFalse(sidebarState.isCollapsed)
        let expandedColor = try renderedSidebarRegionColor(in: window)
        XCTAssertNotEqual(collapsedColor, expandedColor, "Clicking the native toolbar button must visibly restore the sidebar")

        button.performClick(nil)
        settle(window)
        XCTAssertTrue(sidebarState.isCollapsed)
        XCTAssertEqual(try renderedSidebarRegionColor(in: window), collapsedColor)

        let toolbarItems = window.toolbar?.items ?? []
        XCTAssertTrue(toolbarItems.contains {
            $0.itemIdentifier == WorkspaceWindowController.sidebarToggleIdentifier
        })
    }

    private func settle(_ window: NSWindow) {
        RunLoop.current.run(until: Date().addingTimeInterval(0.5))
        window.displayIfNeeded()
    }

    private func renderedSidebarRegionColor(in window: NSWindow) throws -> NSColor {
        let view = try XCTUnwrap(window.contentView)
        let rect = NSRect(x: 0, y: 0, width: 240, height: view.bounds.height)
        let bitmap = try XCTUnwrap(view.bitmapImageRepForCachingDisplay(in: rect))
        view.cacheDisplay(in: rect, to: bitmap)
        let x = min(bitmap.pixelsWide - 1, Int(CGFloat(30) * CGFloat(bitmap.pixelsWide) / max(rect.width, 1)))
        let y = bitmap.pixelsHigh / 2
        let color = try XCTUnwrap(bitmap.colorAt(x: x, y: y))
        return try XCTUnwrap(color.usingColorSpace(.deviceRGB))
    }
}
