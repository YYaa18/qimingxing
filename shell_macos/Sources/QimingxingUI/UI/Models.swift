import Foundation

enum AppConnectionPhase: String, Sendable {
    case starting
    case connected
    case offline
    case error
}

struct ProfileMeta: Identifiable, Hashable, Sendable {
    let name: String
    let label: String
    let provider: String
    let model: String
    let supportsVision: Bool
    let contextWindow: Int
    let isLocal: Bool

    init(
        name: String,
        label: String,
        provider: String,
        model: String,
        supportsVision: Bool,
        contextWindow: Int = 0,
        isLocal: Bool = false
    ) {
        self.name = name
        self.label = label
        self.provider = provider
        self.model = model
        self.supportsVision = supportsVision
        self.contextWindow = contextWindow
        self.isLocal = isLocal
    }

    var id: String { name }

    /// Concise model name without redundant vendor prefixes (e.g. "Google Gemini · ", "阶跃星辰 Step Plan · ").
    var displayModelName: String {
        let stripSlashPrefix: (String) -> String = { raw in
            let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if let slash = trimmed.lastIndex(of: "/") {
                let tail = trimmed[trimmed.index(after: slash)...].trimmingCharacters(in: .whitespacesAndNewlines)
                if !tail.isEmpty { return tail }
            }
            return trimmed
        }

        let trimmedLabel = label.trimmingCharacters(in: .whitespacesAndNewlines)
        for separator in [" · ", "·"] {
            if let range = trimmedLabel.range(of: separator) {
                let suffix = stripSlashPrefix(String(trimmedLabel[range.upperBound...]))
                if !suffix.isEmpty {
                    return suffix
                }
            }
        }
        let trimmedModel = stripSlashPrefix(model)
        if !trimmedModel.isEmpty {
            return trimmedModel
        }
        return trimmedLabel.isEmpty ? name : stripSlashPrefix(trimmedLabel)
    }

    /// Stitch Screen 17 compact right-aligned capability/origin meta tag (never raw internal profile IDs).
    var capabilityTag: String {
        if isLocal {
            return "本地 · 离线"
        }
        var parts: [String] = []
        if contextWindow >= 1_000_000 {
            let millions = Int((Double(contextWindow) / 1_000_000.0).rounded())
            parts.append("\(max(1, millions))M")
        } else if contextWindow >= 1_024 {
            let kilos = contextWindow % 1_024 == 0
                ? contextWindow / 1_024
                : Int((Double(contextWindow) / 1_000.0).rounded())
            parts.append("\(kilos)K")
        }
        let tokens = Set(
            "\(model) \(label)"
                .lowercased()
                .split { !$0.isLetter && !$0.isNumber }
                .map(String.init)
        )
        if tokens.contains("reasoner") || tokens.contains("r1") || tokens.contains("thinking") || tokens.contains("o1") || tokens.contains("o3") {
            parts.append("推理")
        } else if tokens.contains("flash") || tokens.contains("mini") || tokens.contains("haiku") || tokens.contains("lite") {
            parts.append("快速")
        } else if supportsVision {
            parts.append("多模态")
        } else {
            parts.append("云端")
        }
        return parts.joined(separator: " · ")
    }
}

struct BackgroundTaskItem: Identifiable, Equatable, Sendable {
    let taskId: String
    var title: String
    var status: String
    var progressPct: Int
    var currentStep: String
    var resultSummary: String
    var artifactPath: String
    var errorMessage: String
    var blockReason: String = ""
    var watchdogReason: String = ""
    var followupAck: String = ""
    var resultRefs: [String] = []
    var bundlePath: String = ""
    var resultMedia: [MediaItem] = []
    var wikiTopicPath: String = ""
    var wikiTopicTitle: String = ""
    var reworkCount: Int = 0
    var sandboxUsed: Bool = false
    var verificationStatus: String = ""
    var verificationIssues: [String] = []
    var triggerProvenance: TriggerProvenanceInfo? = nil
    var pendingApproval: AsyncParkedApprovalInfo? = nil
    var originTurnID: String = ""
    var resultBody: String = ""

    var dispatchLabel: String {
        switch status {
        case "waiting_approval": return "等待授权"
        case "waiting_input": return "等待补充"
        case "verifying": return "正在复核"
        case "completed":
            if verificationStatus == "failed" { return "未通过复核" }
            if verificationStatus == "unverified" { return "结果待核验" }
            return "查看后台结果"
        case "failed", "interrupted", "stalled": return "查看未完成原因"
        case "cancelled": return "已取消"
        default: return "后台处理中 · \(progressPct)%"
        }
    }

    var id: String { taskId }

    var isActive: Bool {
        status == "queued" || status == "planning" || status == "running"
            || status == "waiting_approval" || status == "waiting_input"
            || status == "verifying"
    }
}

struct PendingApprovalItem: Identifiable, Equatable, Sendable {
    let approvalId: String
    let turnId: String
    let toolName: String
    let riskLevel: String
    let summary: String
    let details: [String: String]
    let options: [String]
    let isClarification: Bool
    let allowRemember: Bool
    let timeoutSec: Int

    var id: String { approvalId }
}

struct ArtifactCapsuleItem: Identifiable, Equatable, Sendable {
    let id: String
    let turnId: String
    let title: String
    let path: String
    let mediaType: String
    let actions: [String]
}

struct SourceItem: Codable, Identifiable, Equatable, Sendable {
    let title: String
    let url: String
    let domain: String

    var id: String { url }

    enum CodingKeys: String, CodingKey {
        case title, url, domain
    }

    init(title: String, url: String, domain: String = "") {
        self.title = title
        self.url = url
        self.domain = domain
    }

    init?(dict: [String: Any]) {
        guard let title = dict["title"] as? String,
              let url = dict["url"] as? String,
              let parsed = URL(string: url),
              parsed.scheme == "http" || parsed.scheme == "https" else { return nil }
        self.title = title
        self.url = url
        self.domain = (dict["domain"] as? String) ?? parsed.host ?? ""
    }
}

struct SheetPreviewItem: Codable, Equatable, Sendable {
    let name: String
    let columns: [String]
    let rows: [[String]]

    enum CodingKeys: String, CodingKey { case name, columns, rows }

    init(name: String, columns: [String] = [], rows: [[String]] = []) {
        self.name = name
        self.columns = columns
        self.rows = rows
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
        columns = try c.decodeIfPresent([String].self, forKey: .columns) ?? []
        rows = try c.decodeIfPresent([[String]].self, forKey: .rows) ?? []
    }
}

struct MediaItem: Codable, Identifiable, Equatable, Sendable {
    let mediaId: String
    let kind: String
    let title: String
    let localPath: String
    let mimeType: String
    let width: Int
    let height: Int
    let durationSec: Double
    let sizeBytes: Int
    let sourceURL: String
    let sourceTitle: String
    let license: String
    let attribution: String
    let provider: String
    let fileExt: String
    let summaryBadge: String
    let previewColumns: [String]
    let previewRows: [[String]]
    let sheetNames: [String]
    let sheetPreviews: [SheetPreviewItem]

    var id: String { mediaId }
    var fileURL: URL? {
        localPath.isEmpty ? nil : URL(fileURLWithPath: localPath)
    }

    enum CodingKeys: String, CodingKey {
        case mediaId = "media_id"
        case kind, title
        case localPath = "local_path"
        case mimeType = "mime_type"
        case width, height
        case durationSec = "duration_sec"
        case sizeBytes = "size_bytes"
        case sourceURL = "source_url"
        case sourceTitle = "source_title"
        case license, attribution, provider
        case fileExt = "file_ext"
        case summaryBadge = "summary_badge"
        case previewColumns = "preview_columns"
        case previewRows = "preview_rows"
        case sheetNames = "sheet_names"
        case sheetPreviews = "sheet_previews"
    }

    init(mediaId: String, kind: String, title: String = "", localPath: String = "",
         mimeType: String = "", width: Int = 0, height: Int = 0,
         durationSec: Double = 0, sizeBytes: Int = 0,
         sourceURL: String = "", sourceTitle: String = "", license: String = "",
         attribution: String = "", provider: String = "", fileExt: String = "",
         summaryBadge: String = "", previewColumns: [String] = [],
         previewRows: [[String]] = [], sheetNames: [String] = [],
         sheetPreviews: [SheetPreviewItem] = []) {
        self.mediaId = mediaId
        self.kind = kind
        self.title = title
        self.localPath = localPath
        self.mimeType = mimeType
        self.width = width
        self.height = height
        self.durationSec = durationSec
        self.sizeBytes = sizeBytes
        self.sourceURL = sourceURL
        self.sourceTitle = sourceTitle
        self.license = license
        self.attribution = attribution
        self.provider = provider
        self.fileExt = fileExt
        self.summaryBadge = summaryBadge
        self.previewColumns = previewColumns
        self.previewRows = previewRows
        self.sheetNames = sheetNames
        self.sheetPreviews = sheetPreviews
    }

    init?(dict: [String: Any]) {
        guard let mediaId = dict["media_id"] as? String,
              let kind = dict["kind"] as? String else { return nil }
        self.mediaId = mediaId
        self.kind = kind
        self.title = (dict["title"] as? String) ?? ""
        self.localPath = (dict["local_path"] as? String) ?? ""
        self.mimeType = (dict["mime_type"] as? String) ?? ""
        self.width = (dict["width"] as? Int) ?? 0
        self.height = (dict["height"] as? Int) ?? 0
        self.durationSec = (dict["duration_sec"] as? Double) ?? 0
        self.sizeBytes = (dict["size_bytes"] as? Int) ?? 0
        self.sourceURL = (dict["source_url"] as? String) ?? ""
        self.sourceTitle = (dict["source_title"] as? String) ?? ""
        self.license = (dict["license"] as? String) ?? ""
        self.attribution = (dict["attribution"] as? String) ?? ""
        self.provider = (dict["provider"] as? String) ?? ""
        self.fileExt = (dict["file_ext"] as? String) ?? ""
        self.summaryBadge = (dict["summary_badge"] as? String) ?? ""
        self.previewColumns = (dict["preview_columns"] as? [String]) ?? []
        self.previewRows = (dict["preview_rows"] as? [[String]]) ?? []
        self.sheetNames = (dict["sheet_names"] as? [String]) ?? []
        self.sheetPreviews = (dict["sheet_previews"] as? [[String: Any]])?.compactMap { raw in
            guard let name = raw["name"] as? String else { return nil }
            return SheetPreviewItem(
                name: name,
                columns: (raw["columns"] as? [String]) ?? [],
                rows: (raw["rows"] as? [[String]]) ?? []
            )
        } ?? []
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mediaId = try c.decode(String.self, forKey: .mediaId)
        kind = try c.decode(String.self, forKey: .kind)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        localPath = try c.decodeIfPresent(String.self, forKey: .localPath) ?? ""
        mimeType = try c.decodeIfPresent(String.self, forKey: .mimeType) ?? ""
        width = try c.decodeIfPresent(Int.self, forKey: .width) ?? 0
        height = try c.decodeIfPresent(Int.self, forKey: .height) ?? 0
        durationSec = try c.decodeIfPresent(Double.self, forKey: .durationSec) ?? 0
        sizeBytes = try c.decodeIfPresent(Int.self, forKey: .sizeBytes) ?? 0
        sourceURL = try c.decodeIfPresent(String.self, forKey: .sourceURL) ?? ""
        sourceTitle = try c.decodeIfPresent(String.self, forKey: .sourceTitle) ?? ""
        license = try c.decodeIfPresent(String.self, forKey: .license) ?? ""
        attribution = try c.decodeIfPresent(String.self, forKey: .attribution) ?? ""
        provider = try c.decodeIfPresent(String.self, forKey: .provider) ?? ""
        fileExt = try c.decodeIfPresent(String.self, forKey: .fileExt) ?? ""
        summaryBadge = try c.decodeIfPresent(String.self, forKey: .summaryBadge) ?? ""
        previewColumns = try c.decodeIfPresent([String].self, forKey: .previewColumns) ?? []
        previewRows = try c.decodeIfPresent([[String]].self, forKey: .previewRows) ?? []
        sheetNames = try c.decodeIfPresent([String].self, forKey: .sheetNames) ?? []
        sheetPreviews = try c.decodeIfPresent([SheetPreviewItem].self, forKey: .sheetPreviews) ?? []
    }
}

struct ChatEntry: Identifiable, Equatable, Sendable {
    let id: String
    let turnId: String
    let isUser: Bool
    var meta: String
    var text: String
    var isStreaming: Bool = false
    var reasoningText: String = ""
    var isReasoningStreaming: Bool = false
    var reasoningStartedAt: Date? = nil
    var reasoningElapsedSec: Double = 0
    var sources: [SourceItem] = []
    var media: [MediaItem] = []
    var cards: [OutputCardItem] = []
    var threadId: String? = nil
}

struct PluginCommandItem: Codable, Identifiable, Equatable, Sendable {
    let name: String
    let description: String
    let inputHint: String
    let risk: String
    let pluginId: String?
    let core: Bool

    var id: String { pluginId.map { "\($0):\(name)" } ?? "core:\(name)" }
    var invocationText: String { "/\(name.hasPrefix("/") ? String(name.dropFirst()) : name)" }

    enum CodingKeys: String, CodingKey {
        case name, description, risk, core
        case inputHint = "input_hint"
        case pluginId = "plugin_id"
    }

    init(name: String, description: String = "", inputHint: String = "", risk: String = "safe",
         pluginId: String? = nil, core: Bool = false) {
        self.name = name
        self.description = description
        self.inputHint = inputHint
        self.risk = risk
        self.pluginId = pluginId
        self.core = core
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        description = try c.decodeIfPresent(String.self, forKey: .description) ?? ""
        inputHint = try c.decodeIfPresent(String.self, forKey: .inputHint) ?? ""
        risk = try c.decodeIfPresent(String.self, forKey: .risk) ?? "safe"
        pluginId = try c.decodeIfPresent(String.self, forKey: .pluginId)
        core = try c.decodeIfPresent(Bool.self, forKey: .core) ?? false
    }

    static func parse(_ raw: [String: Any]) -> PluginCommandItem? {
        guard let name = raw["name"] as? String, !name.isEmpty else { return nil }
        return PluginCommandItem(
            name: name,
            description: raw["description"] as? String ?? "",
            inputHint: raw["input_hint"] as? String ?? "",
            risk: raw["risk"] as? String ?? "safe",
            pluginId: raw["plugin_id"] as? String,
            core: raw["core"] as? Bool ?? false
        )
    }
}

enum CardActionArgumentValue: Codable, Equatable, Sendable {
    case string(String)
    case bool(Bool)
    case int(Int)
    case double(Double)
    case null
    case array([CardActionArgumentValue])
    case object([String: CardActionArgumentValue])

    var rawValue: Any {
        switch self {
        case let .string(value): return value
        case let .bool(value): return value
        case let .int(value): return value
        case let .double(value): return value
        case .null: return NSNull()
        case let .array(value): return value.map(\.rawValue)
        case let .object(value): return value.mapValues(\.rawValue)
        }
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let value = try? c.decode(String.self) { self = .string(value) }
        else if let value = try? c.decode(Bool.self) { self = .bool(value) }
        else if let value = try? c.decode(Int.self) { self = .int(value) }
        else if let value = try? c.decode(Double.self) { self = .double(value) }
        else if c.decodeNil() { self = .null }
        else if let value = try? c.decode([CardActionArgumentValue].self) { self = .array(value) }
        else { self = .object(try c.decode([String: CardActionArgumentValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case let .string(value): try c.encode(value)
        case let .bool(value): try c.encode(value)
        case let .int(value): try c.encode(value)
        case let .double(value): try c.encode(value)
        case .null: try c.encodeNil()
        case let .array(value): try c.encode(value)
        case let .object(value): try c.encode(value)
        }
    }

    init?(raw: Any) {
        switch raw {
        case is NSNull: self = .null
        case let value as String: self = .string(value)
        case let value as Bool: self = .bool(value)
        case let value as Int: self = .int(value)
        case let value as Double: self = .double(value)
        case let values as [Any]: self = .array(values.compactMap(Self.init(raw:)))
        case let values as [String: Any]: self = .object(values.compactMapValues(Self.init(raw:)))
        default: return nil
        }
    }
}

struct CardActionItem: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let label: String
    var handler: String?
    var capabilityToken: String?
    var cardId: String?
    var threadId: String?
    var pluginId: String?
    var actionId: String?
    var expiresAt: Int?
    var args: [String: CardActionArgumentValue]?

    var isPluginAction: Bool {
        handler == "plugin_action" || id == "plugin_action"
    }

    init(
        id: String,
        label: String,
        handler: String? = nil,
        capabilityToken: String? = nil,
        cardId: String? = nil,
        threadId: String? = nil,
        pluginId: String? = nil,
        actionId: String? = nil,
        expiresAt: Int? = nil,
        args: [String: CardActionArgumentValue]? = nil
    ) {
        self.id = id
        self.label = label
        self.handler = handler
        self.capabilityToken = capabilityToken
        self.cardId = cardId
        self.threadId = threadId
        self.pluginId = pluginId
        self.actionId = actionId
        self.expiresAt = expiresAt
        self.args = args
    }

    enum CodingKeys: String, CodingKey {
        case id, label, handler, args
        case capabilityToken = "capability_token"
        case capability
        case cardId = "card_id"
        case threadId = "thread_id"
        case pluginId = "plugin_id"
        case actionId = "action_id"
        case expiresAt = "expires_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? id
        handler = try c.decodeIfPresent(String.self, forKey: .handler)
        capabilityToken = try c.decodeIfPresent(String.self, forKey: .capabilityToken)
            ?? c.decodeIfPresent(String.self, forKey: .capability)
        cardId = try c.decodeIfPresent(String.self, forKey: .cardId)
        threadId = try c.decodeIfPresent(String.self, forKey: .threadId)
        pluginId = try c.decodeIfPresent(String.self, forKey: .pluginId)
        actionId = try c.decodeIfPresent(String.self, forKey: .actionId)
        expiresAt = try c.decodeIfPresent(Int.self, forKey: .expiresAt)
        args = try c.decodeIfPresent([String: CardActionArgumentValue].self, forKey: .args)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(label, forKey: .label)
        try c.encodeIfPresent(handler, forKey: .handler)
        try c.encodeIfPresent(capabilityToken, forKey: .capabilityToken)
        try c.encodeIfPresent(cardId, forKey: .cardId)
        try c.encodeIfPresent(threadId, forKey: .threadId)
        try c.encodeIfPresent(pluginId, forKey: .pluginId)
        try c.encodeIfPresent(actionId, forKey: .actionId)
        try c.encodeIfPresent(expiresAt, forKey: .expiresAt)
        try c.encodeIfPresent(args, forKey: .args)
    }

    init?(dict: [String: Any]) {
        guard let id = dict["id"] as? String, !id.isEmpty else { return nil }
        self.id = id
        label = (dict["label"] as? String) ?? id
        handler = dict["handler"] as? String
        capabilityToken = (dict["capability_token"] as? String) ?? (dict["capability"] as? String)
        cardId = dict["card_id"] as? String
        threadId = dict["thread_id"] as? String
        pluginId = dict["plugin_id"] as? String
        actionId = dict["action_id"] as? String
        expiresAt = dict["expires_at"] as? Int ?? (dict["expires_at"] as? NSNumber)?.intValue
        args = (dict["args"] as? [String: Any])?.compactMapValues(CardActionArgumentValue.init(raw:))
    }
}

struct OutputCardItem: Codable, Identifiable, Equatable, Sendable {
    let cardId: String
    let cardType: String
    let title: String
    let contentMarkdown: String
    let actions: [CardActionItem]
    let catalogId: String
    let surfaceVersion: Int
    let htmlContent: String
    let heightHint: Double
    let dataModelJSON: String

    var id: String { cardId }

    var isInteractiveHTML: Bool {
        let lowerType = cardType.lowercased()
        return (lowerType == "interactive_html" || catalogId == "qmx.interactive_html")
            && !htmlContent.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    enum CodingKeys: String, CodingKey {
        case cardId = "card_id"
        case cardType = "card_type"
        case title
        case contentMarkdown = "content_markdown"
        case actions
        case catalogId = "catalog_id"
        case surfaceVersion = "surface_version"
        case htmlContent = "html_content"
        case heightHint = "height_hint"
        case dataModelJSON = "data_model_json"
    }

    init(
        cardId: String,
        cardType: String,
        title: String,
        contentMarkdown: String,
        actions: [CardActionItem],
        catalogId: String = "",
        surfaceVersion: Int = 1,
        htmlContent: String = "",
        heightHint: Double = 320,
        dataModelJSON: String = "{}"
    ) {
        self.cardId = cardId
        self.cardType = cardType
        self.title = title
        self.contentMarkdown = contentMarkdown
        self.actions = actions
        self.catalogId = catalogId
        self.surfaceVersion = surfaceVersion
        self.htmlContent = htmlContent
        self.heightHint = heightHint
        self.dataModelJSON = dataModelJSON
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.cardId = try c.decode(String.self, forKey: .cardId)
        self.cardType = try c.decodeIfPresent(String.self, forKey: .cardType) ?? "markdown"
        self.title = try c.decodeIfPresent(String.self, forKey: .title) ?? ""
        self.contentMarkdown = try c.decodeIfPresent(String.self, forKey: .contentMarkdown) ?? ""
        self.actions = try c.decodeIfPresent([CardActionItem].self, forKey: .actions) ?? []
        self.catalogId = try c.decodeIfPresent(String.self, forKey: .catalogId) ?? ""
        self.surfaceVersion = try c.decodeIfPresent(Int.self, forKey: .surfaceVersion) ?? 1
        self.htmlContent = try c.decodeIfPresent(String.self, forKey: .htmlContent) ?? ""
        self.heightHint = try c.decodeIfPresent(Double.self, forKey: .heightHint) ?? 320
        self.dataModelJSON = try c.decodeIfPresent(String.self, forKey: .dataModelJSON) ?? "{}"
    }

    init?(dict: [String: Any]) {
        guard let cardId = dict["card_id"] as? String, !cardId.isEmpty else { return nil }
        let rawActions = (dict["actions"] as? [[String: Any]]) ?? []
        let props = (dict["props"] as? [String: Any]) ?? [:]
        let html = (props["html"] as? String) ?? (dict["html_content"] as? String) ?? ""
        let rawHeight = (props["height_hint"] as? Double)
            ?? Double((props["height_hint"] as? Int) ?? 0)
        let effectiveHeight = rawHeight >= 100 ? min(680, rawHeight) : 320
        let dataModelStr: String = {
            if let dm = dict["data_model"] as? [String: Any],
               !dm.isEmpty,
               let encoded = try? JSONSerialization.data(withJSONObject: dm, options: [.sortedKeys]),
               let text = String(data: encoded, encoding: .utf8) {
                return text
            }
            if let text = dict["data_model_json"] as? String, !text.isEmpty {
                return text
            }
            return "{}"
        }()

        self.cardId = cardId
        self.cardType = (dict["card_type"] as? String) ?? "markdown"
        self.title = (dict["title"] as? String) ?? ""
        self.contentMarkdown = (dict["content_markdown"] as? String) ?? ""
        self.actions = rawActions.compactMap(CardActionItem.init(dict:))
        self.catalogId = (dict["catalog_id"] as? String) ?? ""
        self.surfaceVersion = (dict["surface_version"] as? Int) ?? 1
        self.htmlContent = html
        self.heightHint = effectiveHeight
        self.dataModelJSON = dataModelStr
    }
}

struct StagedAttachment: Identifiable, Equatable, Sendable {
    let artifactId: String
    let filename: String
    let kind: String

    var id: String { artifactId }
}

struct ModelCapabilityViewModel: Equatable, Sendable {
    var contextWindow: Int = 0
    var maxOutputTokens: Int = 0
    var supportsTools: Bool = true
    var supportsVision: Bool = false
    var supportsCache: Bool = false
    var supportsReasoning: Bool = false
    var isPreview: Bool = false
    var source: String = "manual"

    var payload: [String: Any] {
        [
            "context_window": contextWindow,
            "max_output_tokens": maxOutputTokens,
            "supports_tools": supportsTools,
            "supports_vision": supportsVision,
            "supports_cache": supportsCache,
            "supports_reasoning": supportsReasoning,
            "is_preview": isPreview,
            "source": source,
        ]
    }
}

struct ProviderViewModel: Identifiable, Equatable, Sendable {
    var name: String
    var label: String
    var protocolName: String
    var baseURL: String
    var authRequired: Bool
    var hasKey: Bool
    var keyMasked: String
    var models: [String]
    var modelCapabilities: [String: ModelCapabilityViewModel] = [:]
    var draftApiKey: String = ""
    var isPersisted: Bool = true

    var id: String { name }
}

struct SlotRouteViewModel: Equatable, Sendable {
    var provider: String
    var model: String
    var voice: String = ""
    var fallbackSlots: [String] = []
}

struct MCPServerViewModel: Identifiable, Equatable, Sendable {
    var name: String
    var enabled: Bool
    var transport: String
    var command: String
    var args: [String]
    var url: String
    var authMode: String
    var safeTools: [String]
    var status: String
    var error: String
    var hasOAuthToken: Bool

    var id: String { name }
}

struct TodayUsageSnapshot: Equatable, Sendable {
    var calls: Int = 0
    var promptTokens: Int = 0
    var cachedInputTokens: Int = 0
    var completionTokens: Int = 0
    var totalCostCny: Double = 0
    var cacheHitRate: Double = 0
}

struct StepPlanCreditBucket: Identifiable, Equatable, Sendable {
    let type: String
    let total: Int
    let remaining: Int
    let usedPercent: Double
    let resetsAtMs: Int
    let expiresAtMs: Int

    var id: String { "\(type):\(expiresAtMs):\(resetsAtMs):\(total)" }
}

struct StepPlanUsageSnapshot: Equatable, Sendable {
    var ok: Bool = false
    var errorCode: String = ""
    var message: String = ""
    var observedAtMs: Int = 0
    var planState: String = ""
    var planName: String = ""
    var planExpiresAtMs: Int = 0
    var quotaAllowed: Bool = false
    var buckets: [StepPlanCreditBucket] = []

    var totalCredits: Int { Self.safeSum(buckets.map(\.total)) }
    var remainingCredits: Int {
        Self.safeSum(buckets.map { min(max(0, $0.total), max(0, $0.remaining)) })
    }
    var usedPercent: Double {
        guard totalCredits > 0 else { return 0 }
        return min(100, max(0, Double(totalCredits - remainingCredits) / Double(totalCredits) * 100))
    }

    private static func safeSum(_ values: [Int]) -> Int {
        var total = 0
        for value in values where value > 0 {
            if value > Int.max - total { return Int.max }
            total += value
        }
        return total
    }

    static func parse(_ raw: [String: Any]) -> StepPlanUsageSnapshot {
        var snapshot = StepPlanUsageSnapshot()
        snapshot.ok = (raw["ok"] as? Bool) ?? false
        snapshot.errorCode = Self.string(raw["error_code"])
        snapshot.message = Self.string(raw["message"])
        snapshot.observedAtMs = Self.integer(raw["observed_at_ms"])
        let plan = raw["plan"] as? [String: Any] ?? [:]
        snapshot.planState = Self.string(plan["state"])
        snapshot.planName = Self.string(plan["name"])
        snapshot.planExpiresAtMs = Self.integer(plan["expires_at_ms"])
        let quota = raw["quota"] as? [String: Any] ?? [:]
        snapshot.quotaAllowed = (quota["allowed"] as? Bool) ?? false
        let rawBuckets = quota["credit_buckets"] as? [[String: Any]] ?? []
        snapshot.buckets = rawBuckets.map { bucket in
            StepPlanCreditBucket(
                type: Self.string(bucket["type"]),
                total: max(0, Self.integer(bucket["total"])),
                remaining: max(0, Self.integer(bucket["remaining"])),
                usedPercent: min(100, max(0, Self.double(bucket["used_percent"]))),
                resetsAtMs: Self.integer(bucket["resets_at_ms"]),
                expiresAtMs: Self.integer(bucket["expires_at_ms"])
            )
        }
        return snapshot
    }

    private static func string(_ value: Any?) -> String {
        if let value = value as? String { return value }
        if let value = value as? NSNumber { return value.stringValue }
        return ""
    }

    private static func integer(_ value: Any?) -> Int {
        if let value = value as? Int { return value }
        if let value = value as? Double { return Int(exactly: value) ?? 0 }
        if let value = value as? NSNumber { return Int(exactly: value.doubleValue) ?? 0 }
        if let value = value as? String { return Int(value) ?? 0 }
        return 0
    }

    private static func double(_ value: Any?) -> Double {
        if let value = value as? Double { return value.isFinite ? value : 0 }
        if let value = value as? Int { return Double(value) }
        if let value = value as? NSNumber {
            let parsed = value.doubleValue
            return parsed.isFinite ? parsed : 0
        }
        if let value = value as? String {
            let parsed = Double(value) ?? 0
            return parsed.isFinite ? parsed : 0
        }
        return 0
    }
}

struct DeepSeekBalanceInfo: Identifiable, Equatable, Sendable {
    let currency: String
    let totalBalance: Double
    let grantedBalance: Double
    let toppedUpBalance: Double

    var id: String { currency }
}

struct DeepSeekBalanceSnapshot: Equatable, Sendable {
    var ok: Bool = false
    var errorCode: String = ""
    var message: String = ""
    var observedAtMs: Int = 0
    var isAvailable: Bool = false
    var balances: [DeepSeekBalanceInfo] = []

    static func parse(_ raw: [String: Any]) -> DeepSeekBalanceSnapshot {
        var snapshot = DeepSeekBalanceSnapshot()
        snapshot.ok = (raw["ok"] as? Bool) ?? false
        snapshot.errorCode = Self.string(raw["error_code"])
        snapshot.message = Self.string(raw["message"])
        snapshot.observedAtMs = Self.integer(raw["observed_at_ms"])
        snapshot.isAvailable = (raw["is_available"] as? Bool) ?? false
        let rawBalances = raw["balance_infos"] as? [[String: Any]] ?? []
        snapshot.balances = rawBalances.map { balance in
            DeepSeekBalanceInfo(
                currency: Self.string(balance["currency"]).uppercased(),
                totalBalance: max(0, Self.double(balance["total_balance"])),
                grantedBalance: max(0, Self.double(balance["granted_balance"])),
                toppedUpBalance: max(0, Self.double(balance["topped_up_balance"]))
            )
        }
        return snapshot
    }

    private static func string(_ value: Any?) -> String {
        if let value = value as? String { return value }
        if let value = value as? NSNumber { return value.stringValue }
        return ""
    }

    private static func integer(_ value: Any?) -> Int {
        if let value = value as? Int { return value }
        if let value = value as? Double { return Int(exactly: value) ?? 0 }
        if let value = value as? NSNumber { return Int(exactly: value.doubleValue) ?? 0 }
        if let value = value as? String { return Int(value) ?? 0 }
        return 0
    }

    private static func double(_ value: Any?) -> Double {
        if let value = value as? Double { return value.isFinite ? value : 0 }
        if let value = value as? Int { return Double(value) }
        if let value = value as? NSNumber {
            let parsed = value.doubleValue
            return parsed.isFinite ? parsed : 0
        }
        if let value = value as? String {
            let parsed = Double(value) ?? 0
            return parsed.isFinite ? parsed : 0
        }
        return 0
    }
}

extension Notification.Name {
    static let qmxOpenWorkspace = Notification.Name("com.qimingxing.desktop.openWorkspace")
    static let qmxDetachWorkspace = Notification.Name("com.qimingxing.desktop.detachWorkspace")
    static let qmxCloseWorkspaceWing = Notification.Name("com.qimingxing.desktop.closeWorkspaceWing")
    static let qmxHideQuickEntry = Notification.Name("com.qimingxing.desktop.hideQuickEntry")
    static let qmxStopMediaPlayback = Notification.Name("com.qimingxing.desktop.stopMediaPlayback")
    static let qmxToggleMediaPlayback = Notification.Name("com.qimingxing.desktop.toggleMediaPlayback")
    static let qmxMediaViewerClosed = Notification.Name("com.qimingxing.desktop.mediaViewerClosed")
    static let qmxFocusComposer = Notification.Name("com.qimingxing.desktop.focusComposer")
    static let qmxToggleWalkieTalkie = Notification.Name("com.qimingxing.desktop.toggleWalkieTalkie")
    static let qmxStartSpatialLasso = Notification.Name("com.qimingxing.desktop.startSpatialLasso")
    static let qmxDragShakeSettingChanged = Notification.Name("com.qimingxing.desktop.dragShakeSettingChanged")
    static let qmxAppearanceModeChanged = Notification.Name("com.qimingxing.desktop.appearanceModeChanged")
}

enum JSONHelper {
    static func dict(from data: Data) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    static func stringified(_ value: Any?) -> String {
        guard let value else { return "" }
        if let s = value as? String { return s }
        if let n = value as? NSNumber { return n.stringValue }
        if let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
           let s = String(data: data, encoding: .utf8) {
            return s
        }
        return String(describing: value)
    }
}


/// Removes control tags that the model uses internally but that should never
/// appear in the rendered answer (e.g. `[EMOTION:happy]`, bare `[neutral]`/`[thinking]`,
/// or leaked `[Advisor consultation #1]...[End of advisor consultation #1]` blocks).
func qmxCleanAssistantText(_ raw: String) -> String {
    var text = raw
    // Models occasionally emit zero-width characters inside the control tag,
    // so strip by delimiters instead of a strict character-class regex.
    while let start = text.range(of: "[EMOTION"),
          let end = text.range(of: "]", range: start.upperBound..<text.endIndex) {
        text.removeSubrange(start.lowerBound..<end.upperBound)
    }
    text = text.replacingOccurrences(of: "\u{200B}", with: "")
    text = text.replacingOccurrences(of: "\u{FEFF}", with: "")
    text = qmxStripLeakedInternalTags(text)
    return text.trimmingCharacters(in: .whitespacesAndNewlines)
}

private let qmxLeadingEmotionTags: Set<String> = [
    "neutral", "thinking", "happy", "curious", "serious", "excited",
    "confused", "surprised", "empathetic", "focused", "calm", "sad", "angry", "warm"
]

private func qmxStripLeakedInternalTags(_ input: String) -> String {
    var text = input.replacingOccurrences(of: "\r\n", with: "\n")

    // 1. Strip multiline `[Advisor consultation #N] ... [End of advisor consultation #N]` blocks
    if text.contains("[Advisor consultation") {
        if let regex = try? NSRegularExpression(
            pattern: #"\[Advisor consultation[^\]]*\][\s\S]*?\[End of advisor consultation[^\]]*\]\s*"#,
            options: [.caseInsensitive]
        ) {
            let range = NSRange(text.startIndex..<text.endIndex, in: text)
            text = regex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "")
        }
        if let lineRegex = try? NSRegularExpression(
            pattern: #"(?m)^\s*\[(?:Advisor consultation|Advisor review|End of advisor consultation)[^\]]*\]\s*$\n?"#,
            options: [.caseInsensitive]
        ) {
            let range = NSRange(text.startIndex..<text.endIndex, in: text)
            text = lineRegex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "")
        }
    }

    // 2. Strip bare leading emotion markers like `[neutral]` or `[thinking]`
    while true {
        let trimmed = text.drop(while: { $0 == " " || $0 == "\t" || $0 == "\n" })
        guard trimmed.first == "[",
              let close = trimmed.firstIndex(of: "]")
        else { break }
        let inner = String(trimmed[trimmed.index(after: trimmed.startIndex)..<close])
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        guard qmxLeadingEmotionTags.contains(inner) else { break }
        let afterClose = trimmed.index(after: close)
        text = String(trimmed[afterClose...]).trimmingCharacters(in: .whitespacesAndNewlines)
    }

    return text
}

/// Cleans raw bracket search citations (`[1]`, `[2.1]`, `[1.2.2, 2.2]`, `[1.4.6, 2.1, ...]`,
/// `【1†source】`, `[cite: ...]`) and leaked internal control tags from prose and table cells
/// while strictly preserving fenced code blocks, inline code spans, Markdown links `[t](url)`,
/// array subscripts `arr[0]`, and task list checkboxes `- [ ]`.
func qmxSanitizeDisplayMarkdown(_ raw: String) -> String {
    let cleaned = qmxCleanAssistantText(raw)
    guard cleaned.contains("[") || cleaned.contains("【") else { return cleaned }

    let lines = cleaned.components(separatedBy: "\n")
    var outLines: [String] = []
    outLines.reserveCapacity(lines.count)
    var inFence = false
    var fenceMarker = ""

    for line in lines {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
            let marker = String(trimmed.prefix(3))
            if !inFence {
                inFence = true
                fenceMarker = marker
            } else if marker == fenceMarker {
                inFence = false
                fenceMarker = ""
            }
            outLines.append(line)
            continue
        }
        if inFence {
            outLines.append(line)
        } else {
            outLines.append(qmxStripInlineCitationsPreservingCode(line))
        }
    }
    return outLines.joined(separator: "\n")
}

/// Strips inline bracket citations from a single non-fenced Markdown line (or table cell),
/// skipping inline `` `code` `` spans.
func qmxStripInlineCitationsPreservingCode(_ line: String) -> String {
    guard line.contains("[") || line.contains("【") else { return line }
    // Split by inline backtick spans so `cptable[874]` or `a[0]` is never altered.
    var result = ""
    result.reserveCapacity(line.count)
    var i = line.startIndex
    var segmentStart = i

    while i < line.endIndex {
        if line[i] == "`" {
            if segmentStart < i {
                result.append(qmxStripCitationsFromProseFragment(String(line[segmentStart..<i])))
            }
            let tickStart = i
            var tickCount = 0
            while i < line.endIndex && line[i] == "`" {
                tickCount += 1
                i = line.index(after: i)
            }
            let delimiter = String(repeating: "`", count: tickCount)
            if let closeRange = line.range(of: delimiter, range: i..<line.endIndex) {
                result.append(contentsOf: line[tickStart..<closeRange.upperBound])
                i = closeRange.upperBound
            } else {
                result.append(contentsOf: line[tickStart..<line.endIndex])
                i = line.endIndex
            }
            segmentStart = i
            continue
        }
        i = line.index(after: i)
    }
    if segmentStart < line.endIndex {
        result.append(qmxStripCitationsFromProseFragment(String(line[segmentStart..<line.endIndex])))
    }
    return result
}

private func qmxStripCitationsFromProseFragment(_ fragment: String) -> String {
    guard fragment.contains("[") || fragment.contains("【") else { return fragment }
    var out = ""
    out.reserveCapacity(fragment.count)
    var i = fragment.startIndex

    while i < fragment.endIndex {
        let ch = fragment[i]

        // 1. Handle `[...]` citation markers like `[1]`, `[2.1]`, `[1.2.2, 2.2]`, `[cite: 1]`
        if ch == "[" {
            if let close = fragment[fragment.index(after: i)...].firstIndex(of: "]") {
                let afterClose = fragment.index(after: close)
                let isMarkdownLink = (afterClose < fragment.endIndex && fragment[afterClose] == "(")
                let prevChar: Character? = i > fragment.startIndex ? fragment[fragment.index(before: i)] : nil
                let isSubscript: Bool = {
                    guard let p = prevChar else { return false }
                    return p.isASCII && (p.isLetter || p.isNumber || p == "_" || p == ")" || p == "]")
                }()

                if !isMarkdownLink && !isSubscript {
                    let inner = String(fragment[fragment.index(after: i)..<close])
                    if qmxIsBracketCitationContent(inner) {
                        // Trim a single space immediately preceding the removed citation
                        if out.last == " " {
                            out.removeLast()
                        }
                        i = afterClose
                        continue
                    }
                }
            }
        }

        // 2. Handle OpenAI/search fullwidth citation markers like `【1†source】` or `【1】`
        if ch == "【" {
            if let close = fragment[fragment.index(after: i)...].firstIndex(of: "】") {
                let inner = String(fragment[fragment.index(after: i)..<close])
                if qmxIsFullwidthCitationContent(inner) {
                    if out.last == " " {
                        out.removeLast()
                    }
                    i = fragment.index(after: close)
                    continue
                }
            }
        }

        out.append(ch)
        i = fragment.index(after: i)
    }

    // Clean up any stray space right before Chinese punctuation left after stripping
    out = out
        .replacingOccurrences(of: " 。", with: "。")
        .replacingOccurrences(of: " ，", with: "，")
        .replacingOccurrences(of: " ；", with: "；")
        .replacingOccurrences(of: " ：", with: "：")
        .replacingOccurrences(of: " ）", with: "）")
        .replacingOccurrences(of: " 、", with: "、")
    return out
}

private func qmxIsBracketCitationContent(_ raw: String) -> Bool {
    let trimmed = raw.trimmingCharacters(in: .whitespaces)
    guard !trimmed.isEmpty, trimmed.count <= 64 else { return false }

    let lower = trimmed.lowercased()
    if lower.hasPrefix("cite:") || lower.hasPrefix("citation:") || lower.hasPrefix("source:") || lower.hasPrefix("ref:") {
        return true
    }

    // Pure numeric / hierarchical citation lists: "1", "2.1", "1.2.2, 2.2", "1-3", "1, 2–4"
    var hasDigit = false
    for scalar in trimmed.unicodeScalars {
        if CharacterSet.decimalDigits.contains(scalar) {
            hasDigit = true
            continue
        }
        switch scalar {
        case ".", ",", ";", "-", "–", "—", " ", "、", "，":
            continue
        default:
            return false
        }
    }
    return hasDigit
}

private func qmxIsFullwidthCitationContent(_ raw: String) -> Bool {
    let trimmed = raw.trimmingCharacters(in: .whitespaces)
    guard !trimmed.isEmpty, trimmed.count <= 48 else { return false }
    if trimmed.contains("†") {
        let head = trimmed.split(separator: "†", maxSplits: 1).first ?? ""
        return head.allSatisfy { $0.isNumber || $0 == ":" || $0 == "-" || $0 == "." || $0 == "," || $0 == " " }
    }
    return qmxIsBracketCitationContent(trimmed)
}

struct QMXUserPromptBadge: Identifiable, Equatable {
    let id: String
    let icon: String
    let label: String
}

/// Extracts leading `[附带屏幕]` and `[附件:filename]` metadata brackets from a user
/// prompt so bubbles and thread titles display clean badges instead of raw brackets.
func qmxExtractUserPromptMetadata(_ raw: String) -> (badges: [QMXUserPromptBadge], body: String) {
    var remaining = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    var badges: [QMXUserPromptBadge] = []
    var idx = 0

    while remaining.hasPrefix("["),
          let close = remaining.firstIndex(of: "]") {
        let inner = String(remaining[remaining.index(after: remaining.startIndex)..<close])
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if inner == "附带屏幕" {
            badges.append(QMXUserPromptBadge(id: "b-\(idx)", icon: "display", label: "附带屏幕"))
        } else if inner.hasPrefix("附件:") || inner.hasPrefix("附件：") {
            let name = String(inner.dropFirst(3)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !name.isEmpty {
                badges.append(QMXUserPromptBadge(id: "b-\(idx)", icon: "paperclip", label: name))
            }
        } else {
            break
        }
        idx += 1
        remaining = String(remaining[remaining.index(after: close)...])
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    return (badges, remaining)
}

/// Rewrite turns should return the replacement text itself. If a model still
/// wraps the whole result in one code fence, strip only that outer fence.
func qmxCleanRewritePayload(_ raw: String) -> String {
    let trimmed = qmxCleanAssistantText(raw)
    let lines = trimmed.components(separatedBy: "\n")
    guard lines.count >= 3,
          lines.first?.trimmingCharacters(in: .whitespaces).hasPrefix("```") == true,
          lines.last?.trimmingCharacters(in: .whitespaces) == "```"
    else { return trimmed }
    return lines
        .dropFirst()
        .dropLast()
        .joined(separator: "\n")
        .trimmingCharacters(in: .whitespacesAndNewlines)
}
