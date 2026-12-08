import AppKit
import SwiftUI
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

        button.performClick(nil)
        settle(window)
        XCTAssertTrue(sidebarState.isCollapsed)

        let toolbarItems = window.toolbar?.items ?? []
        XCTAssertTrue(toolbarItems.contains {
            $0.itemIdentifier == WorkspaceWindowController.sidebarToggleIdentifier
        })
    }

    func testCollapsedClearanceClearsRealTrafficLightsAndSidebarToggleButton() throws {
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

        let zoomBtn = try XCTUnwrap(window.standardWindowButton(.zoomButton))
        let item = try XCTUnwrap(window.toolbar?.items.first {
            $0.itemIdentifier == WorkspaceWindowController.sidebarToggleIdentifier
        })
        let toggleButton = try XCTUnwrap(item.view as? NSButton)

        let zoomMaxX = zoomBtn.convert(zoomBtn.bounds, to: nil).maxX
        let toggleMaxX = toggleButton.convert(toggleButton.bounds, to: nil).maxX
        let chromeMaxX = max(zoomMaxX, toggleMaxX)

        // Right pane card sits at window x = 8 when collapsed; content starts at 8 + collapsedLeadingClearance.
        let contentStartWindowX = 8 + sidebarState.collapsedLeadingClearance
        XCTAssertGreaterThanOrEqual(
            contentStartWindowX,
            chromeMaxX + 8,
            "Collapsed top bar content (x=\(contentStartWindowX)) must clear traffic lights (zoomMaxX=\(zoomMaxX)) and sidebar toggle (toggleMaxX=\(toggleMaxX))"
        )
        XCTAssertGreaterThanOrEqual(
            sidebarState.collapsedLeadingClearance,
            QMXTheme.collapsedSidebarLeadingClearance
        )
    }

    func testAllPrimaryMenusLayoutCleanlyWhenSidebarCollapsed() {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "test",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let store = WorkspaceStore(previewItems: [])
        let allMenuFilters: [WorkspaceFilter] = [
            .today, .veins, .docs, .journal, .topics, .sheets,
            .conversations, .tasks, .artifacts, .sources, .workers
        ]

        for filter in allMenuFilters {
            let sidebarState = WorkspaceSidebarState(isCollapsed: true)
            sidebarState.updateWindowWidth(820)
            sidebarState.updateCollapsedLeadingClearance(128)
            let root = WorkspaceRootView(
                store: store,
                brainClient: client,
                initialFilter: filter,
                previewSidebarCollapsed: true,
                sidebarState: sidebarState
            )
            let host = NSHostingView(rootView: root.frame(width: 820, height: 600))
            host.layoutSubtreeIfNeeded()
            XCTAssertGreaterThan(host.fittingSize.width, 0, "Failed layout for menu \(filter.rawValue)")
            XCTAssertLessThanOrEqual(host.fittingSize.width, 821, "Horizontal overflow in collapsed menu \(filter.rawValue)")
        }
    }

    private func settle(_ window: NSWindow) {
        RunLoop.current.run(until: Date().addingTimeInterval(0.5))
        window.displayIfNeeded()
    }
}
