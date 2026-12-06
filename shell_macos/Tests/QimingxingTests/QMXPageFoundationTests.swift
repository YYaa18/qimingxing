import AppKit
import SwiftUI
import XCTest
@testable import QimingxingUI

@MainActor
final class QMXPageFoundationTests: XCTestCase {
    func testPageHeaderFitsNarrowWorkbenchContentWidth() {
        let header = QMXPageHeader(
            title: "专职代理",
            statusText: "共 12 位 · 9 位在岗"
        ) {
            Button("刷新") {}.buttonStyle(.qmxIcon)
            Button("新建专职代理") {}.buttonStyle(.qmxProminent)
        }
        let host = NSHostingView(rootView: header.frame(width: 764))
        host.layoutSubtreeIfNeeded()

        XCTAssertLessThanOrEqual(host.fittingSize.width, 765)
        XCTAssertLessThanOrEqual(host.fittingSize.height, 45)
    }

    func testToolbarControlsShareOneCompactRow() {
        let toolbar = HStack(spacing: QMXSpacing.ms) {
            QMXSegmentedControl(
                options: [("all", "全部"), ("builtin", "内置"), ("custom", "自定义")],
                selection: .constant("all")
            )
            Spacer(minLength: QMXSpacing.sm)
            QMXSearchField(text: .constant(""), placeholder: "搜索名称、能力包或 @别名…")
        }
        let host = NSHostingView(rootView: toolbar.frame(width: 764))
        host.layoutSubtreeIfNeeded()

        XCTAssertLessThanOrEqual(host.fittingSize.width, 765)
        XCTAssertLessThanOrEqual(host.fittingSize.height, 40)
    }

    func testToolbarSegmentedStyleFitsCompactRow() {
        let toolbar = HStack(spacing: QMXSpacing.ms) {
            QMXSegmentedControl(
                options: [("all", "全部"), ("builtin", "内置"), ("custom", "自定义")],
                selection: .constant("all"),
                style: .toolbar
            )
            Spacer(minLength: QMXSpacing.sm)
            QMXSearchField(text: .constant(""), placeholder: "搜索名称、能力包或 @别名…")
        }
        let host = NSHostingView(rootView: toolbar.frame(width: 764))
        host.layoutSubtreeIfNeeded()

        XCTAssertLessThanOrEqual(host.fittingSize.width, 765)
        XCTAssertLessThanOrEqual(host.fittingSize.height, 32)
    }

    func testSheetScaffoldKeepsStableEditingSize() {
        let sheet = QMXSheetScaffold(
            title: "模型与思考",
            subtitle: "思考强度、最大步数与返工上限",
            indexLabel: "02",
            actions: {
                Button("完成") {}.buttonStyle(.qmxProminent)
            },
            content: {
                QMXInputField(label: "模型", placeholder: "选择模型", text: .constant(""))
            }
        )
        let host = NSHostingView(rootView: sheet)
        host.layoutSubtreeIfNeeded()

        XCTAssertEqual(host.fittingSize.width, 520, accuracy: 0.5)
        XCTAssertEqual(host.fittingSize.height, 420, accuracy: 0.5)
    }

    func testLongPageStateMessageWrapsWithoutHorizontalOverflow() {
        let state = QMXPageStateView(
            style: .error,
            title: "专职代理加载失败",
            message: "无法连接本地 Brain 服务。请确认服务已经启动，然后重新加载；如果问题持续存在，请查看诊断信息。",
            actionTitle: "重新加载",
            action: {}
        )
        let host = NSHostingView(rootView: state.frame(width: 400))
        host.layoutSubtreeIfNeeded()

        XCTAssertLessThanOrEqual(host.fittingSize.width, 401)
        XCTAssertLessThanOrEqual(host.fittingSize.height, 260)
    }
}
