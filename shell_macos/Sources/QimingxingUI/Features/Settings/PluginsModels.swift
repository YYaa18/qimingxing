import Foundation
import Combine

/// JSON values accepted by the controlled plugin schema subset. Secret values
/// are never retained in these API models: they are replaced with `masked`.
enum PluginConfigValue: Equatable, Sendable, Hashable {
    case string(String)
    case integer(Int)
    case number(Double)
    case boolean(Bool)
    case object([String: PluginConfigValue])
    case array([PluginConfigValue])
    case null

    static let maskedSecret = "********"

    init?(json: Any) {
        switch json {
        case let value as String: self = .string(value)
        case let value as Bool: self = .boolean(value)
        case let value as Int: self = .integer(value)
        case let value as Double where value.isFinite: self = .number(value)
        case let value as [String: Any]:
            var result: [String: PluginConfigValue] = [:]
            for (key, child) in value {
                guard let parsed = PluginConfigValue(json: child) else { return nil }
                result[key] = parsed
            }
            self = .object(result)
        case let value as [Any]:
            var result: [PluginConfigValue] = []
            for child in value {
                guard let parsed = PluginConfigValue(json: child) else { return nil }
                result.append(parsed)
            }
            self = .array(result)
        case is NSNull: self = .null
        default: return nil
        }
    }

    var json: Any {
        switch self {
        case .string(let value): return value
        case .integer(let value): return value
        case .number(let value): return value
        case .boolean(let value): return value
        case .object(let value): return value.mapValues(\.json)
        case .array(let value): return value.map(\.json)
        case .null: return NSNull()
        }
    }

    var stringValue: String? {
        if case .string(let value) = self { return value }
        return nil
    }

    var boolValue: Bool? {
        if case .boolean(let value) = self { return value }
        return nil
    }

    var displayText: String {
        switch self {
        case .string(let value): return value
        case .integer(let value): return String(value)
        case .number(let value): return String(value)
        case .boolean(let value): return value ? "是" : "否"
        case .null: return "未设置"
        case .object, .array: return "结构化配置"
        }
    }
}

struct PluginSchemaField: Identifiable, Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case string
        case integer
        case number
        case boolean
        case enumeration([String])
        case unsupported
    }

    let name: String
    let path: String
    let title: String
    let description: String
    let kind: Kind
    let isRequired: Bool
    let isSecret: Bool
    let defaultValue: PluginConfigValue?
    let choices: [PluginConfigValue]
    let minLength: Int?
    let maxLength: Int?
    let minimum: Double?
    let maximum: Double?
    let exclusiveMinimum: Double?
    let exclusiveMaximum: Double?

    var id: String { path }

    var label: String { title.isEmpty ? name : title }

    /// Detects directory/path configuration fields so the macOS UI can offer a native directory picker.
    var isDirectoryPathField: Bool {
        guard case .string = kind, !isSecret else { return false }
        let combined = "\(name) \(title) \(description)".lowercased()
        let tokens = ["dir", "folder", "root_path", "search_path", "base_path", "allowed_path", "workspace_path", "目录", "文件夹"]
        return tokens.contains { combined.contains($0) }
    }
}

struct PluginConfigSchema: Equatable, Sendable {
    let fields: [PluginSchemaField]
    let hasUnsupportedFields: Bool

    init(json: [String: Any]) {
        let properties = json["properties"] as? [String: Any] ?? [:]
        let required = Set(json["required"] as? [String] ?? [])
        var fields: [PluginSchemaField] = []
        for key in properties.keys.sorted() {
            guard let raw = properties[key] as? [String: Any] else { continue }
            let type = raw["type"] as? String
            let isSecret = (raw["x-qmx-secret"] as? Bool) == true
            let choices = (raw["enum"] as? [Any] ?? []).compactMap(PluginConfigValue.init(json:))
            let kind: PluginSchemaField.Kind
            if isSecret && (type == nil || type == "string") {
                kind = .string
            } else if !choices.isEmpty && choices.allSatisfy({ $0.stringValue != nil }) {
                kind = .enumeration(choices.compactMap(\.stringValue))
            } else {
                switch type {
                case "string": kind = .string
                case "integer": kind = .integer
                case "number": kind = .number
                case "boolean": kind = .boolean
                default: kind = .unsupported
                }
            }
            fields.append(PluginSchemaField(
                name: key,
                path: key,
                title: raw["title"] as? String ?? "",
                description: raw["description"] as? String ?? "",
                kind: kind,
                isRequired: required.contains(key),
                isSecret: isSecret,
                defaultValue: raw["default"].flatMap(PluginConfigValue.init(json:)),
                choices: choices,
                minLength: raw["minLength"] as? Int,
                maxLength: raw["maxLength"] as? Int,
                minimum: (raw["minimum"] as? Double) ?? (raw["minimum"] as? Int).map(Double.init),
                maximum: (raw["maximum"] as? Double) ?? (raw["maximum"] as? Int).map(Double.init),
                exclusiveMinimum: (raw["exclusiveMinimum"] as? Double) ?? (raw["exclusiveMinimum"] as? Int).map(Double.init),
                exclusiveMaximum: (raw["exclusiveMaximum"] as? Double) ?? (raw["exclusiveMaximum"] as? Int).map(Double.init)
            ))
        }
        self.fields = fields
        self.hasUnsupportedFields = fields.contains { $0.kind == .unsupported }
    }

    func sanitizedConfig(_ config: [String: PluginConfigValue]) -> [String: PluginConfigValue] {
        var result = config
        for field in fields where field.isSecret {
            if let value = result[field.name] {
                result[field.name] = value == .null ? .null : .string(PluginConfigValue.maskedSecret)
            }
        }
        // Defense in depth: even an unknown nested secret or sentinel returned by
        // an older server must not reach views, logs, or previews.
        for key in result.keys {
            if let value = result[key] { result[key] = Self.redact(value) }
        }
        return result
    }

    private static func redact(_ value: PluginConfigValue) -> PluginConfigValue {
        switch value {
        case .string(let text):
            if text.hasPrefix("keychain:com.qimingxing.plugin-secret:") { return .string(PluginConfigValue.maskedSecret) }
            return .string(text)
        case .object(let object):
            return .object(object.mapValues(redact))
        case .array(let array):
            return .array(array.map(redact))
        default:
            return value
        }
    }
}

struct PluginContributesSummary: Equatable, Sendable {
    var tools: Int = 0
    var commands: Int = 0
    var skills: Int = 0
    var workers: Int = 0
    var connectors: Int = 0
    var hooks: Int = 0
    var cards: Int = 0

    static let empty = PluginContributesSummary()

    var badges: [String] {
        var items: [String] = []
        if tools > 0 { items.append("\(tools) 工具") }
        if commands > 0 { items.append("\(commands) 指令") }
        if skills > 0 { items.append("\(skills) 技能") }
        if workers > 0 { items.append("\(workers) 助手") }
        if connectors > 0 { items.append("\(connectors) 连接器") }
        if hooks > 0 { items.append("\(hooks) Hook") }
        if cards > 0 { items.append("\(cards) 卡片") }
        return items
    }

    static func parse(_ raw: [String: Any]?) -> PluginContributesSummary {
        guard let raw else { return .empty }
        return PluginContributesSummary(
            tools: (raw["tools"] as? Int) ?? 0,
            commands: (raw["commands"] as? Int) ?? 0,
            skills: (raw["skills"] as? Int) ?? 0,
            workers: (raw["workers"] as? Int) ?? 0,
            connectors: (raw["connectors"] as? Int) ?? 0,
            hooks: (raw["hooks"] as? Int) ?? 0,
            cards: (raw["cards"] as? Int) ?? 0
        )
    }
}

struct PluginListItem: Identifiable, Equatable, Sendable {
    let pluginId: String
    let name: String
    let title: String
    let summary: String
    let version: String
    let generation: String
    let generationHash: String
    let previousDigest: String?
    let trustTier: String
    let status: String
    let enabled: Bool
    let config: [String: PluginConfigValue]
    let configSchema: PluginConfigSchema
    let configEpoch: Int
    let revision: Int
    let permissions: [String: PluginConfigValue]
    let owner: String
    let hostVersion: String
    let error: String
    let cards: [String]
    let contributesSummary: PluginContributesSummary

    init(
        pluginId: String,
        name: String,
        title: String = "",
        summary: String = "",
        version: String,
        generation: String,
        generationHash: String,
        previousDigest: String?,
        trustTier: String,
        status: String,
        enabled: Bool,
        config: [String: PluginConfigValue],
        configSchema: PluginConfigSchema,
        configEpoch: Int,
        revision: Int,
        permissions: [String: PluginConfigValue],
        owner: String,
        hostVersion: String,
        error: String,
        cards: [String],
        contributesSummary: PluginContributesSummary = .empty
    ) {
        self.pluginId = pluginId
        self.name = name
        self.title = title
        self.summary = summary
        self.version = version
        self.generation = generation
        self.generationHash = generationHash
        self.previousDigest = previousDigest
        self.trustTier = trustTier
        self.status = status
        self.enabled = enabled
        self.config = config
        self.configSchema = configSchema
        self.configEpoch = configEpoch
        self.revision = revision
        self.permissions = permissions
        self.owner = owner
        self.hostVersion = hostVersion
        self.error = error
        self.cards = cards
        self.contributesSummary = contributesSummary
    }

    var id: String { pluginId }
    var displayName: String {
        if !title.isEmpty { return title }
        return name.isEmpty ? pluginId : name
    }
    var hasConfigurableFields: Bool { !configSchema.fields.isEmpty }
    var canRollback: Bool { previousDigest?.isEmpty == false }
    var isQuarantined: Bool { status == "quarantined" }
    var isDegraded: Bool { status == "degraded" }
    var isActive: Bool { status == "active" && enabled }

    var statusLabel: String {
        switch status {
        case "active": return enabled ? "运行中" : "已停用"
        case "degraded": return "已降级"
        case "quarantined": return "已隔离"
        case "disabled": return "已停用"
        case "inactive": return "未激活"
        default: return status.isEmpty ? "未知" : status
        }
    }

    var trustTierLabel: String {
        switch trustTier {
        case "declarative": return "T0 · 声明式"
        case "sandboxed": return "T1 · 沙箱"
        case "in_process_trusted": return "T2 · 进程内受信"
        default: return "未知信任等级"
        }
    }

    var purposeText: String {
        let trimmed = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed }
        if !contributesSummary.badges.isEmpty {
            return "提供 \(contributesSummary.badges.joined(separator: "、")) 能力"
        }
        return "本地扩展插件"
    }

    var primaryDirectoryField: PluginSchemaField? {
        configSchema.fields.first(where: \.isDirectoryPathField)
    }

    var configuredDirectoryPath: String? {
        if let field = primaryDirectoryField,
           let val = config[field.name]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines),
           !val.isEmpty {
            return val
        }
        for (key, value) in config {
            let lower = key.lowercased()
            if (lower.contains("dir") || lower.contains("folder") || lower.contains("path")),
               let str = value.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines),
               !str.isEmpty {
                return str
            }
        }
        return nil
    }

    var needsDirectoryConfiguration: Bool {
        primaryDirectoryField != nil && configuredDirectoryPath == nil
    }

    private func permissionStringValues(for keys: [String]) -> [String] {
        var result: [String] = []
        for key in keys {
            guard let val = permissions[key] else { continue }
            switch val {
            case .array(let items):
                for item in items {
                    let s = item.displayText.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !s.isEmpty, !result.contains(s) { result.append(s) }
                }
            case .string(let s):
                let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty, !result.contains(trimmed) { result.append(trimmed) }
            default:
                break
            }
        }
        return result
    }

    private static func prettyPath(_ raw: String) -> String {
        let home = NSHomeDirectory()
        return raw.hasPrefix(home) ? "~" + raw.dropFirst(home.count) : raw
    }

    var isFileSearchPlugin: Bool {
        let lower = "\(pluginId) \(name) \(title) \(summary)".lowercased()
        return lower.contains("fs_search") || lower.contains("file-search")
            || lower.contains("file_search") || lower.contains("文件检索") || lower.contains("文件搜索")
    }

    var needsPermissionReconfirmation: Bool {
        error.contains("历史授权记录缺失") || error.contains("重新确认")
    }

    /// Human-readable Chinese scope summary shown on the plugin card's first screen.
    var accessibleScopeSummary: String {
        if needsPermissionReconfirmation {
            return "历史授权记录缺失，请重新确认可访问范围"
        }
        var parts: [String] = []
        if let dir = configuredDirectoryPath {
            parts.append("已配置目录：\(Self.prettyPath(dir))")
        } else if primaryDirectoryField != nil {
            parts.append("尚未授权访问目录（请先选择目录）")
        }

        let readable = permissionStringValues(for: ["readable_paths", "fs_read"]).map(Self.prettyPath)
        if !readable.isEmpty {
            parts.append("可读目录：\(readable.joined(separator: "、"))")
        }
        let writable = permissionStringValues(for: ["writable_paths", "fs_write"]).map(Self.prettyPath)
        if !writable.isEmpty {
            parts.append("可写目录：\(writable.joined(separator: "、"))")
        }

        let domains = permissionStringValues(for: ["allowed_domains"])
        let allowNetwork = permissions["allow_network"]?.boolValue ?? false
        if !domains.isEmpty {
            parts.append("外联域名：\(domains.joined(separator: "、"))")
        } else if allowNetwork {
            parts.append("联网范围：允许外网访问")
        } else if let network = permissions["network"] {
            let text = network.displayText.trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty && text != "false" && text != "[]" {
                parts.append("联网范围：\(text)")
            }
        }

        let hostCaps = permissionStringValues(for: ["host_capabilities"])
        if !hostCaps.isEmpty {
            parts.append("宿主能力：\(hostCaps.joined(separator: "、"))")
        }

        if parts.isEmpty {
            return trustTier == "declarative"
                ? "仅本地只读声明能力，不访问系统目录或外网"
                : "仅在已授权范围内运行，未申请额外目录或联网权限"
        }
        return parts.joined(separator: " · ")
    }

    func usageExample(commands: [PluginCommandItem]) -> (display: String, prefill: String)? {
        let owned = commands.filter { !$0.core && $0.pluginId == pluginId }
        if let first = owned.first {
            let hint = first.inputHint.trimmingCharacters(in: .whitespacesAndNewlines)
            let display = hint.isEmpty ? first.invocationText : "\(first.invocationText) \(hint)"
            return (display: display, prefill: "\(first.invocationText) ")
        }
        if contributesSummary.tools > 0 || contributesSummary.skills > 0 || contributesSummary.connectors > 0 {
            let lower = "\(pluginId) \(name) \(title) \(summary)".lowercased()
            let isFileSearch = lower.contains("fs_search") || lower.contains("file-search")
                || lower.contains("file_search") || lower.contains("文件检索") || lower.contains("文件搜索")
            if isFileSearch {
                return (
                    display: "对话调用：用「\(displayName)」搜索指定目录中的文件",
                    prefill: "请使用「\(displayName)」帮我搜索目录中的文件："
                )
            }
            return (
                display: "对话调用：用「\(displayName)」处理当前任务",
                prefill: "请使用「\(displayName)」帮我"
            )
        }
        return nil
    }

    static func parse(_ raw: [String: Any]) -> PluginListItem? {
        guard let id = raw["plugin_id"] as? String, !id.isEmpty else { return nil }
        let schemaJSON = raw["config_schema"] as? [String: Any] ?? [:]
        let schema = PluginConfigSchema(json: schemaJSON)
        let config = (raw["config"] as? [String: Any] ?? [:]).compactMap { key, value in
            PluginConfigValue.init(json: value).map { (key, $0) }
        }.reduce(into: [String: PluginConfigValue]()) { $0[$1.0] = $1.1 }
        return PluginListItem(
            pluginId: id,
            name: raw["name"] as? String ?? id,
            title: raw["title"] as? String ?? "",
            summary: raw["summary"] as? String ?? "",
            version: raw["version"] as? String ?? "",
            generation: raw["generation"] as? String ?? "",
            generationHash: raw["generation_hash"] as? String ?? raw["digest"] as? String ?? "",
            previousDigest: raw["previous_digest"] as? String,
            trustTier: raw["trust_tier"] as? String ?? "unknown",
            status: raw["status"] as? String ?? "inactive",
            enabled: (raw["enabled"] as? Bool) ?? false,
            config: schema.sanitizedConfig(config),
            configSchema: schema,
            configEpoch: (raw["config_epoch"] as? Int) ?? 0,
            revision: (raw["revision"] as? Int) ?? 1,
            permissions: Dictionary(uniqueKeysWithValues: (raw["permissions"] as? [String: Any] ?? [:]).compactMap { key, value in
                PluginConfigValue.init(json: value).map { (key, $0) }
            }),
            owner: raw["owner"] as? String ?? "",
            hostVersion: raw["host_version"] as? String ?? "",
            error: BrainClient.redactedPluginMessage(raw["error"] as? String ?? ""),
            cards: raw["cards"] as? [String] ?? [],
            contributesSummary: PluginContributesSummary.parse(raw["contributes_summary"] as? [String: Any])
        )
    }
}

struct PluginStoreMetadata: Equatable, Sendable {
    let id: String
    let displayName: String
    let catalogRevision: String
    let publishedAt: String
    let fromCache: Bool
    let fetchedAt: String

    var displayTitle: String { displayName.isEmpty ? "在线商店" : displayName }
}

struct PluginStoreSource: Equatable, Sendable {
    let kind: String
    let package: String
    let version: String
    let repository: String
    let commit: String
    let path: String

    var upstreamLabel: String {
        if !package.isEmpty {
            return version.isEmpty ? package : "\(package) @ \(version)"
        }
        return [kind, version].filter { !$0.isEmpty }.joined(separator: " @ ")
    }
}

struct PluginStorePlugin: Identifiable, Equatable, Sendable {
    enum InstallAction: Equatable, Sendable {
        case install
        case update
        case installed
    }

    let pluginId: String
    let name: String
    let summary: String
    let version: String
    let category: String
    let tags: [String]
    let trustTier: String
    let compatibility: String
    let license: String
    let source: PluginStoreSource
    let engines: [String: String]
    let platforms: [String]
    let iconURL: String
    let archiveSize: Int
    let archiveSHA256: String
    let treeSHA256: String
    let installedVersion: String?
    let updateAvailable: Bool

    var id: String { pluginId }
    var displayName: String { name.isEmpty ? pluginId : name }

    var trustTierLabel: String {
        switch trustTier {
        case "declarative": return "T0 · 声明式"
        case "sandboxed": return "T1 · 沙箱"
        case "in_process_trusted": return "T2 · 进程内受信"
        case "unknown", "": return "信任等级未知"
        default: return trustTier
        }
    }

    var compatibilityLabel: String {
        compatibility.isEmpty ? "兼容性由服务端校验" : compatibility
    }

    var installAction: InstallAction {
        guard let installedVersion, !installedVersion.isEmpty else { return .install }
        return updateAvailable ? .update : .installed
    }

    var isInstalled: Bool { installAction == .installed }

    static func parse(_ raw: [String: Any]) -> PluginStorePlugin? {
        guard let id = raw["id"] as? String, !id.isEmpty else { return nil }
        let source = raw["source"] as? [String: Any] ?? [:]
        let installed = raw["installed_version"] as? String
        return PluginStorePlugin(
            pluginId: id,
            name: raw["name"] as? String ?? id,
            summary: raw["summary"] as? String ?? "",
            version: raw["version"] as? String ?? "",
            category: raw["category"] as? String ?? "",
            tags: raw["tags"] as? [String] ?? [],
            trustTier: raw["trust_tier"] as? String ?? "unknown",
            compatibility: PluginStorePlugin.compatibilityText(raw["compatibility"]),
            license: raw["license"] as? String ?? "",
            source: PluginStoreSource(
                kind: source["kind"] as? String ?? "",
                package: source["package"] as? String ?? "",
                version: source["version"] as? String ?? "",
                repository: source["repository"] as? String ?? "",
                commit: source["commit"] as? String ?? "",
                path: source["path"] as? String ?? ""
            ),
            engines: raw["engines"] as? [String: String] ?? [:],
            platforms: raw["platforms"] as? [String] ?? [],
            iconURL: raw["icon_url"] as? String ?? "",
            archiveSize: raw["archive_size"] as? Int ?? 0,
            archiveSHA256: raw["archive_sha256"] as? String ?? "",
            treeSHA256: raw["tree_sha256"] as? String ?? "",
            installedVersion: installed,
            updateAvailable: (raw["update_available"] as? Bool) ?? false
        )
    }

    private static func compatibilityText(_ value: Any?) -> String {
        switch value {
        case let text as String: return text
        case let values as [String]: return values.joined(separator: " · ")
        case let versions as [String: Any]:
            let qimingxing = versions["qimingxing"]
            if let text = qimingxing as? String { return "启明星 \(text)" }
            if let range = qimingxing as? [String: Any] {
                let minimum = range["min"] as? String ?? range["minimum"] as? String
                let maximum = range["max"] as? String ?? range["maximum"] as? String
                return [minimum.map { "≥ \($0)" }, maximum.map { "≤ \($0)" }]
                    .compactMap { $0 }.joined(separator: "，")
            }
            return versions.keys.sorted().map { "\($0) \(versions[$0] ?? "")" }.joined(separator: " · ")
        case is NSNull, nil: return ""
        default: return String(describing: value!)
        }
    }
}

struct PluginStoreCatalog: Equatable, Sendable {
    let store: PluginStoreMetadata
    let plugins: [PluginStorePlugin]

    static func parse(response: [String: Any]) -> PluginStoreCatalog? {
        guard response["status"] as? String == "ok",
              let store = response["store"] as? [String: Any],
              let rawPlugins = response["plugins"] as? [[String: Any]] else { return nil }
        let plugins = rawPlugins.compactMap(PluginStorePlugin.parse)
        guard plugins.count == rawPlugins.count else { return nil }
        return PluginStoreCatalog(
            store: PluginStoreMetadata(
                id: store["id"] as? String ?? "",
                displayName: store["display_name"] as? String ?? "",
                catalogRevision: PluginStoreCatalog.revisionText(store["catalog_revision"]),
                publishedAt: store["published_at"] as? String ?? "",
                fromCache: (store["from_cache"] as? Bool) ?? false,
                fetchedAt: store["fetched_at"] as? String ?? ""
            ),
            plugins: plugins.sorted {
                $0.displayName.localizedStandardCompare($1.displayName) == .orderedAscending
            }
        )
    }

    private static func revisionText(_ value: Any?) -> String {
        if let text = value as? String { return text }
        if let number = value as? Int { return String(number) }
        if let number = value as? Double { return String(Int(number)) }
        return ""
    }

    var availableUpdateCount: Int { plugins.filter { $0.installAction == .update }.count }

    /// A successful commit is authoritative for the installed plugin until the
    /// next catalog response; never leave a stale update button on screen.
    func reconcilingInstalledPlugin(_ plugin: PluginListItem) -> PluginStoreCatalog {
        guard plugins.contains(where: { $0.pluginId == plugin.pluginId }) else { return self }
        return PluginStoreCatalog(store: store, plugins: plugins.map { item in
            guard item.pluginId == plugin.pluginId else { return item }
            return PluginStorePlugin(
                pluginId: item.pluginId, name: item.name, summary: item.summary,
                version: item.version, category: item.category, tags: item.tags,
                trustTier: item.trustTier, compatibility: item.compatibility,
                license: item.license, source: item.source, engines: item.engines,
                platforms: item.platforms, iconURL: item.iconURL,
                archiveSize: item.archiveSize, archiveSHA256: item.archiveSHA256,
                treeSHA256: item.treeSHA256, installedVersion: plugin.version,
                updateAvailable: false
            )
        })
    }
}

@MainActor
final class PluginStoreCatalogModel: ObservableObject {
    enum Phase: Equatable, Sendable {
        case idle
        case loading
        case loaded
        case empty
        case offline(String)
        case error(String)
    }

    @Published private(set) var catalog: PluginStoreCatalog?
    @Published private(set) var phase: Phase = .idle

    var plugins: [PluginStorePlugin] { catalog?.plugins ?? [] }

    func beginLoading(allowCachedResults: Bool = true) {
        phase = allowCachedResults && catalog != nil ? .loaded : .loading
    }

    func receive(_ catalog: PluginStoreCatalog) {
        self.catalog = catalog
        phase = catalog.plugins.isEmpty ? .empty : .loaded
    }

    func fail(_ error: Error) {
        let message: String
        if let apiError = error as? PluginAPIError {
            message = apiError.statusCode == 0
                ? "无法连接在线商店。请检查网络与 Brain 服务后重试。"
                : apiError.message
        } else {
            message = "无法加载在线商店，请稍后重试。"
        }
        if let apiError = error as? PluginAPIError, apiError.statusCode == 0 {
            phase = .offline(message)
        } else {
            phase = .error(message)
        }
    }

    func didCommit(_ plugin: PluginListItem) {
        if let catalog { receive(catalog.reconcilingInstalledPlugin(plugin)) }
    }
}

extension PluginPreparation: Identifiable {
    var id: String { stagingId }
}

struct PluginPreparation: Equatable, Sendable {
    let stagingId: String
    let pluginId: String
    let digest: String
    let permissions: [String: PluginConfigValue]
    let hostVersion: String
    let owner: String
    let expiresAt: Double
    let challenge: String
    let trustTier: String

    var approvalPayload: [String: Any] {
        [
            "plugin_id": pluginId,
            "staging_id": stagingId,
            "pkg_sha256": digest,
            "trust_tier": trustTier,
            "permissions": permissions.mapValues(\.json),
            "host_version": hostVersion,
            "challenge": challenge,
            "expires_at": String(Int((expiresAt * 1000).rounded())),
        ]
    }

    static func parse(response: [String: Any], requestedTrustTier: String?) -> PluginPreparation? {
        guard let staging = response["staging"] as? [String: Any],
              let stagingId = staging["staging_id"] as? String,
              let pluginId = staging["plugin_id"] as? String,
              let digest = staging["pkg_sha256"] as? String,
              let challenge = response["challenge"] as? String,
              digest.count == 64 else { return nil }
        return PluginPreparation(
            stagingId: stagingId,
            pluginId: pluginId,
            digest: digest,
            permissions: Dictionary(uniqueKeysWithValues: (staging["permissions"] as? [String: Any] ?? [:]).compactMap { key, value in
                PluginConfigValue.init(json: value).map { (key, $0) }
            }),
            hostVersion: staging["host_version"] as? String ?? "",
            owner: staging["owner"] as? String ?? "",
            expiresAt: ((staging["expires_at"] as? Double)
                ?? (staging["expires_at"] as? Int).map(Double.init)
                ?? 0) / 1000,
            challenge: challenge,
            trustTier: staging["trust_tier"] as? String ?? requestedTrustTier ?? "unknown"
        )
    }
}

struct PluginConfigUpdate: Equatable, Sendable {
    let config: [String: PluginConfigValue]
    let secrets: [String: String]
    let clearSecrets: [String]

    var requestBody: [String: Any] {
        [
            "config": config.mapValues(\.json),
            "secrets": secrets,
            "clear_secrets": clearSecrets,
        ]
    }
}

enum PluginConfigFieldError: Equatable {
    case required
    case invalidNumber
    case outOfRange
    case invalidLength
    case invalidChoice
}

struct PluginAPIError: Error, Equatable, Sendable {
    let statusCode: Int
    let message: String

    var isConflict: Bool { statusCode == 409 }
    var isNotFound: Bool { statusCode == 404 }
}

/// Transient form state. It is intentionally not Codable, Sendable, logged, or
/// retained by API models. Plaintext exists only while the user is re-entering it.
@MainActor
final class PluginConfigFormDraft: ObservableObject {
    @Published var values: [String: PluginConfigValue]
    @Published var secretInputs: [String: String]
    @Published var clearSecrets: Set<String>
    @Published private(set) var storedSecrets: Set<String>
    @Published private(set) var errors: [String: PluginConfigFieldError]

    let plugin: PluginListItem

    init(plugin: PluginListItem) {
        self.plugin = plugin
        var values: [String: PluginConfigValue] = [:]
        var stored = Set<String>()
        for field in plugin.configSchema.fields {
            let current = plugin.config[field.name] ?? field.defaultValue
            if field.isSecret {
                if case .string(let value) = current, value == PluginConfigValue.maskedSecret {
                    stored.insert(field.name)
                }
            } else if let current {
                values[field.name] = current
            }
        }
        self.values = values
        self.storedSecrets = stored
        secretInputs = [:]
        clearSecrets = []
        errors = [:]
    }

    func setValue(_ field: PluginSchemaField, value: PluginConfigValue) {
        values[field.name] = value
        errors[field.name] = nil
    }

    func removeValue(_ field: PluginSchemaField) {
        values[field.name] = nil
        errors[field.name] = nil
    }

    func cancelSecretClear(_ field: PluginSchemaField) {
        clearSecrets.remove(field.name)
        if case .string(let value) = plugin.config[field.name], value == PluginConfigValue.maskedSecret {
            storedSecrets.insert(field.name)
        }
    }

    func setSecret(_ field: PluginSchemaField, input: String) {
        secretInputs[field.name] = input
        clearSecrets.remove(field.name)
        errors[field.name] = nil
    }

    func clearStoredSecret(_ field: PluginSchemaField) {
        secretInputs[field.name] = ""
        clearSecrets.insert(field.name)
        storedSecrets.remove(field.name)
        errors[field.name] = nil
    }

    var isDirty: Bool {
        let stored = plugin.config.filter { key, _ in
            plugin.configSchema.fields.contains { $0.name == key && !$0.isSecret }
        }
        return !secretInputs.values.filter { !$0.isEmpty }.isEmpty || !clearSecrets.isEmpty || values != stored
    }

    func validatedUpdate() -> PluginConfigUpdate? {
        errors = [:]
        for field in plugin.configSchema.fields {
            let error = validationError(field)
            errors[field.name] = error
            if error != nil { return nil }
        }
        var config: [String: PluginConfigValue] = [:]
        var secrets: [String: String] = [:]
        var cleared: [String] = []
        for field in plugin.configSchema.fields {
            if field.isSecret {
                let input = secretInputs[field.name] ?? ""
                if !input.isEmpty {
                    secrets[field.name] = input
                } else if clearSecrets.contains(field.name) {
                    cleared.append(field.name)
                }
            } else if let value = values[field.name] {
                config[field.name] = value
            }
        }
        return PluginConfigUpdate(config: config, secrets: secrets, clearSecrets: cleared.sorted())
    }

    private func validationError(_ field: PluginSchemaField) -> PluginConfigFieldError? {
        if field.isSecret {
            let input = secretInputs[field.name] ?? ""
            if !input.isEmpty && input == PluginConfigValue.maskedSecret { return .invalidChoice }
            if field.isRequired && input.isEmpty && !storedSecrets.contains(field.name) { return .required }
            return nil
        }
        guard let value = values[field.name] else {
            return field.isRequired ? .required : nil
        }
        switch field.kind {
        case .string:
            guard case .string(let text) = value else { return .invalidChoice }
            if let min = field.minLength, text.count < min { return .invalidLength }
            if let max = field.maxLength, text.count > max { return .invalidLength }
        case .integer:
            guard case .integer(let number) = value else { return .invalidNumber }
            return numericRangeError(Double(number), field: field)
        case .number:
            guard case .number(let number) = value else { return .invalidNumber }
            return numericRangeError(number, field: field)
        case .enumeration(let choices):
            guard case .string(let text) = value, choices.contains(text) else { return .invalidChoice }
        case .unsupported:
            return nil
        case .boolean:
            guard value.boolValue != nil else { return .invalidChoice }
        }
        return nil
    }

    private func numericRangeError(_ number: Double, field: PluginSchemaField) -> PluginConfigFieldError? {
        if let min = field.minimum, number < min { return .outOfRange }
        if let max = field.maximum, number > max { return .outOfRange }
        if let min = field.exclusiveMinimum, number <= min { return .outOfRange }
        if let max = field.exclusiveMaximum, number >= max { return .outOfRange }
        return nil
    }
}
