import AppKit
import SwiftUI
import XCTest
@testable import QimingxingUI

final class RichVisualsTests: XCTestCase {
    func testChartSpecParsesSingleSeriesAndMultiSeries() {
        let singleJSON = """
        {
          "type": "bar",
          "title": "启动耗时对比",
          "unit": "ms",
          "data": [
            {"label": "Python", "value": 180},
            {"label": "Go", "value": 18},
            {"label": "Rust", "value": 9}
          ]
        }
        """
        let spec = QMXChartSpec.parse(singleJSON)
        XCTAssertNotNil(spec)
        XCTAssertEqual(spec?.type, .bar)
        XCTAssertEqual(spec?.unit, "ms")
        XCTAssertEqual(spec?.series.count, 1)
        XCTAssertEqual(spec?.series.first?.data.count, 3)

        let csv = spec?.toCSV() ?? ""
        XCTAssertTrue(csv.contains("Python,180"))
        XCTAssertTrue(csv.contains("Rust,9"))

        let multiJSON = """
        {
          "type": "line",
          "title": "月度耗时趋势",
          "series": [
            {"name": "冷启动", "data": [{"label": "1月", "value": 3.0}, {"label": "2月", "value": 1.0}]},
            {"name": "热启动", "data": [{"label": "1月", "value": 0.4}, {"label": "2月", "value": 0.25}]}
          ]
        }
        """
        let multi = QMXChartSpec.parse(multiJSON)
        XCTAssertEqual(multi?.type, .line)
        XCTAssertEqual(multi?.series.count, 2)
        XCTAssertTrue((multi?.toCSV() ?? "").contains("冷启动,热启动"))
    }

    func testChartSpecRejectsMalformedInput() {
        XCTAssertNil(QMXChartSpec.parse("not json"))
        XCTAssertNil(QMXChartSpec.parse("{\"type\":\"bar\",\"data\":[]}"))
    }

    func testMermaidParserFlowchartAndSequence() {
        let flowRaw = """
        flowchart TD
          A([用户输入]) --> B[Quick Entry]
          B -->|WebSocket| C{Brain 路由}
          C -.->|检索| D[Web / 图库]
          C ==> E((Native 渲染))
        """
        let parsedFlow = QMXMermaidParser.parse(flowRaw)
        guard case .flowchart(let flow) = parsedFlow else {
            return XCTFail("Expected flowchart")
        }
        XCTAssertEqual(flow.direction, .topDown)
        XCTAssertEqual(flow.nodes.count, 5)
        XCTAssertEqual(flow.edges.count, 4)
        XCTAssertEqual(flow.nodes.first(where: { $0.id == "A" })?.shape, .pill)
        XCTAssertEqual(flow.nodes.first(where: { $0.id == "C" })?.shape, .diamond)
        XCTAssertEqual(flow.edges[1].label, "WebSocket")
        XCTAssertEqual(flow.edges[2].style, .dashed)
        XCTAssertEqual(flow.edges[3].style, .thick)
        XCTAssertGreaterThanOrEqual(flow.layers().count, 4)

        let seqRaw = """
        sequenceDiagram
          participant UI as 启明星壳
          participant Brain as Brain 服务
          UI->>Brain: input.text
          Brain-->>UI: output.text_delta
        """
        let parsedSeq = QMXMermaidParser.parse(seqRaw)
        guard case .sequence(let seq) = parsedSeq else {
            return XCTFail("Expected sequence diagram")
        }
        XCTAssertEqual(seq.participants.count, 2)
        XCTAssertEqual(seq.participants[0].label, "启明星壳")
        XCTAssertEqual(seq.messages.count, 2)
        XCTAssertFalse(seq.messages[0].dashed)
        XCTAssertTrue(seq.messages[1].dashed)

        // Unsupported diagram kind gracefully falls back
        XCTAssertNil(QMXMermaidParser.parse("gantt\n  title Demo"))
    }

    func testStructuredCardParsers() {
        let metricsPipe = """
        冷启动 | 1.0s | 优化 66%
        内存占用 | 345 MB | +0
        """
        let metrics = QMXStructuredCardParser.parseMetrics(metricsPipe)
        XCTAssertEqual(metrics?.items.count, 2)
        XCTAssertEqual(metrics?.items[0].value, "1.0s")
        XCTAssertEqual(metrics?.items[0].tone, .positive)

        let timelineText = """
        - [done] 接收输入：完成上下文切片
        - [active] 搜索配图：正在从 Wikimedia 拉取缩略图
        - [pending] 输出渲染：等待媒体条更新
        """
        let timeline = QMXStructuredCardParser.parseTimeline(timelineText)
        XCTAssertEqual(timeline?.steps.count, 3)
        XCTAssertEqual(timeline?.steps[0].status, .done)
        XCTAssertEqual(timeline?.steps[1].status, .active)
        XCTAssertEqual(timeline?.steps[2].status, .pending)

        let compJSON = """
        {
          "left": {"title": "Python", "subtitle": "开发快", "points": ["生态丰富", "胶水语言之王"]},
          "right": {"title": "Rust", "subtitle": "性能高", "points": ["零成本抽象", "无 GC 内存安全"]}
        }
        """
        let comp = QMXStructuredCardParser.parseComparison(compJSON)
        XCTAssertEqual(comp?.columns.count, 2)
        XCTAssertEqual(comp?.columns[1].title, "Rust")
    }

    @MainActor
    func testExpandedMediaStripNeverOverflowsContainerWidthAcrossResize() async throws {
        // 1. Direct metrics verification across narrow -> wide widths (including < minTileWidth)
        let expectedColumns: [(CGFloat, Int)] = [
            (120, 1),
            (268, 1),
            (360, 2),
            (560, 3),
            (820, 4),
            (1120, 4),
        ]
        for (width, expectedColCount) in expectedColumns {
            let m = MediaWrapGridLayout.metrics(for: width, itemCount: 4)
            XCTAssertEqual(m.columns, expectedColCount, "Unexpected column count at width \(width)")
            let usedWidth = CGFloat(m.columns) * m.tileWidth + CGFloat(max(0, m.columns - 1)) * 10
            XCTAssertLessThanOrEqual(usedWidth, width + 0.01, "Grid row width \(usedWidth) exceeded container \(width)")
        }

        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx-media-strip-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let specs: [(String, Int, Int, NSColor)] = [
            ("wide", 1600, 900, .systemBlue),
            ("ultrawide", 2100, 900, .systemOrange),
            ("square", 600, 600, .systemGreen),
            ("tall", 600, 1200, .systemPurple),
        ]

        var items: [MediaItem] = []
        for (idx, spec) in specs.enumerated() {
            let (name, w, h, color) = spec
            let url = tempDir.appendingPathComponent("\(name).png")
            guard let rep = NSBitmapImageRep(
                bitmapDataPlanes: nil,
                pixelsWide: w,
                pixelsHigh: h,
                bitsPerSample: 8,
                samplesPerPixel: 4,
                hasAlpha: true,
                isPlanar: false,
                colorSpaceName: .deviceRGB,
                bytesPerRow: 0,
                bitsPerPixel: 0
            ) else {
                XCTFail("Failed to allocate bitmap for \(name)")
                return
            }
            NSGraphicsContext.saveGraphicsState()
            if let ctx = NSGraphicsContext(bitmapImageRep: rep) {
                NSGraphicsContext.current = ctx
                color.setFill()
                NSRect(x: 0, y: 0, width: w, height: h).fill()
            }
            NSGraphicsContext.restoreGraphicsState()
            guard let pngData = rep.representation(using: .png, properties: [:]) else {
                XCTFail("Failed to encode PNG for \(name)")
                return
            }
            try pngData.write(to: url)

            let item = MediaItem(
                mediaId: "test-\(idx)-\(name)-\(UUID().uuidString.prefix(6))",
                kind: "image",
                title: "Test Image \(name)",
                localPath: url.path,
                mimeType: "image/png",
                width: w,
                height: h,
                sourceTitle: "Very Long Source Attribution Title That Should Truncate Cleanly \(name)",
                license: "CC BY-SA 4.0"
            )
            _ = await MediaThumbnailCache.shared.thumbnail(for: item)
            items.append(item)
        }

        // 2. Unconstrained hosting view must not inherit oversized intrinsic width from long captions
        let unconstrainedHost = NSHostingView(
            rootView: MediaStripView(media: items, mode: .expanded, contextTitle: "工作区")
        )
        unconstrainedHost.layoutSubtreeIfNeeded()
        XCTAssertLessThanOrEqual(
            unconstrainedHost.fittingSize.width,
            268,
            "Unconstrained MediaStripView intrinsic width \(unconstrainedHost.fittingSize.width) exceeded 268pt"
        )

        // 3. Dynamic resize sequence simulating narrowing, widening, and narrowing back down
        let host = NSHostingView(
            rootView: AnyView(
                MediaStripView(media: items, mode: .expanded, contextTitle: "工作区")
                    .frame(width: 560, alignment: .topLeading)
            )
        )
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 560, height: 800),
            styleMask: [.borderless],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        host.layoutSubtreeIfNeeded()
        try await Task.sleep(nanoseconds: 80_000_000)

        var recordedHeights: [CGFloat] = []
        let sequence: [CGFloat] = [268, 360, 560, 820, 1120, 268]
        for width in sequence {
            host.rootView = AnyView(
                MediaStripView(media: items, mode: .expanded, contextTitle: "工作区")
                    .frame(width: width, alignment: .topLeading)
            )
            window.setContentSize(NSSize(width: width, height: 1200))
            host.frame = NSRect(x: 0, y: 0, width: width, height: 1200)
            host.layoutSubtreeIfNeeded()
            let fitting = host.fittingSize
            XCTAssertLessThanOrEqual(
                fitting.width,
                width + 1.0,
                "Expanded MediaStripView overflowed width \(width): fittingWidth=\(fitting.width)"
            )
            XCTAssertGreaterThan(fitting.height, 0, "Expected positive height at width \(width)")
            recordedHeights.append(fitting.height)
        }

        // [0]=268 (4 rows), [1]=360 (2 rows), [2]=560 (2 rows), [3]=820 (1 row), [4]=1120 (1 row), [5]=268 (4 rows)
        XCTAssertGreaterThan(recordedHeights[0], recordedHeights[1], "Expected height(268) > height(360)")
        XCTAssertGreaterThan(recordedHeights[1], recordedHeights[3], "Expected height(360) > height(820)")
        XCTAssertEqual(
            recordedHeights[5],
            recordedHeights[0],
            accuracy: 1.0,
            "Expected narrowing back to 268pt to restore identical row height"
        )
    }
}
