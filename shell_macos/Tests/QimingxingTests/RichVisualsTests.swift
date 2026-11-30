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
}
