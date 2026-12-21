import AppKit
import Combine
import SwiftUI

// MARK: - Store

@MainActor
final class WorkspaceStore: ObservableObject {
    @Published private(set) var items: [WorkspaceItem] = []
    @Published private(set) var wikiPages: [WikiPageSummary] = []
    @Published private(set) var wikiPage: WikiPageDetail?
    @Published private(set) var wikiCounts: [String: Int] = [:]
    @Published private(set) var wikiLoading = false
    @Published private(set) var wikiError = ""
    @Published private(set) var wikiHistory: [String] = []
    @Published private(set) var wikiSaveState: WikiSaveState = .idle
    @Published private(set) var sheetSummaries: [SheetSummary] = []
    @Published private(set) var sheetPayload: [String: Any]?
    @Published private(set) var sheetLoading = false
    @Published private(set) var sheetError = ""
    @Published private(set) var draftThreads: [WorkspaceThread] = []
    @Published var pendingTaskOpenRequest: String? = nil
    @Published var pendingWorkspaceHandoff: WorkspaceHandoff? = nil
    @Published var activeBrainThreadID: String? = nil
    @Published private(set) var composerDrafts: [String: ComposerDraft] = [:]
    @Published private(set) var threadTitles: [String: String] = [:]

    private let brainClient: BrainClient?
    private let fileURL: URL?
    private var cancellables = Set<AnyCancellable>()
    private var persistTask: Task<Void, Never>?
    private var messageSignatures: [String: MessageSignature] = [:]
    private var turnThreadBindings: [String: String] = [:]
    private var turnDisplayPrompts: [String: String] = [:]
    private var didHydrateThreads = false
    private(set) var lastActiveBrainThreadID: String? = nil {
        didSet {
            if activeBrainThreadID != lastActiveBrainThreadID {
                activeBrainThreadID = lastActiveBrainThreadID
            }
        }
    }
    private let persistQueue = DispatchQueue(
        label: "com.qimingxing.workspace.persist",
        qos: .utility
    )

    convenience init(brainClient: BrainClient) {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first!
            .appendingPathComponent("Qimingxing", isDirectory: true)
        try? FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        self.init(
            brainClient: brainClient,
            fileURL: support.appendingPathComponent("workspace.json")
        )
    }

    init(brainClient: BrainClient, fileURL: URL?) {
        self.brainClient = brainClient
        self.fileURL = fileURL
        if let fileURL {
            try? FileManager.default.createDirectory(
                at: fileURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            load()
        }
        observe()
    }

    init(previewItems: [WorkspaceItem]) {
        self.brainClient = nil
        self.fileURL = nil
        self.items = previewItems.sorted { $0.updatedAt > $1.updatedAt }
    }

    init(previewWikiPages: [WikiPageSummary], wikiPage: WikiPageDetail?) {
        self.brainClient = nil
        self.fileURL = nil
        self.wikiPages = previewWikiPages
        self.wikiPage = wikiPage
        self.wikiCounts = ["topic": previewWikiPages.count]
        self.wikiHistory = wikiPage == nil ? [] : ["topics/previous-topic.md"]
    }

    init(previewSheetSummaries: [SheetSummary], sheetPayload: [String: Any]?) {
        self.brainClient = nil
        self.fileURL = nil
        self.sheetSummaries = previewSheetSummaries
        self.sheetPayload = sheetPayload
    }

    private func observe() {
        guard let brainClient else { return }
        brainClient.$messages
            .sink { [weak self] messages in self?.ingestMessages(messages) }
            .store(in: &cancellables)
        brainClient.$backgroundTasks
            .sink { [weak self] tasks in self?.ingestTasks(tasks) }
            .store(in: &cancellables)
        brainClient.$artifactCapsules
            .sink { [weak self] artifacts in self?.ingestArtifacts(artifacts) }
            .store(in: &cancellables)
        brainClient.$phase
            .sink { [weak self] phase in
                guard let self, phase == .connected, !self.didHydrateThreads else { return }
                self.didHydrateThreads = true
                Task { @MainActor [weak self] in
                    await self?.hydrateThreadsFromBrain()
                }
            }
            .store(in: &cancellables)
    }

    private struct TurnSnapshot {
        let id: String
        var prompt: String = ""
        var answer: String = ""
        var streaming: Bool = false
        var sources: [SourceItem] = []
        var media: [MediaItem] = []
        var cards: [OutputCardItem] = []
        var threadId: String? = nil
    }

    private struct MessageSignature: Equatable {
        let textCount: Int
        let streaming: Bool
        let sources: [SourceItem]
        let media: [MediaItem]
        let cards: [OutputCardItem]
        let threadId: String?

        init(_ message: ChatEntry) {
            textCount = message.text.count
            streaming = message.isStreaming
            sources = message.sources
            media = message.media
            cards = message.cards
            threadId = message.threadId
        }
    }

    private func ingestMessages(_ messages: [ChatEntry]) {
        guard !messages.isEmpty else {
            messageSignatures = [:]
            return
        }
        // Turn 1 may finish while Turn 2 is already streaming, so "last turn"
        // is not enough: detect every message whose text/status/media changed.
        var dirtyTurnIds: Set<String> = []
        var nextSignatures: [String: MessageSignature] = [:]
        nextSignatures.reserveCapacity(messages.count)
        for message in messages {
            let signature = MessageSignature(message)
            nextSignatures[message.id] = signature
            if messageSignatures[message.id] != signature {
                dirtyTurnIds.insert(message.turnId)
            }
        }
        messageSignatures = nextSignatures
        guard !dirtyTurnIds.isEmpty else { return }

        var order: [String] = []
        var map: [String: TurnSnapshot] = [:]
        for message in messages where dirtyTurnIds.contains(message.turnId) {
            if map[message.turnId] == nil {
                order.append(message.turnId)
                map[message.turnId] = TurnSnapshot(id: message.turnId)
            }
            if let messageThreadId = ConversationThreadID.normalize(message.threadId) {
                map[message.turnId]?.threadId = messageThreadId
            }
            if message.isUser {
                map[message.turnId]?.prompt = message.text
            } else {
                map[message.turnId]?.answer = qmxCleanAssistantText(message.text)
                map[message.turnId]?.streaming = message.isStreaming
                map[message.turnId]?.sources = message.sources
                map[message.turnId]?.media = message.media
                map[message.turnId]?.cards = message.cards
            }
        }

        for id in order {
            guard let turn = map[id] else { continue }
            guard !turn.prompt.isEmpty || !turn.answer.isEmpty || !turn.cards.isEmpty else { continue }
            let itemID = ConversationTurnID.storageID(id) ?? id
            let existing = items.first(where: {
                $0.id == itemID || ConversationTurnID.isSame($0.id, itemID)
            })
            let canonicalTurnID = ConversationTurnID.normalize(id) ?? id
            let boundThreadId = turnThreadBindings[canonicalTurnID]
                ?? turnThreadBindings[id]
                ?? turn.threadId
                ?? existing?.threadId
                ?? activeBrainThreadID
            // Ephemeral surface-scoped AI drawers (Live Sheet / Veins) stay isolated
            // from the unified main conversation thread stream and never hijack activeBrainThreadID.
            if ConversationThreadID.isEphemeralSurface(boundThreadId) {
                continue
            }
            if let boundThreadId, !boundThreadId.isEmpty {
                turnThreadBindings[canonicalTurnID] = boundThreadId
                // Background ingestion must not steal the user's explicit
                // Workspace selection. Only adopt when no thread is selected,
                // or when the dirty turn belongs to the selected thread.
                if activeBrainThreadID == nil || activeBrainThreadID == boundThreadId {
                    lastActiveBrainThreadID = boundThreadId
                }
                draftThreads.removeAll { $0.id == boundThreadId }
            }
            let displayPrompt: String = {
                if let explicit = turnDisplayPrompts[canonicalTurnID], !explicit.isEmpty {
                    return explicit
                }
                if let explicit = turnDisplayPrompts[id], !explicit.isEmpty {
                    return explicit
                }
                if let existingPrompt = existing?.prompt, !existingPrompt.isEmpty, turn.prompt.hasPrefix("[延续 ") {
                    return existingPrompt
                }
                return turn.prompt
            }()
            let titleSource = displayPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
            let title = titleSource.isEmpty ? "对话" : String(titleSource.prefix(80))
            let hasContent = !turn.answer.isEmpty || !turn.cards.isEmpty
            let status = hasContent ? (turn.streaming ? "streaming" : "completed") : "waiting"
            if let existing,
               existing.prompt == displayPrompt,
               existing.body == turn.answer,
               existing.status == status,
               existing.sources == turn.sources,
               existing.media == turn.media,
               (existing.cards ?? []) == turn.cards,
               existing.threadId == boundThreadId {
                continue
            }
            upsert(WorkspaceItem(
                id: itemID,
                kind: .answer,
                title: title,
                prompt: displayPrompt,
                body: turn.answer,
                status: status,
                progress: 0,
                path: "",
                createdAt: existing?.createdAt ?? Date(),
                updatedAt: Date(),
                sources: turn.sources.isEmpty ? nil : turn.sources,
                media: turn.media.isEmpty ? nil : turn.media,
                cards: turn.cards.isEmpty ? nil : turn.cards,
                threadId: boundThreadId
            ))
        }
    }

    @discardableResult
    func createDraftThread(id explicitID: String? = nil) -> WorkspaceThread {
        let now = Date()
        let tid = ConversationThreadID.normalize(explicitID) ?? ConversationThreadID.generate()
        if let existing = draftThreads.first(where: { $0.id == tid }) {
            return existing
        }
        let draft = WorkspaceThread(
            id: tid,
            day: Calendar.current.startOfDay(for: now),
            turns: []
        )
        draftThreads.insert(draft, at: 0)
        return draft
    }

    func removeDraftThread(id: String) {
        draftThreads.removeAll { $0.id == id }
    }

    // MARK: - Unified Conversation Kernel (H1-H5)

    /// Returns the active conversation thread ID (never a `surface_*` ephemeral drawer).
    /// Creates a fresh `th_<uuid12>` thread if none exists yet.
    @discardableResult
    func ensureActiveBrainThreadID() -> String {
        if let active = ConversationThreadID.normalize(activeBrainThreadID),
           !ConversationThreadID.isEphemeralSurface(active) {
            return active
        }
        if let latest = WorkspaceThread.group(items.filter { $0.kind == .answer }).first {
            lastActiveBrainThreadID = latest.id
            return latest.id
        }
        if let firstDraft = draftThreads.first {
            lastActiveBrainThreadID = firstDraft.id
            return firstDraft.id
        }
        let created = createDraftThread()
        lastActiveBrainThreadID = created.id
        return created.id
    }

    /// Starts a new conversation topic (`thread_new`) without deleting or hiding prior threads (H4).
    @discardableResult
    func startNewBrainThread(title: String = "") -> WorkspaceThread {
        let previousID = ConversationThreadID.normalize(activeBrainThreadID)
        let created = createDraftThread()
        if !title.isEmpty {
            threadTitles[created.id] = title
        }
        lastActiveBrainThreadID = created.id
        brainClient?.startNewThread(
            previousThreadId: previousID,
            newThreadId: created.id,
            title: title,
            archivePrevious: false
        )
        return created
    }

    /// Switches the active conversation thread shared by QuickEntry and Workspace (H2).
    func activateBrainThread(_ threadID: String, notifyBrain: Bool = true) {
        guard let normalized = ConversationThreadID.normalize(threadID),
              !ConversationThreadID.isEphemeralSurface(normalized)
        else { return }
        lastActiveBrainThreadID = normalized
        if notifyBrain {
            brainClient?.resumeThread(normalized)
        }
    }

    func draft(for threadID: String) -> ComposerDraft {
        composerDrafts[threadID] ?? ComposerDraft()
    }

    func updateDraft(for threadID: String, _ mutate: (inout ComposerDraft) -> Void) {
        var current = composerDrafts[threadID] ?? ComposerDraft()
        mutate(&current)
        if current.isEmpty {
            composerDrafts.removeValue(forKey: threadID)
        } else {
            composerDrafts[threadID] = current
        }
    }

    func clearDraft(for threadID: String) {
        composerDrafts.removeValue(forKey: threadID)
    }

    /// Returns chronological turns for `threadID`, supporting both explicit `threadId`
    /// and legacy `thread_yyyyMMdd` day buckets.
    func turns(for threadID: String) -> [WorkspaceItem] {
        let allAnswers = items.filter { $0.kind == .answer }
        if let grouped = WorkspaceThread.group(allAnswers).first(where: { $0.id == threadID }) {
            return grouped.turns
        }
        return []
    }

    func thread(for threadID: String) -> WorkspaceThread? {
        let allAnswers = items.filter { $0.kind == .answer }
        if let grouped = WorkspaceThread.group(allAnswers).first(where: { $0.id == threadID }) {
            return grouped
        }
        return draftThreads.first(where: { $0.id == threadID })
    }

    func hydrateThreadsFromBrain(limit: Int = 20) async {
        guard let brainClient else { return }
        let summaries = await brainClient.fetchThreads(limit: limit, includeArchived: false)
        guard !summaries.isEmpty else { return }
        for summary in summaries where !ConversationThreadID.isEphemeralSurface(summary.threadId) {
            if !summary.title.isEmpty {
                threadTitles[summary.threadId] = summary.title
            }
        }
        // Hydrate the most recent threads whose turns are not yet present locally.
        for summary in summaries.prefix(6) where summary.turnCount > 0 {
            let localTurns = turns(for: summary.threadId)
            if localTurns.count >= summary.turnCount { continue }
            guard let detail = await brainClient.fetchThreadHistory(threadId: summary.threadId, limit: 120) else {
                continue
            }
            for turn in detail.turns {
                let itemID = ConversationTurnID.storageID(turn.turnId) ?? turn.turnId
                if items.contains(where: { $0.id == itemID }) { continue }
                let titleSrc = turn.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
                upsert(WorkspaceItem(
                    id: itemID,
                    kind: .answer,
                    title: titleSrc.isEmpty ? (detail.title.isEmpty ? "对话" : detail.title) : String(titleSrc.prefix(80)),
                    prompt: turn.prompt,
                    body: qmxCleanAssistantText(turn.answer),
                    status: turn.answer.isEmpty ? "waiting" : "completed",
                    progress: 0,
                    path: "",
                    createdAt: turn.createdAt,
                    updatedAt: turn.updatedAt,
                    sources: turn.sources.isEmpty ? nil : turn.sources,
                    media: turn.media.isEmpty ? nil : turn.media,
                    cards: turn.cards.isEmpty ? nil : turn.cards,
                    threadId: detail.threadId
                ))
            }
        }
        if activeBrainThreadID == nil, let top = summaries.first {
            lastActiveBrainThreadID = top.threadId
        }
    }

    func registerTurn(_ turnId: String, inThread threadId: String, displayPrompt: String) {
        if ConversationThreadID.isEphemeralSurface(threadId) {
            return
        }
        let canonicalTurnID = ConversationTurnID.normalize(turnId) ?? turnId
        turnThreadBindings[canonicalTurnID] = threadId
        if !displayPrompt.isEmpty {
            turnDisplayPrompts[canonicalTurnID] = displayPrompt
        }
        lastActiveBrainThreadID = threadId
        draftThreads.removeAll { $0.id == threadId }

        let itemID = ConversationTurnID.storageID(turnId) ?? turnId
        let now = Date()
        let cleanedTitle = displayPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        upsert(WorkspaceItem(
            id: itemID,
            kind: .answer,
            title: cleanedTitle.isEmpty ? "对话" : String(cleanedTitle.prefix(80)),
            prompt: displayPrompt,
            body: "",
            status: "waiting",
            progress: 0,
            path: "",
            createdAt: now,
            updatedAt: now,
            threadId: threadId
        ))
    }

    // MARK: - Wiki

    func loadWikiCounts() async {
        guard let brainClient else { return }
        async let docs = brainClient.fetchWikiIndex(kind: "doc")
        async let topics = brainClient.fetchWikiIndex(kind: "topic")
        async let journal = brainClient.fetchWikiIndex(kind: "journal")
        async let sources = brainClient.fetchWikiIndex(kind: "source")
        async let sheets = brainClient.fetchSheetIndex()
        let (d, t, j, s, sheetItems) = await (docs, topics, journal, sources, sheets)
        wikiCounts = [
            "doc": d.count,
            "topic": t.count,
            "journal": j.count,
            "source": s.count,
        ]
        sheetSummaries = sheetItems
    }

    func loadWiki(kind: String) async {
        guard let brainClient else { return }
        wikiLoading = true
        wikiError = ""
        defer { wikiLoading = false }
        let pages = await brainClient.fetchWikiIndex(kind: kind)
        wikiPages = pages
        if pages.isEmpty {
            wikiError = "知识库暂时为空，完成任务后会自动沉淀。"
        }
    }

    // MARK: - Smart Tables

    func loadSheetIndex() async {
        guard let brainClient else { return }
        sheetLoading = true
        sheetError = ""
        defer { sheetLoading = false }
        let items = await brainClient.fetchSheetIndex()
        sheetSummaries = items
        if items.isEmpty {
            sheetError = "还没有智能表。后续从 QuickEntry 沉淀或导入 CSV/XLSX 后会出现在这里。"
        }
    }

    func applySavedSheetPayload(path: String, table: [String: Any], revision: String) {
        guard var current = sheetPayload,
              (current["sheet_path"] as? String) == path else { return }
        for (key, value) in table {
            current[key] = value
        }
        if !revision.isEmpty {
            current["revision"] = revision
        }
        sheetPayload = current
    }

    private var wikiOpenRequestSeq: Int = 0
    private var sheetLoadRequestSeq: Int = 0

    func loadSheet(path: String) async {
        guard let brainClient else { return }
        sheetLoadRequestSeq += 1
        let requestSeq = sheetLoadRequestSeq
        if (sheetPayload?["sheet_path"] as? String) != path {
            sheetPayload = nil
        }
        sheetLoading = true
        sheetError = ""
        defer {
            if requestSeq == sheetLoadRequestSeq {
                sheetLoading = false
            }
        }
        if let payload = await brainClient.fetchSheetPayload(path: path) {
            guard requestSeq == sheetLoadRequestSeq else { return }
            sheetPayload = payload
        } else {
            guard requestSeq == sheetLoadRequestSeq else { return }
            sheetPayload = nil
            sheetError = "读取智能表失败：\(path)"
            brainClient.liveSheetBridge.sendClearContext()
        }
    }

    func clearSheet() {
        sheetPayload = nil
        sheetError = ""
    }

    func refreshWiki(kind: String, query: String = "") async {
        guard let brainClient else { return }
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            await loadWiki(kind: kind)
        } else {
            await searchWiki(query: trimmed)
        }
        await loadWikiCounts()
        if let path = wikiPage?.path,
           let page = await brainClient.fetchWikiPage(path: path) {
            wikiPage = page
        }
    }

    func searchWiki(query: String) async {
        guard let brainClient else { return }
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return
        }
        wikiLoading = true
        defer { wikiLoading = false }
        wikiPages = await brainClient.searchWiki(query: trimmed)
    }

    func openWikiPage(_ path: String) async {
        guard let brainClient, !path.isEmpty else { return }
        wikiOpenRequestSeq += 1
        let requestSeq = wikiOpenRequestSeq
        if wikiPage?.path != path {
            if let current = wikiPage?.path, !current.isEmpty {
                wikiHistory.append(current)
            }
        }
        wikiLoading = true
        defer {
            if requestSeq == wikiOpenRequestSeq {
                wikiLoading = false
            }
        }
        if let page = await brainClient.fetchWikiPage(path: path) {
            guard requestSeq == wikiOpenRequestSeq else { return }
            wikiPage = page
            wikiError = ""
            wikiSaveState = .idle
        } else {
            guard requestSeq == wikiOpenRequestSeq else { return }
            wikiError = "无法读取 Wiki 页面：\(path)"
        }
    }

    func setWikiDirty(_ dirty: Bool) {
        if dirty {
            if case .saving = wikiSaveState { return }
            if case .conflict = wikiSaveState { return }
            wikiSaveState = .dirty
        } else if wikiSaveState == .dirty {
            wikiSaveState = .saved
        }
    }

    func updateSheetTitleLocally(path: String, title: String) {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if var payload = sheetPayload,
           (payload["sheet_path"] as? String) == path {
            payload["title"] = trimmed
            sheetPayload = payload
        }
        if let idx = sheetSummaries.firstIndex(where: { $0.path == path }),
           sheetSummaries[idx].title != trimmed {
            let existing = sheetSummaries[idx]
            sheetSummaries[idx] = SheetSummary(
                path: existing.path,
                title: trimmed,
                revision: existing.revision,
                rowCount: existing.rowCount,
                columnCount: existing.columnCount
            )
        }
    }

    func updateWikiTitleLocally(path: String, title: String) {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if let current = wikiPage, current.path == path, current.title != trimmed {
            wikiPage = WikiPageDetail(
                path: current.path,
                title: trimmed,
                kind: current.kind,
                origin: current.origin,
                summary: current.summary,
                tags: current.tags,
                markdown: current.markdown,
                revision: current.revision,
                isPrivate: current.isPrivate,
                fileURL: current.fileURL,
                topics: current.topics,
                sources: current.sources,
                pitfalls: current.pitfalls
            )
        }
        if let idx = wikiPages.firstIndex(where: { $0.path == path }),
           wikiPages[idx].title != trimmed {
            let existing = wikiPages[idx]
            wikiPages[idx] = WikiPageSummary(
                path: existing.path,
                title: trimmed,
                kind: existing.kind,
                origin: existing.origin,
                summary: existing.summary,
                tags: existing.tags,
                updatedAt: existing.updatedAt,
                isPrivate: existing.isPrivate,
                linkCount: existing.linkCount
            )
        }
    }

    func saveWikiPage(path: String, markdown: String, title: String? = nil) async {
        guard let brainClient, let current = wikiPage, current.path == path else { return }
        wikiSaveState = .saving
        let result = await brainClient.saveWikiPage(
            path: path,
            markdown: markdown,
            baseRevision: current.revision,
            title: title
        )
        switch result {
        case .saved(let updated):
            brainClient.liveDocBridge.markSaved(revision: updated.revision)
            wikiPage = updated
            wikiSaveState = .saved
            if let idx = wikiPages.firstIndex(where: { $0.path == updated.path }) {
                let existing = wikiPages[idx]
                wikiPages[idx] = WikiPageSummary(
                    path: existing.path,
                    title: updated.title,
                    kind: existing.kind,
                    origin: updated.origin,
                    summary: updated.summary.isEmpty ? existing.summary : updated.summary,
                    tags: updated.tags.isEmpty ? existing.tags : updated.tags,
                    updatedAt: Date(),
                    isPrivate: updated.isPrivate,
                    linkCount: existing.linkCount
                )
            }
        case .conflict(let currentRevision):
            wikiSaveState = .conflict(currentRevision: currentRevision)
        case .failed(let message):
            wikiSaveState = .failed(message)
        }
    }

    func createWikiPage(
        title: String = "",
        kind: String = "doc",
        markdown: String = "",
        origin: String = ""
    ) async -> WikiPageDetail? {
        guard let brainClient else { return nil }
        wikiLoading = true
        defer { wikiLoading = false }
        guard let created = await brainClient.createWikiPage(
            title: title,
            kind: kind,
            markdown: markdown,
            origin: origin
        ) else {
            wikiError = "新建文档失败，请确认 Brain 服务在线。"
            return nil
        }
        if let current = wikiPage?.path, !current.isEmpty, current != created.path {
            wikiHistory.append(current)
        }
        wikiPage = created
        wikiError = ""
        wikiSaveState = .idle
        let pages = await brainClient.fetchWikiIndex(kind: kind)
        wikiPages = pages
        await loadWikiCounts()
        return created
    }

    @discardableResult
    func deleteWikiPage(path: String, kind: String) async -> Bool {
        guard let brainClient else { return false }
        let ok = await brainClient.deleteWikiPage(path: path)
        guard ok else {
            wikiError = "删除文档失败，请确认 Brain 服务在线。"
            return false
        }
        wikiPages.removeAll { $0.path == path }
        wikiHistory.removeAll { $0 == path }
        if wikiPage?.path == path {
            wikiPage = nil
            wikiSaveState = .idle
            if let nextPath = wikiPages.first?.path {
                await openWikiPage(nextPath)
            }
        }
        await loadWikiCounts()
        return true
    }

    func reloadCurrentWikiPage() async {
        guard let path = wikiPage?.path, !path.isEmpty else { return }
        await openWikiPage(path)
    }

    func wikiBack() async {
        guard let previous = wikiHistory.popLast() else { return }
        guard let brainClient else { return }
        if let page = await brainClient.fetchWikiPage(path: previous) {
            wikiPage = page
        }
    }

    func setWikiPrivate(_ isPrivate: Bool) async {
        guard let brainClient, let path = wikiPage?.path else { return }
        let value = await brainClient.setWikiPrivate(path: path, isPrivate: isPrivate)
        if let page = wikiPage {
            wikiPage = WikiPageDetail(
                path: page.path,
                title: page.title,
                kind: page.kind,
                origin: page.origin,
                markdown: page.markdown,
                revision: page.revision,
                isPrivate: value,
                fileURL: page.fileURL,
                topics: page.topics,
                sources: page.sources,
                pitfalls: page.pitfalls
            )
        }
        if let idx = wikiPages.firstIndex(where: { $0.path == path }) {
            let existing = wikiPages[idx]
            wikiPages[idx] = WikiPageSummary(
                path: existing.path,
                title: existing.title,
                kind: existing.kind,
                origin: existing.origin,
                summary: existing.summary,
                tags: existing.tags,
                updatedAt: existing.updatedAt,
                isPrivate: value,
                linkCount: existing.linkCount
            )
        }
    }

    func sendCardAction(_ card: OutputCardItem, action: CardActionItem, turnItemID: String) {
        switch CardActionRouter.route(action) {
        case .remote:
            guard let brainClient else { return }
            let turnId = turnItemID.hasPrefix("turn_")
                ? String(turnItemID.dropFirst("turn_".count))
                : turnItemID
            let boundThreadId = items.first(where: { $0.id == turnItemID })?.threadId
                ?? turnThreadBindings[turnId]
                ?? activeBrainThreadID
            brainClient.sendCardAction(
                cardId: card.cardId,
                action: CardActionRouter.remoteActionName(action),
                turnId: turnId,
                data: CardActionRouter.data(for: action),
                threadId: boundThreadId
            )
        case .local:
            if action.id == "copy" {
                let pasteboard = NSPasteboard.general
                pasteboard.clearContents()
                pasteboard.setString(card.contentMarkdown, forType: .string)
            }
        case .ignore:
            break
        }
    }

    func addNote(title: String, body: String, question: String = "") {
        let now = Date()
        let note = WorkspaceItem(
            id: "note_\(UUID().uuidString.prefix(12).lowercased())",
            kind: .note,
            title: title,
            prompt: question,
            body: body,
            status: "completed",
            progress: 100,
            path: "",
            createdAt: now,
            updatedAt: now
        )
        upsert(note)
    }

    func removeWorkspaceItems(ids: Set<String>) {
        guard !ids.isEmpty else { return }
        let before = items.count
        items.removeAll { ids.contains($0.id) }
        if items.count != before {
            schedulePersist()
        }
    }

    /// Card tables are deduped out of the media strip; the notice inside the
    /// card opens the full viewer, preferring the brain media twin.
    func openCardTable(
        _ table: QMXMarkdownTable,
        media: [MediaItem]?,
        contextTitle: String
    ) {
        let signature = table.dedupeSignature
        if let match = (media ?? []).first(where: {
            $0.isMarkdownTable
                && QMXTableDedupe.signature(
                    columns: $0.previewColumns,
                    rows: $0.previewRows
                ) == signature
        }) {
            MediaViewerLauncher.open(
                items: [match],
                selectedID: match.mediaId,
                title: match.title.isEmpty ? "表格" : match.title,
                contextLabel: contextTitle,
                prefersLargeWindow: true
            )
            return
        }
        let fallback = table.asMediaItem(
            id: "card_table_\(table.id)",
            contextTitle: contextTitle
        )
        MediaViewerLauncher.open(
            items: [fallback],
            selectedID: fallback.mediaId,
            title: fallback.title,
            contextLabel: contextTitle,
            prefersLargeWindow: true
        )
    }

    private func ingestTasks(_ tasks: [BackgroundTaskItem]) {
        for task in tasks {
            let itemID = "task_\(task.taskId)"
            let existing = items.first(where: { $0.id == itemID })
            var parts: [String] = []
            if !task.resultSummary.isEmpty {
                parts.append(task.resultSummary)
            } else if !task.currentStep.isEmpty {
                parts.append(task.currentStep)
            }
            if !task.followupAck.isEmpty {
                parts.append(task.followupAck)
            }
            let body = parts.joined(separator: " · ")
            let media = task.resultMedia.isEmpty ? nil : task.resultMedia
            let resultRefs = task.resultRefs.isEmpty ? nil : task.resultRefs
            let bundle = task.bundlePath.isEmpty ? nil : task.bundlePath
            let blockReason = task.blockReason.isEmpty ? nil : task.blockReason
            let watchdogReason = task.watchdogReason.isEmpty ? nil : task.watchdogReason
            let reworkCount = task.reworkCount > 0 ? task.reworkCount : nil
            let sandboxUsed: Bool? = task.sandboxUsed ? true : nil
            let verificationStatus = task.verificationStatus.isEmpty ? nil : task.verificationStatus
            let verificationIssues = task.verificationIssues.isEmpty ? nil : task.verificationIssues
            let trimmedFullBody = task.resultBody.trimmingCharacters(in: .whitespacesAndNewlines)
            let fullResultBody: String? = trimmedFullBody.isEmpty ? nil : trimmedFullBody
            if let existing,
               existing.title == task.title,
               existing.body == body,
               existing.resultBody == fullResultBody,
               existing.status == task.status,
               existing.progress == task.progressPct,
               existing.path == task.artifactPath,
               existing.media == media,
               existing.resultRefs == resultRefs,
               existing.bundlePath == bundle,
               existing.wikiTopicPath == (task.wikiTopicPath.isEmpty ? nil : task.wikiTopicPath),
               existing.wikiTopicTitle == (task.wikiTopicTitle.isEmpty ? nil : task.wikiTopicTitle),
               existing.blockReason == blockReason,
               existing.watchdogReason == watchdogReason,
               existing.verificationStatus == verificationStatus,
               existing.verificationIssues == verificationIssues,
               existing.reworkCount == reworkCount,
               existing.sandboxUsed == sandboxUsed {
                continue
            }
            upsert(WorkspaceItem(
                id: itemID,
                kind: .task,
                title: task.title,
                prompt: "",
                body: body,
                status: task.status,
                progress: task.progressPct,
                path: task.artifactPath,
                createdAt: existing?.createdAt ?? Date(),
                updatedAt: Date(),
                media: media,
                resultRefs: resultRefs,
                bundlePath: bundle,
                wikiTopicPath: task.wikiTopicPath.isEmpty ? nil : task.wikiTopicPath,
                wikiTopicTitle: task.wikiTopicTitle.isEmpty ? nil : task.wikiTopicTitle,
                reworkCount: reworkCount,
                sandboxUsed: sandboxUsed,
                blockReason: blockReason,
                watchdogReason: watchdogReason,
                verificationStatus: verificationStatus,
                verificationIssues: verificationIssues,
                resultBody: fullResultBody
            ))
        }
    }

    private func ingestArtifacts(_ artifacts: [ArtifactCapsuleItem]) {
        for artifact in artifacts {
            let itemID = "artifact_\(artifact.id)"
            let existing = items.first(where: { $0.id == itemID })
            if let existing,
               existing.title == artifact.title,
               existing.path == artifact.path {
                continue
            }
            upsert(WorkspaceItem(
                id: itemID,
                kind: .artifact,
                title: artifact.title,
                prompt: "",
                body: artifact.path,
                status: "ready",
                progress: 100,
                path: artifact.path,
                createdAt: existing?.createdAt ?? Date(),
                updatedAt: Date()
            ))
        }
    }

    private func upsert(_ item: WorkspaceItem) {
        if let index = items.firstIndex(where: {
            $0.id == item.id || (item.kind == .answer && ConversationTurnID.isSame($0.id, item.id))
        }) {
            var merged = item
            merged.createdAt = items[index].createdAt
            items[index] = merged
        } else {
            items.insert(item, at: 0)
        }
        items.sort { $0.updatedAt > $1.updatedAt }
        if items.count > 500 {
            items = Array(items.prefix(500))
        }
        schedulePersist()
    }

    private func schedulePersist() {
        guard fileURL != nil else { return }
        persistTask?.cancel()
        persistTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: 500_000_000)
            guard !Task.isCancelled, let self else { return }
            self.persistNow()
        }
    }

    private func persistNow() {
        guard let fileURL else { return }
        let snapshot = items
        // Encoding ~500 items (hundreds of KB) on the main actor caused a
        // visible hitch at the end of long turns; a serial queue keeps writes
        // ordered without blocking UI.
        persistQueue.async {
            Self.write(snapshot, to: fileURL)
        }
    }

    /// Flush pending debounced/queued writes before the app terminates.
    func flushOnTerminate() {
        guard let fileURL else { return }
        persistTask?.cancel()
        persistTask = nil
        let snapshot = items
        persistQueue.sync {
            Self.write(snapshot, to: fileURL)
        }
    }

    nonisolated private static func write(_ snapshot: [WorkspaceItem], to fileURL: URL) {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        guard let data = try? encoder.encode(snapshot) else { return }
        try? data.write(to: fileURL, options: .atomic)
        try? FileManager.default.setAttributes(
            [.posixPermissions: 0o600],
            ofItemAtPath: fileURL.path
        )
    }

    private func load() {
        guard let fileURL, let data = try? Data(contentsOf: fileURL) else { return }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        let decoded = (try? decoder.decode([WorkspaceItem].self, from: data)) ?? []
        var seenIDs = Set<String>()
        items = decoded
            .sorted { $0.updatedAt > $1.updatedAt }
            .compactMap { item -> WorkspaceItem? in
                var cleaned = item
                if cleaned.kind == .answer {
                    cleaned.body = qmxCleanAssistantText(cleaned.body)
                    cleaned.prompt = qmxCleanAssistantText(cleaned.prompt)
                    cleaned.id = ConversationTurnID.storageID(cleaned.id) ?? cleaned.id
                }
                guard seenIDs.insert(cleaned.id).inserted else { return nil }
                return cleaned
            }
        items.sort { $0.updatedAt > $1.updatedAt }
    }
}
