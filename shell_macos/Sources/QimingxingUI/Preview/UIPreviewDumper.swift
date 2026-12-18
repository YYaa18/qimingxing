#if DEBUG
import AppKit
import SwiftUI

@MainActor
enum UIPreviewDumper {
    static func dumpAll(
        to outputDir: URL,
        appearance: NSAppearance.Name = .darkAqua,
        includePanelLifecycle: Bool = true
    ) {
        try? FileManager.default.createDirectory(at: outputDir, withIntermediateDirectories: true)
        NSApp.appearance = NSAppearance(named: appearance)

        let supervisor = ProcessSupervisor()
        let desktop = DesktopActions()
        let audio = AudioStreamPlayer()
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "2.0.0",
            desktopActions: desktop,
            audioPlayer: audio
        )
        client.phase = .connected
        client.sensesConnected = true
        client.activeProfile = "deepseek_flash"
        client.profiles = [
            ProfileMeta(name: "deepseek_flash", label: "DeepSeek Flash", provider: "openai_compatible", model: "deepseek-flash", supportsVision: true),
            ProfileMeta(name: "fast_deepseek", label: "DeepSeek Chat", provider: "openai_compatible", model: "deepseek-chat", supportsVision: false),
        ]
        client.backgroundTasks = [
            BackgroundTaskItem(
                taskId: "bg_demo_1",
                title: "整理浏览器标签并生成周报",
                status: "running",
                progressPct: 65,
                currentStep: "正在汇总 12 个技术文档标签页…",
                resultSummary: "",
                artifactPath: "",
                errorMessage: ""
            )
        ]

        // Workspace preview data shared with the wing and the full window.
        let repoPath = FileManager.default.currentDirectoryPath
        let now = Date()
        let demoSources = [
            SourceItem(title: "中央气象台", url: "https://www.weather.com.cn/", domain: "weather.com.cn"),
            SourceItem(title: "Google 官方博客", url: "https://blog.google/technology/ai/", domain: "blog.google"),
            SourceItem(title: "DeepSeek API Docs", url: "https://api-docs.deepseek.com/", domain: "api-docs.deepseek.com"),
        ]
        let demoTable = MediaItem(
            mediaId: "media_demo_table",
            kind: "file",
            title: "端口检查结果",
            mimeType: "text/markdown",
            sourceTitle: "本轮回答",
            provider: "qimingxing",
            fileExt: "md-table",
            summaryBadge: "2 行 × 2 列",
            previewColumns: ["检查项", "结果"],
            previewRows: [["18790", "已监听"], ["返回值", "0"]]
        )
        let demoMedia = [
            demoTable,
            MediaItem(
                mediaId: "media_demo_image",
                kind: "image",
                title: "live-line-preview.png",
                localPath: repoPath + "/assets/app_icon.png",
                mimeType: "image/png",
                width: 256, height: 256, sizeBytes: 49_207,
                sourceURL: "https://www.weather.com.cn/",
                sourceTitle: "中央气象台",
                license: "示例许可",
                provider: "tavily"
            ),
            MediaItem(
                mediaId: "media_demo_audio",
                kind: "audio",
                title: "周报摘要.m4a",
                localPath: "/tmp/qmx_demo_weekly.m4a",
                mimeType: "audio/mp4",
                durationSec: 42, sizeBytes: 680_000
            ),
            MediaItem(
                mediaId: "media_demo_video",
                kind: "video",
                title: "排障回放.mp4",
                localPath: "/tmp/qmx_demo_debug.mp4",
                mimeType: "video/mp4",
                width: 1920, height: 1080, durationSec: 18, sizeBytes: 4_200_000
            ),
        ]
        let demoCard = OutputCardItem(
            cardId: "card_demo",
            cardType: "spoiler_steps",
            title: "红狮子城 Boss 提示",
            contentMarkdown: "- 第一阶段先清小怪，别急着贴脸\n- 听到长吼后再翻滚，二阶段会重置仇恨\n\n| 阶段 | 应对 |\n| --- | --- |\n| P1 | 绕背 |\n| P2 | 拉开距离 |",
            actions: [
                CardActionItem(id: "more_hint", label: "还是没头绪，看第 2 级提示"),
                CardActionItem(id: "dismiss", label: "知道了，收起"),
            ]
        )
        let workspaceItems = [
            WorkspaceItem(
                id: "turn_demo",
                kind: .answer,
                title: "帮我写一个 Python 快速检查端口占用的脚本",
                prompt: "帮我写一个 Python 快速检查端口占用的脚本",
                body: "可以使用标准库 `socket` 在 10 行内完成：\n\n```python\nimport socket\nwith socket.socket() as s:\n    print(s.connect_ex(('127.0.0.1', 18790)) == 0)\n```\n\n如果返回 `True` 说明端口已被监听。\n\n**端口检查结果**\n\n| 检查项 | 结果 |\n| --- | --- |\n| 18790 | 已监听 |\n| 返回值 | 0 |",
                status: "completed",
                progress: 0,
                path: "",
                createdAt: now.addingTimeInterval(-3600),
                updatedAt: now.addingTimeInterval(-3500),
                sources: demoSources,
                media: demoMedia
            ),
            WorkspaceItem(
                id: "turn_demo2",
                kind: .answer,
                title: "再解释一下 connect_ex 的返回值",
                prompt: "再解释一下 connect_ex 的返回值",
                body: "`connect_ex` 返回的是错误码而不是布尔值：`0` 表示连接成功，其余值是 `errno`。\n\n所以在脚本里判断 `== 0` 才是「端口已监听」。",
                status: "completed",
                progress: 0,
                path: "",
                createdAt: now.addingTimeInterval(-120),
                updatedAt: now.addingTimeInterval(-100)
            ),
            WorkspaceItem(
                id: "task_demo",
                kind: .task,
                title: "整理浏览器标签并生成周报",
                prompt: "",
                body: "正在汇总 12 个技术文档标签页…",
                status: "running",
                progress: 65,
                path: "",
                createdAt: now.addingTimeInterval(-2400),
                updatedAt: now.addingTimeInterval(-120)
            ),
            WorkspaceItem(
                id: "artifact_demo",
                kind: .artifact,
                title: "port_check_report.md",
                prompt: "",
                body: "/tmp/port_check_report.md",
                status: "ready",
                progress: 100,
                path: "/tmp/port_check_report.md",
                createdAt: now.addingTimeInterval(-3300),
                updatedAt: now.addingTimeInterval(-3300)
            )
        ]
        let workspaceStore = WorkspaceStore(previewItems: workspaceItems)

        // 1. Quick Entry (idle Grand Spotlight)
        let inputState1 = QuickEntryInputState()
        inputState1.isExpanded = false
        let qeEmpty = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputState1,
            onClose: {}
        )
        render(qeEmpty, size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight), to: outputDir.appendingPathComponent("quick_entry_empty.png"))

        let inputStateContext = QuickEntryInputState()
        inputStateContext.isExpanded = false
        inputStateContext.targetWorkerSlug = "doc_secretary"
        inputStateContext.targetWorkerDisplayName = "办公文档秘书"
        inputStateContext.selectedSkillIDs = ["code-review"]
        inputStateContext.stagedAttachments = [
            StagedAttachment(artifactId: "art_1", filename: "Q4_budget_v3.xlsx", kind: "file"),
            StagedAttachment(artifactId: "art_2", filename: "architecture_notes.pdf", kind: "pdf"),
        ]
        inputStateContext.contextRefs = [
            QuickEntryContextRef(
                kind: "live_sheet",
                ref: "projects.qtable.json",
                title: "Q4 渠道投放台账",
                subtitle: "42 行 · 9 列",
                revision: "abc123def456",
                viewId: nil,
                mode: "explicit"
            ),
            QuickEntryContextRef(
                kind: "live_doc",
                ref: "docs/q4-channel-review.md",
                title: "Q4 渠道复盘",
                subtitle: "活文档",
                revision: "def456abc123",
                viewId: nil,
                mode: "explicit"
            )
        ]
        let qeContext = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateContext,
            onClose: {}
        )
        render(
            qeContext,
            size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight + QuickEntryLayout.contextStripHeight),
            to: outputDir.appendingPathComponent("quick_entry_context_refs.png")
        )

        let qeFilesDrawer = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateContext,
            onClose: {},
            previewShowFilesDrawer: true
        )
        render(
            qeFilesDrawer,
            size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight + QuickEntryLayout.contextStripHeight + 168),
            to: outputDir.appendingPathComponent("quick_entry_files_drawer.png")
        )

        let inputStatePicker = QuickEntryInputState()
        inputStatePicker.isExpanded = false
        let qeContextPicker = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStatePicker,
            onClose: {},
            previewShowContextPicker: true
        )
        render(
            qeContextPicker,
            size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight + 272),
            to: outputDir.appendingPathComponent("quick_entry_context_picker.png")
        )

        let inputStateSkill = QuickEntryInputState()
        inputStateSkill.isExpanded = false
        inputStateSkill.selectedSkillIDs = ["code-review"]
        let qeSkillDrawer = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateSkill,
            onClose: {},
            previewShowSkillDrawer: true
        )
        render(
            qeSkillDrawer,
            size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight + QuickEntryLayout.contextStripHeight + 256),
            to: outputDir.appendingPathComponent("quick_entry_skill_drawer.png")
        )

        // 1b. Quick Entry Model Picker Drawer (Stitch Screen 17)
        let modelDrawerClient = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "2.0.0",
            desktopActions: desktop,
            audioPlayer: audio
        )
        modelDrawerClient.phase = .connected
        modelDrawerClient.activeProfile = "routed_chat"
        modelDrawerClient.profiles = [
            ProfileMeta(name: "routed_chat", label: "Google Gemini · gemini-4-hydrogen", provider: "gemini", model: "gemini-4-hydrogen", supportsVision: true, contextWindow: 1_048_576, isLocal: false),
            ProfileMeta(name: "model_deepseek_deepseek_chat", label: "DeepSeek · deepseek-chat", provider: "openai", model: "deepseek-chat", supportsVision: false, contextWindow: 65_536, isLocal: false),
            ProfileMeta(name: "model_deepseek_deepseek_reasoner", label: "DeepSeek · deepseek-reasoner", provider: "openai", model: "deepseek-reasoner", supportsVision: false, contextWindow: 65_536, isLocal: false),
            ProfileMeta(name: "model_gemini_gemini_4_flash", label: "Google Gemini · gemini-4-flash", provider: "gemini", model: "gemini-4-flash", supportsVision: true, contextWindow: 1_048_576, isLocal: false),
            ProfileMeta(name: "model_gemini_gemini_3_pro", label: "Google Gemini · gemini-3-pro", provider: "gemini", model: "gemini-3-pro", supportsVision: true, contextWindow: 1_048_576, isLocal: false),
            ProfileMeta(name: "model_local_qwen", label: "Ollama · Qwen 2.5 32B (MLX)", provider: "openai", model: "qwen2.5:32b", supportsVision: false, contextWindow: 32_768, isLocal: true)
        ]
        let qeModelDrawer = QuickEntryRootView(
            brainClient: modelDrawerClient,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputState1,
            onClose: {},
            previewShowModelDrawer: true
        )
        render(qeModelDrawer, size: CGSize(width: QuickEntryLayout.chatWidth, height: 300), to: outputDir.appendingPathComponent("quick_entry_model_drawer.png"))

        // 2. Quick Entry (expanded two-column Spotlight)
        client.messages = [
            ChatEntry(id: "u1", turnId: "t1", isUser: true, meta: "我", text: "帮我写一个 Python 快速检查端口占用的脚本"),
            ChatEntry(
                id: "a1",
                turnId: "t1",
                isUser: false,
                meta: "启明星 · DeepSeek Flash",
                text: "可以使用标准库 `socket` 在 10 行内完成：\n\n```python\nimport socket\nwith socket.socket() as s:\n    print(s.connect_ex(('127.0.0.1', 18790)) == 0)\n```\n\n如果返回 `True` 说明端口已被监听。\n\n**端口检查结果**\n\n| 检查项 | 结果 |\n| --- | --- |\n| 18790 | 已监听 |\n| 返回值 | 0 |",
                sources: demoSources,
                media: demoMedia,
                cards: [demoCard]
            )
        ]
        let inputState2 = QuickEntryInputState()
        inputState2.isExpanded = true
        client.isGenerating = true
        var measuredChatHeight: CGFloat = 0
        func makeChat() -> QuickEntryRootView {
            QuickEntryRootView(
                brainClient: client,
                desktopActions: desktop,
                workspaceStore: workspaceStore,
                inputState: inputState2,
                onClose: {},
                onDesiredHeightChange: { height, _ in measuredChatHeight = height }
            )
        }
        // First pass measures the natural content height; second pass renders
        // at exactly that height, matching the running panel.
        render(makeChat(), size: CGSize(width: QuickEntryLayout.chatWidth, height: 520), to: outputDir.appendingPathComponent("quick_entry_chat.png"))
        let chatHeight = measuredChatHeight > 0 ? measuredChatHeight : 430
        render(makeChat(), size: CGSize(width: QuickEntryLayout.chatWidth, height: chatHeight), to: outputDir.appendingPathComponent("quick_entry_chat.png"))

        render(
            StreamingAnswerContentView(
                text: "## 发布演练\n\n西区修正后未触发连续两窗停发条件。\n\n---\n\n- [x] 核对样本数\n  - [ ] 复核 199 次请求\n    - [ ] 附上窗口明细\n\n## 三窗对照\n\n| 地区 | W1 | W2 | W3 |\n|---|---|---|---|\n| 西区 | 9% | 4.02% | 2% |",
                fontSize: 16, turnID: "review", isServerStreaming: false
            ).padding().background(QMXTheme.listSurface),
            size: CGSize(width: QuickEntryLayout.chatWidth, height: 350),
            to: outputDir.appendingPathComponent("quick_entry_review.png")
        )

        // 2a-promote. Promote drawer over completed answer with Markdown table
        client.isGenerating = false
        let qePromote = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputState2,
            onClose: {},
            previewShowPromoteDrawer: true
        )
        render(qePromote, size: CGSize(width: QuickEntryLayout.chatWidth, height: 560), to: outputDir.appendingPathComponent("quick_entry_promote_drawer.png"))

        // 2b. Card-only answer: no spoken text, no media. The card is the answer.
        client.messages = [
            ChatEntry(id: "u2", turnId: "t2", isUser: true, meta: "我", text: "给我一个不剧透的 Boss 提示"),
            ChatEntry(
                id: "a2",
                turnId: "t2",
                isUser: false,
                meta: "启明星 · DeepSeek Flash",
                text: "",
                cards: [demoCard]
            ),
        ]
        client.isGenerating = false
        measuredChatHeight = 0
        render(makeChat(), size: CGSize(width: QuickEntryLayout.chatWidth, height: 420), to: outputDir.appendingPathComponent("quick_entry_card_only.png"))
        let cardHeight = measuredChatHeight > 0 ? measuredChatHeight : 360
        render(makeChat(), size: CGSize(width: QuickEntryLayout.chatWidth, height: cardHeight), to: outputDir.appendingPathComponent("quick_entry_card_only.png"))

        // 2c. Quick Entry with the attached workspace wing
        let inputStateWing = QuickEntryInputState()
        inputStateWing.isExpanded = true
        inputStateWing.isWorkspaceWingOpen = true
        let qeWing = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateWing,
            onClose: {}
        )
        render(qeWing, size: CGSize(width: QuickEntryLayout.chatWidth + QuickEntryLayout.wingWidth, height: 430), to: outputDir.appendingPathComponent("quick_entry_wing.png"))

        // 2d. Attached media wing with a virtual markdown table
        MediaViewerModel.shared.load(
            items: [demoTable],
            selectedID: demoTable.mediaId,
            title: demoTable.title,
            contextLabel: "本轮回答"
        )
        let inputStateMediaWing = QuickEntryInputState()
        inputStateMediaWing.isExpanded = true
        inputStateMediaWing.isWorkspaceWingOpen = true
        inputStateMediaWing.auxiliaryTab = .media
        let qeMediaWing = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateMediaWing,
            onClose: {}
        )
        render(
            qeMediaWing,
            size: CGSize(width: QuickEntryLayout.chatWidth + QuickEntryLayout.wingWidth, height: 430),
            to: outputDir.appendingPathComponent("quick_entry_wing_media.png")
        )

        // 2b. Quick Entry (thinking: compact, no answer yet)
        client.messages = []
        client.isGenerating = true
        let inputStateThinking = QuickEntryInputState()
        inputStateThinking.isExpanded = true
        let qeThinking = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateThinking,
            onClose: {}
        )
        render(
            qeThinking,
            size: CGSize(
                width: QuickEntryLayout.chatWidth,
                height: QuickEntryLayout.compactThinkingHeight(
                    promptHeight: 0,
                    attachmentBarHeight: 0,
                    inputExtraHeight: 0
                )
            ),
            to: outputDir.appendingPathComponent("quick_entry_thinking.png")
        )

        // 2c. Quick Entry (Phase 3 Ghost Write captured selection capsule)
        client.isGenerating = false
        let inputStateGhost = QuickEntryInputState()
        let sampleLines = (1...18).map { "line \($0)" }.joined(separator: "\n")
        inputStateGhost.capturedSelection = CapturedSelectionContext.make(
            text: sampleLines,
            appName: "Xcode",
            bundleId: "com.apple.dt.Xcode"
        )
        let qeGhost = QuickEntryRootView(
            brainClient: client,
            desktopActions: desktop,
            workspaceStore: workspaceStore,
            inputState: inputStateGhost,
            onClose: {}
        )
        render(
            qeGhost,
            size: CGSize(width: QuickEntryLayout.chatWidth, height: QuickEntryLayout.idleHeight + 34),
            to: outputDir.appendingPathComponent("quick_entry_ghost_selection.png")
        )

        // 3. Menu Bar Popover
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
        let popoverHost = NSHostingView(rootView: popover)
        popoverHost.layoutSubtreeIfNeeded()
        let popoverHeight = max(340, ceil(popoverHost.fittingSize.height))
        render(popover, size: CGSize(width: 280, height: popoverHeight), to: outputDir.appendingPathComponent("menubar_popover.png"))

        // 4. Settings Window (General & Routing)
        let store = SettingsViewStore()
        store.providers = [
            ProviderViewModel(
                name: "deepseek",
                label: "DeepSeek",
                protocolName: "openai_compatible",
                baseURL: "https://api.deepseek.com/v1",
                authRequired: true,
                hasKey: true,
                keyMasked: "sk-a****9f21",
                models: ["deepseek-flash", "deepseek-v4-pro"],
                modelCapabilities: [
                    "deepseek-flash": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 393216, supportsTools: true, supportsVision: false, supportsCache: true, supportsReasoning: true, source: "provider_api"),
                    "deepseek-v4-pro": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 393216, supportsTools: true, supportsVision: false, supportsCache: true, supportsReasoning: true, source: "provider_api"),
                ]
            ),
            ProviderViewModel(
                name: "gemini",
                label: "Google Gemini",
                protocolName: "openai_compatible",
                baseURL: "https://generativelanguage.googleapis.com/v1beta/openai/",
                authRequired: true,
                hasKey: false,
                keyMasked: "",
                models: ["gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-4-argon"],
                modelCapabilities: [
                    "gemini-4-carbon": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 65536, supportsTools: true, supportsVision: true, supportsCache: true, supportsReasoning: true, source: "catalog"),
                    "gemini-4-neon": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 65536, supportsTools: true, supportsVision: true, supportsCache: true, supportsReasoning: true, source: "catalog"),
                    "gemini-4-hydrogen": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 65536, supportsTools: true, supportsVision: true, supportsCache: true, supportsReasoning: true, source: "catalog"),
                    "gemini-4-argon": ModelCapabilityViewModel(contextWindow: 1048576, maxOutputTokens: 65536, supportsTools: true, supportsVision: true, supportsCache: true, supportsReasoning: true, source: "catalog"),
                ],
                draftApiKey: "AIzaSyPreviewKey"
            ),
            ProviderViewModel(
                name: "openai",
                label: "OpenAI",
                protocolName: "openai_compatible",
                baseURL: "https://api.openai.com/v1",
                authRequired: true,
                hasKey: false,
                keyMasked: "",
                models: ["gpt-4o", "gpt-4o-mini"],
                modelCapabilities: [
                    "gpt-4o": ModelCapabilityViewModel(contextWindow: 128000, maxOutputTokens: 16384, supportsTools: true, supportsVision: true, supportsCache: true, source: "catalog"),
                    "gpt-4o-mini": ModelCapabilityViewModel(contextWindow: 128000, maxOutputTokens: 16384, supportsTools: true, supportsVision: true, supportsCache: true, source: "catalog"),
                ]
            ),
            ProviderViewModel(
                name: "custom_ab12cd34",
                label: "我的中转站",
                protocolName: "openai_compatible",
                baseURL: "https://relay.example.com/v1",
                authRequired: true,
                hasKey: false,
                keyMasked: "",
                models: ["gpt-4o"],
                modelCapabilities: [
                    "gpt-4o": ModelCapabilityViewModel(contextWindow: 32768, maxOutputTokens: 4096, supportsTools: true, supportsVision: false, source: "manual")
                ]
            ),
        ]
        store.chatSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
        store.visionSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
        store.fastSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
        store.asrSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-asr")
        store.ttsSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-tts", voice: "stella")
        store.selectedSection = .general
        let settingsGen = SettingsRootView(
            store: store,
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onClose: {}
        )
        render(settingsGen, size: CGSize(width: 860, height: 580), to: outputDir.appendingPathComponent("settings_general.png"))

        store.selectedSection = .voicePrivacy
        let settingsVoice = SettingsRootView(
            store: store,
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onClose: {}
        )
        render(settingsVoice, size: CGSize(width: 860, height: 580), to: outputDir.appendingPathComponent("settings_voice.png"))

        store.selectedSection = .routing
        let settingsRouting = SettingsRootView(
            store: store,
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onClose: {}
        )
        render(settingsRouting, size: CGSize(width: 860, height: 580), to: outputDir.appendingPathComponent("settings_routing.png"))
        render(settingsRouting, size: CGSize(width: 860, height: 1400), to: outputDir.appendingPathComponent("settings_routing_full.png"))
        render(settingsRouting, size: CGSize(width: 760, height: 760), to: outputDir.appendingPathComponent("settings_routing_narrow.png"))

        let allProviders = store.providers
        store.providers = Array(allProviders.prefix(1))
        store.decisionCustomModel = true
        store.decisionSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
        let settingsDecision = SettingsRootView(
            store: store,
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onClose: {}
        )
        render(settingsDecision, size: CGSize(width: 860, height: 1240), to: outputDir.appendingPathComponent("settings_decision.png"))
        store.providers = allProviders

        store.selectedSection = .knowledge
        store.decisionCustomModel = true
        store.decisionSlot = SlotRouteViewModel(provider: "deepseek", model: "deepseek-flash")
        store.wikiRootDir = "~/Library/Application Support/Qimingxing/wiki"
        store.todayUsage = TodayUsageSnapshot(
            calls: 12,
            promptTokens: 28_400,
            cachedInputTokens: 19_800,
            completionTokens: 4_200,
            totalCostCny: 1.27,
            cacheHitRate: 0.697
        )
        let settingsKnowledge = SettingsRootView(
            store: store,
            brainClient: client,
            supervisor: supervisor,
            desktopActions: desktop,
            onClose: {}
        )
        render(settingsKnowledge, size: CGSize(width: 860, height: 1280), to: outputDir.appendingPathComponent("settings_knowledge.png"))
        render(settingsKnowledge, size: CGSize(width: 760, height: 900), to: outputDir.appendingPathComponent("settings_knowledge_narrow.png"))

        let demoSkills = SkillsSnapshot(
            autoLearn: true,
            items: [
                SkillListItem(
                    skillId: "skill_invoice",
                    name: "发票金额核对",
                    kind: "pitfall",
                    status: "active",
                    triggerIntent: "含税金额与未税金额两列并存时，直接相加会重复计税。",
                    prerequisites: "表格中同时存在税率列与含税列",
                    steps: ["先确认列含义", "按税率反算未税金额", "用合计行做交叉校验"],
                    antiPatterns: ["不要直接相加未税金额", "不要用含税合计反推单行税额"],
                    packTags: ["doc_office"],
                    successCount: 4,
                    failureCount: 1,
                    useCount: 5,
                    successRate: 0.8,
                    updatedAt: now,
                    source: "learned",
                    sourceTier: "",
                    overlay: SkillOverlay()
                ),
                SkillListItem(
                    skillId: "skill_weekly",
                    name: "周报汇总流程",
                    kind: "procedure",
                    status: "active",
                    triggerIntent: "每周五汇总本周任务与产物时。",
                    prerequisites: "工作区存在本周任务记录",
                    steps: ["按主题归类任务", "提取关键产物", "生成三段式周报"],
                    antiPatterns: [],
                    packTags: ["general", "web_research"],
                    successCount: 7,
                    failureCount: 0,
                    useCount: 7,
                    successRate: 1,
                    updatedAt: now.addingTimeInterval(-86_400),
                    source: "learned",
                    sourceTier: "",
                    overlay: SkillOverlay()
                )
            ],
            external: [
                SkillListItem(
                    skillId: "ext_supplier_sop",
                    name: "供应商对账外部技能",
                    kind: "procedure",
                    status: "active",
                    triggerIntent: "供应商发票 expected/actual 差异核对；差异 > 50 元复核。",
                    prerequisites: "",
                    steps: [],
                    antiPatterns: [],
                    packTags: ["doc_office"],
                    successCount: 5,
                    failureCount: 1,
                    useCount: 6,
                    successRate: 0.8333,
                    updatedAt: now,
                    source: "external",
                    sourceTier: "Tier A",
                    overlay: SkillOverlay(
                        whenToUse: ["供应商发票存在 expected/actual 两列"],
                        whenNotToUse: ["只有一张汇总表"],
                        bestPractices: ["先确认列含义，再用合计行交叉校验"],
                        localPitfalls: ["不要把未税金额直接相加"]
                    ),
                    path: "/tmp/qmx_demo_external/ext_supplier_sop",
                    integrityOK: true,
                    detailText: "处理供应商发票差异；差异绝对值大于 50 元标记复核",
                    sourceURL: "https://example.com/skills/supplier",
                    lastUsedAt: now.addingTimeInterval(-3600),
                    reworks: 2,
                    avgSteps: 6.4
                )
            ]
        )
        let demoScheduledTasks = [
            ScheduledTaskListItem(
                taskId: "sched_demo_1",
                title: "每日 22:00 复盘今天的工作区",
                taskType: "llm_summary",
                scheduleKind: "daily",
                scheduleExpr: "每日 22:00",
                nextRunAt: now.addingTimeInterval(3 * 3600),
                lastRunAt: now.addingTimeInterval(-86_400),
                status: "active",
                createdAt: now.addingTimeInterval(-7 * 86_400)
            ),
            ScheduledTaskListItem(
                taskId: "sched_demo_2",
                title: "周五提醒提交周报",
                taskType: "reminder",
                scheduleKind: "once",
                scheduleExpr: "周五 17:30",
                nextRunAt: now.addingTimeInterval(2 * 86_400),
                lastRunAt: nil,
                status: "active",
                createdAt: now.addingTimeInterval(-2 * 86_400)
            )
        ]
        store.selectedSection = .skills
        for (previewTab, suffix) in [(0, ""), (1, "_external"), (2, "_scheduled")] {
            let pane = SettingsRootView(
                store: store,
                brainClient: client,
                supervisor: supervisor,
                desktopActions: desktop,
                onClose: {},
                previewSkills: demoSkills,
                previewScheduledTasks: demoScheduledTasks,
                previewSkillsTab: previewTab
            )
            render(
                pane,
                size: CGSize(width: 860, height: 760),
                to: outputDir.appendingPathComponent("settings_skills\(suffix).png")
            )
        }

        let demoWorkerItems: [WorkerListItem] = [
            WorkerListItem(
                slug: "research_analyst",
                spec: WorkerSpec(
                    identity: WorkerIdentitySpec(
                        slug: "research_analyst",
                        name: "深度调研员",
                        icon: "magnifyingglass.circle.fill",
                        accentColor: "indigo",
                        description: "联网检索多源一手资料、交叉核验事实并沉淀到活文档。",
                        enabled: true,
                        builtin: true,
                        triggers: WorkerTriggersSpec(mentions: ["@调研员"])
                    ),
                    model: WorkerModelSpec(thinkingEffort: "medium", maxSteps: 18),
                    tools: WorkerToolsSpec(allowedPacks: ["web_research", "knowledge_wiki"])
                ),
                resolvedTools: ["ask_user", "web_fetch", "web_search", "wiki_read", "wiki_search"],
                stats: WorkerStats7d(
                    runs7d: 14,
                    completed7d: 13,
                    failed7d: 1,
                    successRate7d: 0.929,
                    avgDurationMs7d: 18400,
                    lastRunAt: now.timeIntervalSince1970 - 1200,
                    topPitfalls: [
                        WorkerPitfallStat(code: .pathMandateViolation, count: 5, rate: 0.36),
                        WorkerPitfallStat(code: .toolSchemaError, count: 3, rate: 0.21),
                        WorkerPitfallStat(code: .loopRepeat, count: 2, rate: 0.14),
                    ]
                )
            ),
            WorkerListItem(
                slug: "doc_secretary",
                spec: WorkerSpec(
                    identity: WorkerIdentitySpec(
                        slug: "doc_secretary",
                        name: "办公文档秘书",
                        icon: "doc.text.fill",
                        accentColor: "blue",
                        description: "处理 PDF、Word、Excel 整理与批量重命名，禁止 shell 兜底。",
                        enabled: true,
                        builtin: true,
                        triggers: WorkerTriggersSpec(mentions: ["@文档秘书"])
                    ),
                    model: WorkerModelSpec(thinkingEffort: "low", maxSteps: 16),
                    tools: WorkerToolsSpec(allowedPacks: ["doc_office"], disableTools: ["shell_exec"])
                ),
                resolvedTools: ["ask_user", "doc_generate", "doc_inspect", "doc_match_rename"],
                stats: WorkerStats7d(
                    runs7d: 8,
                    completed7d: 8,
                    failed7d: 0,
                    successRate7d: 1.0,
                    avgDurationMs7d: 9200,
                    lastRunAt: now.timeIntervalSince1970 - 3600
                )
            ),
        ]
        render(
            WorkersCenterView(brainClient: client, previewItems: demoWorkerItems),
            size: CGSize(width: 920, height: 680),
            to: outputDir.appendingPathComponent("workspace_workers.png")
        )
        render(
            WorkersCenterView(brainClient: client, previewItems: demoWorkerItems),
            size: CGSize(width: 545, height: 680),
            to: outputDir.appendingPathComponent("workers_overview_545.png")
        )

        let emptyWorkers = WorkersStore(previewItems: [])
        render(
            WorkersCenterView(brainClient: client, previewStore: emptyWorkers),
            size: CGSize(width: 920, height: 680),
            to: outputDir.appendingPathComponent("workers_empty.png")
        )

        let failedWorkers = WorkersStore(previewItems: [])
        failedWorkers.statusMessage = "无法连接本地 Brain 服务，请确认服务已启动。"
        failedWorkers.statusIsError = true
        render(
            WorkersCenterView(brainClient: client, previewStore: failedWorkers),
            size: CGSize(width: 920, height: 680),
            to: outputDir.appendingPathComponent("workers_error.png")
        )

        let noMatchWorkers = WorkersStore(previewItems: demoWorkerItems)
        noMatchWorkers.searchQuery = "不存在的代理"
        render(
            WorkersCenterView(brainClient: client, previewStore: noMatchWorkers),
            size: CGSize(width: 820, height: 540),
            to: outputDir.appendingPathComponent("workers_no_results.png")
        )

        let studioWorkers = WorkersStore(
            previewItems: demoWorkerItems,
            previewProposals: ["research_analyst": [proposalPreview()]]
        )
        studioWorkers.openWorkbench(for: demoWorkerItems[0])
        studioWorkers.coBuildMessages = [
            WorkerCoBuildMessage(
                role: .user,
                text: "把联网调研作为核心能力，并保留来源引用。"
            ),
            WorkerCoBuildMessage(
                role: .assistant,
                text: "已更新能力包与确定性验收要求。可以在属性面板继续微调，或直接隔离试跑。",
                changedModules: [.tools, .verifier]
            ),
        ]
        render(
            WorkersCenterView(brainClient: client, previewStore: studioWorkers),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workers_studio.png")
        )
        render(
            WorkersCenterView(brainClient: client, previewStore: studioWorkers),
            size: CGSize(width: 820, height: 540),
            to: outputDir.appendingPathComponent("workers_studio_narrow.png")
        )
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers
            ),
            size: CGSize(width: 545, height: 680),
            to: outputDir.appendingPathComponent("workers_conversation_545.png")
        )
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers
            ),
            size: CGSize(width: 925, height: 780),
            to: outputDir.appendingPathComponent("workers_conversation_925.png")
        )
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers
            ),
            size: CGSize(width: 1085, height: 780),
            to: outputDir.appendingPathComponent("workers_conversation_1085.png")
        )
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers,
                previewExpandedModule: .model
            ),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workers_studio_inspector_expanded.png")
        )
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers,
                previewInspectorVisible: false
            ),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workers_studio_inspector_collapsed.png")
        )

        let savedWorkers = WorkersStore(previewItems: demoWorkerItems)
        savedWorkers.openWorkbench(for: demoWorkerItems[0])
        savedWorkers.saveResult = WorkersStore.WorkerSaveResult(
            spec: demoWorkerItems[0].spec,
            alias: WorkersStore.callAlias(for: demoWorkerItems[0].spec),
            commit: "abc1234",
            message: "已保存"
        )
        render(
            WorkersCenterView(brainClient: client, previewStore: savedWorkers),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workers_save_success.png")
        )

        let originalProfiles = client.profiles
        let originalProfile = client.activeProfile
        client.profiles.append(ProfileMeta(
            name: "very_long_model_profile",
            label: "非常长的模型名称用于验证工具栏自适应",
            provider: "openai_compatible",
            model: "very-long-model-name",
            supportsVision: true
        ))
        client.activeProfile = "very_long_model_profile"
        studioWorkers.composerText = "第一行\n第二行\n第三行\n第四行\n第五行\n第六行"
        studioWorkers.isDrafting = true
        render(
            WorkersCenterView(
                brainClient: client,
                previewStore: studioWorkers
            ),
            size: CGSize(width: 545, height: 680),
            to: outputDir.appendingPathComponent("workers_conversation_stress_545.png")
        )
        studioWorkers.isDrafting = false
        studioWorkers.composerText = ""
        client.profiles = originalProfiles
        client.activeProfile = originalProfile

        render(
            WorkspaceRootView(
                store: workspaceStore,
                brainClient: client,
                initialFilter: .workers,
                previewSidebarCollapsed: true
            ),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workspace_workers_sidebar_collapsed.png")
        )
        render(
            WorkspaceRootView(
                store: workspaceStore,
                brainClient: client,
                initialFilter: .workers
            ),
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workspace_workers_integrated.png")
        )

        render(
            previewFrameworkFoundation,
            size: CGSize(width: 920, height: 760),
            to: outputDir.appendingPathComponent("framework_foundation.png")
        )

        store.selectedSection = .shortcuts
        render(
            SettingsRootView(store: store, brainClient: client, supervisor: supervisor, desktopActions: desktop, onClose: {}),
            size: CGSize(width: 860, height: 640),
            to: outputDir.appendingPathComponent("settings_shortcuts.png")
        )
        store.selectedSection = .browser
        render(
            SettingsRootView(store: store, brainClient: client, supervisor: supervisor, desktopActions: desktop, onClose: {}),
            size: CGSize(width: 860, height: 640),
            to: outputDir.appendingPathComponent("settings_browser.png")
        )
        store.selectedSection = .mcp
        render(
            SettingsRootView(store: store, brainClient: client, supervisor: supervisor, desktopActions: desktop, onClose: {}),
            size: CGSize(width: 860, height: 580),
            to: outputDir.appendingPathComponent("settings_mcp.png")
        )

        let customSheet = CustomProviderSheet { _ in }
        render(customSheet, size: CGSize(width: 480, height: 460), to: outputDir.appendingPathComponent("custom_provider_sheet.png"))

        // 4b. Plugin settings, online store, and schema-driven configuration form.
        let pluginForm = pluginConfigFormPreview()
        render(
            ScrollView {
                PluginConfigFormView(draft: pluginForm, isSaving: false, onSave: { _ in }, onCancel: {})
                    .padding(QMXSpacing.lg)
            }
            .background(QMXTheme.surface),
            size: CGSize(width: 620, height: 560),
            to: outputDir.appendingPathComponent("plugin_config_form.png")
        )
        let pluginFormClear = pluginConfigFormPreview()
        if let secretField = pluginFormClear.plugin.configSchema.fields.first(where: { $0.name == "api_token" }) {
            pluginFormClear.clearStoredSecret(secretField)
        }
        render(
            ScrollView {
                PluginConfigFormView(draft: pluginFormClear, isSaving: false, onSave: { _ in }, onCancel: {})
                    .padding(QMXSpacing.lg)
            }
            .background(QMXTheme.surface),
            size: CGSize(width: 620, height: 560),
            to: outputDir.appendingPathComponent("plugin_config_form_clear.png")
        )
        let previewPluginItems = pluginsSettingsPreviewItems()
        render(
            ScrollView {
                PluginsSettingsPane(
                    brainClient: client,
                    previewPlugins: previewPluginItems,
                    previewSection: .installed,
                    previewExpandedPluginId: "jira_assistant"
                )
                .padding(QMXSpacing.lg)
            }
            .background(QMXTheme.surface),
            size: CGSize(width: 680, height: 620),
            to: outputDir.appendingPathComponent("plugins_settings_pane.png")
        )
        render(
            ScrollView {
                PluginsSettingsPane(
                    brainClient: client,
                    previewPlugins: previewPluginItems,
                    previewStoreCatalog: pluginStorePreviewCatalog(),
                    previewSection: .onlineStore
                )
                .padding(QMXSpacing.lg)
            }
            .background(QMXTheme.surface),
            size: CGSize(width: 680, height: 620),
            to: outputDir.appendingPathComponent("plugin_store_list.png")
        )
        let previewCuaManager = CuaDriverManager(
            previewStatus: .ready(
                version: "0.73.7",
                identifier: CuaDriverManager.signedIdentifier,
                installedAt: "2026-12-16T07:00:00Z",
                usesLocalCertificate: true
            ),
            previewPin: CuaDriverPin(
                version: "0.73.7",
                tag: "cua-driver-rs-v0.73.7",
                asset: "cua-driver-rs-0.73.7-darwin-universal-binary.tar.gz",
                url: "https://github.com/trycua/cua/releases/download/cua-driver-rs-v0.73.7/cua-driver-rs-0.73.7-darwin-universal-binary.tar.gz",
                sha256: "5a20e20d1decb87a411edbc9bacc5da3496761abd09033a50fba56fe5876c9b9",
                minMacOS: "14.0"
            ),
            previewLogLines: [
                "macOS 15.3 ✓",
                "架构 arm64 ✓（使用 darwin-universal 资产）",
                "SHA-256 ✓",
                "已用本机证书重签名：Qimingxing Local Code Signing",
                "签名标识：com.qimingxing.runtime.cua-driver ✓"
            ]
        )
        render(
            ScrollView {
                PluginsSettingsPane(
                    brainClient: client,
                    previewPlugins: previewPluginItems,
                    previewSection: .desktopControl,
                    previewCuaDriverManager: previewCuaManager
                )
                .padding(QMXSpacing.lg)
            }
            .background(QMXTheme.surface),
            size: CGSize(width: 680, height: 620),
            to: outputDir.appendingPathComponent("cua_driver_settings.png")
        )

        // 5. Approval Modal
        let aprItem = PendingApprovalItem(
            approvalId: "apr_demo",
            turnId: "t_demo",
            toolName: "macos_notes_create",
            riskLevel: "confirm",
            summary: "新建备忘录「今日技术标签总结」",
            details: ["app": "Notes", "folder": "工作", "title": "今日技术标签总结", "body_preview": "1. 原生 macOS 设计系统\n2. Swift 6 并发模型"],
            options: [],
            isClarification: false,
            allowRemember: true,
            timeoutSec: 48
        )
        let aprView = ApprovalModalView(
            item: aprItem,
            queueIndex: 0,
            queueTotal: 2
        ) { _, _, _ in }
        render(aprView, size: CGSize(width: 440, height: 372), to: outputDir.appendingPathComponent("approval_modal.png"))

        let aprHighItem = PendingApprovalItem(
            approvalId: "apr-demo-high",
            turnId: "t-demo-high",
            toolName: "shell_exec",
            riskLevel: "high",
            summary: "执行危险终端命令清理临时目录",
            details: [
                "operation": "exec",
                "command": "rm -rf /tmp/qmx-cache && ls -la",
                "path": "/tmp/qmx-cache",
                "reason": "清理旧缓存释放磁盘空间",
            ],
            options: [],
            isClarification: false,
            allowRemember: false,
            timeoutSec: 60
        )
        let aprHighView = ApprovalModalView(
            item: aprHighItem,
            queueIndex: 0,
            queueTotal: 1
        ) { _, _, _ in }
        render(aprHighView, size: CGSize(width: 440, height: 372), to: outputDir.appendingPathComponent("approval_modal_high.png"))

        let aprScanItem = PendingApprovalItem(
            approvalId: "apr-demo-skill",
            turnId: "t-demo-skill",
            toolName: "skill_install",
            riskLevel: "confirm",
            summary: "安装外部技能「财务表格核对」并写入本地技能库",
            details: [
                "source_tier": "Tier B",
                "scan_summary": "规则扫描：通过；语义扫描：需人工复核（包含外部网络读取）",
                "risk_flags": "warning: outbound network",
                "writable_paths": "data/external_skills/finance-check",
                "topic_path": "topics/finance-check.md",
            ],
            options: [],
            isClarification: false,
            allowRemember: false,
            timeoutSec: 60
        )
        let aprScanView = ApprovalModalView(
            item: aprScanItem,
            queueIndex: 0,
            queueTotal: 1
        ) { _, _, _ in }
        render(aprScanView, size: CGSize(width: 440, height: 420), to: outputDir.appendingPathComponent("approval_modal_skill_scan.png"))

        for (tier, risk, filename) in [
            ("declarative", "safe", "approval_modal_plugin_t0.png"),
            ("sandboxed", "high", "approval_modal_plugin_t1.png"),
        ] {
            let pluginApproval = PendingApprovalItem(
                approvalId: "apr-plugin-\(tier)",
                turnId: "turn-plugin",
                toolName: "plugin_install",
                riskLevel: risk,
                summary: "安装插件「jira_assistant」并授予其声明的本机能力",
                details: [
                    "plugin_id": "jira_assistant",
                    "staging_id": "staging_preview",
                    "pkg_sha256": String(repeating: "a", count: 64),
                    "trust_tier": tier,
                    "host_version": "2.4.0",
                    "permissions": "{\"allow_network\":true,\"allowed_domains\":[\"api.atlassian.com\"]}",
                    "challenge": "one-time-preview-challenge",
                    "expires_at": "2026-12-10 18:00:00 +0000",
                    "readable_paths": "$WORKSPACE",
                    "writable_paths": "$PLUGIN_DATA",
                    "allowed_domains": "api.atlassian.com",
                    "hooks": "tools/post_execute",
                ],
                options: [],
                isClarification: false,
                allowRemember: false,
                timeoutSec: 60
            )
            render(
                ApprovalModalView(item: pluginApproval) { _, _, _ in },
                size: CGSize(width: 480, height: 496),
                to: outputDir.appendingPathComponent(filename)
            )
        }

        // 5a. Drop Shelf (Scheme C: 3 states)
        let pocketController = DropPocketController(brainClient: client)
        let shelfEmpty = EdgeShelfRootView(controller: pocketController, onClose: {})
        render(
            shelfEmpty,
            size: ScreenEdgeResolver.targetSize(for: .idleEar, itemCount: 0),
            to: outputDir.appendingPathComponent("drop_pocket_empty.png")
        )

        let expandedController = DropPocketController(brainClient: client)
        expandedController.configureForPreview(edge: .right, phase: .dragExpanded(hoveredSlot: .summary), items: [])
        render(
            EdgeShelfRootView(controller: expandedController, onClose: {}),
            size: ScreenEdgeResolver.targetSize(for: .dragExpanded(hoveredSlot: .summary), itemCount: 0),
            to: outputDir.appendingPathComponent("drop_pocket_expanded.png")
        )

        let stashedController = DropPocketController(brainClient: client)
        let sampleImage = NSImage(contentsOfFile: repoPath + "/assets/app_icon.png")
        let stashedDemoItems = [
            DropPocketItem(
                id: UUID(),
                filename: "happy.png",
                kind: "image",
                isUploading: false,
                attachment: StagedAttachment(artifactId: "a1", filename: "happy.png", kind: "image"),
                thumbnail: sampleImage
            ),
            DropPocketItem(
                id: UUID(),
                filename: "架构方案.pdf",
                kind: "pdf",
                isUploading: false,
                attachment: StagedAttachment(artifactId: "a2", filename: "架构方案.pdf", kind: "pdf"),
                thumbnail: NSWorkspace.shared.icon(forFile: "/tmp/sample.pdf")
            ),
            DropPocketItem(
                id: UUID(),
                filename: "接口调试日志片段",
                kind: "text",
                isUploading: false,
                textSnippet: "curl -s http://127.0.0.1:18790/health"
            ),
            DropPocketItem(
                id: UUID(),
                filename: "extra.md",
                kind: "file",
                isUploading: false,
                textSnippet: "more"
            ),
        ]
        stashedController.configureForPreview(edge: .right, phase: .stashedStack, items: stashedDemoItems)
        render(
            EdgeShelfRootView(controller: stashedController, onClose: {}),
            size: ScreenEdgeResolver.targetSize(for: .stashedStack, edge: .right, itemCount: stashedDemoItems.count),
            to: outputDir.appendingPathComponent("drop_pocket_stashed.png")
        )

        let topEmptyController = DropPocketController(brainClient: client)
        topEmptyController.configureForPreview(edge: .top, phase: .idleEar, items: [])
        render(
            EdgeShelfRootView(controller: topEmptyController, onClose: {}),
            size: ScreenEdgeResolver.targetSize(for: .idleEar, edge: .top, itemCount: 0),
            to: outputDir.appendingPathComponent("drop_pocket_top_empty.png")
        )

        let topStashedController = DropPocketController(brainClient: client)
        topStashedController.configureForPreview(edge: .top, phase: .stashedStack, items: stashedDemoItems)
        render(
            EdgeShelfRootView(controller: topStashedController, onClose: {}),
            size: ScreenEdgeResolver.targetSize(for: .stashedStack, edge: .top, itemCount: stashedDemoItems.count),
            to: outputDir.appendingPathComponent("drop_pocket_top_stashed.png")
        )

        // 5b. Phase 2: Walkie-Talkie Capsule, Spatial Lasso Popover & Pinned Note
        let walkieController = WalkieTalkieVoiceController()
        walkieController.configureForPreview(transcript: "帮我检查一下 18790 端口现在是否正常", level: 0.72)
        render(
            WalkieTalkieCapsuleView(controller: walkieController, onCancel: {}, onDone: {}),
            size: CGSize(width: 360, height: 62),
            to: outputDir.appendingPathComponent("walkie_talkie_capsule.png")
        )

        let lassoState = LassoPopoverState()
        lassoState.thumbnail = sampleImage
        lassoState.submittedQuestion = "这是什么报错？怎么修"
        lassoState.answerText = "这是 Swift 6 跨隔离域传递非 Sendable 值引发的编译错误。可以在回调中先提取 `CGImage` 或基础标量字段后再切换回 `@MainActor`。"
        render(
            LassoPopoverView(state: lassoState, onSubmit: { _, _ in }, onPin: {}, onClose: {}),
            size: CGSize(width: SpatialLassoGeometry.popoverWidth, height: SpatialLassoGeometry.answeredHeight),
            to: outputDir.appendingPathComponent("lasso_popover.png")
        )

        // 5b-2. Liquid Glass Toast Banner previews over wallpaper-like gradient
        let toastSuccessBackdrop = ZStack {
            LinearGradient(
                colors: [
                    Color(red: 0.94, green: 0.25, blue: 0.42),
                    Color(red: 0.98, green: 0.54, blue: 0.28),
                    Color(red: 0.22, green: 0.56, blue: 0.89),
                    Color(red: 0.10, green: 0.26, blue: 0.56),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            TaskToastBannerView(
                title: "已原位替换",
                message: "内容已写回目标应用选区",
                style: .success,
                actionTitle: "查看结果",
                onOpen: {},
                onClose: {}
            )
        }
        render(toastSuccessBackdrop, size: CGSize(width: 560, height: 220), to: outputDir.appendingPathComponent("task_toast_success.png"))

        let toastErrorBackdrop = ZStack {
            LinearGradient(
                colors: [
                    Color(red: 0.14, green: 0.17, blue: 0.26),
                    Color(red: 0.24, green: 0.20, blue: 0.34),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            TaskToastBannerView(
                title: "需要屏幕录制权限",
                message: "请在系统设置 → 隐私与安全性 → 录屏与系统录音 中授权启明星",
                style: .error,
                actionTitle: "打开设置",
                onOpen: {},
                onClose: {}
            )
        }
        render(toastErrorBackdrop, size: CGSize(width: 560, height: 220), to: outputDir.appendingPathComponent("task_toast_error.png"))

        render(
            PermissionGuideCardView(
                kind: .accessibility,
                isGranted: false,
                onOpenSettings: {},
                onClose: {}
            ),
            size: PermissionGuideController.cardSize,
            to: outputDir.appendingPathComponent("permission_guide.png")
        )

        // 5c. Detached media viewer with a virtual markdown table
        let tableView = MediaViewerContent(model: MediaViewerModel.shared, mode: .detached)
        render(tableView, size: CGSize(width: 860, height: 620), to: outputDir.appendingPathComponent("media_viewer_table.png"))

        // 5d. Phase 3 Rich Visuals: Native Charts, Mermaid Diagrams, Structured Cards
        let chartSample = """
        {
          "type": "bar",
          "title": "各运行时冷启动对比",
          "unit": "ms",
          "series": [
            {"name": "冷启动", "data": [{"label": "Python", "value": 180}, {"label": "Swift", "value": 24}, {"label": "Go", "value": 18}, {"label": "Rust", "value": 9}]},
            {"name": "热启动", "data": [{"label": "Python", "value": 45}, {"label": "Swift", "value": 8}, {"label": "Go", "value": 6}, {"label": "Rust", "value": 3}]}
          ]
        }
        """
        if let spec = QMXChartSpec.parse(chartSample) {
            render(
                QMXChartView(spec: spec, rawJSON: chartSample).padding(16),
                size: CGSize(width: 620, height: 300),
                to: outputDir.appendingPathComponent("rich_chart_view.png")
            )
        }

        let flowSample = """
        flowchart LR
          A([用户输入]) --> B[Quick Entry]
          B -->|WS| C{Brain 路由}
          C -.->|搜图/生图| D[MediaCache]
          C ==>|Chart/Mermaid| E((原生视图))
        """
        if let flowDiagram = QMXMermaidParser.parse(flowSample) {
            render(
                QMXDiagramView(diagram: flowDiagram, rawSource: flowSample).padding(16),
                size: CGSize(width: 780, height: 240),
                to: outputDir.appendingPathComponent("rich_mermaid_flowchart.png")
            )
        }

        let seqSample = """
        sequenceDiagram
          participant UI as 启明星壳
          participant Brain as Brain 服务
          participant Source as 公开图库
          UI->>Brain: 给我看呼伦贝尔草原照片
          Brain->>Source: Wikimedia / Openverse 检索
          Source-->>Brain: 返回 CC 图片 URL
          Brain-->>UI: MediaStripView 原生展示
        """
        if let seqDiagram = QMXMermaidParser.parse(seqSample) {
            render(
                QMXDiagramView(diagram: seqDiagram, rawSource: seqSample).padding(16),
                size: CGSize(width: 640, height: 320),
                to: outputDir.appendingPathComponent("rich_mermaid_sequence.png")
            )
        }

        let structuredStack = VStack(spacing: 12) {
            QMXOutputCardView(
                card: OutputCardItem(
                    cardId: "c-metrics",
                    cardType: "metrics",
                    title: "运行效率总览",
                    contentMarkdown: "冷启动时间 | 1.0s | 提升 66%\n空闲内存 | 345 MB | 稳定\n安装体积 | 388 MB | -29 MB",
                    actions: []
                )
            )
            QMXOutputCardView(
                card: OutputCardItem(
                    cardId: "c-timeline",
                    cardType: "timeline",
                    title: "任务执行进度",
                    contentMarkdown: "- [done] 上下文切片与路由：已完成（12ms）\n- [active] 拉取公开图库配图：正在写入 MediaCache\n- [pending] 原生媒体条展示：等待完成",
                    actions: []
                )
            )
            QMXOutputCardView(
                card: OutputCardItem(
                    cardId: "c-comp",
                    cardType: "comparison",
                    title: "架构选型对比",
                    contentMarkdown: #"{"left":{"title":"原生 Swift 渲染","subtitle":"推荐","points":["零 WebView 内存占用","完全离线可导出截图","暗/浅色主题自然融合"]},"right":{"title":"内嵌 WebView","subtitle":"兜底","points":["语法覆盖极广","启动慢、主题切换易闪烁","多进程包体与内存膨胀"]}}"#,
                    actions: []
                )
            )
        }
        .padding(16)
        render(
            structuredStack,
            size: CGSize(width: 640, height: 540),
            to: outputDir.appendingPathComponent("rich_cards_structured.png")
        )

        // 6. Workspace
        let workspaceView = WorkspaceRootView(store: workspaceStore, brainClient: client)
        render(workspaceView, size: CGSize(width: 920, height: 620), to: outputDir.appendingPathComponent("workspace.png"))
        let workspaceRichView = WorkspaceRootView(store: workspaceStore, brainClient: client, initialFilter: .conversations)
        render(workspaceRichView, size: CGSize(width: 920, height: 900), to: outputDir.appendingPathComponent("workspace_rich.png"))

        let sheetStore = WorkspaceStore(
            previewSheetSummaries: [
                SheetSummary(
                    path: "projects.qtable.json",
                    title: "Q4 渠道投放台账",
                    revision: "abc123def456",
                    rowCount: 42,
                    columnCount: 9
                ),
                SheetSummary(
                    path: "procurement.qtable.json",
                    title: "11月采购与合同台账",
                    revision: "def456abc123",
                    rowCount: 18,
                    columnCount: 7
                )
            ],
            sheetPayload: [
                "sheet_path": "projects.qtable.json",
                "title": "Q4 渠道投放台账",
                "revision": "abc123def456",
                "schema": [
                    "columns": [
                        ["column_id": "name", "name": "渠道与项目", "type": "text"],
                        ["column_id": "status", "name": "状态", "type": "select"],
                        ["column_id": "amount", "name": "月度消耗", "type": "currency"]
                    ]
                ],
                "views": [
                    ["view_id": "all", "name": "全部", "type": "table"]
                ],
                "rows": [
                    ["row_id": "r1", "name": "小红书 · 职场效率词包", "status": "异常预警", "amount": "48200"],
                    ["row_id": "r2", "name": "Newsletter · 效率周刊", "status": "投放中", "amount": "15200"]
                ],
                "active_view": "all",
                "read_only": true
            ]
        )
        let sheetView = WorkspaceRootView(
            store: sheetStore,
            brainClient: client,
            initialFilter: .sheets
        )
        render(
            sheetView,
            size: CGSize(width: 1200, height: 780),
            to: outputDir.appendingPathComponent("workspace_sheets.png")
        )

        let wikiPages = [
            WikiPageSummary(
                path: "topics/qimingxing-architecture.md",
                title: "启明星原生架构与 Worker 编排",
                kind: "topic",
                summary: "从多入口到单舞台，以及 System One 与 LLM Wiki 的职责边界。",
                tags: ["architecture", "worker", "wiki"],
                updatedAt: now,
                isPrivate: false,
                linkCount: 12
            ),
            WikiPageSummary(
                path: "topics/invoice-sop.md",
                title: "发票核对 SOP",
                kind: "topic",
                summary: "含税/未税列并存时的核对流程。",
                tags: ["finance", "sop"],
                updatedAt: now.addingTimeInterval(-3600),
                isPrivate: true,
                linkCount: 4
            )
        ]
        let topicNeighbors = (1...10).map { index in
            WikiNeighborItem(
                path: "topics/related-\(index).md",
                relation: "mentions",
                weight: 1,
                title: "关联主题 \(index) · \(["上下文预算", "工具编排", "验收契约", "本地知识库", "语音闭环"][index % 5])"
            )
        }
        let wikiPreviewStore = WorkspaceStore(
            previewWikiPages: wikiPages,
            wikiPage: WikiPageDetail(
                path: "topics/qimingxing-architecture.md",
                title: "启明星原生架构与 Worker 编排",
                kind: "topic",
                markdown: """
                # 启明星原生架构与 Worker 编排

                多入口最终汇入同一个结果舞台；System One 只做低成本决策，不替代 Worker。

                | 层 | 职责 | 输入 | 输出 | 风险 | 备注 |
                | --- | --- | --- | --- | --- | --- |
                | 入口 | 收集意图 | 语音/选中/快捷键 | 任务 | 低 | 多入口 |
                | Router | 快筛与召回 | 候选记忆 | 决策 | 中 | 可回退 |
                | Worker | 执行与验收 | 计划 | 交付 | 高 | 可返工 |
                | Wiki | 本地沉淀 | 任务结果 | Markdown | 低 | 可重建 |

                ## 关键约束

                - Wiki 以 Markdown 为唯一事实来源，SQLite 只做索引。
                - 私密页不参与自动召回。
                """,
                isPrivate: false,
                fileURL: "",
                topics: topicNeighbors,
                sources: [
                    WikiNeighborItem(
                        path: "sources/2026/12/src_demo.md",
                        relation: "derived_from",
                        weight: 1,
                        title: "System One 设计讨论"
                    )
                ],
                pitfalls: [
                    WikiNeighborItem(
                        path: "skill:skill_invoice",
                        relation: "avoids_pitfall",
                        weight: 1,
                        title: "发票金额核对",
                        summary: "含税/未税两列并存时，直接相加会重复计税。",
                        antiPatterns: ["不要直接相加未税金额", "先确认列含义再汇总"],
                        packTags: ["doc_office"]
                    ),
                    WikiNeighborItem(
                        path: "skill:skill_sandbox",
                        relation: "avoids_pitfall",
                        weight: 1,
                        title: "沙箱越界读取",
                        summary: "脚本尝试通过符号链接访问授权目录外的文件。",
                        antiPatterns: ["解析真实路径后再校验根目录"],
                        packTags: ["python_sandbox"]
                    )
                ]
            )
        )
        let wikiView = WorkspaceRootView(
            store: wikiPreviewStore,
            brainClient: client,
            initialFilter: .topics
        )
        render(wikiView, size: CGSize(width: 920, height: 620), to: outputDir.appendingPathComponent("workspace_wiki.png"))
        render(wikiView, size: CGSize(width: 820, height: 620), to: outputDir.appendingPathComponent("workspace_wiki_narrow.png"))

        let taskPreviewStore = WorkspaceStore(previewItems: [
            WorkspaceItem(
                id: "task_phase_demo",
                kind: .task,
                title: "分析销售明细并生成异常清单",
                prompt: "",
                body: "正在校验沙箱输出与产物清单…",
                status: "waiting_input",
                progress: 68,
                path: "/tmp/qmx_demo_sales.xlsx",
                createdAt: now.addingTimeInterval(-1800),
                updatedAt: now,
                reworkCount: 1,
                sandboxUsed: true,
                blockReason: "沙箱脚本尝试通过符号链接访问授权目录外的文件，已安全中止本次执行。",
                watchdogReason: "连续两次读取被拒绝，等待你确认是否放宽授权目录。"
            )
        ])
        let taskView = WorkspaceRootView(
            store: taskPreviewStore,
            brainClient: client,
            initialFilter: .tasks
        )
        render(taskView, size: CGSize(width: 920, height: 620), to: outputDir.appendingPathComponent("workspace_task_phase.png"))

        let healthyTrace = tracePreviewResponse(unresolvedPitfall: false)
        render(
            TaskTraceXRayView(
                taskId: "task_bg_trace_healthy",
                taskStatus: "completed",
                brainClient: client,
                previewResponse: healthyTrace,
                initialExpanded: false
            ),
            size: CGSize(width: 760, height: 120),
            to: outputDir.appendingPathComponent("trace_xray_collapsed.png")
        )
        render(
            TaskTraceXRayView(
                taskId: "task_bg_trace_failed",
                taskStatus: "failed",
                brainClient: client,
                previewResponse: tracePreviewResponse(unresolvedPitfall: true)
            ),
            size: CGSize(width: 760, height: 520),
            to: outputDir.appendingPathComponent("trace_xray_failed_expanded.png")
        )
        render(
            TaskTraceXRayView(
                taskId: "task_bg_trace_pitfalls",
                taskStatus: "completed",
                brainClient: client,
                previewResponse: tracePreviewResponse(unresolvedPitfall: true),
                initialExpanded: true,
                initialPitfallsOnly: true
            ),
            size: CGSize(width: 760, height: 360),
            to: outputDir.appendingPathComponent("trace_xray_pitfalls_only.png")
        )
        render(
            TaskTraceXRayView(
                taskId: "task_bg_trace_branches",
                taskStatus: "completed",
                brainClient: client,
                previewResponse: tracePreviewResponse(unresolvedPitfall: false),
                initialExpanded: true,
                initialIncludeAbandoned: true
            ),
            size: CGSize(width: 760, height: 560),
            to: outputDir.appendingPathComponent("trace_xray_branches.png")
        )
        render(
            WorkerProposalDiffSheet(
                proposal: proposalPreview(),
                onClose: {},
                onAction: { _ in }
            ),
            size: CGSize(width: 680, height: 520),
            to: outputDir.appendingPathComponent("worker_proposal_diff.png")
        )

        // 7. Real NSPanel lifecycle verification (idle -> Q&A -> New Chat).
        // Offscreen-only CI runs pass includePanelLifecycle=false.
        if includePanelLifecycle {
            verifyRealPanelLifecycle(
                outputDir: outputDir,
                desktop: desktop,
                audio: audio
            )
        }
    }

    private static func verifyRealPanelLifecycle(
        outputDir: URL,
        desktop: DesktopActions,
        audio: AudioStreamPlayer
    ) {
        let panelClient = BrainClient(
            httpBase: "http://127.0.0.1:1",
            wsURLString: "ws://127.0.0.1:1/ws",
            appVersion: "2.0.0",
            desktopActions: desktop,
            audioPlayer: audio
        )
        panelClient.phase = .connected
        panelClient.activeProfile = "deepseek_flash"
        panelClient.profiles = [
            ProfileMeta(name: "deepseek_flash", label: "DeepSeek Flash", provider: "openai_compatible", model: "deepseek-flash", supportsVision: true),
        ]
        let panelWorkspaceStore = WorkspaceStore(brainClient: panelClient)
        let controller = QuickEntryController(
            brainClient: panelClient,
            desktopActions: desktop,
            workspaceStore: panelWorkspaceStore
        )

        func pump(_ seconds: TimeInterval) {
            RunLoop.main.run(until: Date().addingTimeInterval(seconds))
        }

        func capturePanel(_ window: NSWindow, to url: URL) {
            guard let root = window.contentView?.superview ?? window.contentView else { return }
            let appearance = NSApp.appearance ?? NSAppearance(named: .darkAqua)!
            appearance.performAsCurrentDrawingAppearance {
                root.layoutSubtreeIfNeeded()
                let bounds = root.bounds
                guard let rep = root.bitmapImageRepForCachingDisplay(in: bounds) else { return }
                root.cacheDisplay(in: bounds, to: rep)
                guard let png = rep.representation(using: .png, properties: [:]) else { return }
                try? png.write(to: url)
            }
        }

        func assertZeroSafeArea(_ panel: NSWindow, phase: String) {
            let insets = panel.contentView?.safeAreaInsets ?? NSEdgeInsets()
            if insets.top != 0 || insets.left != 0 || insets.bottom != 0 || insets.right != 0 {
                fatalError("PANEL_VERIFY FAIL (\(phase)): non-zero safeAreaInsets=\(insets)")
            }
        }

        controller.show()
        pump(0.25)
        guard let panel = controller.debugPanel else {
            fatalError("PANEL_VERIFY FAIL: panel was not created")
        }
        let idleFrame = panel.frame
        assertZeroSafeArea(panel, phase: "initial_idle")
        if abs(idleFrame.width - QuickEntryLayout.chatWidth) > 0.5 ||
            abs(idleFrame.height - QuickEntryLayout.idleHeight) > 0.5 {
            fatalError("PANEL_VERIFY FAIL (initial_idle): unexpected frame \(idleFrame)")
        }
        if !panel.canBecomeKey {
            fatalError("PANEL_VERIFY FAIL (initial_idle): panel.canBecomeKey is false")
        }
        capturePanel(panel, to: outputDir.appendingPathComponent("panel_1_initial_idle.png"))

        // Thinking phase (compact height based on prompt + 28pt status bar, not fixed 248pt)
        panelClient.isGenerating = true
        panelClient.messages = [
            ChatEntry(id: "pv_u1", turnId: "pv_t1", isUser: true, meta: "我", text: "帮我详细说明一下工作区与实时流式面板的作用")
        ]
        pump(0.25)
        let thinkingFrame = panel.frame
        assertZeroSafeArea(panel, phase: "thinking")
        if thinkingFrame.height <= QuickEntryLayout.idleHeight || thinkingFrame.height >= 248 {
            fatalError("PANEL_VERIFY FAIL (thinking): expected compact height in (120, 248), got \(thinkingFrame.height)")
        }

        // Streaming mid phase (~5 lines)
        let streamMidText = (1...5).map { "第 \($0) 条：工作区会自动归档每一轮问答的上下文与产物，方便你随时回看与检索。" }.joined(separator: "\n")
        panelClient.messages.append(
            ChatEntry(
                id: "pv_a1",
                turnId: "pv_t1",
                isUser: false,
                meta: "启明星 · DeepSeek Flash",
                text: streamMidText,
                isStreaming: true
            )
        )
        pump(0.25)
        let streamMidFrame = panel.frame
        assertZeroSafeArea(panel, phase: "streaming_mid")
        if streamMidFrame.height <= thinkingFrame.height {
            fatalError("PANEL_VERIFY FAIL (streaming_mid): expected height > thinking (\(thinkingFrame.height)), got \(streamMidFrame.height)")
        }
        capturePanel(panel, to: outputDir.appendingPathComponent("panel_2a_streaming_mid.png"))

        // Streaming long phase (~12 lines)
        let streamLongText = (1...12).map { "第 \($0) 条：流式输出过程中，窗口高度会随已渲染的内容行数平滑地自适应增高，而不会先静止再突然跳变。" }.joined(separator: "\n")
        if let idx = panelClient.messages.lastIndex(where: { !$0.isUser && $0.turnId == "pv_t1" }) {
            panelClient.messages[idx].text = streamLongText
        }
        pump(0.25)
        let streamLongFrame = panel.frame
        assertZeroSafeArea(panel, phase: "streaming_long")
        if streamLongFrame.height <= streamMidFrame.height + 60 {
            fatalError("PANEL_VERIFY FAIL (streaming_long): expected progressive growth > \(streamMidFrame.height + 60), got \(streamLongFrame.height)")
        }

        // Streaming finished -> should not abruptly jump
        panelClient.isGenerating = false
        if let idx = panelClient.messages.lastIndex(where: { !$0.isUser && $0.turnId == "pv_t1" }) {
            panelClient.messages[idx].isStreaming = false
        }
        pump(0.25)
        let finalFrame = panel.frame
        assertZeroSafeArea(panel, phase: "after_qa")
        if abs(finalFrame.height - streamLongFrame.height) >= 2.0 {
            fatalError("PANEL_VERIFY FAIL (after_qa): unexpected jump from \(streamLongFrame.height) to \(finalFrame.height)")
        }
        capturePanel(panel, to: outputDir.appendingPathComponent("panel_2_after_qa.png"))

        func verifyDraftReset(_ name: String) {
            let baseline = panel.frame.height
            for _ in 0..<3 {
                controller.debugInputState.text = String(repeating: "模拟复盘与发布交接，核对金额与零样本。", count: 30)
                pump(0.3)
                let withDraft = panel.frame.height
                controller.debugInputState.text = ""
                pump(0.5)
                let restored = panel.frame.height
                print("DRAFT_VERIFY \(name) baseline=\(baseline) draft=\(withDraft) restored=\(restored)")
                precondition(abs(restored - baseline) <= 4, "Draft height leaked into answer")
                if name == "short" { precondition(withDraft > baseline + 40) }
            }
            capturePanel(panel, to: outputDir.appendingPathComponent("panel_draft_\(name).png"))
        }
        verifyDraftReset("long")
        panelClient.messages = [
            ChatEntry(id: "pv_u2", turnId: "pv_t2", isUser: true, meta: "我", text: "只给三个数字"),
            ChatEntry(id: "pv_a2", turnId: "pv_t2", isUser: false, meta: "启明星", text: "354,700；19,600；−12,758")
        ]
        pump(0.5)
        verifyDraftReset("short")

        _ = panelWorkspaceStore.startNewBrainThread()
        pump(0.25)
        let collapsedFrame = panel.frame
        assertZeroSafeArea(panel, phase: "after_new_chat")
        if controller.debugInputState.isExpanded {
            fatalError("PANEL_VERIFY FAIL (after_new_chat): isExpanded stayed true")
        }
        if abs(collapsedFrame.width - QuickEntryLayout.chatWidth) > 0.5 ||
            abs(collapsedFrame.height - QuickEntryLayout.idleHeight) > 0.5 {
            fatalError("PANEL_VERIFY FAIL (after_new_chat): unexpected frame \(collapsedFrame)")
        }
        capturePanel(panel, to: outputDir.appendingPathComponent("panel_3_after_new_chat.png"))

        let safeArea = panel.contentView?.safeAreaInsets ?? NSEdgeInsets()
        print("PANEL_VERIFY PASS idle=\(idleFrame.size) thinking=\(thinkingFrame.size) streamMid=\(streamMidFrame.size) streamLong=\(streamLongFrame.size) final=\(finalFrame.size) after_new_chat=\(collapsedFrame.size) safeArea=(\(safeArea.top),\(safeArea.left),\(safeArea.bottom),\(safeArea.right)) isExpanded=\(controller.debugInputState.isExpanded) canBecomeKey=\(panel.canBecomeKey)")
        controller.hideAndRestoreFocus()
    }

    private static func tracePreviewResponse(unresolvedPitfall: Bool) -> TraceResponse {
        let root = TraceSpan(
            spanID: "spn_root",
            traceID: "trc_preview",
            ticketID: "bg_trace_preview",
            originTurnID: "turn_preview",
            phase: .router,
            component: "router",
            workerSlug: "router",
            startedAt: 1_700_000_000,
            durationMS: 40,
            summary: "识别到调研任务并派发给专职代理"
        )
        let dispatch = TraceSpan(
            spanID: "spn_dispatch",
            parentSpanID: root.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .dispatch,
            component: "dispatcher",
            workerSlug: "research_analyst",
            startedAt: 1_700_000_000.05,
            durationMS: 20,
            summary: "@调研员 直派命中"
        )
        let search = TraceSpan(
            spanID: "spn_search",
            parentSpanID: dispatch.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .execute,
            component: "tool:web_search",
            workerSlug: "research_analyst",
            startedAt: 1_700_000_000.1,
            durationMS: 820,
            promptTokens: 420,
            completionTokens: 120,
            summary: "完成 6 个一手来源检索"
        )
        let pitfall = TraceSpan(
            spanID: "spn_path_guard",
            parentSpanID: dispatch.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .execute,
            component: "tool:shell",
            workerSlug: "research_analyst",
            outcome: .blocked,
            pitfallCode: .pathMandateViolation,
            startedAt: 1_700_000_001,
            durationMS: 12,
            summary: "输出路径越过授权目录，已被代码层拦截",
            resolved: !unresolvedPitfall,
            recoverySpanID: unresolvedPitfall ? "" : "spn_recovery"
        )
        let recovery = TraceSpan(
            spanID: "spn_recovery",
            parentSpanID: dispatch.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .execute,
            component: "tool:doc_generate",
            workerSlug: "research_analyst",
            startedAt: 1_700_000_001.05,
            durationMS: 460,
            summary: "改用授权输出目录并生成调研文档"
        )
        let verify = TraceSpan(
            spanID: "spn_verify",
            parentSpanID: dispatch.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .verify,
            component: "verifier",
            workerSlug: "research_analyst",
            outcome: unresolvedPitfall ? .error : .ok,
            startedAt: 1_700_000_002,
            durationMS: 180,
            summary: unresolvedPitfall ? "验收未通过：产物路径仍不在授权目录" : "来源、章节与产物路径验收通过"
        )
        let deliver = TraceSpan(
            spanID: "spn_deliver",
            parentSpanID: root.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            phase: .deliver,
            component: "git_engine",
            workerSlug: "research_analyst",
            outcome: unresolvedPitfall ? .error : .ok,
            startedAt: 1_700_000_002.2,
            durationMS: 90,
            summary: unresolvedPitfall ? "任务失败，保留完整轨迹用于返工" : "交付物已合并到主工作区"
        )
        let abandoned = TraceSpan(
            spanID: "spn_abandoned_verify",
            parentSpanID: dispatch.spanID,
            traceID: root.traceID,
            ticketID: root.ticketID,
            originTurnID: root.originTurnID,
            branch: "fork_from_spn_dispatch",
            phase: .verify,
            component: "verifier",
            workerSlug: "research_analyst",
            outcome: .error,
            pitfallCode: .verifierReject,
            startedAt: 1_700_000_001.5,
            durationMS: 150,
            summary: "旧分支缺少来源 URL，验收打回",
            isAbandoned: true
        )
        return TraceResponse(
            spans: [root, dispatch, search, pitfall, recovery, verify, deliver, abandoned],
            summary: TraceSummary(
                totalSpans: 12,
                totalDurationMS: 2_290,
                totalTokens: 540,
                estimatedCostCNY: 0.018,
                pitfallCount: 2,
                resolvedPitfallCount: unresolvedPitfall ? 1 : 2,
                unresolvedPitfallCount: unresolvedPitfall ? 1 : 0,
                abandonedBranchCount: 1
            ),
            abandonedBranches: ["fork_from_spn_dispatch"],
            nextCursor: nil
        )
    }

    private static func proposalPreview() -> WorkerProposal {
        WorkerProposal(
            proposalID: "prop_preview",
            workerSlug: "research_analyst",
            pitfallCode: .pathMandateViolation,
            title: "收窄调研输出目录",
            rationale: "近 7 天出现 5 次路径越界。将写入范围收窄到独立调研目录，可减少无效重试并保留来源追踪。",
            status: .pending,
            beforeYAML: "mandate:\n  allowed_paths: []\n",
            afterYAML: "mandate:\n  allowed_paths:\n    - /tmp/qmx-research\n",
            unifiedDiff: " mandate:\n-  allowed_paths: []\n+  allowed_paths:\n+    - /tmp/qmx-research\n",
            beforeMetrics: WorkerProposalMetrics(
                successRate: 0.78,
                averageSteps: 14,
                averageCostCNY: 0.18,
                pitfallRate: 0.18,
                runs: 18
            ),
            afterMetrics: WorkerProposalMetrics(
                successRate: 0.94,
                averageSteps: 11,
                averageCostCNY: 0.12,
                pitfallRate: 0.04,
                runs: 17
            ),
            baseGitCommit: "9f12ab34cd56",
            appliedGitCommit: "",
            revertedGitCommit: "",
            evidenceTraceIDs: ["trc_preview"],
            createdAt: 1_700_000_000,
            updatedAt: 1_700_000_000
        )
    }

    @MainActor
    private static func pluginConfigFormPreview() -> PluginConfigFormDraft {
        let schema = PluginConfigSchema(json: [
            "type": "object",
            "required": ["base_url", "max_items"],
            "properties": [
                "base_url": [
                    "type": "string",
                    "title": "Jira 服务地址",
                    "description": "插件仅允许访问此处配置的 HTTPS 服务；保存后会重新校验整包权限与网络域名白名单。",
                    "default": "https://api.atlassian.com",
                ],
                "api_token": [
                    "type": "string",
                    "title": "API Token",
                    "description": "密钥只保存在系统钥匙串中；列表、日志和预览均不会显示明文。",
                    "x-qmx-secret": true,
                ],
                "max_items": [
                    "type": "integer",
                    "title": "单次拉取上限",
                    "default": 20,
                    "minimum": 1,
                    "maximum": 100,
                ],
                "sync_enabled": ["type": "boolean", "title": "自动同步", "default": true],
                "project": [
                    "type": "string",
                    "title": "默认项目",
                    "enum": ["QMX", "DESIGN", "PLATFORM"],
                    "default": "QMX",
                ],
            ],
        ])
        let plugin = PluginListItem(
            pluginId: "jira_assistant",
            name: "Jira Assistant",
            title: "Jira 研发助手",
            summary: "同步 Jira 冲刺任务并支持在对话中通过斜杠指令快速检索与更新工单。",
            version: "1.2.0",
            generation: "1.2.0+abcdef123456",
            generationHash: "abcdef123456",
            previousDigest: "123456abcdef",
            trustTier: "sandboxed",
            status: "active",
            enabled: true,
            config: [
                "base_url": .string("https://api.atlassian.com"),
                "api_token": .string(PluginConfigValue.maskedSecret),
                "max_items": .integer(20),
                "sync_enabled": .boolean(true),
                "project": .string("QMX"),
            ],
            configSchema: schema,
            configEpoch: 3,
            revision: 7,
            permissions: [:],
            owner: "local-preview",
            hostVersion: "2.4.0",
            error: "",
            cards: ["cards/issue_table.html"],
            contributesSummary: PluginContributesSummary(tools: 3, commands: 2, skills: 1, workers: 0, connectors: 0, hooks: 0, cards: 1)
        )
        return PluginConfigFormDraft(plugin: plugin)
    }

    private static func pluginsSettingsPreviewItems() -> [PluginListItem] {
        let jira = pluginConfigFormPreview().plugin
        let fsSearch = PluginListItem(
            pluginId: "dsh_fs_search",
            name: "dsh_fs_search",
            title: "本地文件检索（DSH）",
            summary: "在授权目录内按文件名与内容快速检索本地文档与代码，无需联网。",
            version: "0.1.1",
            generation: "0.1.1+987654fedcba",
            generationHash: "987654fedcba",
            previousDigest: nil,
            trustTier: "declarative",
            status: "active",
            enabled: true,
            config: [:],
            configSchema: PluginConfigSchema(json: [:]),
            configEpoch: 0,
            revision: 7,
            permissions: ["allow_network": .boolean(false)],
            owner: "local",
            hostVersion: "2.4.0",
            error: "",
            cards: [],
            contributesSummary: PluginContributesSummary(tools: 0, commands: 1, skills: 1, workers: 0, connectors: 0, hooks: 0, cards: 0)
        )
        return [fsSearch, jira]
    }

    private static func pluginStorePreviewCatalog() -> PluginStoreCatalog {
        PluginStoreCatalog(
            store: PluginStoreMetadata(
                id: "qmx-dsh-official",
                displayName: "启明星 DSH 官方插件商店",
                catalogRevision: "3",
                publishedAt: "2026-12-10T08:00:00Z",
                fromCache: false,
                fetchedAt: "2026-12-10T08:05:00Z"
            ),
            plugins: [
                PluginStorePlugin(
                    pluginId: "dsh_fs_search",
                    name: "本地文件检索（DSH）",
                    summary: "在授权目录内按文件名与内容快速检索本地文档与代码，离线声明式运行。",
                    version: "0.1.2",
                    category: "productivity",
                    tags: ["search", "local", "files"],
                    trustTier: "declarative",
                    compatibility: "启明星 >= 2.4.0",
                    license: "MIT",
                    source: PluginStoreSource(
                        kind: "github",
                        package: "YYaa18/qmx-plugin-store",
                        version: "0.1.2",
                        repository: "https://github.com/YYaa18/qmx-plugin-store",
                        commit: "a1b2c3d",
                        path: "plugins/dsh_fs_search"
                    ),
                    engines: ["qimingxing": ">=2.4.0"],
                    platforms: ["macos"],
                    iconURL: "",
                    archiveSize: 18432,
                    archiveSHA256: String(repeating: "a", count: 64),
                    treeSHA256: String(repeating: "b", count: 64),
                    installedVersion: "0.1.1",
                    updateAvailable: true
                ),
                PluginStorePlugin(
                    pluginId: "dsh_markdown_notes",
                    name: "Markdown 知识卡片",
                    summary: "将常用 Markdown 笔记目录映射为只读知识技能与斜杠指令，支持全文摘要。",
                    version: "0.2.0",
                    category: "knowledge",
                    tags: ["markdown", "notes", "knowledge"],
                    trustTier: "declarative",
                    compatibility: "启明星 >= 2.4.0",
                    license: "Apache-2.0",
                    source: PluginStoreSource(
                        kind: "github",
                        package: "YYaa18/qmx-plugin-store",
                        version: "0.2.0",
                        repository: "https://github.com/YYaa18/qmx-plugin-store",
                        commit: "d4e5f6a",
                        path: "plugins/dsh_markdown_notes"
                    ),
                    engines: ["qimingxing": ">=2.4.0"],
                    platforms: ["macos"],
                    iconURL: "",
                    archiveSize: 24576,
                    archiveSHA256: String(repeating: "c", count: 64),
                    treeSHA256: String(repeating: "d", count: 64),
                    installedVersion: nil,
                    updateAvailable: false
                ),
            ]
        )
    }

    private static var previewFrameworkFoundation: some View {
        QMXPageScaffold {
            QMXPageHeader(
                title: "框架基础组件",
                statusText: "Quiet Native v3"
            ) {
                Button("主要操作") {}
                    .buttonStyle(.qmxProminent)
            }
        } content: {
            ScrollView {
                VStack(alignment: .leading, spacing: QMXSpacing.md) {
                    HStack(spacing: QMXSpacing.ms) {
                        QMXSegmentedControl(
                            options: [("all", "全部"), ("active", "在岗")],
                            selection: .constant("all")
                        )
                        Spacer()
                        QMXSearchField(text: .constant(""), placeholder: "搜索对象")
                    }

                    QMXInlineStatusBanner(
                        message: "配置已保存并提交到 Git。",
                        isError: false,
                        onDismiss: {}
                    )

                    HStack(spacing: QMXSpacing.ms) {
                        QMXCardContainer {
                            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                                Text("静态卡片")
                                    .font(QMXTypography.cardTitle)
                                    .foregroundStyle(QMXTheme.textPrimary)
                                Text("内容由页面提供，表面与交互状态由框架统一。")
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(QMXTheme.textSecondary)
                            }
                            .frame(height: 90, alignment: .topLeading)
                        }
                        QMXCardContainer(isUpdated: true, action: {}) {
                            VStack(alignment: .leading, spacing: QMXSpacing.sm) {
                                Text("可点击卡片")
                                    .font(QMXTypography.cardTitle)
                                    .foregroundStyle(QMXTheme.textPrimary)
                                Text("刚更新")
                                    .font(QMXTypography.label)
                                    .foregroundStyle(QMXTheme.success)
                            }
                            .frame(height: 90, alignment: .topLeading)
                        }
                    }

                    QMXInputField(label: "名称", placeholder: "输入对象名称", text: .constant(""))
                    QMXStepperRow(label: "最大步数", value: .constant(12), range: 1...30, step: 1)

                    QMXPageStateView(
                        style: .noResults,
                        title: "没有匹配的对象",
                        message: "清空筛选词后再试。"
                    )
                    .frame(height: 180)
                }
                .padding(QMXSpacing.pageInset)
            }
        }
    }

    private static func render<V: View>(_ view: V, size: CGSize, to url: URL) {
        let appearance = NSApp.appearance ?? NSAppearance(named: .darkAqua)!

        let hosting = NSHostingView(
            rootView: view
                .frame(width: size.width, height: size.height, alignment: .top)
                .environment(\.colorScheme, appearance.name == .aqua ? .light : .dark)
        )
        hosting.frame = NSRect(origin: .zero, size: size)
        hosting.wantsLayer = true
        hosting.appearance = appearance

        appearance.performAsCurrentDrawingAppearance {
            hosting.layoutSubtreeIfNeeded()
            guard let rep = hosting.bitmapImageRepForCachingDisplay(in: hosting.bounds) else { return }
            hosting.cacheDisplay(in: hosting.bounds, to: rep)
            guard let png = rep.representation(using: .png, properties: [:]) else { return }
            try? png.write(to: url)
        }
    }
}
#endif
