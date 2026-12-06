import Foundation

/// The nine deterministic pitfall codes shared with the Python telemetry model.
enum PitfallCode: String, Codable, CaseIterable, Sendable {
    case toolSchemaError = "TOOL_SCHEMA_ERROR"
    case pathMandateViolation = "PATH_MANDATE_VIOLATION"
    case safetyBlocked = "SAFETY_BLOCKED"
    case approvalDenied = "APPROVAL_DENIED"
    case loopRepeat = "LOOP_REPEAT"
    case verifierReject = "VERIFIER_REJECT"
    case detourWaste = "DETOUR_WASTE"
    case contextOverflow = "CONTEXT_OVERFLOW"
    case gitConflict = "GIT_CONFLICT"

    var label: String {
        switch self {
        case .toolSchemaError: return "工具参数"
        case .pathMandateViolation: return "路径越界"
        case .safetyBlocked: return "安全拦截"
        case .approvalDenied: return "审批拒绝"
        case .loopRepeat: return "重复循环"
        case .verifierReject: return "验收打回"
        case .detourWaste: return "绕路浪费"
        case .contextOverflow: return "上下文溢出"
        case .gitConflict: return "Git 冲突"
        }
    }

    var symbol: String {
        switch self {
        case .toolSchemaError: return "curlybrakes"
        case .pathMandateViolation: return "folder.badge.minus"
        case .safetyBlocked: return "shield.lefthalf.filled"
        case .approvalDenied: return "hand.raised"
        case .loopRepeat: return "arrow.triangle.2.circlepath"
        case .verifierReject: return "checkmark.seal"
        case .detourWaste: return "arrow.triangle.branch"
        case .contextOverflow: return "text.badge.minus"
        case .gitConflict: return "gitmerge"
        }
    }
}

enum TracePhase: String, Codable, CaseIterable, Sendable {
    case router
    case dispatch
    case execute
    case verify
    case deliver

    var label: String {
        switch self {
        case .router: return "路由"
        case .dispatch: return "派发"
        case .execute: return "执行"
        case .verify: return "校验"
        case .deliver: return "交付"
        }
    }

    var index: Int {
        switch self {
        case .router: return 0
        case .dispatch: return 1
        case .execute: return 2
        case .verify: return 3
        case .deliver: return 4
        }
    }
}

enum TraceOutcome: String, Codable, CaseIterable, Sendable {
    case ok
    case error
    case blocked
    case denied
    case wasted
    case retried

    var isFailure: Bool {
        self == .error || self == .blocked || self == .denied
    }
}

/// Full REST representation. Realtime events intentionally use `TraceSpanEvent`
/// below so a compact WS payload cannot silently erase REST-only metadata.
struct TraceSpan: Identifiable, Codable, Equatable, Sendable {
    var spanID: String
    var parentSpanID: String
    var traceID: String
    var ticketID: String
    var turnID: String
    var originTurnID: String
    var sessionID: String
    var branch: String
    var runMode: String
    var phase: TracePhase
    var component: String
    var workerSlug: String
    var outcome: TraceOutcome
    var pitfallCode: PitfallCode?
    var startedAt: Double
    var durationMS: Int
    var promptTokens: Int
    var cachedTokens: Int
    var completionTokens: Int
    var estimatedCostCNY: Double
    var summary: String
    var inputPreview: String
    var outputPreview: String
    var artifactRef: String
    var injectedSkillIDs: [String]
    var resolved: Bool
    var recoverySpanID: String
    var isAbandoned: Bool

    var id: String { spanID }

    var totalTokens: Int {
        promptTokens + completionTokens
    }

    var isPitfall: Bool {
        pitfallCode != nil
    }

    var isUnresolvedPitfall: Bool {
        isPitfall && !resolved
    }

    init(
        spanID: String,
        parentSpanID: String = "",
        traceID: String = "",
        ticketID: String = "",
        turnID: String = "",
        originTurnID: String = "",
        sessionID: String = "",
        branch: String = "main",
        runMode: String = "prod",
        phase: TracePhase,
        component: String,
        workerSlug: String = "",
        outcome: TraceOutcome = .ok,
        pitfallCode: PitfallCode? = nil,
        startedAt: Double = 0,
        durationMS: Int = 0,
        promptTokens: Int = 0,
        cachedTokens: Int = 0,
        completionTokens: Int = 0,
        estimatedCostCNY: Double = 0,
        summary: String = "",
        inputPreview: String = "",
        outputPreview: String = "",
        artifactRef: String = "",
        injectedSkillIDs: [String] = [],
        resolved: Bool = false,
        recoverySpanID: String = "",
        isAbandoned: Bool = false
    ) {
        self.spanID = spanID
        self.parentSpanID = parentSpanID
        self.traceID = traceID
        self.ticketID = ticketID
        self.turnID = turnID
        self.originTurnID = originTurnID
        self.sessionID = sessionID
        self.branch = branch
        self.runMode = runMode
        self.phase = phase
        self.component = component
        self.workerSlug = workerSlug
        self.outcome = outcome
        self.pitfallCode = pitfallCode
        self.startedAt = startedAt
        self.durationMS = durationMS
        self.promptTokens = promptTokens
        self.cachedTokens = cachedTokens
        self.completionTokens = completionTokens
        self.estimatedCostCNY = estimatedCostCNY
        self.summary = summary
        self.inputPreview = inputPreview
        self.outputPreview = outputPreview
        self.artifactRef = artifactRef
        self.injectedSkillIDs = injectedSkillIDs
        self.resolved = resolved
        self.recoverySpanID = recoverySpanID
        self.isAbandoned = isAbandoned
    }

    enum CodingKeys: String, CodingKey {
        case spanID = "span_id"
        case parentSpanID = "parent_span_id"
        case traceID = "trace_id"
        case ticketID = "ticket_id"
        case turnID = "turn_id"
        case originTurnID = "origin_turn_id"
        case sessionID = "session_id"
        case branch
        case runMode = "run_mode"
        case phase
        case component
        case workerSlug = "worker_slug"
        case outcome
        case pitfallCode = "pitfall_code"
        case startedAt = "started_at"
        case durationMS = "duration_ms"
        case promptTokens = "prompt_tokens"
        case cachedTokens = "cached_tokens"
        case completionTokens = "completion_tokens"
        case estimatedCostCNY = "estimated_cost_cny"
        case summary
        case inputPreview = "input_preview"
        case outputPreview = "output_preview"
        case artifactRef = "artifact_ref"
        case injectedSkillIDs = "injected_skill_ids"
        case resolved
        case recoverySpanID = "recovery_span_id"
        case isAbandoned = "is_abandoned"
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.spanID = try c.decodeIfPresent(String.self, forKey: .spanID) ?? ""
        self.parentSpanID = try c.decodeIfPresent(String.self, forKey: .parentSpanID) ?? ""
        self.traceID = try c.decodeIfPresent(String.self, forKey: .traceID) ?? ""
        self.ticketID = try c.decodeIfPresent(String.self, forKey: .ticketID) ?? ""
        self.turnID = try c.decodeIfPresent(String.self, forKey: .turnID) ?? ""
        self.originTurnID = try c.decodeIfPresent(String.self, forKey: .originTurnID) ?? ""
        self.sessionID = try c.decodeIfPresent(String.self, forKey: .sessionID) ?? ""
        self.branch = try c.decodeIfPresent(String.self, forKey: .branch) ?? "main"
        self.runMode = try c.decodeIfPresent(String.self, forKey: .runMode) ?? "prod"
        self.phase = try c.decodeIfPresent(TracePhase.self, forKey: .phase) ?? .execute
        self.component = try c.decodeIfPresent(String.self, forKey: .component) ?? ""
        self.workerSlug = try c.decodeIfPresent(String.self, forKey: .workerSlug) ?? ""
        self.outcome = try c.decodeIfPresent(TraceOutcome.self, forKey: .outcome) ?? .ok
        let rawPitfall = try c.decodeIfPresent(String.self, forKey: .pitfallCode) ?? ""
        self.pitfallCode = PitfallCode(rawValue: rawPitfall)
        self.startedAt = try c.decodeIfPresent(Double.self, forKey: .startedAt) ?? 0
        self.durationMS = try c.decodeIfPresent(Int.self, forKey: .durationMS) ?? 0
        self.promptTokens = try c.decodeIfPresent(Int.self, forKey: .promptTokens) ?? 0
        self.cachedTokens = try c.decodeIfPresent(Int.self, forKey: .cachedTokens) ?? 0
        self.completionTokens = try c.decodeIfPresent(Int.self, forKey: .completionTokens) ?? 0
        self.estimatedCostCNY = try c.decodeIfPresent(Double.self, forKey: .estimatedCostCNY) ?? 0
        self.summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        self.inputPreview = try c.decodeIfPresent(String.self, forKey: .inputPreview) ?? ""
        self.outputPreview = try c.decodeIfPresent(String.self, forKey: .outputPreview) ?? ""
        self.artifactRef = try c.decodeIfPresent(String.self, forKey: .artifactRef) ?? ""
        self.injectedSkillIDs = try c.decodeIfPresent([String].self, forKey: .injectedSkillIDs) ?? []
        self.resolved = try c.decodeIfPresent(Bool.self, forKey: .resolved) ?? false
        self.recoverySpanID = try c.decodeIfPresent(String.self, forKey: .recoverySpanID) ?? ""
        self.isAbandoned = try c.decodeIfPresent(Bool.self, forKey: .isAbandoned) ?? false
    }

    /// Merge compact WS data without regressing fields that only REST carries.
    func merging(_ event: TraceSpanEvent) -> TraceSpan {
        var merged = self
        merged.parentSpanID = event.parentSpanID
        merged.traceID = event.traceID
        merged.ticketID = event.ticketID
        if !event.turnID.isEmpty { merged.turnID = event.turnID }
        if !event.originTurnID.isEmpty { merged.originTurnID = event.originTurnID }
        if !event.sessionID.isEmpty { merged.sessionID = event.sessionID }
        merged.branch = event.branch
        merged.runMode = event.runMode
        merged.phase = event.phase
        merged.component = event.component
        merged.workerSlug = event.workerSlug
        merged.outcome = event.outcome
        merged.pitfallCode = event.pitfallCode
        merged.startedAt = event.startedAt
        merged.durationMS = event.durationMS
        merged.summary = event.summary
        return merged
    }
}

/// Compact `trace.span_event` payload. The additional timestamp/branch/worker
/// fields are required by the confirmed phase-3 contract.
struct TraceSpanEvent: Codable, Equatable, Sendable {
    var spanID: String
    var parentSpanID: String
    var traceID: String
    var ticketID: String
    var turnID: String
    var originTurnID: String
    var sessionID: String
    var branch: String
    var runMode: String
    var phase: TracePhase
    var component: String
    var workerSlug: String
    var outcome: TraceOutcome
    var pitfallCode: PitfallCode?
    var startedAt: Double
    var durationMS: Int
    var summary: String

    enum CodingKeys: String, CodingKey {
        case spanID = "span_id"
        case parentSpanID = "parent_span_id"
        case traceID = "trace_id"
        case ticketID = "ticket_id"
        case turnID = "turn_id"
        case originTurnID = "origin_turn_id"
        case sessionID = "session_id"
        case branch
        case runMode = "run_mode"
        case phase
        case component
        case workerSlug = "worker_slug"
        case outcome
        case pitfallCode = "pitfall_code"
        case startedAt = "started_at"
        case durationMS = "duration_ms"
        case summary
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.spanID = try c.decodeIfPresent(String.self, forKey: .spanID) ?? ""
        self.parentSpanID = try c.decodeIfPresent(String.self, forKey: .parentSpanID) ?? ""
        self.traceID = try c.decodeIfPresent(String.self, forKey: .traceID) ?? ""
        self.ticketID = try c.decodeIfPresent(String.self, forKey: .ticketID) ?? ""
        self.turnID = try c.decodeIfPresent(String.self, forKey: .turnID) ?? ""
        self.originTurnID = try c.decodeIfPresent(String.self, forKey: .originTurnID) ?? ""
        self.sessionID = try c.decodeIfPresent(String.self, forKey: .sessionID) ?? ""
        self.branch = try c.decodeIfPresent(String.self, forKey: .branch) ?? "main"
        self.runMode = try c.decodeIfPresent(String.self, forKey: .runMode) ?? "prod"
        self.phase = try c.decodeIfPresent(TracePhase.self, forKey: .phase) ?? .execute
        self.component = try c.decodeIfPresent(String.self, forKey: .component) ?? ""
        self.workerSlug = try c.decodeIfPresent(String.self, forKey: .workerSlug) ?? ""
        self.outcome = try c.decodeIfPresent(TraceOutcome.self, forKey: .outcome) ?? .ok
        let rawPitfall = try c.decodeIfPresent(String.self, forKey: .pitfallCode) ?? ""
        self.pitfallCode = PitfallCode(rawValue: rawPitfall)
        self.startedAt = try c.decodeIfPresent(Double.self, forKey: .startedAt) ?? 0
        self.durationMS = try c.decodeIfPresent(Int.self, forKey: .durationMS) ?? 0
        self.summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
    }

    init(
        spanID: String,
        parentSpanID: String = "",
        traceID: String = "",
        ticketID: String = "",
        turnID: String = "",
        originTurnID: String = "",
        sessionID: String = "",
        branch: String = "main",
        runMode: String = "prod",
        phase: TracePhase = .execute,
        component: String = "",
        workerSlug: String = "",
        outcome: TraceOutcome = .ok,
        pitfallCode: PitfallCode? = nil,
        startedAt: Double = 0,
        durationMS: Int = 0,
        summary: String = ""
    ) {
        self.spanID = spanID
        self.parentSpanID = parentSpanID
        self.traceID = traceID
        self.ticketID = ticketID
        self.turnID = turnID
        self.originTurnID = originTurnID
        self.sessionID = sessionID
        self.branch = branch
        self.runMode = runMode
        self.phase = phase
        self.component = component
        self.workerSlug = workerSlug
        self.outcome = outcome
        self.pitfallCode = pitfallCode
        self.startedAt = startedAt
        self.durationMS = durationMS
        self.summary = summary
    }

    var span: TraceSpan {
        TraceSpan(
            spanID: spanID,
            parentSpanID: parentSpanID,
            traceID: traceID,
            ticketID: ticketID,
            turnID: turnID,
            originTurnID: originTurnID,
            sessionID: sessionID,
            branch: branch,
            runMode: runMode,
            phase: phase,
            component: component,
            workerSlug: workerSlug,
            outcome: outcome,
            pitfallCode: pitfallCode,
            startedAt: startedAt,
            durationMS: durationMS,
            summary: summary
        )
    }
}

struct TraceSummary: Codable, Equatable, Sendable {
    var totalSpans: Int?
    var spanCount: Int?
    var totalDurationMS: Int?
    var durationMS: Int?
    var promptTokens: Int?
    var cachedTokens: Int?
    var completionTokens: Int?
    var totalTokens: Int?
    var cacheHitRatio: Double?
    var estimatedCostCNY: Double?
    var pitfallCount: Int?
    var resolvedPitfallCount: Int?
    var unresolvedPitfallCount: Int?
    var abandonedBranchCount: Int?

    enum CodingKeys: String, CodingKey {
        case totalSpans = "total_spans"
        case spanCount = "span_count"
        case totalDurationMS = "total_duration_ms"
        case durationMS = "duration_ms"
        case promptTokens = "prompt_tokens"
        case cachedTokens = "cached_tokens"
        case completionTokens = "completion_tokens"
        case totalTokens = "total_tokens"
        case cacheHitRatio = "cache_hit_ratio"
        case estimatedCostCNY = "estimated_cost_cny"
        case pitfallCount = "pitfall_count"
        case resolvedPitfallCount = "resolved_pitfall_count"
        case unresolvedPitfallCount = "unresolved_pitfall_count"
        case abandonedBranchCount = "abandoned_branch_count"
    }

    init(
        totalSpans: Int? = nil,
        spanCount: Int? = nil,
        totalDurationMS: Int? = nil,
        durationMS: Int? = nil,
        promptTokens: Int? = nil,
        cachedTokens: Int? = nil,
        completionTokens: Int? = nil,
        totalTokens: Int? = nil,
        cacheHitRatio: Double? = nil,
        estimatedCostCNY: Double? = nil,
        pitfallCount: Int? = nil,
        resolvedPitfallCount: Int? = nil,
        unresolvedPitfallCount: Int? = nil,
        abandonedBranchCount: Int? = nil
    ) {
        self.totalSpans = totalSpans
        self.spanCount = spanCount
        self.totalDurationMS = totalDurationMS
        self.durationMS = durationMS
        self.promptTokens = promptTokens
        self.cachedTokens = cachedTokens
        self.completionTokens = completionTokens
        self.totalTokens = totalTokens
        self.cacheHitRatio = cacheHitRatio
        self.estimatedCostCNY = estimatedCostCNY
        self.pitfallCount = pitfallCount
        self.resolvedPitfallCount = resolvedPitfallCount
        self.unresolvedPitfallCount = unresolvedPitfallCount
        self.abandonedBranchCount = abandonedBranchCount
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.totalSpans = try c.decodeIfPresent(Int.self, forKey: .totalSpans)
        self.spanCount = try c.decodeIfPresent(Int.self, forKey: .spanCount)
        self.totalDurationMS = try c.decodeIfPresent(Int.self, forKey: .totalDurationMS)
        self.durationMS = try c.decodeIfPresent(Int.self, forKey: .durationMS)
        self.promptTokens = try c.decodeIfPresent(Int.self, forKey: .promptTokens)
        self.cachedTokens = try c.decodeIfPresent(Int.self, forKey: .cachedTokens)
        self.completionTokens = try c.decodeIfPresent(Int.self, forKey: .completionTokens)
        self.totalTokens = try c.decodeIfPresent(Int.self, forKey: .totalTokens)
        self.cacheHitRatio = try c.decodeIfPresent(Double.self, forKey: .cacheHitRatio)
        self.estimatedCostCNY = try c.decodeIfPresent(Double.self, forKey: .estimatedCostCNY)
        self.pitfallCount = try c.decodeIfPresent(Int.self, forKey: .pitfallCount)
        self.resolvedPitfallCount = try c.decodeIfPresent(Int.self, forKey: .resolvedPitfallCount)
        self.unresolvedPitfallCount = try c.decodeIfPresent(Int.self, forKey: .unresolvedPitfallCount)
        self.abandonedBranchCount = try c.decodeIfPresent(Int.self, forKey: .abandonedBranchCount)
    }

    var steps: Int? { totalSpans ?? spanCount }

    var elapsedMS: Int? { totalDurationMS ?? durationMS }

    var effectiveCacheHitRatio: Double? {
        if let ratio = cacheHitRatio {
            return min(1.0, max(0.0, ratio))
        }
        guard let prompt = promptTokens, prompt > 0, let cached = cachedTokens else { return nil }
        return min(1.0, max(0.0, Double(cached) / Double(prompt)))
    }
}

struct TraceEvalExportResult: Codable, Equatable, Sendable {
    var traceID: String
    var yamlText: String
    var outputPath: String

    enum CodingKeys: String, CodingKey {
        case traceID = "trace_id"
        case yamlText = "yaml_text"
        case outputPath = "output_path"
    }

    init(traceID: String = "", yamlText: String = "", outputPath: String = "") {
        self.traceID = traceID
        self.yamlText = yamlText
        self.outputPath = outputPath
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.traceID = try c.decodeIfPresent(String.self, forKey: .traceID) ?? ""
        self.yamlText = try c.decodeIfPresent(String.self, forKey: .yamlText) ?? ""
        self.outputPath = try c.decodeIfPresent(String.self, forKey: .outputPath) ?? ""
    }
}

struct ProposalRegressionGateCaseResult: Identifiable, Codable, Equatable, Sendable {
    var caseID: String
    var title: String
    var passed: Bool
    var issues: [String]

    var id: String { caseID }

    enum CodingKeys: String, CodingKey {
        case caseID = "case_id"
        case title
        case passed
        case issues
    }

    init(caseID: String, title: String = "", passed: Bool = false, issues: [String] = []) {
        self.caseID = caseID
        self.title = title
        self.passed = passed
        self.issues = issues
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.caseID = try c.decodeIfPresent(String.self, forKey: .caseID) ?? ""
        self.title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        self.passed = try c.decodeIfPresent(Bool.self, forKey: .passed) ?? false
        self.issues = try c.decodeIfPresent([String].self, forKey: .issues) ?? []
    }
}

struct ProposalRegressionGateResult: Codable, Equatable, Sendable {
    var passed: Bool
    var totalCases: Int
    var passedCases: Int
    var passRate: Double
    var minPassRate: Double
    var skipped: Bool
    var reason: String
    var caseResults: [ProposalRegressionGateCaseResult]

    enum CodingKeys: String, CodingKey {
        case passed
        case totalCases = "total_cases"
        case passedCases = "passed_cases"
        case passRate = "pass_rate"
        case minPassRate = "min_pass_rate"
        case skipped
        case reason
        case caseResults = "case_results"
    }

    init(
        passed: Bool,
        totalCases: Int = 0,
        passedCases: Int = 0,
        passRate: Double = 0,
        minPassRate: Double = 0.8,
        skipped: Bool = false,
        reason: String = "",
        caseResults: [ProposalRegressionGateCaseResult] = []
    ) {
        self.passed = passed
        self.totalCases = totalCases
        self.passedCases = passedCases
        self.passRate = passRate
        self.minPassRate = minPassRate
        self.skipped = skipped
        self.reason = reason
        self.caseResults = caseResults
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.passed = try c.decodeIfPresent(Bool.self, forKey: .passed) ?? false
        self.totalCases = try c.decodeIfPresent(Int.self, forKey: .totalCases) ?? 0
        self.passedCases = try c.decodeIfPresent(Int.self, forKey: .passedCases) ?? 0
        self.passRate = try c.decodeIfPresent(Double.self, forKey: .passRate) ?? 0
        self.minPassRate = try c.decodeIfPresent(Double.self, forKey: .minPassRate) ?? 0.8
        self.skipped = try c.decodeIfPresent(Bool.self, forKey: .skipped) ?? false
        self.reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        self.caseResults = try c.decodeIfPresent([ProposalRegressionGateCaseResult].self, forKey: .caseResults) ?? []
    }
}

struct TraceResponse: Codable, Equatable, Sendable {
    var spans: [TraceSpan]
    var summary: TraceSummary
    var abandonedBranches: [String]
    var nextCursor: String?
    var traceID: String?

    enum CodingKeys: String, CodingKey {
        case spans
        case summary
        case abandonedBranches = "abandoned_branches"
        case nextCursor = "next_cursor"
        case traceID = "trace_id"
        case trace
    }

    init(
        spans: [TraceSpan],
        summary: TraceSummary = TraceSummary(),
        abandonedBranches: [String] = [],
        nextCursor: String? = nil,
        traceID: String? = nil
    ) {
        self.spans = spans
        self.summary = summary
        self.abandonedBranches = abandonedBranches
        self.nextCursor = nextCursor
        self.traceID = traceID
    }

    init(from decoder: any Decoder) throws {
        let root = try decoder.container(keyedBy: CodingKeys.self)
        self.traceID = try root.decodeIfPresent(String.self, forKey: .traceID)
        let c: KeyedDecodingContainer<TraceResponse.CodingKeys>
        if root.contains(.trace) {
            c = try root.nestedContainer(keyedBy: CodingKeys.self, forKey: .trace)
            if self.traceID == nil {
                self.traceID = try c.decodeIfPresent(String.self, forKey: .traceID)
            }
        } else {
            c = root
        }
        self.spans = try c.decodeIfPresent([TraceSpan].self, forKey: .spans) ?? []
        self.summary = try c.decodeIfPresent(TraceSummary.self, forKey: .summary) ?? TraceSummary()
        self.abandonedBranches = try c.decodeIfPresent([String].self, forKey: .abandonedBranches) ?? []
        let cursor = try c.decodeIfPresent(TraceCursorPayload.self, forKey: .nextCursor)
        self.nextCursor = cursor?.value
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(spans, forKey: .spans)
        try container.encode(summary, forKey: .summary)
        try container.encode(abandonedBranches, forKey: .abandonedBranches)
        try container.encodeIfPresent(nextCursor, forKey: .nextCursor)
        try container.encodeIfPresent(traceID, forKey: .traceID)
    }

    private struct TraceCursorPayload: Decodable {
        let value: String

        init(from decoder: any Decoder) throws {
            if let string = try? decoder.singleValueContainer().decode(String.self) {
                self.value = string
                return
            }
            var array = try decoder.unkeyedContainer()
            let createdAt = try array.decode(Double.self)
            let spanID = try array.decode(String.self)
            self.value = "\(createdAt):\(spanID)"
        }
    }
}

struct TraceTreeNode: Identifiable, Equatable, Sendable {
    let span: TraceSpan
    let depth: Int
    var id: String { span.id }
}

/// O(n) index and iterative traversal. Iteration avoids recursive stack growth
/// for adversarial 10k-span chains.
struct TraceTreeIndex: Sendable {
    let spansByID: [String: TraceSpan]
    let childrenByParent: [String: [String]]
    let roots: [String]
    let orderedSpans: [TraceSpan]

    init(_ spans: [TraceSpan]) {
        var byID: [String: TraceSpan] = [:]
        byID.reserveCapacity(spans.count)
        for span in spans where !span.spanID.isEmpty {
            byID[span.spanID] = span
        }

        let sorted = byID.values.sorted { lhs, rhs in
            if lhs.startedAt == rhs.startedAt {
                return lhs.spanID < rhs.spanID
            }
            return lhs.startedAt < rhs.startedAt
        }

        var children: [String: [String]] = [:]
        children.reserveCapacity(sorted.count)
        var roots: [String] = []
        roots.reserveCapacity(min(sorted.count, 32))
        for span in sorted {
            if span.parentSpanID.isEmpty || byID[span.parentSpanID] == nil {
                roots.append(span.spanID)
            } else {
                children[span.parentSpanID, default: []].append(span.spanID)
            }
        }

        self.spansByID = byID
        self.childrenByParent = children
        self.roots = roots
        self.orderedSpans = sorted
    }

    func visibleNodes(
        collapsedSpanIDs: Set<String>,
        pitfallsOnly: Bool,
        includeAbandoned: Bool
    ) -> [TraceTreeNode] {
        var result: [TraceTreeNode] = []
        result.reserveCapacity(orderedSpans.count)

        var stack: [(String, Int)] = roots.reversed().map { ($0, 0) }
        var visited = Set<String>()
        visited.reserveCapacity(orderedSpans.count)
        while let (id, depth) = stack.popLast() {
            guard visited.insert(id).inserted, let span = spansByID[id] else { continue }
            if includeAbandoned || !span.isAbandoned {
                if !pitfallsOnly || span.isPitfall {
                    result.append(TraceTreeNode(span: span, depth: depth))
                }
            }
            if !collapsedSpanIDs.contains(id) {
                guard let children = childrenByParent[id] else { continue }
                for child in children.reversed() {
                    stack.append((child, depth + 1))
                }
            }
        }
        return result
    }
}

/// Constant-time WS accumulation. The view model flushes this accumulator on a
/// 75 ms cadence instead of publishing once per event.
struct TraceSpanBatchAccumulator: Sendable {
    private var spans: [String: TraceSpan] = [:]
    private var dirtyIDs: Set<String> = []

    init(spans: [TraceSpan] = []) {
        for span in spans {
            self.spans[span.spanID] = span
        }
    }

    var count: Int { spans.count }

    mutating func insert(_ event: TraceSpanEvent) -> Bool {
        guard !event.spanID.isEmpty else { return false }
        let incoming: TraceSpan
        if let existing = spans[event.spanID] {
            incoming = existing.merging(event)
        } else {
            incoming = event.span
        }
        guard spans[event.spanID] != incoming else { return false }
        spans[event.spanID] = incoming
        dirtyIDs.insert(event.spanID)
        return true
    }

    mutating func flush() -> [TraceSpan] {
        guard !dirtyIDs.isEmpty else { return [] }
        let flushed = dirtyIDs.compactMap { spans[$0] }.sorted { lhs, rhs in
            if lhs.startedAt == rhs.startedAt {
                return lhs.spanID < rhs.spanID
            }
            return lhs.startedAt < rhs.startedAt
        }
        dirtyIDs.removeAll(keepingCapacity: true)
        return flushed
    }
}

enum WorkerProposalStatus: String, Codable, CaseIterable, Sendable {
    case pending
    case applied
    case dismissed
    case reverted

    var label: String {
        switch self {
        case .pending: return "待确认"
        case .applied: return "已应用"
        case .dismissed: return "已忽略"
        case .reverted: return "已回滚"
        }
    }
}

struct WorkerProposalMetrics: Codable, Equatable, Sendable {
    var successRate: Double?
    var averageSteps: Double?
    var averageDurationMS: Double?
    var averageCostCNY: Double?
    var pitfallRate: Double?
    var runs: Int?

    enum CodingKeys: String, CodingKey {
        case successRate = "success_rate"
        case averageSteps = "avg_steps"
        case averageStepsAlias = "average_steps"
        case averageDurationMS = "avg_duration_ms"
        case averageDurationMSAlias = "average_duration_ms"
        case averageCostCNY = "avg_cost_cny"
        case averageCostCNYAlias = "average_cost_cny"
        case pitfallRate = "pitfall_rate"
        case runs
        case runsAlias = "trace_count"
    }

    init(
        successRate: Double? = nil,
        averageSteps: Double? = nil,
        averageDurationMS: Double? = nil,
        averageCostCNY: Double? = nil,
        pitfallRate: Double? = nil,
        runs: Int? = nil
    ) {
        self.successRate = successRate
        self.averageSteps = averageSteps
        self.averageDurationMS = averageDurationMS
        self.averageCostCNY = averageCostCNY
        self.pitfallRate = pitfallRate
        self.runs = runs
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.successRate = try c.decodeIfPresent(Double.self, forKey: .successRate)
        self.averageSteps = try c.decodeIfPresent(Double.self, forKey: .averageSteps)
            ?? c.decodeIfPresent(Double.self, forKey: .averageStepsAlias)
        self.averageDurationMS = try c.decodeIfPresent(Double.self, forKey: .averageDurationMS)
            ?? c.decodeIfPresent(Double.self, forKey: .averageDurationMSAlias)
        self.averageCostCNY = try c.decodeIfPresent(Double.self, forKey: .averageCostCNY)
            ?? c.decodeIfPresent(Double.self, forKey: .averageCostCNYAlias)
        self.pitfallRate = try c.decodeIfPresent(Double.self, forKey: .pitfallRate)
        self.runs = try c.decodeIfPresent(Int.self, forKey: .runs)
            ?? c.decodeIfPresent(Int.self, forKey: .runsAlias)
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(successRate, forKey: .successRate)
        try container.encodeIfPresent(averageSteps, forKey: .averageSteps)
        try container.encodeIfPresent(averageDurationMS, forKey: .averageDurationMS)
        try container.encodeIfPresent(averageCostCNY, forKey: .averageCostCNY)
        try container.encodeIfPresent(pitfallRate, forKey: .pitfallRate)
        try container.encodeIfPresent(runs, forKey: .runs)
    }
}

struct WorkerProposal: Identifiable, Codable, Equatable, Sendable {
    var proposalID: String
    var workerSlug: String
    var pitfallCode: PitfallCode?
    var title: String
    var rationale: String
    var status: WorkerProposalStatus
    var beforeYAML: String
    var afterYAML: String
    var unifiedDiff: String
    var beforeMetrics: WorkerProposalMetrics
    var afterMetrics: WorkerProposalMetrics
    var beforeWindowComplete: Bool?
    var beforeObservedUntil: Double?
    var afterWindowComplete: Bool?
    var afterObservedUntil: Double?
    var baseGitCommit: String
    var appliedGitCommit: String
    var revertedGitCommit: String
    var evidenceTraceIDs: [String]
    var regressionGate: ProposalRegressionGateResult?
    var createdAt: Double
    var appliedAt: Double?
    var revertedAt: Double?
    var updatedAt: Double

    var id: String { proposalID }

    var isAfterWindowComplete: Bool {
        afterWindowComplete ?? false
    }

    func isWindowComplete(now: Double = Date().timeIntervalSince1970) -> Bool {
        guard let appliedAt, appliedAt > 0 else { return false }
        if isAfterWindowComplete { return true }
        guard status == .applied else { return false }
        let end = max(now, afterObservedUntil ?? appliedAt)
        return (end - appliedAt) >= 7.0 * 86_400.0
    }

    var observedDays: Int {
        observedDays(now: Date().timeIntervalSince1970)
    }

    func observedDays(now: Double) -> Int {
        guard let appliedAt, appliedAt > 0 else { return 0 }
        if status == .applied, isWindowComplete(now: now) {
            return 7
        }
        let end: Double
        if status == .reverted {
            end = min(appliedAt + 7.0 * 86_400.0, revertedAt ?? afterObservedUntil ?? appliedAt)
        } else {
            end = min(appliedAt + 7.0 * 86_400.0, max(now, afterObservedUntil ?? appliedAt))
        }
        let elapsed = max(0, end - appliedAt)
        let days = Int(ceil(elapsed / 86_400.0))
        return min(7, max(1, days))
    }

    var observationProgress: Double {
        observationProgress(now: Date().timeIntervalSince1970)
    }

    func observationProgress(now: Double) -> Double {
        guard let appliedAt, appliedAt > 0 else { return 0 }
        if status == .applied, isWindowComplete(now: now) {
            return 1.0
        }
        let end: Double
        if status == .reverted {
            end = min(appliedAt + 7.0 * 86_400.0, revertedAt ?? afterObservedUntil ?? appliedAt)
        } else {
            end = min(appliedAt + 7.0 * 86_400.0, max(now, afterObservedUntil ?? appliedAt))
        }
        let elapsed = max(0, end - appliedAt)
        return min(1.0, max(0.05, elapsed / (7.0 * 86_400.0)))
    }

    var regressionAlertMessage: String? {
        if let before = beforeMetrics.pitfallRate,
           let after = afterMetrics.pitfallRate,
           after > before {
            return String(
                format: "指标劣化提醒：同类踩坑复发率由 %.1f%% 升至 %.1f%%，建议一键 Git 回滚并重新评估。",
                before * 100,
                after * 100
            )
        }
        if let before = beforeMetrics.successRate,
           let after = afterMetrics.successRate,
           after < before {
            return String(
                format: "指标劣化提醒：成功率由 %.1f%% 降至 %.1f%%，若持续恶化可随时一键 Git 回滚。",
                before * 100,
                after * 100
            )
        }
        if let before = beforeMetrics.averageDurationMS,
           let after = afterMetrics.averageDurationMS,
           before > 0,
           (after - before) / before > 0.10 {
            let pct = ((after - before) / before) * 100
            return String(
                format: "指标劣化提醒：单次平均耗时由 %.1fs 升至 %.1fs (+%.1f%%)，若持续恶化可随时一键 Git 回滚。",
                before / 1000.0,
                after / 1000.0,
                pct
            )
        }
        return nil
    }

    enum CodingKeys: String, CodingKey {
        case proposalID = "proposal_id"
        case workerSlug = "worker_slug"
        case pitfallCode = "pitfall_code"
        case title
        case rationale
        case status
        case beforeYAML = "before_yaml"
        case afterYAML = "after_yaml"
        case unifiedDiff = "unified_diff"
        case beforeMetrics = "before_metrics"
        case afterMetrics = "after_metrics"
        case beforeMetricsJSON = "before_metrics_json"
        case afterMetricsJSON = "after_metrics_json"
        case beforeWindowComplete = "before_window_complete"
        case beforeObservedUntil = "before_observed_until"
        case afterWindowComplete = "after_window_complete"
        case afterObservedUntil = "after_observed_until"
        case patchJSON = "patch_json"
        case evidenceTraceIDsJSON = "evidence_trace_ids_json"
        case baseGitCommit = "base_git_commit"
        case appliedGitCommit = "applied_git_commit"
        case revertedGitCommit = "reverted_git_commit"
        case evidenceTraceIDs = "evidence_trace_ids"
        case regressionGate = "regression_gate"
        case createdAt = "created_at"
        case appliedAt = "applied_at"
        case revertedAt = "reverted_at"
        case updatedAt = "updated_at"
    }

    init(
        proposalID: String,
        workerSlug: String,
        pitfallCode: PitfallCode? = nil,
        title: String,
        rationale: String = "",
        status: WorkerProposalStatus = .pending,
        beforeYAML: String = "",
        afterYAML: String = "",
        unifiedDiff: String = "",
        beforeMetrics: WorkerProposalMetrics = WorkerProposalMetrics(),
        afterMetrics: WorkerProposalMetrics = WorkerProposalMetrics(),
        beforeWindowComplete: Bool? = nil,
        beforeObservedUntil: Double? = nil,
        afterWindowComplete: Bool? = nil,
        afterObservedUntil: Double? = nil,
        baseGitCommit: String = "",
        appliedGitCommit: String = "",
        revertedGitCommit: String = "",
        evidenceTraceIDs: [String] = [],
        regressionGate: ProposalRegressionGateResult? = nil,
        createdAt: Double = 0,
        appliedAt: Double? = nil,
        revertedAt: Double? = nil,
        updatedAt: Double = 0
    ) {
        self.proposalID = proposalID
        self.workerSlug = workerSlug
        self.pitfallCode = pitfallCode
        self.title = title
        self.rationale = rationale
        self.status = status
        self.beforeYAML = beforeYAML
        self.afterYAML = afterYAML
        self.unifiedDiff = unifiedDiff
        self.beforeMetrics = beforeMetrics
        self.afterMetrics = afterMetrics
        self.beforeWindowComplete = beforeWindowComplete
        self.beforeObservedUntil = beforeObservedUntil
        self.afterWindowComplete = afterWindowComplete
        self.afterObservedUntil = afterObservedUntil
        self.baseGitCommit = baseGitCommit
        self.appliedGitCommit = appliedGitCommit
        self.revertedGitCommit = revertedGitCommit
        self.evidenceTraceIDs = evidenceTraceIDs
        self.regressionGate = regressionGate
        self.createdAt = createdAt
        self.appliedAt = appliedAt
        self.revertedAt = revertedAt
        self.updatedAt = updatedAt
    }

    init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.proposalID = try c.decodeIfPresent(String.self, forKey: .proposalID) ?? ""
        self.workerSlug = try c.decodeIfPresent(String.self, forKey: .workerSlug) ?? ""
        let rawPitfall = try c.decodeIfPresent(String.self, forKey: .pitfallCode) ?? ""
        self.pitfallCode = PitfallCode(rawValue: rawPitfall)
        self.title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        self.rationale = try c.decodeIfPresent(String.self, forKey: .rationale) ?? ""
        self.status = try c.decodeIfPresent(WorkerProposalStatus.self, forKey: .status) ?? .pending
        let patch = Self.decodePatch(from: c)
        self.beforeYAML = try c.decodeIfPresent(String.self, forKey: .beforeYAML) ?? patch["before_yaml"] ?? ""
        self.afterYAML = try c.decodeIfPresent(String.self, forKey: .afterYAML) ?? patch["after_yaml"] ?? ""
        self.unifiedDiff = try c.decodeIfPresent(String.self, forKey: .unifiedDiff) ?? patch["unified_diff"] ?? ""
        self.beforeMetrics = Self.decodeMetrics(from: c, directKey: .beforeMetrics, jsonKey: .beforeMetricsJSON)
        self.afterMetrics = Self.decodeMetrics(from: c, directKey: .afterMetrics, jsonKey: .afterMetricsJSON)
        self.beforeWindowComplete = try c.decodeIfPresent(Bool.self, forKey: .beforeWindowComplete)
        self.beforeObservedUntil = try c.decodeIfPresent(Double.self, forKey: .beforeObservedUntil)
        self.afterWindowComplete = try c.decodeIfPresent(Bool.self, forKey: .afterWindowComplete)
        self.afterObservedUntil = try c.decodeIfPresent(Double.self, forKey: .afterObservedUntil)
        self.baseGitCommit = try c.decodeIfPresent(String.self, forKey: .baseGitCommit) ?? ""
        self.appliedGitCommit = try c.decodeIfPresent(String.self, forKey: .appliedGitCommit) ?? ""
        self.revertedGitCommit = try c.decodeIfPresent(String.self, forKey: .revertedGitCommit) ?? ""
        self.evidenceTraceIDs = try c.decodeIfPresent([String].self, forKey: .evidenceTraceIDs)
            ?? c.decodeIfPresent([String].self, forKey: .evidenceTraceIDsJSON)
            ?? Self.decodeStringArray(from: c, forKey: .evidenceTraceIDsJSON)
        self.regressionGate = try c.decodeIfPresent(ProposalRegressionGateResult.self, forKey: .regressionGate)
        self.createdAt = try c.decodeIfPresent(Double.self, forKey: .createdAt) ?? 0
        self.appliedAt = try c.decodeIfPresent(Double.self, forKey: .appliedAt)
        self.revertedAt = try c.decodeIfPresent(Double.self, forKey: .revertedAt)
        self.updatedAt = try c.decodeIfPresent(Double.self, forKey: .updatedAt) ?? 0
    }

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(proposalID, forKey: .proposalID)
        try container.encode(workerSlug, forKey: .workerSlug)
        try container.encodeIfPresent(pitfallCode, forKey: .pitfallCode)
        try container.encode(title, forKey: .title)
        try container.encode(rationale, forKey: .rationale)
        try container.encode(status, forKey: .status)
        try container.encode(beforeYAML, forKey: .beforeYAML)
        try container.encode(afterYAML, forKey: .afterYAML)
        try container.encode(unifiedDiff, forKey: .unifiedDiff)
        try container.encode(beforeMetrics, forKey: .beforeMetrics)
        try container.encode(afterMetrics, forKey: .afterMetrics)
        try container.encodeIfPresent(beforeWindowComplete, forKey: .beforeWindowComplete)
        try container.encodeIfPresent(beforeObservedUntil, forKey: .beforeObservedUntil)
        try container.encodeIfPresent(afterWindowComplete, forKey: .afterWindowComplete)
        try container.encodeIfPresent(afterObservedUntil, forKey: .afterObservedUntil)
        try container.encode(baseGitCommit, forKey: .baseGitCommit)
        try container.encode(appliedGitCommit, forKey: .appliedGitCommit)
        try container.encode(revertedGitCommit, forKey: .revertedGitCommit)
        try container.encode(evidenceTraceIDs, forKey: .evidenceTraceIDs)
        try container.encodeIfPresent(regressionGate, forKey: .regressionGate)
        try container.encode(createdAt, forKey: .createdAt)
        try container.encodeIfPresent(appliedAt, forKey: .appliedAt)
        try container.encodeIfPresent(revertedAt, forKey: .revertedAt)
        try container.encode(updatedAt, forKey: .updatedAt)
    }

    private static func decodePatch(
        from container: KeyedDecodingContainer<CodingKeys>
    ) -> [String: String] {
        if let patch = try? container.decodeIfPresent([String: String].self, forKey: .patchJSON) {
            return patch
        }
        guard let raw = try? container.decodeIfPresent(String.self, forKey: .patchJSON),
              let data = raw.data(using: .utf8),
              let patch = try? JSONDecoder().decode([String: String].self, from: data)
        else { return [:] }
        return patch
    }

    private static func decodeMetrics(
        from container: KeyedDecodingContainer<CodingKeys>,
        directKey: CodingKeys,
        jsonKey: CodingKeys
    ) -> WorkerProposalMetrics {
        if let metrics = try? container.decodeIfPresent(WorkerProposalMetrics.self, forKey: directKey) {
            return metrics
        }
        if let metrics = try? container.decodeIfPresent(WorkerProposalMetrics.self, forKey: jsonKey) {
            return metrics
        }
        if let raw = try? container.decodeIfPresent(String.self, forKey: jsonKey),
           let data = raw.data(using: .utf8),
           let metrics = try? JSONDecoder().decode(WorkerProposalMetrics.self, from: data) {
            return metrics
        }
        return WorkerProposalMetrics()
    }

    private static func decodeStringArray(
        from container: KeyedDecodingContainer<CodingKeys>,
        forKey key: CodingKeys
    ) -> [String] {
        guard let raw = try? container.decodeIfPresent(String.self, forKey: key),
              let data = raw.data(using: .utf8),
              let values = try? JSONDecoder().decode([String].self, from: data)
        else { return [] }
        return values
    }
}

/// Workspace rows use `task_<api task id>` as their local identity. Only the
/// `bg_` family is an API task id; arbitrary local task rows keep their id.
enum TraceTaskID {
    static func normalize(_ id: String) -> String {
        guard id.hasPrefix("task_bg_") else { return id }
        return String(id.dropFirst("task_".count))
    }
}
