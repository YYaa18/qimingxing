import AppKit
import SwiftUI
import XCTest
@testable import QimingxingUI

final class UXOverhaulTests: XCTestCase {
    func testMonotonicPanelHeightEngineAllowShrink() {
        var engine = MonotonicPanelHeightEngine(baseHeight: 120)

        let grown = engine.evaluate(measured: 420, maxAllowed: 760, currentHeight: 120, isExpanded: true)
        XCTAssertEqual(grown.target, 420, accuracy: 0.5)
        XCTAssertTrue(grown.shouldUpdate)

        let kept = engine.evaluate(measured: 280, maxAllowed: 760, currentHeight: 420, isExpanded: true, allowShrink: false)
        XCTAssertEqual(kept.target, 420, accuracy: 0.5)
        XCTAssertFalse(kept.shouldUpdate)

        let shrunk = engine.evaluate(measured: 280, maxAllowed: 760, currentHeight: 420, isExpanded: true, allowShrink: true)
        XCTAssertEqual(shrunk.target, 280, accuracy: 0.5)
        XCTAssertTrue(shrunk.shouldUpdate)
    }

    @MainActor
    func testCompletedStatusSummaryReplacesProgressiveVerb() {
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在联网检索…", elapsedSec: 3.4),
            "已联网检索 · 3.4s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "正在思考与调度", elapsedSec: 1.2),
            "已完成思考 · 1.2s"
        )
        XCTAssertEqual(
            QuickEntryRootView.completedStatusSummary(toolLabel: "", elapsedSec: 0.02),
            "已完成 · 0.1s"
        )
    }

    func testApprovalDetailOrderAndRiskTiering() {
        let sorted = ApprovalDetailOrder.sortedKeys([
            "reason", "custom_z", "preview_image_path", "path", "operation", "command", "custom_a"
        ])
        XCTAssertEqual(sorted, ["operation", "path", "command", "reason", "custom_a", "custom_z"])
        XCTAssertFalse(sorted.contains("preview_image_path"))

        XCTAssertFalse(ApprovalDetailOrder.requiresHold(riskLevel: "confirm", toolName: "files_write"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "high", toolName: "shell_exec"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "danger", toolName: "files_delete"))
        XCTAssertTrue(ApprovalDetailOrder.requiresHold(riskLevel: "confirm", toolName: "browser_act"))
    }

    func testShortcutFormatterSymbols() {
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "cmd+shift+space"), "⇧⌘Space")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+l"), "⌥L")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "ctrl+opt+k"), "⌃⌥K")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "right_option"), "右 ⌥")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: ""), "未设置")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+i"), "⌥I")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+w"), "⌥W")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+t"), "⌥T")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "command+,"), "⌘,")
        XCTAssertEqual(ShortcutFormatter.displaySymbols(for: "option+shift+w"), "⌥⇧W")
    }

    @MainActor
    func testMenuBarPopoverCompactFittingSizeAndDefaultActionHotkeys() {
        let defaults = UserDefaults.standard
        let savedInsert = defaults.object(forKey: ShortcutFormatter.insertAtCursorDefaultsKey)
        let savedWorkspace = defaults.object(forKey: ShortcutFormatter.workspaceDefaultsKey)
        defaults.removeObject(forKey: ShortcutFormatter.insertAtCursorDefaultsKey)
        defaults.removeObject(forKey: ShortcutFormatter.workspaceDefaultsKey)
        defer {
            if let savedInsert { defaults.set(savedInsert, forKey: ShortcutFormatter.insertAtCursorDefaultsKey) }
            if let savedWorkspace { defaults.set(savedWorkspace, forKey: ShortcutFormatter.workspaceDefaultsKey) }
        }

        let supervisor = ProcessSupervisor()
        let desktop = DesktopActions()
        let audio = AudioStreamPlayer()
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "1.3.0",
            desktopActions: desktop,
            audioPlayer: audio
        )
        XCTAssertEqual(client.insertAtCursorHotkey, "")
        XCTAssertEqual(client.workspaceHotkey, "option+w")

        let popover = MenuBarPopoverView(
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onOpenQuickEntry: {},
            onOpenInsert: {},
            onOpenDropPocket: {},
            onSpatialLasso: {},
            onOpenSettings: {},
            onOpenWorkspace: {},
            onQuit: {}
        )
        let host = NSHostingView(rootView: popover)
        host.layoutSubtreeIfNeeded()
        let fitting = host.fittingSize
        XCTAssertEqual(fitting.width, 264, accuracy: 1.0)
        XCTAssertGreaterThan(fitting.height, 250)
        XCTAssertLessThanOrEqual(fitting.height, 455, "MenuBarPopoverView fitting height inflated: \(fitting.height)")
    }

    @MainActor
    func testAppearanceModeDefaultsAndMapping() {
        let defaults = UserDefaults.standard
        let saved = defaults.object(forKey: QMXAppearanceMode.defaultsKey)
        defaults.removeObject(forKey: QMXAppearanceMode.defaultsKey)
        defer {
            if let saved {
                defaults.set(saved, forKey: QMXAppearanceMode.defaultsKey)
            } else {
                defaults.removeObject(forKey: QMXAppearanceMode.defaultsKey)
            }
        }

        XCTAssertEqual(QMXAppearanceMode.current, .system)
        XCTAssertNil(QMXAppearanceMode.system.nsAppearance)
        XCTAssertEqual(QMXAppearanceMode.light.nsAppearance?.name, .aqua)
        XCTAssertEqual(QMXAppearanceMode.dark.nsAppearance?.name, .darkAqua)
        XCTAssertEqual(QMXAppearanceMode.system.label, "跟随系统")
        XCTAssertEqual(QMXAppearanceMode.light.label, "浅色")
        XCTAssertEqual(QMXAppearanceMode.dark.label, "深色")

        QMXAppearanceMode.apply(.dark)
        XCTAssertEqual(QMXAppearanceMode.current, .dark)
        QMXAppearanceMode.apply(.light)
        XCTAssertEqual(QMXAppearanceMode.current, .light)
    }

    func testWorkspaceThreadDisplayTitleAndStaleWaiting() {
        let now = Date()
        let old = now.addingTimeInterval(-3600)
        let recent = now.addingTimeInterval(-60)

        let substantive = WorkspaceItem(
            id: "1",
            kind: .answer,
            title: "对比分析",
            prompt: "请对比 SwiftUI 和 AppKit 的渲染性能差异",
            body: "详细对比如下",
            status: "completed",
            progress: 100,
            path: "/tmp/1",
            createdAt: now.addingTimeInterval(-120),
            updatedAt: now.addingTimeInterval(-120)
        )
        let signoff = WorkspaceItem(
            id: "2",
            kind: .answer,
            title: "睡了",
            prompt: "睡了，明天再说",
            body: "晚安",
            status: "completed",
            progress: 100,
            path: "/tmp/2",
            createdAt: now,
            updatedAt: now
        )
        let thread = WorkspaceThread(id: "t1", day: now, turns: [substantive, signoff])
        XCTAssertEqual(thread.displayTitle, "请对比 SwiftUI 和 AppKit 的渲染性能差异")

        let staleItem = WorkspaceItem(
            id: "3",
            kind: .answer,
            title: "挂起",
            prompt: "等待测试",
            body: "",
            status: "waiting",
            progress: 0,
            path: "/tmp/3",
            createdAt: old,
            updatedAt: old
        )
        let freshItem = WorkspaceItem(
            id: "4",
            kind: .answer,
            title: "等待",
            prompt: "正在测试",
            body: "",
            status: "waiting",
            progress: 0,
            path: "/tmp/4",
            createdAt: recent,
            updatedAt: recent
        )
        XCTAssertTrue(WorkspaceThread.isStaleWaiting(staleItem, now: now))
        XCTAssertFalse(WorkspaceThread.isStaleWaiting(freshItem, now: now))
        XCTAssertEqual(WorkspaceThread(id: "t2", day: old, turns: [staleItem]).preview, "未完成")
        XCTAssertEqual(WorkspaceThread(id: "t3", day: recent, turns: [freshItem]).preview, "等待回复…")
    }

    @MainActor
    func testQuickEntryTallCardScrollsWithoutClippingChrome() {
        let desktop = DesktopActions()
        let audio = AudioStreamPlayer()
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "1.3.0",
            desktopActions: desktop,
            audioPlayer: audio
        )
        let workspaceStore = WorkspaceStore(brainClient: client)

        let longBullets = (1...35).map { "- 第 \($0) 条关键审核要点：甲方信息、费用比例与付款节点需逐条核对完整后再签署生效" }.joined(separator: "\n")
        let tallCard = OutputCardItem(
            cardId: "card_tall_test",
            cardType: "card",
            title: "标前合作协议·关键信息速览",
            contentMarkdown: longBullets,
            actions: [CardActionItem(id: "dismiss", label: "知道了，收起")]
        )
        let docMedia = MediaItem(
            mediaId: "art_doc_1",
            kind: "file",
            title: "标前合作协议_排版版.docx",
            localPath: "/tmp/nonexistent_demo.docx",
            mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            summaryBadge: "32 段 · 3 表"
        )
        client.messages = [
            ChatEntry(id: "u-tall", turnId: "t-tall", isUser: true, meta: "我", text: "[附件: 标前合作协议.docx] 请提炼核心结论与关键信息"),
            ChatEntry(
                id: "a-tall",
                turnId: "t-tall",
                isUser: false,
                meta: "启明星 · DeepSeek",
                text: "这份文件是一份还没填完的《标前合作协议》模板，关键信息已提炼如下：",
                media: [docMedia],
                cards: [tallCard]
            ),
        ]

        let inputState = QuickEntryInputState()
        inputState.isExpanded = true

        let qe = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputState,
            onClose: {}
        )
        let screenCap = NSScreen.main?.visibleFrame.height ?? 960
        let host = NSHostingView(
            rootView: qe.frame(width: QuickEntryLayout.chatWidth, height: min(720, screenCap), alignment: .top)
        )
        host.frame = NSRect(x: 0, y: 0, width: QuickEntryLayout.chatWidth, height: min(720, screenCap))
        host.layoutSubtreeIfNeeded()

        XCTAssertEqual(host.fittingSize.width, QuickEntryLayout.chatWidth, accuracy: 1.0)
        XCTAssertLessThanOrEqual(
            host.fittingSize.height,
            screenCap,
            "Tall expanded card caused QuickEntryRootView to exceed screen height cap: \(host.fittingSize.height)"
        )
    }

    func testProfileMetaStripsVendorPrefixAndFormatsCapabilityTag() {
        let gemini = ProfileMeta(
            name: "routed_chat",
            label: "Google Gemini · gemini-4-hydrogen",
            provider: "gemini",
            model: "gemini-4-hydrogen",
            supportsVision: true,
            contextWindow: 1_048_576,
            isLocal: false
        )
        XCTAssertEqual(gemini.displayModelName, "gemini-4-hydrogen")
        XCTAssertEqual(gemini.capabilityTag, "1M · 多模态")

        let reasoner = ProfileMeta(
            name: "model_deepseek_deepseek_reasoner",
            label: "DeepSeek · deepseek-reasoner",
            provider: "openai",
            model: "deepseek-reasoner",
            supportsVision: false,
            contextWindow: 65_536,
            isLocal: false
        )
        XCTAssertEqual(reasoner.displayModelName, "deepseek-reasoner")
        XCTAssertEqual(reasoner.capabilityTag, "64K · 推理")

        let flash = ProfileMeta(
            name: "model_gemini_gemini_4_flash",
            label: "Google Gemini · gemini-4-flash",
            provider: "gemini",
            model: "gemini-4-flash",
            supportsVision: true,
            contextWindow: 1_048_576,
            isLocal: false
        )
        XCTAssertEqual(flash.displayModelName, "gemini-4-flash")
        XCTAssertEqual(flash.capabilityTag, "1M · 快速")

        let local = ProfileMeta(
            name: "model_local_qwen",
            label: "Ollama · Qwen 2.5 32B (MLX)",
            provider: "openai",
            model: "qwen2.5:32b",
            supportsVision: false,
            contextWindow: 32_768,
            isLocal: true
        )
        XCTAssertEqual(local.displayModelName, "Qwen 2.5 32B (MLX)")
        XCTAssertEqual(local.capabilityTag, "本地 · 离线")
    }

    func testMonotonicTaskProgressPreventsRegressionsWithinActiveRun() {
        let running = BackgroundTaskItem(
            taskId: "bg_1",
            title: "呼和浩特明日天气",
            status: "running",
            progressPct: 62,
            currentStep: "[2/3] 检索预警",
            resultSummary: "",
            artifactPath: "",
            errorMessage: ""
        )
        // Stale lower percentage during same active run must never pull bar backwards
        XCTAssertEqual(
            BrainClient.monotonicTaskProgress(existing: running, incomingStatus: "running", incomingPct: 13),
            62
        )
        XCTAssertEqual(
            BrainClient.monotonicTaskProgress(existing: running, incomingStatus: "verifying", incomingPct: 90),
            90
        )
        XCTAssertEqual(
            BrainClient.monotonicTaskProgress(existing: running, incomingStatus: "completed", incomingPct: 90),
            100
        )
        // Re-queuing a task resets progress cleanly
        XCTAssertEqual(
            BrainClient.monotonicTaskProgress(existing: running, incomingStatus: "queued", incomingPct: 0),
            0
        )
    }

    func testChatComposerMetricsAndVendorFreeModelNames() {
        // Vendor prefixes (Chinese & English, spaced or unspaced, slash-prefixed) are stripped cleanly
        let stepfun = ProfileMeta(
            name: "stepfun_router",
            label: "阶跃星辰 Step Plan · step-router-v1",
            provider: "openai",
            model: "step-router-v1",
            supportsVision: false
        )
        XCTAssertEqual(stepfun.displayModelName, "step-router-v1")

        let openRouter = ProfileMeta(
            name: "or_claude",
            label: "OpenRouter · anthropic/claude-sonnet-4",
            provider: "openai",
            model: "anthropic/claude-sonnet-4",
            supportsVision: true
        )
        XCTAssertEqual(openRouter.displayModelName, "claude-sonnet-4")

        let compactDot = ProfileMeta(
            name: "ds_r1",
            label: "DeepSeek·deepseek-reasoner",
            provider: "openai",
            model: "deepseek-reasoner",
            supportsVision: false
        )
        XCTAssertEqual(compactDot.displayModelName, "deepseek-reasoner")

        // Auto-growing input height clamps cleanly between single-line min and scroll max
        XCTAssertEqual(QMXChatComposerMetrics.clampedInputHeight(contentHeight: 14), QMXChatComposerMetrics.minInputHeight)
        XCTAssertEqual(QMXChatComposerMetrics.clampedInputHeight(contentHeight: 72.2), 73)
        XCTAssertEqual(QMXChatComposerMetrics.clampedInputHeight(contentHeight: 420), QMXChatComposerMetrics.maxInputHeight)

        // Resizable drawer width clamps cleanly to safe bounds
        XCTAssertEqual(QMXChatComposerMetrics.clampedDrawerWidth(180), 320)
        XCTAssertEqual(QMXChatComposerMetrics.clampedDrawerWidth(480), 480)
        XCTAssertEqual(QMXChatComposerMetrics.clampedDrawerWidth(920), 640)

        // Sub-point layout jitter must not retrigger AppKit text measurement.
        let baseMeasurement = QMXComposerMeasurementSignature.make(
            text: "hello",
            width: 320.2,
            fontSize: 14
        )
        XCTAssertEqual(
            baseMeasurement,
            QMXComposerMeasurementSignature.make(
                text: "hello",
                width: 320.4,
                fontSize: 14
            )
        )
        XCTAssertNotEqual(
            baseMeasurement,
            QMXComposerMeasurementSignature.make(
                text: "hello\n",
                width: 320.2,
                fontSize: 14
            )
        )
        XCTAssertNotEqual(
            baseMeasurement,
            QMXComposerMeasurementSignature.make(
                text: "hello",
                width: 321,
                fontSize: 14
            )
        )
    }

    @MainActor
    func testChatComposerFitsNarrowAndWideContainersWithoutOverflow() {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "2.3.0",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        client.profiles = [
            ProfileMeta(
                name: "stepfun",
                label: "阶跃星辰 Step Plan · step-router-v1",
                provider: "openai",
                model: "step-router-v1",
                supportsVision: false
            ),
            ProfileMeta(
                name: "gemini",
                label: "Google Gemini · gemini-2.5-pro",
                provider: "gemini",
                model: "gemini-2.5-pro",
                supportsVision: true
            ),
        ]
        client.activeProfile = "stepfun"

        for targetWidth in [CGFloat(320), CGFloat(520), CGFloat(880)] {
            var text = "第一行测试内容\n第二行多行内容自适应增高验证"
            var attachments: [StagedAttachment] = []
            var refs: [QuickEntryContextRef] = []
            var selectedSkillIDs: [String] = []
            let view = QMXChatComposer(
                brainClient: client,
                text: Binding(get: { text }, set: { text = $0 }),
                attachments: Binding(get: { attachments }, set: { attachments = $0 }),
                contextRefs: Binding(get: { refs }, set: { refs = $0 }),
                selectedSkillIDs: Binding(get: { selectedSkillIDs }, set: { selectedSkillIDs = $0 }),
                placeholder: "输入消息…",
                onSubmit: {}
            )
            .frame(width: targetWidth)

            let host = NSHostingView(rootView: view)
            host.frame = NSRect(x: 0, y: 0, width: targetWidth, height: 260)
            host.layoutSubtreeIfNeeded()

            XCTAssertLessThanOrEqual(
                host.fittingSize.width,
                targetWidth + 2,
                "QMXChatComposer overflowed container width \(targetWidth): \(host.fittingSize.width)"
            )
        }
    }

    @MainActor
    func testComposerTextViewHandlesShiftEnterNewlineAndEnterSubmit() {
        let tv = QMXComposerNSTextView(frame: NSRect(x: 0, y: 0, width: 320, height: 28))
        tv.string = "第一行"
        tv.setSelectedRange(NSRange(location: (tv.string as NSString).length, length: 0))

        var submitCount = 0
        var layoutRecalcCount = 0
        tv.onSubmit = { submitCount += 1 }
        tv.onLayoutWidthChange = { layoutRecalcCount += 1 }

        if let shiftReturn = NSEvent.keyEvent(
            with: .keyDown,
            location: .zero,
            modifierFlags: [.shift],
            timestamp: 0,
            windowNumber: 0,
            context: nil,
            characters: "\r",
            charactersIgnoringModifiers: "\r",
            isARepeat: false,
            keyCode: 36
        ) {
            tv.keyDown(with: shiftReturn)
        }
        XCTAssertEqual(tv.string, "第一行\n")
        XCTAssertEqual(submitCount, 0)
        XCTAssertGreaterThanOrEqual(layoutRecalcCount, 1)

        if let optionReturn = NSEvent.keyEvent(
            with: .keyDown,
            location: .zero,
            modifierFlags: [.option],
            timestamp: 0,
            windowNumber: 0,
            context: nil,
            characters: "\r",
            charactersIgnoringModifiers: "\r",
            isARepeat: false,
            keyCode: 36
        ) {
            tv.keyDown(with: optionReturn)
        }
        XCTAssertEqual(tv.string, "第一行\n\n")
        XCTAssertEqual(submitCount, 0)

        if let plainReturn = NSEvent.keyEvent(
            with: .keyDown,
            location: .zero,
            modifierFlags: [],
            timestamp: 0,
            windowNumber: 0,
            context: nil,
            characters: "\r",
            charactersIgnoringModifiers: "\r",
            isARepeat: false,
            keyCode: 36
        ) {
            tv.keyDown(with: plainReturn)
        }
        XCTAssertEqual(submitCount, 1)
        XCTAssertEqual(tv.string, "第一行\n\n")
    }

    @MainActor
    func testComposerFocusTokenRestoresFirstResponder() throws {
        func makeInput(token: UUID) -> QMXAutoGrowingComposerInput {
            QMXAutoGrowingComposerInput(
                text: .constant(""),
                measuredHeight: .constant(28),
                isFocused: .constant(false),
                focusToken: token,
                placeholder: "输入消息",
                fontSize: 14,
                minHeight: 28,
                maxHeight: 120,
                onSubmit: {},
                onKeyCommand: nil,
                onPasteImage: nil
            )
        }

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 120),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        let container = NSView(frame: NSRect(x: 0, y: 0, width: 420, height: 120))
        let host = NSHostingView(rootView: makeInput(token: UUID()))
        host.frame = container.bounds
        container.addSubview(host)
        window.contentView = container
        window.makeKeyAndOrderFront(nil)
        host.layoutSubtreeIfNeeded()

        let textView = try XCTUnwrap(findDescendant(of: QMXComposerNSTextView.self, in: host))
        XCTAssertEqual(textView.accessibilityLabel(), "输入消息")
        XCTAssertEqual(textView.accessibilityIdentifier(), "qmx.chatComposer.input")
        window.makeFirstResponder(nil)
        XCTAssertFalse(window.firstResponder === textView)

        host.rootView = makeInput(token: UUID())
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))

        XCTAssertTrue(window.firstResponder === textView)
    }

    @MainActor
    func testComposerFocusTokenConsumedAfterWindowAttachment() throws {
        let token = UUID()
        let input = QMXAutoGrowingComposerInput(
            text: .constant(""),
            measuredHeight: .constant(28),
            isFocused: .constant(false),
            focusToken: token,
            placeholder: "输入消息",
            fontSize: 14,
            minHeight: 28,
            maxHeight: 120,
            onSubmit: {},
            onKeyCommand: nil,
            onPasteImage: nil
        )
        let host = NSHostingView(rootView: input)
        host.frame = NSRect(x: 0, y: 0, width: 420, height: 120)
        host.layoutSubtreeIfNeeded()
        let textView = try XCTUnwrap(findDescendant(of: QMXComposerNSTextView.self, in: host))
        XCTAssertNil(textView.window)

        let window = NSWindow(
            contentRect: host.frame,
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        window.contentView = host
        window.makeKeyAndOrderFront(nil)
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.05))

        XCTAssertTrue(window.firstResponder === textView)
    }

    @MainActor
    private func findDescendant<T: NSView>(of type: T.Type, in view: NSView) -> T? {
        if let match = view as? T { return match }
        for child in view.subviews {
            if let match = findDescendant(of: type, in: child) { return match }
        }
        return nil
    }
}
