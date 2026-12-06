import Foundation
import SwiftUI

enum WorkerProposalAction: Equatable {
    case apply
    case applyWithGate
    case dismiss
    case revert
}

enum WorkerCoBuildMode: String, CaseIterable, Identifiable {
    case build = "构建与修改"
    case dryRun = "隔离试跑"

    var id: String { rawValue }
}

enum WorkerModuleID: String, CaseIterable, Identifiable {
    case identity
    case model
    case mandate
    case tools
    case output
    case verifier

    var id: String { rawValue }

    var indexLabel: String {
        switch self {
        case .identity: return "01"
        case .model: return "02"
        case .mandate: return "03"
        case .tools: return "04"
        case .output: return "05"
        case .verifier: return "06"
        }
    }

    var title: String {
        switch self {
        case .identity: return "身份与触发"
        case .model: return "模型与思考"
        case .mandate: return "边界与权限"
        case .tools: return "能力包与工具"
        case .output: return "产出与指令"
        case .verifier: return "确定性验收"
        }
    }

    var subtitle: String {
        switch self {
        case .identity: return "名称、图标与 @ 呼出别名"
        case .model: return "思考强度、最大步数与返工上限"
        case .mandate: return "Harness 代码层强校验边界"
        case .tools: return "固定排序工具桶，保护 KV Cache"
        case .output: return "默认交付载体与专职操作规范"
        case .verifier: return "交付前自动巡检，不通过自动返工"
        }
    }
}

struct WorkerCoBuildMessage: Identifiable, Equatable {
    enum Role: Equatable {
        case user
        case assistant
    }

    let id: UUID
    let role: Role
    let mode: WorkerCoBuildMode
    let text: String
    let changedModules: [WorkerModuleID]
    let dryRunReport: WorkerDryRunReport?
    let specSnapshot: WorkerSpec?
    let isError: Bool
    let createdAt: Date

    init(
        id: UUID = UUID(),
        role: Role,
        mode: WorkerCoBuildMode = .build,
        text: String,
        changedModules: [WorkerModuleID] = [],
        dryRunReport: WorkerDryRunReport? = nil,
        specSnapshot: WorkerSpec? = nil,
        isError: Bool = false,
        createdAt: Date = Date()
    ) {
        self.id = id
        self.role = role
        self.mode = mode
        self.text = text
        self.changedModules = changedModules
        self.dryRunReport = dryRunReport
        self.specSnapshot = specSnapshot
        self.isError = isError
        self.createdAt = createdAt
    }
}

@MainActor
final class WorkersStore: ObservableObject {
    @Published var items: [WorkerListItem] = []
    @Published var options: WorkerOptions = .fallback
    @Published var isLoading = false
    @Published var isSaving = false
    @Published var isDrafting = false
    @Published var isDryRunning = false
    @Published var statusMessage = ""
    @Published var statusIsError = false
    @Published private(set) var proposalsByWorker: [String: [WorkerProposal]] = [:]
    @Published private(set) var loadingProposalSlugs: Set<String> = []
    @Published private(set) var mutatingProposalIDs: Set<String> = []
    @Published private(set) var gatingProposalIDs: Set<String> = []
    @Published private(set) var regressionGateByProposal: [String: ProposalRegressionGateResult] = [:]
    @Published private(set) var proposalErrorByID: [String: String] = [:]

    @Published var searchQuery = ""
    @Published var scopeFilter: ScopeFilter = .all

    @Published var editingSpec: WorkerSpec? = nil
    @Published var editingRevision: Int = 0
    @Published var isCreatingNew = false
    @Published var quickDraftPrompt = ""
    @Published var dryRunPrompt = ""
    @Published var dryRunReport: WorkerDryRunReport? = nil
    @Published var saveResult: WorkerSaveResult? = nil

    struct WorkerSaveResult: Equatable {
        let spec: WorkerSpec
        let alias: String
        let commit: String
        let message: String
    }

    // Split Co-Builder Studio (Concept D) state
    @Published var coBuildMessages: [WorkerCoBuildMessage] = []
    @Published var composerText = ""
    @Published var composerAttachments: [StagedAttachment] = []
    @Published var composerContextRefs: [QuickEntryContextRef] = []
    @Published var composerMode: WorkerCoBuildMode = .build
    @Published var recentlyUpdatedModules: Set<WorkerModuleID> = []

    private var baselineSpec: WorkerSpec?
    private var dryRunSpecSnapshot: WorkerSpec?
    private var flashClearTask: Task<Void, Never>?

    var hasUnsavedChanges: Bool {
        guard let editingSpec else { return false }
        return baselineSpec == nil || editingSpec != baselineSpec
    }

    var isDryRunStale: Bool {
        guard let snapshot = dryRunSpecSnapshot, dryRunReport != nil else { return false }
        return snapshot != editingSpec
    }

    var unsupportedTriggerWarning: String? {
        guard let spec = editingSpec else { return nil }
        if !spec.identity.triggers.scheduleCron.isEmpty {
            return "已保存定时配置，但当前版本不支持定时触发，不会自动运行。"
        }
        if !spec.identity.triggers.autoDispatchKeywords.isEmpty {
            return "已保存自动派发关键词，但当前版本不会自动触发；请使用 @别名明确调用。"
        }
        return nil
    }

    static func callAlias(for spec: WorkerSpec) -> String {
        let mention = spec.identity.triggers.mentions.first(where: { !$0.isEmpty }) ?? spec.slug
        return mention.hasPrefix("@") ? mention : "@\(mention)"
    }

    var currentListItem: WorkerListItem? {
        guard let slug = editingSpec?.slug else { return nil }
        return items.first(where: { $0.slug == slug })
    }

    enum ScopeFilter: String, CaseIterable, Identifiable {
        case all = "全部"
        case builtin = "内置"
        case custom = "自定义"
        var id: Self { self }
    }

    init(
        previewItems: [WorkerListItem]? = nil,
        previewProposals: [String: [WorkerProposal]] = [:]
    ) {
        if let previewItems {
            self.items = previewItems
        }
        self.proposalsByWorker = previewProposals
    }

    var filteredItems: [WorkerListItem] {
        let needle = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return items.filter { item in
            switch scopeFilter {
            case .all: break
            case .builtin: if !item.spec.identity.builtin { return false }
            case .custom: if item.spec.identity.builtin { return false }
            }
            guard !needle.isEmpty else { return true }
            return item.spec.identity.name.lowercased().contains(needle)
                || item.slug.lowercased().contains(needle)
                || item.spec.identity.description.lowercased().contains(needle)
                || item.spec.tools.allowedPacks.contains { $0.lowercased().contains(needle) }
        }
    }

    func reload(brainClient: BrainClient) async {
        isLoading = true
        statusMessage = ""
        statusIsError = false
        defer { isLoading = false }
        async let fetchedOptions = brainClient.fetchWorkerOptions()
        async let fetchedItems = brainClient.fetchWorkersResult()
        let (opts, listResult) = await (fetchedOptions, fetchedItems)
        options = opts
        if listResult.error.isEmpty {
            items = listResult.items
            brainClient.workerCount = listResult.items.count
            // Refresh the currently open studio worker if it has no unsaved edits,
            // while keeping the overview screen when editingSpec == nil.
            if let currentSlug = editingSpec?.slug,
               !isCreatingNew,
               !hasUnsavedChanges,
               let refreshed = items.first(where: { $0.slug == currentSlug }) {
                editingSpec = refreshed.spec
                baselineSpec = refreshed.spec
            }
        } else {
            statusMessage = listResult.error
            statusIsError = true
        }
    }

    func openWorkbench(for item: WorkerListItem) {
        editingSpec = item.spec
        baselineSpec = item.spec
        dryRunSpecSnapshot = nil
        editingRevision += 1
        isCreatingNew = false
        dryRunReport = nil
        coBuildMessages = []
        recentlyUpdatedModules = []
        statusMessage = ""
        statusIsError = false
        saveResult = nil
    }

    func openBlankCustom() {
        let suffix = String(UUID().uuidString.prefix(6)).lowercased()
        editingSpec = WorkerSpec.blankCustom(slug: "worker_\(suffix)")
        baselineSpec = nil
        dryRunSpecSnapshot = nil
        editingRevision += 1
        isCreatingNew = true
        dryRunReport = nil
        coBuildMessages = []
        recentlyUpdatedModules = []
        composerMode = .build
        statusMessage = ""
        statusIsError = false
        saveResult = nil
    }

    func closeWorkbench() {
        editingSpec = nil
        baselineSpec = nil
        dryRunSpecSnapshot = nil
        editingRevision += 1
        isCreatingNew = false
        dryRunReport = nil
        coBuildMessages = []
        recentlyUpdatedModules = []
        saveResult = nil
    }

    func flashModules(_ modules: [WorkerModuleID]) {
        flashClearTask?.cancel()
        recentlyUpdatedModules = Set(modules)
        guard !modules.isEmpty else { return }
        flashClearTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 2_400_000_000)
            if !Task.isCancelled {
                withAnimation(.easeOut(duration: 0.25)) {
                    recentlyUpdatedModules = []
                }
            }
        }
    }

    func sendCoBuildMessage(
        prompt overridePrompt: String? = nil,
        mode overrideMode: WorkerCoBuildMode? = nil,
        brainClient: BrainClient
    ) async {
        let rawText = (overridePrompt ?? composerText).trimmingCharacters(in: .whitespacesAndNewlines)
        let stagedRefs = composerContextRefs
        let stagedFiles = composerAttachments
        guard !rawText.isEmpty || !stagedRefs.isEmpty || !stagedFiles.isEmpty else { return }

        let effectiveMode: WorkerCoBuildMode = {
            if let overrideMode { return overrideMode }
            if composerMode == .dryRun { return .dryRun }
            if rawText.hasPrefix("试跑") || rawText.hasPrefix("测试：") || rawText.hasPrefix("试运行") {
                return .dryRun
            }
            return .build
        }()

        if overridePrompt == nil {
            composerText = ""
            composerContextRefs = []
            composerAttachments = []
        }

        var contextNotes: [String] = []
        if !stagedRefs.isEmpty {
            let refDesc = stagedRefs.map { "\($0.badge)「\($0.displayLabel)」(\($0.ref))" }.joined(separator: "、")
            contextNotes.append("参考工作区上下文：\(refDesc)")
        }
        if !stagedFiles.isEmpty {
            let fileDesc = stagedFiles.map(\.filename).joined(separator: "、")
            contextNotes.append("参考本地附件：\(fileDesc)")
        }
        let enrichedPrompt: String = {
            if contextNotes.isEmpty { return rawText }
            let header = contextNotes.joined(separator: "；")
            return rawText.isEmpty ? header : "[\(header)]\n\(rawText)"
        }()
        let displayUserText: String = {
            if !rawText.isEmpty && contextNotes.isEmpty { return rawText }
            var chips: [String] = stagedRefs.map { "@\($0.displayLabel)" } + stagedFiles.map { "[附件:\($0.filename)]" }
            if !rawText.isEmpty { chips.append(rawText) }
            return chips.joined(separator: " ")
        }()

        coBuildMessages.append(
            WorkerCoBuildMessage(role: .user, mode: effectiveMode, text: displayUserText)
        )

        switch effectiveMode {
        case .build:
            isDrafting = true
            statusMessage = ""
            statusIsError = false
            defer { isDrafting = false }

            // When creating from a blank placeholder, generate a fresh spec; otherwise refine incrementally.
            let shouldRefine = (editingSpec != nil) && !(isCreatingNew && baselineSpec == nil && editingSpec?.identity.name == "新建专职代理")
            let res = await brainClient.draftWorker(
                prompt: enrichedPrompt,
                currentSpec: shouldRefine ? editingSpec : nil,
                contextRefs: stagedRefs
            )
            if res.ok, let spec = res.spec {
                let modules = res.changedModules.compactMap(WorkerModuleID.init(rawValue:))
                editingSpec = spec
                if !shouldRefine {
                    baselineSpec = nil
                    isCreatingNew = true
                }
                editingRevision += 1
                flashModules(modules.isEmpty ? WorkerModuleID.allCases : modules)

                let summaryText: String
                if shouldRefine {
                    let labels = modules.map { "\($0.indexLabel) \($0.title)" }.joined(separator: "、")
                    summaryText = labels.isEmpty
                        ? "已按你的指令更新代理配置，可在属性面板继续微调或直接试跑。"
                        : "已为你更新 \(labels)，代理属性已实时同步。"
                } else {
                    summaryText = "已生成「\(spec.identity.name)」的配置草稿，尚未保存。可继续对话微调、展开属性面板或先隔离试跑。"
                }
                coBuildMessages.append(
                    WorkerCoBuildMessage(
                        role: .assistant,
                        mode: .build,
                        text: summaryText,
                        changedModules: modules.isEmpty ? WorkerModuleID.allCases : modules
                    )
                )
            } else {
                let err = res.message.isEmpty ? "草稿生成失败，请稍后重试。" : res.message
                statusMessage = err
                statusIsError = true
                coBuildMessages.append(
                    WorkerCoBuildMessage(role: .assistant, mode: .build, text: err, isError: true)
                )
            }

        case .dryRun:
            guard let spec = editingSpec else {
                coBuildMessages.append(
                    WorkerCoBuildMessage(
                        role: .assistant,
                        mode: .dryRun,
                        text: "请先选择一个专职代理或生成草稿后再试跑。",
                        isError: true
                    )
                )
                return
            }
            isDryRunning = true
            dryRunPrompt = enrichedPrompt
            dryRunReport = nil
            dryRunSpecSnapshot = spec
            statusMessage = ""
            statusIsError = false
            defer { isDryRunning = false }

            let res = await brainClient.dryRunWorker(
                slug: spec.slug,
                prompt: enrichedPrompt,
                spec: spec,
                contextRefs: stagedRefs
            )
            dryRunReport = res.report
            if let report = res.report, report.ok {
                let headline = report.verifierPassed
                    ? "已在临时 Git Worktree 完成隔离试跑，确定性验收全部通过。"
                    : "已在临时 Git Worktree 完成试跑，但存在 \(report.verifierIssues.count) 项验收未通过，可直接在下方让我帮你调整规格。"
                coBuildMessages.append(
                    WorkerCoBuildMessage(
                        role: .assistant,
                        mode: .dryRun,
                        text: headline,
                        dryRunReport: report,
                        specSnapshot: spec
                    )
                )
            } else {
                let err = res.message.isEmpty
                    ? (res.report?.error.isEmpty == false ? (res.report?.error ?? "试运行失败") : "试运行失败")
                    : res.message
                statusMessage = err
                statusIsError = true
                coBuildMessages.append(
                    WorkerCoBuildMessage(
                        role: .assistant,
                        mode: .dryRun,
                        text: err,
                        dryRunReport: res.report,
                        specSnapshot: spec,
                        isError: true
                    )
                )
            }
        }
    }

    func generateDraft(brainClient: BrainClient) async {
        let prompt = quickDraftPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else { return }
        quickDraftPrompt = ""
        await sendCoBuildMessage(prompt: prompt, mode: .build, brainClient: brainClient)
    }

    func saveEditing(brainClient: BrainClient) async {
        guard let spec = editingSpec else { return }
        isSaving = true
        defer { isSaving = false }
        let result: (ok: Bool, item: WorkerListItem?, commit: String, message: String)
        if isCreatingNew {
            result = await brainClient.createWorker(spec)
        } else {
            result = await brainClient.updateWorker(slug: spec.slug, spec: spec)
        }
        statusMessage = result.commit.isEmpty
            ? result.message
            : "\(result.message)（Git \(String(result.commit.prefix(7)))）"
        statusIsError = !result.ok
        if result.ok, let saved = result.item {
            editingSpec = saved.spec
            baselineSpec = saved.spec
            editingRevision += 1
            isCreatingNew = false
            let alias = Self.callAlias(for: saved.spec)
            let availability = saved.spec.identity.enabled
                ? "\(alias) 已可呼出"
                : "已停用，\(alias) 不会派发任务"
            let git = result.commit.isEmpty ? "未生成 Git 提交" : "Git \(String(result.commit.prefix(7)))"
            let message = "已保存「\(saved.spec.identity.name)」· \(availability) · \(git)"
            saveResult = WorkerSaveResult(spec: saved.spec, alias: alias, commit: result.commit, message: message)
            statusMessage = message
            statusIsError = false
            coBuildMessages.append(
                WorkerCoBuildMessage(
                    role: .assistant,
                    mode: .build,
                    text: message
                )
            )
            await reload(brainClient: brainClient)
            if let warning = unsupportedTriggerWarning {
                statusMessage = warning
                statusIsError = false
            }
        }
    }

    func toggle(slug: String, enabled: Bool, brainClient: BrainClient) async {
        let res = await brainClient.toggleWorker(slug: slug, enabled: enabled)
        statusMessage = res.message
        statusIsError = !res.ok
        if res.ok, let updated = res.item,
           let idx = items.firstIndex(where: { $0.slug == slug }) {
            items[idx] = updated
            if editingSpec?.slug == slug {
                editingSpec?.identity.enabled = updated.spec.identity.enabled
                baselineSpec?.identity.enabled = updated.spec.identity.enabled
            }
        } else if res.ok {
            await reload(brainClient: brainClient)
        }
    }

    func deleteEditing(brainClient: BrainClient) async {
        guard let spec = editingSpec, !spec.identity.builtin else { return }
        isSaving = true
        defer { isSaving = false }
        let res = await brainClient.deleteWorker(slug: spec.slug)
        statusMessage = res.message
        statusIsError = !res.ok
        if res.ok {
            closeWorkbench()
            await reload(brainClient: brainClient)
        }
    }

    func proposals(for slug: String) -> [WorkerProposal] {
        proposalsByWorker[slug] ?? []
    }

    func pendingProposals(for slug: String) -> [WorkerProposal] {
        proposals(for: slug).filter { $0.status == .pending }
    }

    func loadProposals(slug: String, brainClient: BrainClient, force: Bool = false) async {
        guard !slug.isEmpty,
              !loadingProposalSlugs.contains(slug),
              force || proposalsByWorker[slug] == nil
        else { return }
        loadingProposalSlugs.insert(slug)
        defer { loadingProposalSlugs.remove(slug) }
        do {
            let fetched = try await brainClient.fetchWorkerProposals(slug: slug)
            proposalsByWorker[slug] = fetched.sorted { $0.createdAt > $1.createdAt }
        } catch {
            statusMessage = error.localizedDescription
            statusIsError = true
        }
    }

    func previewRegressionGate(
        for proposal: WorkerProposal,
        brainClient: BrainClient
    ) async {
        guard !gatingProposalIDs.contains(proposal.id) else { return }
        gatingProposalIDs.insert(proposal.id)
        proposalErrorByID[proposal.id] = nil
        defer { gatingProposalIDs.remove(proposal.id) }
        do {
            let gate = try await brainClient.previewProposalRegressionGate(
                slug: proposal.workerSlug,
                proposalId: proposal.id
            )
            regressionGateByProposal[proposal.id] = gate
        } catch {
            proposalErrorByID[proposal.id] = error.localizedDescription
            statusMessage = error.localizedDescription
            statusIsError = true
        }
    }

    func performProposalAction(
        _ proposal: WorkerProposal,
        action: WorkerProposalAction,
        brainClient: BrainClient
    ) async -> WorkerProposal? {
        guard !mutatingProposalIDs.contains(proposal.id) else { return proposal }
        let mutatesSpec = (action == .apply || action == .applyWithGate || action == .revert)
        if mutatesSpec && hasUnsavedChanges {
            let msg = "请先保存或放弃当前修改，再应用配置提案。"
            proposalErrorByID[proposal.id] = msg
            statusMessage = msg
            statusIsError = true
            return proposal
        }
        mutatingProposalIDs.insert(proposal.id)
        proposalErrorByID[proposal.id] = nil
        statusMessage = ""
        statusIsError = false
        defer { mutatingProposalIDs.remove(proposal.id) }
        do {
            let result: (proposal: WorkerProposal?, message: String)
            switch action {
            case .apply:
                result = try await brainClient.applyWorkerProposal(
                    slug: proposal.workerSlug,
                    proposalId: proposal.id,
                    runRegressionGate: false
                )
            case .applyWithGate:
                result = try await brainClient.applyWorkerProposal(
                    slug: proposal.workerSlug,
                    proposalId: proposal.id,
                    runRegressionGate: true
                )
            case .dismiss:
                result = try await brainClient.dismissWorkerProposal(slug: proposal.workerSlug, proposalId: proposal.id)
            case .revert:
                result = try await brainClient.revertWorkerProposal(slug: proposal.workerSlug, proposalId: proposal.id)
            }
            if let updated = result.proposal {
                if let gate = updated.regressionGate {
                    regressionGateByProposal[updated.id] = gate
                }
                var list = proposals(for: proposal.workerSlug)
                if let index = list.firstIndex(where: { $0.id == updated.id }) {
                    list[index] = updated
                } else {
                    list.append(updated)
                }
                proposalsByWorker[proposal.workerSlug] = list.sorted { $0.createdAt > $1.createdAt }
            }
            statusMessage = result.message.isEmpty ? Self.proposalSuccessMessage(action) : result.message
            if mutatesSpec {
                await reload(brainClient: brainClient)
                statusMessage = result.message.isEmpty ? Self.proposalSuccessMessage(action) : result.message
            }
            return result.proposal
        } catch {
            proposalErrorByID[proposal.id] = error.localizedDescription
            statusMessage = error.localizedDescription
            statusIsError = true
            return nil
        }
    }

    private static func proposalSuccessMessage(_ action: WorkerProposalAction) -> String {
        switch action {
        case .apply, .applyWithGate: return "优化提案已应用并提交 Git"
        case .dismiss: return "已忽略该优化提案"
        case .revert: return "已回滚该优化提案"
        }
    }

    func runDryRun(brainClient: BrainClient) async {
        let prompt = dryRunPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else {
            statusMessage = "请先输入一条试运行测试语句"
            statusIsError = true
            return
        }
        await sendCoBuildMessage(prompt: prompt, mode: .dryRun, brainClient: brainClient)
    }
}
