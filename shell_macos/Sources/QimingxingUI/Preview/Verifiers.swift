import AppKit
import SwiftUI

@MainActor
enum StreamingEngineVerifier {
    private static func check(_ condition: Bool, _ message: String) {
        if !condition {
            fatalError("STREAMING_VERIFY FAIL: \(message)")
        }
    }

    static func runAll() {
        verifySanitizer()
        verifyBlockParserAndTables()
        verifyAdaptiveRevealer()
        verifyMonotonicHeightEngine()
        verifyMediaTableDedupe()
        print("STREAMING_VERIFY PASS")
    }

    private static func verifySanitizer() {
        check(
            StreamingMarkdownSanitizer.sanitizeInline("关键是 **高度锁定") == "关键是 **高度锁定**",
            "unclosed bold should be auto-closed"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("关键是 **") == "关键是 ",
            "dangling ** without content should be stripped"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("执行 `lsof -i") == "执行 `lsof -i`",
            "unclosed inline code should be auto-closed"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("执行 `") == "执行 ",
            "dangling backtick should be stripped"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("详见 [官方手册](https://example.com/do") == "详见 官方手册",
            "unclosed link should display readable label"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("图 ![预览](https://example.com/a.p") == "图 ",
            "unclosed image should be hidden"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("价格为 \\*100") == "价格为 \\*100",
            "escaped asterisk should not trigger closing asterisk"
        )
        check(
            StreamingMarkdownSanitizer.sanitizeInline("* 列表项") == "* 列表项",
            "list bullet should not trigger closing asterisk"
        )
    }

    private static func verifyBlockParserAndTables() {
        // 1. Settled vs activeTail split
        let split = StreamingBlockParser.parse(
            "第一段已闭合。\n\n第二段正在 **生成",
            turnId: "t1",
            isFinished: false
        )
        check(split.settled.count == 1, "expected 1 settled block, got \(split.settled.count)")
        check(split.settled.first?.kind == .paragraph("第一段已闭合。"), "settled paragraph mismatch")
        check(split.activeTail?.kind == .paragraph("第二段正在 **生成"), "activeTail mismatch")

        // 2. Unclosed fenced code block
        let unclosedCode = StreamingBlockParser.parse(
            "示例：\n\n```swift\nlet x = 1",
            turnId: "t1",
            isFinished: false
        )
        check(unclosedCode.settled.count == 1, "prose before code fence should settle")
        if case .codeBlock(let lang, let code, let isClosed)? = unclosedCode.activeTail?.kind {
            check(lang == "swift" && code == "let x = 1" && !isClosed, "unclosed code block fields mismatch")
        } else {
            check(false, "expected unclosed codeBlock as activeTail")
        }

        // 3. Wide table (>3 cols) pre-placeholder at header + separator prefix
        let wideHeaderOnly = StreamingBlockParser.parse("| A | B | C | D |\n|---", turnId: "t2", isFinished: false)
        check(wideHeaderOnly.hasAnyTable, "wide table should trigger immediately on |---")
        if case .tableNotice(_, _, let cols, let rows, let streaming, _)? = wideHeaderOnly.activeTail?.kind {
            check(cols == 4 && rows == 0 && streaming, "wide table notice mismatch: cols=\(cols) rows=\(rows)")
        } else {
            check(false, "expected wide tableNotice on activeTail")
        }

        // 4. Active pipe header buffered without flashing raw pipes
        let partialPipeHeader = StreamingBlockParser.parse("| 端口 | 进程", turnId: "t2", isFinished: false)
        check(partialPipeHeader.settled.isEmpty && partialPipeHeader.activeTail == nil, "partial pipe header should be buffered")

        // 5. False positive pipe header reverts to prose
        let falsePositive = StreamingBlockParser.parse("A | B\n普通正文继续", turnId: "t2", isFinished: false)
        if case .paragraph(let body)? = falsePositive.activeTail?.kind {
            check(body.contains("A | B"), "false-positive pipe line should revert to prose")
        } else {
            check(false, "expected reverted prose paragraph")
        }

        // 6. Mini table (<=3 cols, <=6 rows) renders inline
        let miniTableMd = """
        **端口检查结果**

        | 端口 | 进程 | 状态 |
        | --- | --- | --- |
        | 18790 | brain | 监听中 |
        | 18791 | senses | 监听中 |
        """
        let miniParsed = StreamingBlockParser.parse(miniTableMd, turnId: "t3", isFinished: true)
        check(miniParsed.activeTail == nil && miniParsed.settled.count == 2, "finished mini table should settle")
        if case .inlineTable(_, let title, let headers, let rows, let total, let streaming, let truncated, _)? = miniParsed.settled.last?.kind {
            check(title == "端口检查结果" && headers.count == 3 && rows.count == 2 && total == 2 && !streaming && !truncated, "mini inline table mismatch")
        } else {
            check(false, "expected inlineTable block")
        }

        // 7. Narrow table (>6 rows) locks to 6 rows and marks truncated
        let longNarrowRows = (1...9).map { "| \($0) | item-\($0) |" }.joined(separator: "\n")
        let longNarrowMd = "| ID | Name |\n| --- | --- |\n" + longNarrowRows
        let longNarrowParsed = StreamingBlockParser.parse(longNarrowMd, turnId: "t4", isFinished: true)
        if case .inlineTable(_, _, let headers, let rows, let total, _, let truncated, _)? = longNarrowParsed.settled.first?.kind {
            check(headers.count == 2 && rows.count == 6 && total == 9 && truncated, "long narrow table should lock at 6 rows and mark truncated")
        } else {
            check(false, "expected truncated inlineTable block")
        }

        // 8. Incomplete data row debounce in inline table
        let partialRowMd = "| 端口 | 状态 |\n| --- | --- |\n| 18790 | 监听 |\n| 8080"
        let partialRowParsed = StreamingBlockParser.parse(partialRowMd, turnId: "t5", isFinished: false)
        if case .inlineTable(_, _, _, let rows, _, _, _, _)? = partialRowParsed.activeTail?.kind {
            check(rows.count == 1, "incomplete streaming data row should be debounced")
        } else {
            check(false, "expected inlineTable with debounced row")
        }
    }

    private static func verifyAdaptiveRevealer() {
        let revealer = AdaptiveStreamRevealer()
        var finished = false
        revealer.reset(turnId: "rev_1") {
            finished = true
        }
        // Grapheme cluster safety with CJK + ZWJ emoji
        let sample = "你好👨‍👩‍👧‍👦世界🚀测试自适应追赶流输出效果是否平滑无乱码！"
        revealer.appendDelta(sample, turnId: "rev_1")
        // Ignore wrong turnId
        revealer.appendDelta("污染文本", turnId: "other_turn")

        check(revealer.currentTargetCPS(backlog: 10) == 55.0, "base CPS should be 55 when backlog <= 15")
        check(revealer.currentTargetCPS(backlog: 40) > 55.0, "catchUp CPS should accelerate when backlog > 15")

        revealer.tick(dt: 0.016)
        check(!revealer.revealedText.isEmpty, "tick should reveal characters")
        check(!revealer.revealedText.contains("污染"), "wrong turnId delta must be ignored")

        revealer.markServerTurnEnded(turnId: "rev_1")
        check(revealer.currentTargetCPS(backlog: 10) >= 120.0, "finish sprint CPS should be >= 120")
        for _ in 0..<20 {
            revealer.tick(dt: 0.016)
            if finished { break }
        }
        check(finished && revealer.revealedText == sample, "revealer should finish cleanly with exact grapheme output")
    }

    private static func verifyMonotonicHeightEngine() {
        var engine = MonotonicPanelHeightEngine(baseHeight: 120)
        let step1 = engine.evaluate(measured: 210, maxAllowed: 700, currentHeight: 120, isExpanded: true)
        check(step1.target == 210 && step1.shouldUpdate, "first expansion should update to 210")

        // Small jitter < 0.5pt should not trigger resize
        let jitter = engine.evaluate(measured: 210.25, maxAllowed: 700, currentHeight: 210, isExpanded: true)
        check(!jitter.shouldUpdate, "delta < 0.5pt should be suppressed")

        // Shrink attempt within turn must be rejected
        let shrink = engine.evaluate(measured: 180, maxAllowed: 700, currentHeight: 210, isExpanded: true)
        check(shrink.target >= 210 && !shrink.shouldUpdate, "monotonic height must never shrink within a turn")

        // Explicit collapse resets back to 120 (or idle height with staged attachments)
        let idleWithAttachment = engine.evaluate(measured: 158, maxAllowed: 700, currentHeight: 120, isExpanded: false)
        check(idleWithAttachment.target == 158 && idleWithAttachment.shouldUpdate, "idle with staged attachment must grow to 158")

        let reset = engine.evaluate(measured: 120, maxAllowed: 700, currentHeight: 212, isExpanded: false)
        check(reset.target == 120 && reset.shouldUpdate, "collapse must reset back to 120")
    }

    private static func verifyMediaTableDedupe() {
        let tableMedia = MediaItem(
            mediaId: "t_1",
            kind: "file",
            title: "表",
            fileExt: "md-table"
        )
        let imgMedia = MediaItem(
            mediaId: "img_1",
            kind: "image",
            title: "图",
            fileExt: "png"
        )
        let streamingAnswer = "结果如下：\n\n| A | B | C | D |\n|---"
        let deduped = qmxMediaWithoutInlineTables([tableMedia, imgMedia], answer: streamingAnswer)
        check(deduped.count == 1 && deduped.first?.mediaId == "img_1", "streaming table should dedupe virtual md-table")

        let noTable = qmxMediaWithoutInlineTables([tableMedia, imgMedia], answer: "仅卡片表格")
        check(noTable.count == 2, "standalone card table without inline markdown should remain in media strip")
    }
}

@MainActor
enum Phase1Verifier {
    private static func check(_ condition: Bool, _ message: String) {
        if !condition {
            fatalError("PHASE1_VERIFY FAIL: \(message)")
        }
    }

    static func runAll() {
        verifyDropPocketGeometry()
        verifyHoldToApproveAndQueue()
        verifyFilePromiseSerialization()
        print("PHASE1_VERIFY PASS")
    }

    private static func verifyDropPocketGeometry() {
        let primary = ShelfScreenBounds(
            frame: CGRect(x: 0, y: 0, width: 1440, height: 900),
            visibleFrame: CGRect(x: 0, y: 36, width: 1440, height: 839)
        )
        let secondary = ShelfScreenBounds(
            frame: CGRect(x: 1440, y: 0, width: 1920, height: 1080),
            visibleFrame: CGRect(x: 1440, y: 0, width: 1920, height: 1055)
        )

        // 1. Single screen: cursor near left docks .left, cursor near right docks .right
        let leftPlace = ScreenEdgeResolver.resolve(for: CGPoint(x: 200, y: 400), screens: [primary])
        check(leftPlace.edge == .left, "single screen left cursor should dock left")
        let leftIdleFrame = ScreenEdgeResolver.frame(for: ScreenEdgeResolver.idleEarSize, placement: leftPlace)
        check(abs(leftIdleFrame.minX - primary.visibleFrame.minX) < 0.5, "left dock must sit flush at minX")
        check(leftIdleFrame.size == CGSize(width: 48, height: 330), "idle ear size must be 48x330")

        let rightPlace = ScreenEdgeResolver.resolve(for: CGPoint(x: 1300, y: 500), screens: [primary])
        check(rightPlace.edge == .right, "single screen right cursor should dock right")

        // 2. Dual screen seam avoidance: cursor near inner seam on left monitor avoids seam and docks .left
        let dualLeftInner = ScreenEdgeResolver.resolve(for: CGPoint(x: 1410, y: 450), screens: [primary, secondary])
        check(dualLeftInner.edge == .left, "left screen with seam on right must dock to outer left edge")

        // Cursor near inner seam on right monitor avoids seam and docks .right
        let dualRightInner = ScreenEdgeResolver.resolve(for: CGPoint(x: 1460, y: 450), screens: [primary, secondary])
        check(dualRightInner.edge == .right, "right screen with seam on left must dock to outer right edge")

        // 3. Vertical clamping with 24pt top/bottom margin
        let topNear = ScreenEdgeResolver.resolve(for: CGPoint(x: 3300, y: 1075), screens: [primary, secondary])
        let topFrame = ScreenEdgeResolver.frame(for: ScreenEdgeResolver.dragExpandedSize, placement: topNear)
        check(topFrame.maxY <= secondary.visibleFrame.maxY - 24 + 0.5, "expanded shelf must clamp top edge by 24pt")
        check(abs(topFrame.maxX - secondary.visibleFrame.maxX) < 0.5, "right expanded shelf must stay anchored flush on right edge")

        let botNear = ScreenEdgeResolver.resolve(for: CGPoint(x: 3300, y: 5), screens: [primary, secondary])
        let botFrame = ScreenEdgeResolver.frame(for: ScreenEdgeResolver.dragExpandedSize, placement: botNear)
        check(botFrame.minY >= secondary.visibleFrame.minY + 24 - 0.5, "expanded shelf must clamp bottom edge by 24pt")

        // 4. Target sizes across all 3 phases + edge-anchored resize invariant
        let expSize = ScreenEdgeResolver.targetSize(for: .dragExpanded(hoveredSlot: .summary), itemCount: 0)
        check(expSize == CGSize(width: 224, height: 330), "dragExpanded size must be 224x330")
        let stashed1 = ScreenEdgeResolver.targetSize(for: .stashedStack, itemCount: 1)
        let stashed3 = ScreenEdgeResolver.targetSize(for: .stashedStack, itemCount: 5)
        check(stashed1.width == 112 && stashed1.height >= 264, "stashed 1-item size mismatch")
        check(stashed3 == CGSize(width: 112, height: 432), "stashed 3+-item size mismatch: \(stashed3)")

        let earRightFrame = ScreenEdgeResolver.frame(for: ScreenEdgeResolver.idleEarSize, placement: rightPlace)
        let expRightFrame = ScreenEdgeResolver.frame(for: expSize, placement: rightPlace)
        check(abs(earRightFrame.maxX - expRightFrame.maxX) < 0.5, "right-docked expansion must keep right edge fixed")

        // 5. Non-activating panel check
        let shelfPanel = DropShelfPanel(
            contentRect: NSRect(origin: .zero, size: ScreenEdgeResolver.idleEarSize),
            styleMask: [.nonactivatingPanel, .borderless],
            backing: .buffered,
            defer: false
        )
        check(!shelfPanel.canBecomeKey && !shelfPanel.canBecomeMain, "DropShelfPanel must never steal key/main focus")

        // 6. 3-Edge magnetic snap classification, top horizontal layout & multi-monitor fallback
        let leftSnap = ScreenEdgeResolver.snapToNearestEdge(
            CGRect(x: 40, y: 400, width: 48, height: 220),
            in: primary.visibleFrame
        )
        check(leftSnap.edge == .left && leftSnap.x == primary.visibleFrame.minX, "drag near left edge must snap .left")

        let rightSnap = ScreenEdgeResolver.snapToNearestEdge(
            CGRect(x: 1360, y: 400, width: 48, height: 220),
            in: primary.visibleFrame
        )
        check(rightSnap.edge == .right && rightSnap.x == primary.visibleFrame.maxX, "drag near right edge must snap .right")

        let topSnap = ScreenEdgeResolver.snapToNearestEdge(
            CGRect(x: 570, y: 810, width: 300, height: 44),
            in: primary.visibleFrame
        )
        check(topSnap.edge == .top && topSnap.y == primary.visibleFrame.maxY && abs(topSnap.x - 720) < 0.5, "drag near top edge must snap .top")

        let topIdle = ScreenEdgeResolver.targetSize(for: .idleEar, edge: .top, itemCount: 0)
        let topExp = ScreenEdgeResolver.targetSize(for: .dragExpanded(hoveredSlot: nil), edge: .top, itemCount: 0)
        let topStash = ScreenEdgeResolver.targetSize(for: .stashedStack, edge: .top, itemCount: 4)
        check(topIdle == CGSize(width: 300, height: 44), "top idle size must be 300x44")
        check(topExp == CGSize(width: 450, height: 184), "top expanded size must be 450x184")
        check(topStash == CGSize(width: 519, height: 88), "top stashed 3+ size mismatch: \(topStash)")

        let restoredTop = ScreenEdgeResolver.resolveFromSaved(topSnap, screens: [primary, secondary])
        let topDockFrame = ScreenEdgeResolver.frame(for: topIdle, placement: restoredTop)
        check(abs(topDockFrame.maxY - primary.visibleFrame.maxY) < 0.5 && abs(topDockFrame.midX - topSnap.x) < 0.5, "top dock must sit flush at top visibleFrame and keep horizontal anchor")

        // Disconnected monitor fallback: saved position on secondary falls back cleanly onto primary
        let offlineFallback = ScreenEdgeResolver.resolveFromSaved(
            SavedShelfPosition(x: 2400, y: 800, edge: .right),
            screens: [primary]
        )
        let offlineFrame = ScreenEdgeResolver.frame(for: ScreenEdgeResolver.idleEarSize, placement: offlineFallback)
        check(primary.visibleFrame.contains(offlineFrame), "disconnected monitor saved coords must clamp onto active screen")
    }

    private static func verifyHoldToApproveAndQueue() {
        let now = Date()
        var hold = HoldToApproveState(appearedAt: now)
        check(!hold.canClickInReduceMotion(now: now.addingTimeInterval(0.20)), "reduce motion must wait 400ms cooldown")
        check(hold.canClickInReduceMotion(now: now.addingTimeInterval(0.45)), "reduce motion should unlock after 400ms")

        hold.beginHold()
        // Early release at 0.25s must cancel and reset progress
        for _ in 0..<5 {
            let triggered = hold.advance(dt: 0.05)
            check(!triggered, "0.25s hold must not trigger approval")
        }
        check(hold.progress > 0.4 && hold.progress < 0.7, "progress should be ~0.55 at 0.25s")
        hold.cancelHold()
        check(hold.progress == 0 && !hold.didTrigger, "early release must reset progress to 0")

        // Full 0.45s hold triggers once
        hold.beginHold()
        var triggeredCount = 0
        for _ in 0..<10 {
            if hold.advance(dt: 0.05) {
                triggeredCount += 1
            }
        }
        check(triggeredCount == 1 && hold.didTrigger, "0.45s hold must trigger exactly once")

        // Stacked queue model
        let queue = ApprovalQueueModel()
        let item1 = PendingApprovalItem(approvalId: "a1", turnId: "t1", toolName: "browser_act", riskLevel: "confirm", summary: "1", details: [:], options: [], isClarification: false, allowRemember: true, timeoutSec: 60)
        let item2 = PendingApprovalItem(approvalId: "a2", turnId: "t1", toolName: "macos_mail_draft", riskLevel: "confirm", summary: "2", details: [:], options: [], isClarification: false, allowRemember: true, timeoutSec: 60)
        queue.sync([item1, item2])
        check(queue.items.count == 2 && queue.currentItem?.approvalId == "a1", "queue should start on first item")
        queue.step(by: 1)
        check(queue.currentItem?.approvalId == "a2", "queue step should advance to second item")
        queue.remove(approvalId: "a2")
        check(queue.currentItem?.approvalId == "a1", "removing resolved item should keep valid selection")
    }

    private static func verifyFilePromiseSerialization() {
        let csv = QMXFilePromiseSerializer.csvData(
            columns: ["名称", "备注"],
            rows: [["启明星", "支持 \"引号\", 逗号"]]
        )
        let csvStr = String(data: csv, encoding: .utf8) ?? ""
        check(csv.starts(with: [0xEF, 0xBB, 0xBF]), "CSV must include UTF-8 BOM for Excel/Numbers")
        check(csvStr.contains("\"支持 \"\"引号\"\", 逗号\""), "CSV must RFC-4180 escape quotes and commas")

        check(QMXFilePromiseSerializer.fileExtension(forLanguage: "python") == "py", "python -> .py")
        check(QMXFilePromiseSerializer.fileExtension(forLanguage: "swift") == "swift", "swift -> .swift")
        check(
            QMXFilePromiseSerializer.suggestedFilename(for: .table(title: "端口/状态:检查", columns: ["A"], rows: [["1"]])) == "端口_状态_检查.csv",
            "table filename must sanitize invalid path chars and append .csv"
        )

        // Lazy write check
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("qmx_promise_test_\(UUID().uuidString.prefix(6))", isDirectory: true)
        try? FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let targetURL = tmpDir.appendingPathComponent("out.csv")
        try? QMXFilePromiseSerializer.write(
            payload: .table(title: "Test", columns: ["Col"], rows: [["Val"]]),
            to: targetURL
        )
        check(FileManager.default.fileExists(atPath: targetURL.path), "lazy write must produce target CSV file")
    }
}

@MainActor
enum Phase2Verifier {
    private static func check(_ condition: Bool, _ message: String) {
        if !condition {
            fatalError("PHASE2_VERIFY FAIL: \(message)")
        }
    }

    static func runAll() {
        verifyDualStateHotkey()
        verifySpatialLassoGeometry()
        verifyWalkieTalkiePanel()
        print("PHASE2_VERIFY PASS")
    }

    private static func verifyDualStateHotkey() {
        // 1. Tap < 220ms
        var tapState = DualStateHotkeyState()
        tapState.handlePress(at: 10.00)
        check(tapState.phase == .pendingTap, "press must enter pendingTap")
        check(tapState.handleThresholdTick(at: 10.15) == .none, "<220ms tick must not trigger hold")
        check(tapState.handleRelease(at: 10.18) == .tap, "release before 220ms must trigger tap")
        check(tapState.phase == .idle, "tap release must return to idle")

        // 2. Hold >= 220ms
        var holdState = DualStateHotkeyState()
        holdState.handlePress(at: 20.00)
        check(holdState.handleThresholdTick(at: 20.22) == .holdStart, ">=220ms tick must start hold")
        check(holdState.phase == .holding, "phase must be holding")
        check(holdState.handleRelease(at: 21.50) == .holdEnd, "release after hold must trigger holdEnd")
        check(holdState.phase == .idle, "holdEnd must reset to idle")

        // 3. Cancel during hold (Esc)
        var cancelState = DualStateHotkeyState()
        cancelState.handlePress(at: 30.00)
        check(cancelState.handleThresholdTick(at: 30.25) == .holdStart, "expected holdStart")
        check(cancelState.cancel() == .holdCancel, "cancel during hold must emit holdCancel")
        check(cancelState.handleRelease(at: 30.40) == .none, "release after cancel must be no-op")
    }

    private static func verifySpatialLassoGeometry() {
        // Normalized rect from reverse drag
        let norm = SpatialLassoGeometry.normalizedRect(
            from: CGPoint(x: 400, y: 600),
            to: CGPoint(x: 200, y: 450)
        )
        check(norm == CGRect(x: 200, y: 450, width: 200, height: 150), "normalizedRect mismatch")

        // AppKit bottom-left -> display-local top-left
        let screenFrame = CGRect(x: 1440, y: 0, width: 1920, height: 1080)
        let appKitSelection = CGRect(x: 1640, y: 680, width: 300, height: 200)
        let localRect = SpatialLassoGeometry.displayLocalSourceRect(
            selection: appKitSelection,
            screenFrame: screenFrame
        )
        check(
            localRect == CGRect(x: 200, y: 200, width: 300, height: 200),
            "displayLocalSourceRect coordinate flip mismatch: \(localRect)"
        )

        // Popover placement below selection + clamping inside visibleFrame
        let visible = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let size = CGSize(width: 340, height: 152)
        let below = SpatialLassoGeometry.popoverFrame(
            for: CGRect(x: 500, y: 500, width: 240, height: 160),
            popoverSize: size,
            visibleFrame: visible
        )
        check(abs(below.maxY - 490) < 0.5 && abs(below.minX - 500) < 0.5, "popover should sit 10pt below selection")

        // Selection near bottom edge flips above selection
        let nearBottom = SpatialLassoGeometry.popoverFrame(
            for: CGRect(x: 1200, y: 20, width: 200, height: 120),
            popoverSize: size,
            visibleFrame: visible
        )
        check(nearBottom.minY >= 150 - 0.5 && nearBottom.maxX <= visible.maxX - 12 + 0.5, "bottom selection must flip above and clamp right edge")

        // Inline artifact extraction for markdown card files
        let tmpFile = FileManager.default.temporaryDirectory
            .appendingPathComponent("qmx_lasso_artifact_\(UUID().uuidString.prefix(6)).md")
        try? "Translated English output".write(to: tmpFile, atomically: true, encoding: .utf8)
        defer { try? FileManager.default.removeItem(at: tmpFile) }
        let cap = ArtifactCapsuleItem(id: "c1", turnId: "t1", title: "译文卡片", path: tmpFile.path, mediaType: "text", actions: [])
        let extracted = SpatialLassoGeometry.extractInlineArtifactText(media: [], capsules: [cap])
        check(extracted.contains("Translated English output"), "extractInlineArtifactText must inline .md artifact content")
    }

    private static func verifyWalkieTalkiePanel() {
        let capsulePanel = WalkieTalkieCapsulePanel(
            contentRect: NSRect(x: 0, y: 0, width: 360, height: 58),
            styleMask: [.nonactivatingPanel, .borderless],
            backing: .buffered,
            defer: false
        )
        check(!capsulePanel.canBecomeKey && !capsulePanel.canBecomeMain, "WalkieTalkieCapsulePanel must never steal key/main focus")
    }
}

@MainActor
enum Phase3Verifier {
    private static func check(_ condition: Bool, _ message: String) {
        if !condition {
            fatalError("PHASE3_VERIFY FAIL: \(message)")
        }
    }

    static func runAll() {
        verifyCapturedSelectionAndPrompt()
        verifyPasteboardSnapshotRoundTrip()
        verifyDragShakeDetector()
        verifyNotificationRoutesAndToast()
        verifyPermissionGuide()
        print("PHASE3_VERIFY PASS")
    }

    private static func verifyCapturedSelectionAndPrompt() {
        check(
            CapturedSelectionContext.make(text: "   \n\t ", appName: "Notes", bundleId: "com.apple.Notes") == nil,
            "whitespace-only selection must be ignored"
        )
        let lines = (1...18).map { "let line\($0) = \($0)" }.joined(separator: "\n")
        guard let ctx = CapturedSelectionContext.make(text: lines, appName: "Xcode", bundleId: "com.apple.dt.Xcode") else {
            check(false, "valid multiline selection must succeed")
            return
        }
        check(ctx.lineCount == 18 && ctx.summaryLabel == "已捕获 · Xcode 选区 · 18 行", "summaryLabel mismatch: \(ctx.summaryLabel)")

        let prompt = GhostWriteEngine.formatPromptWithSelection(userPrompt: "优化这段代码", selection: ctx)
        check(prompt.contains("Xcode") && prompt.contains("let line18 = 18") && prompt.contains("优化这段代码"), "formatted ghost write prompt missing fields")
    }

    private static func verifyPasteboardSnapshotRoundTrip() {
        let items = [
            PasteboardSnapshotItem(entries: [
                .init(typeRawValue: NSPasteboard.PasteboardType.string.rawValue, data: Data("原始剪贴板内容".utf8)),
                .init(typeRawValue: "com.example.custom-type", data: Data([0xDE, 0xAD, 0xBE, 0xEF])),
            ])
        ]
        check(PasteboardSnapshot.roundTripVerify(items: items), "pasteboard snapshot must losslessly preserve multi-type items")
    }

    private static func verifyDragShakeDetector() {
        var detector = DragShakeDetector()

        // Linear drag in one direction must not trigger
        check(!detector.record(x: 100, at: 1.00), "initial sample should not trigger")
        check(!detector.record(x: 120, at: 1.05), "linear drag step 1 should not trigger")
        check(!detector.record(x: 140, at: 1.10), "linear drag step 2 should not trigger")
        check(!detector.record(x: 165, at: 1.15), "linear drag step 3 should not trigger")

        // Micro-jitter < 12pt must not trigger
        check(!detector.record(x: 158, at: 1.18), "micro jitter should be ignored")

        // 3 rapid reversals >= 12pt within 400ms must trigger
        var fast = DragShakeDetector()
        check(!fast.record(x: 500, at: 2.00), "start")
        check(!fast.record(x: 524, at: 2.07), "right move")
        check(!fast.record(x: 496, at: 2.14), "reversal 1")
        check(!fast.record(x: 530, at: 2.21), "reversal 2")
        check(fast.record(x: 498, at: 2.28), "reversal 3 within 400ms must trigger")

        // Immediate follow-up inside 1.2s cooldown must be suppressed
        check(!fast.record(x: 530, at: 2.35), "cooldown must suppress immediate repeat")
        check(!fast.record(x: 495, at: 2.42), "cooldown must suppress reversal 1")

        // Slow reversals > 400ms must reset and not trigger
        var slow = DragShakeDetector()
        check(!slow.record(x: 500, at: 5.00), "slow start")
        check(!slow.record(x: 524, at: 5.20), "slow right")
        check(!slow.record(x: 496, at: 5.45), "window expired -> reset")
        check(!slow.record(x: 530, at: 5.65), "only reversal 1 after reset")
    }

    private static func verifyNotificationRoutesAndToast() {
        let routes: [NotificationRoute] = [
            .quickEntry,
            .workspace(taskId: "task_123"),
            .settings(tab: "general"),
            .systemURL("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"),
            .none,
        ]
        for route in routes {
            let info = route.toUserInfo()
            let parsed = NotificationRoute.from(userInfo: info)
            check(parsed == route, "NotificationRoute round-trip mismatch for \(route)")
        }
        check(
            NotificationRoute.from(userInfo: ["task_id": "legacy_42"]) == .workspace(taskId: "legacy_42"),
            "legacy task_id fallback must map to .workspace"
        )
        check(
            NotificationRoute.quickEntry.categoryIdentifier == DesktopActions.notificationCategoryResult,
            "quickEntry category mismatch"
        )
        check(
            NotificationRoute.settings(tab: nil).categoryIdentifier == DesktopActions.notificationCategorySettings,
            "settings category mismatch"
        )
        check(TaskToastController.bannerSize == NSSize(width: 436, height: 106), "TaskToast banner size mismatch")
    }

    private static func verifyPermissionGuide() {
        let dragKinds = SystemPermissionKind.allCases.filter(\.supportsDragDrop)
        check(dragKinds == [.accessibility, .screenRecording], "only accessibility & screenRecording support TCC drag-drop")
        for kind in SystemPermissionKind.allCases {
            check(URL(string: kind.settingsURLString) != nil, "invalid settings URL for \(kind)")
        }
        let bundleURL = PermissionGuideHelper.resolvedAppBundleURL()
        check(bundleURL.isFileURL, "resolved app bundle URL must be a file URL")
        let iconView = DraggableAppBundleIconView(iconSize: 46)
        check(iconView.acceptsFirstMouse(for: nil), "drag icon must accept first mouse click while Settings is frontmost")
        check(DraggableAppBundleIconView.supportedDragMask == [.copy, .link], "drag mask mismatch")
    }
}
