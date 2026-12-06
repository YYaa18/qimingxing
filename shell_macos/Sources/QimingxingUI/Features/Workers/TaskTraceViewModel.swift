import Combine
import Foundation

@MainActor
final class TaskTraceViewModel: ObservableObject {
    @Published private(set) var response = TraceResponse(spans: [])
    @Published private(set) var treeIndex = TraceTreeIndex([])
    @Published private(set) var isLoading = false
    @Published private(set) var errorMessage = ""
    @Published private(set) var isExportingEval = false
    @Published private(set) var exportEvalNotice = ""
    @Published private(set) var exportEvalIsError = false
    @Published var isExpanded: Bool
    @Published var pitfallsOnly: Bool
    @Published var includeAbandoned: Bool
    @Published private(set) var collapsedSpanIDs: Set<String> = []

    let taskId: String
    private(set) var taskStatus: String
    private let brainClient: BrainClient?
    private let cache: TraceCacheStore
    private let isPreview: Bool
    private let pageSize = 100
    private var cancellables = Set<AnyCancellable>()
    private var accumulator: TraceSpanBatchAccumulator
    private var acceptedTraceIDs: Set<String> = []
    private var flushTask: Task<Void, Never>?
    private var resyncTask: Task<Void, Never>?
    private var loadedPageCount = 0
    private var hasStarted = false
    private var didAutoExpand = false

    init(
        taskId: String,
        taskStatus: String,
        brainClient: BrainClient?,
        previewResponse: TraceResponse? = nil,
        cache: TraceCacheStore = .shared,
        initialExpanded: Bool? = nil,
        initialPitfallsOnly: Bool = false,
        initialIncludeAbandoned: Bool = false
    ) {
        self.taskId = TraceTaskID.normalize(taskId)
        self.taskStatus = taskStatus
        self.brainClient = brainClient
        self.cache = cache
        self.isPreview = previewResponse != nil
        self.pitfallsOnly = initialPitfallsOnly
        self.includeAbandoned = initialIncludeAbandoned
        self.accumulator = TraceSpanBatchAccumulator(spans: previewResponse?.spans ?? [])

        let seeded = previewResponse ?? TraceResponse(spans: [])
        self.response = seeded
        self.treeIndex = TraceTreeIndex(seeded.spans)
        self.acceptedTraceIDs = Set(seeded.spans.map(\.traceID).filter { !$0.isEmpty })
        let unresolved = seeded.spans.contains(where: \.isUnresolvedPitfall)
        self.isExpanded = initialExpanded ?? (Self.isFailureStatus(taskStatus) || unresolved)
        self.didAutoExpand = self.isExpanded && (Self.isFailureStatus(taskStatus) || unresolved)

        brainClient?.traceEventSubject
            .sink { [weak self] event in
                self?.receive(event)
            }
            .store(in: &cancellables)
        brainClient?.onTraceResync = { [weak self] in
            Task { await self?.resync() }
        }
    }

    var spans: [TraceSpan] {
        treeIndex.orderedSpans
    }

    var visibleNodes: [TraceTreeNode] {
        treeIndex.visibleNodes(
            collapsedSpanIDs: collapsedSpanIDs,
            pitfallsOnly: pitfallsOnly,
            includeAbandoned: includeAbandoned
        )
    }

    var stepCount: Int {
        response.summary.steps ?? spans.count
    }

    var durationMS: Int {
        response.summary.elapsedMS ?? {
            guard let first = spans.first, let last = spans.last else { return 0 }
            return max(0, Int((last.startedAt + Double(last.durationMS) / 1000 - first.startedAt) * 1000))
        }()
    }

    var durationLabel: String {
        if durationMS < 1000 { return "\(durationMS)ms" }
        return String(format: "%.1fs", Double(durationMS) / 1000)
    }

    var cacheHitRatio: Double? {
        response.summary.effectiveCacheHitRatio
    }

    var cacheHitLabel: String? {
        guard let ratio = cacheHitRatio, (response.summary.promptTokens ?? 0) > 0 || response.summary.cacheHitRatio != nil else {
            return nil
        }
        return String(format: "缓存命中 %.0f%%", ratio * 100)
    }

    var effectiveTraceID: String? {
        if let id = response.traceID, !id.isEmpty { return id }
        return spans.first(where: { !$0.traceID.isEmpty })?.traceID
    }

    var pitfallCount: Int {
        response.summary.pitfallCount ?? spans.filter(\.isPitfall).count
    }

    var unresolvedPitfallCount: Int {
        response.summary.unresolvedPitfallCount ?? spans.filter(\.isUnresolvedPitfall).count
    }

    var resolvedPitfallCount: Int {
        response.summary.resolvedPitfallCount ?? max(0, pitfallCount - unresolvedPitfallCount)
    }

    var abandonedBranches: [String] {
        var merged = Set(response.abandonedBranches.filter { !$0.isEmpty })
        for span in spans where span.isAbandoned && !span.branch.isEmpty {
            merged.insert(span.branch)
        }
        return merged.sorted()
    }

    var branchComparisons: [TraceBranchComparison] {
        let activeAll = spans.filter { !$0.isAbandoned }
        var activeByBranch: [String: [TraceSpan]] = [:]
        for span in activeAll {
            let key = span.branch.isEmpty ? "main" : span.branch
            activeByBranch[key, default: []].append(span)
        }
        let isCompleted = taskStatus == "completed"
        let hasMore = hasMorePages

        return abandonedBranches.compactMap { branchName in
            let abandonedSpans = spans.filter { $0.isAbandoned && $0.branch == branchName }
            guard !abandonedSpans.isEmpty else { return nil }
            let forkParents = Set(abandonedSpans.map(\.parentSpanID).filter { !$0.isEmpty })
            let abandonedStart = abandonedSpans.map(\.startedAt).min() ?? 0

            let selectedBranch = activeByBranch.keys.max { lhs, rhs in
                let lhsSpans = activeByBranch[lhs] ?? []
                let rhsSpans = activeByBranch[rhs] ?? []
                return Self.branchRank(
                    name: lhs,
                    spans: lhsSpans,
                    forkParents: forkParents,
                    abandonedStart: abandonedStart
                ) < Self.branchRank(
                    name: rhs,
                    spans: rhsSpans,
                    forkParents: forkParents,
                    abandonedStart: abandonedStart
                )
            }

            let adoptedSpans: [TraceSpan]
            if let selectedBranch, let candidate = activeByBranch[selectedBranch] {
                let subtree = Self.subtreeFromForkParents(forkParents, within: candidate)
                adoptedSpans = subtree.isEmpty ? candidate : subtree
            } else {
                adoptedSpans = []
            }

            return TraceBranchComparison(
                abandonedBranch: branchName,
                abandonedSpans: abandonedSpans,
                activeBranchName: selectedBranch ?? "main",
                activeSpans: adoptedSpans,
                isTaskCompleted: isCompleted,
                hasMorePages: hasMore
            )
        }
    }

    private static func branchRank(
        name: String,
        spans: [TraceSpan],
        forkParents: Set<String>,
        abandonedStart: Double
    ) -> (Int, Int, Int, Double, String) {
        let sharesFork = (!forkParents.isEmpty && spans.contains { forkParents.contains($0.parentSpanID) }) ? 1 : 0
        let branchStart = spans.map(\.startedAt).min() ?? 0
        let startsAfter = (branchStart >= abandonedStart) ? 1 : 0
        let isMain = (name == "main") ? 1 : 0
        let latestEnd = spans.map { $0.startedAt + Double(max(0, $0.durationMS)) / 1000.0 }.max() ?? 0
        return (sharesFork, startsAfter, isMain, latestEnd, name)
    }

    private static func subtreeFromForkParents(
        _ forkParents: Set<String>,
        within branchSpans: [TraceSpan]
    ) -> [TraceSpan] {
        guard !forkParents.isEmpty else { return [] }
        let direct = branchSpans.filter { forkParents.contains($0.parentSpanID) }
        guard !direct.isEmpty else { return [] }
        var childrenByParent: [String: [TraceSpan]] = [:]
        for span in branchSpans where !span.parentSpanID.isEmpty {
            childrenByParent[span.parentSpanID, default: []].append(span)
        }
        var result: [TraceSpan] = []
        var visited = Set<String>()
        var stack = direct
        while let current = stack.popLast() {
            guard visited.insert(current.spanID).inserted else { continue }
            result.append(current)
            if let children = childrenByParent[current.spanID] {
                stack.append(contentsOf: children)
            }
        }
        return result.sorted { lhs, rhs in
            if lhs.startedAt == rhs.startedAt { return lhs.spanID < rhs.spanID }
            return lhs.startedAt < rhs.startedAt
        }
    }

    var hasMorePages: Bool {
        response.nextCursor != nil
    }

    var shouldAutoExpand: Bool {
        Self.isFailureStatus(taskStatus) || unresolvedPitfallCount > 0
    }

    func start() async {
        guard !hasStarted, !isPreview else { return }
        hasStarted = true
        guard brainClient != nil else { return }
        await loadInitialPage(forceRefresh: false)
    }

    func updateTaskStatus(_ status: String) {
        taskStatus = status
        maybeAutoExpand()
    }

    func loadNextPage() async {
        guard brainClient != nil, let cursor = response.nextCursor, !isLoading else { return }
        isLoading = true
        errorMessage = ""
        defer { isLoading = false }
        do {
            let page = try await fetchPage(cursor: cursor, traceID: response.traceID)
            apply(page, cursor: cursor, replace: false)
            loadedPageCount += 1
            await cache.insert(page, taskId: taskId, cursor: cursor)
        } catch {
            // Keep response.nextCursor untouched so retry uses the same stable
            // cursor and cannot skip a page.
            errorMessage = error.localizedDescription
        }
    }

    func loadInitialPage(forceRefresh: Bool) async {
        guard brainClient != nil else { return }
        if !forceRefresh, let cached = await cache.response(taskId: taskId) {
            apply(cached, cursor: nil, replace: true)
            loadedPageCount = 1
            return
        }
        isLoading = true
        errorMessage = ""
        defer { isLoading = false }
        do {
            let page = try await fetchPage(cursor: nil, traceID: nil)
            apply(page, cursor: nil, replace: true)
            loadedPageCount = 1
            await cache.insert(page, taskId: taskId)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    /// Re-fetch every page that was previously loaded, then replace the local
    /// snapshot. This reconciles resolved/recovery/abandoned fields that compact
    /// WS events cannot carry after a reconnect.
    func resync() async {
        guard brainClient != nil, !isPreview, !isLoading else { return }
        resyncTask?.cancel()
        isLoading = true
        errorMessage = ""
        defer { isLoading = false }
        let pagesToFetch = max(1, loadedPageCount)
        do {
            var mergedSpans: [String: TraceSpan] = [:]
            var summary = TraceSummary()
            var branches: Set<String> = []
            var cursor: String? = nil
            var activeTraceID: String?
            var fetchedPages = 0

            repeat {
                let page = try await fetchPage(cursor: cursor, traceID: activeTraceID)
                if activeTraceID == nil {
                    activeTraceID = page.traceID
                }
                for span in page.spans {
                    mergedSpans[span.spanID] = span
                }
                if fetchedPages == 0 { summary = page.summary }
                branches.formUnion(page.abandonedBranches)
                cursor = page.nextCursor
                fetchedPages += 1
            } while cursor != nil && fetchedPages < pagesToFetch && !Task.isCancelled

            let merged = TraceResponse(
                spans: Array(mergedSpans.values),
                summary: summary,
                abandonedBranches: branches.sorted(),
                nextCursor: cursor,
                traceID: activeTraceID
            )
            accumulator = TraceSpanBatchAccumulator(spans: merged.spans)
            acceptedTraceIDs = Set(merged.spans.map(\.traceID).filter { !$0.isEmpty })
            apply(merged, cursor: nil, replace: true)
            loadedPageCount = fetchedPages
            await cache.insert(merged, taskId: taskId)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func toggleExpanded(_ spanId: String) {
        if collapsedSpanIDs.contains(spanId) {
            collapsedSpanIDs.remove(spanId)
        } else {
            collapsedSpanIDs.insert(spanId)
        }
    }

    func exportEvalCase() async {
        guard let brainClient, let traceId = effectiveTraceID, !isExportingEval else { return }
        isExportingEval = true
        exportEvalNotice = ""
        exportEvalIsError = false
        defer { isExportingEval = false }
        do {
            let result = try await brainClient.exportTraceEval(traceId: traceId, writeFile: true)
            exportEvalNotice = result.outputPath.isEmpty
                ? "已生成脱敏回归用例 YAML"
                : "已导出回归用例：\(result.outputPath)"
        } catch {
            exportEvalIsError = true
            exportEvalNotice = error.localizedDescription
        }
    }

    private func fetchPage(cursor: String?, traceID: String?) async throws -> TraceResponse {
        guard let brainClient else { throw BrainClient.TraceAPIError.invalidResponse }
        if let traceID, !traceID.isEmpty {
            return try await brainClient.fetchTrace(
                traceId: traceID,
                includeAbandoned: true,
                limit: pageSize,
                cursor: cursor
            )
        }
        let lookup = try await brainClient.fetchTraceByTask(
            taskId: taskId,
            includeAbandoned: true,
            limit: pageSize,
            cursor: cursor
        )
        if cursor == nil, lookup.spans.count > pageSize, let traceID = lookup.traceID {
            return try await brainClient.fetchTrace(
                traceId: traceID,
                includeAbandoned: true,
                limit: pageSize,
                cursor: nil
            )
        }
        return lookup
    }

    private func receive(_ event: TraceSpanEvent) {
        if acceptedTraceIDs.isEmpty, !event.ticketID.isEmpty,
           TraceTaskID.normalize(event.ticketID) != taskId {
            return
        }
        if !event.traceID.isEmpty {
            if !acceptedTraceIDs.isEmpty && !acceptedTraceIDs.contains(event.traceID) {
                return
            }
            acceptedTraceIDs.insert(event.traceID)
        }
        guard accumulator.insert(event) else { return }
        scheduleFlush()
    }

    private func scheduleFlush() {
        guard flushTask == nil else { return }
        flushTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 75_000_000)
            guard !Task.isCancelled else { return }
            self?.flushPendingEvents()
        }
    }

    private func flushPendingEvents() {
        flushTask = nil
        let changed = accumulator.flush()
        guard !changed.isEmpty else { return }
        var byID = treeIndex.spansByID
        for span in changed {
            byID[span.spanID] = span
        }
        let mergedSpans = Array(byID.values)
        response = TraceResponse(
            spans: mergedSpans,
            summary: response.summary,
            abandonedBranches: response.abandonedBranches,
            nextCursor: response.nextCursor,
            traceID: response.traceID
        )
        treeIndex = TraceTreeIndex(mergedSpans)
        maybeAutoExpand()
    }

    private func apply(_ page: TraceResponse, cursor: String?, replace: Bool) {
        var byID: [String: TraceSpan] = replace ? [:] : treeIndex.spansByID
        for span in page.spans {
            byID[span.spanID] = span
        }
        let mergedSpans = Array(byID.values)
        var branches = Set(response.abandonedBranches)
        branches.formUnion(page.abandonedBranches)
        response = TraceResponse(
            spans: mergedSpans,
            summary: page.summary,
            abandonedBranches: branches.sorted(),
            nextCursor: page.nextCursor,
            traceID: page.traceID ?? response.traceID
        )
        treeIndex = TraceTreeIndex(mergedSpans)
        accumulator = TraceSpanBatchAccumulator(spans: mergedSpans)
        acceptedTraceIDs = Set(mergedSpans.map(\.traceID).filter { !$0.isEmpty })
        maybeAutoExpand()
    }

    private func maybeAutoExpand() {
        guard !didAutoExpand, shouldAutoExpand else { return }
        isExpanded = true
        didAutoExpand = true
    }

    private static func isFailureStatus(_ status: String) -> Bool {
        ["failed", "stalled", "cancelled", "interrupted"].contains(status)
    }
}
