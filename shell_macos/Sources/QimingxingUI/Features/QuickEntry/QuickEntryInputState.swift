import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers


enum AuxiliaryWingTab: String, CaseIterable, Identifiable {
    case workspace
    case media

    var id: String { rawValue }
    var label: String { self == .workspace ? "工作区" : "媒体" }
}

struct LinkedLiveDocContext: Equatable, Sendable {
    let path: String
    let title: String
    let revision: String
    let selectedText: String

    var summaryLabel: String {
        let displayTitle = title.isEmpty ? path : title
        if !selectedText.isEmpty {
            return "关联文档 · \(displayTitle)（已选 \(selectedText.count) 字）"
        }
        return "关联文档 · \(displayTitle)"
    }
}

struct QuickEntryContextRef: Identifiable, Equatable, Sendable {
    let kind: String
    let ref: String
    let title: String
    let subtitle: String
    let revision: String?
    let viewId: String?
    let mode: String

    var id: String { "\(kind):\(ref)" }
    var displayLabel: String { title.isEmpty ? ref : title }

    var badge: String {
        switch kind {
        case "live_sheet", "sheet": return "智能表"
        case "live_doc", "doc": return "文档"
        case "topic": return "主题库"
        case "journal": return "日记"
        case "source": return "来源库"
        case "recipe": return "配方"
        case "vein": return "脉络"
        case "vein_node": return "脉络节点"
        default: return kind
        }
    }

    var payload: [String: Any] {
        var result: [String: Any] = [
            "kind": kind,
            "ref": ref,
            "mode": mode,
        ]
        if let revision, !revision.isEmpty {
            result["revision"] = revision
        }
        if let viewId, !viewId.isEmpty {
            result["view_id"] = viewId
        }
        return result
    }
}

struct QuickEntryContextCandidate: Identifiable, Equatable, Sendable {
    let kind: String
    let ref: String
    let title: String
    let subtitle: String
    let revision: String?

    var id: String { "\(kind):\(ref)" }

    var asRef: QuickEntryContextRef {
        QuickEntryContextRef(
            kind: kind,
            ref: ref,
            title: title,
            subtitle: subtitle,
            revision: revision,
            viewId: nil,
            mode: "explicit"
        )
    }
}

struct QuickEntryLaunchPayload: Sendable {
    let prefillText: String
    let linkedLiveDoc: LinkedLiveDocContext?
    let workerTest: Bool
    let targetWorkerSlug: String?

    init(
        prefillText: String,
        linkedLiveDoc: LinkedLiveDocContext? = nil,
        workerTest: Bool = false,
        targetWorkerSlug: String? = nil
    ) {
        self.prefillText = prefillText
        self.linkedLiveDoc = linkedLiveDoc
        self.workerTest = workerTest
        self.targetWorkerSlug = targetWorkerSlug
    }
}

@MainActor
final class QuickEntryInputState: ObservableObject {
    @Published var text: String = ""
    @Published var stagedAttachments: [StagedAttachment] = []
    @Published var uploadingNames: [String] = []
    @Published var capturedSelection: CapturedSelectionContext? = nil
    @Published var linkedLiveDoc: LinkedLiveDocContext? = nil
    @Published var contextRefs: [QuickEntryContextRef] = []
    @Published var selectedSkillIDs: [String] = []
    @Published var targetWorkerSlug: String? = nil
    @Published var targetWorkerDisplayName: String? = nil
    @Published var insertedWorkerMention: String? = nil
    @Published var insertedWorkerMentionLength: Int? = nil
    @Published var suppressWorkerMentionFallback = false
    @Published var isWorkerTest = false
    @Published var suppressNextSourceCaptureOnce = false
    @Published var sourceContext: TurnSourceContext? = nil
    @Published var ghostWriteTurnId: String? = nil
    @Published var activeTurnMode: TurnMode? = nil
    @Published var activeSourceText: String? = nil
    @Published var activeSourceAt: Date? = nil
    @Published var focusRequestToken: UUID = UUID()
    @Published var isPaletteDrawerOpen: Bool = false
    @Published var isExpanded: Bool = false
    @Published var forceExpanded: Bool = false
    @Published var isWorkspaceWingOpen: Bool = false
    @Published var auxiliaryTab: AuxiliaryWingTab = .workspace
    @Published var layoutToken: UUID = UUID()

    var readyAttachmentCount: Int {
        stagedAttachments.count
    }

    var uploadingAttachmentCount: Int {
        uploadingNames.count
    }

    var isUploadingAttachments: Bool {
        !uploadingNames.isEmpty
    }

    var totalAttachedFileCount: Int {
        stagedAttachments.count + uploadingNames.count
    }

    var attachmentContextSummary: String {
        if uploadingAttachmentCount > 0 && readyAttachmentCount == 0 {
            return "正在上传 \(uploadingAttachmentCount) 个文件，上传完成后可发送"
        }
        if uploadingAttachmentCount > 0 && readyAttachmentCount > 0 {
            return "已就绪 \(readyAttachmentCount) 个 · 正在上传 \(uploadingAttachmentCount) 个"
        }
        if readyAttachmentCount > 0 {
            return "已附加本地文件上下文"
        }
        return ""
    }

    var attachmentButtonBadge: String {
        if uploadingAttachmentCount > 0 && readyAttachmentCount == 0 {
            return "正在上传 \(uploadingAttachmentCount) 个"
        }
        if uploadingAttachmentCount > 0 && readyAttachmentCount > 0 {
            return "\(readyAttachmentCount) 就绪 · \(uploadingAttachmentCount) 上传中"
        }
        return "\(readyAttachmentCount) 个文件"
    }

    var filesDrawerHeaderTitle: String {
        if uploadingAttachmentCount > 0 && readyAttachmentCount == 0 {
            return "正在上传 \(uploadingAttachmentCount) 个文件"
        }
        if uploadingAttachmentCount > 0 && readyAttachmentCount > 0 {
            return "已就绪 \(readyAttachmentCount) 个 · 正在上传 \(uploadingAttachmentCount) 个"
        }
        return "已附加 \(readyAttachmentCount) 个文件"
    }

    var showsInsertChip: Bool {
        activeTurnMode == .insert && sourceContext != nil
    }

    /// Single source of truth for whether the silent context strip is visible.
    /// Shared by `QuickEntryController.idleContentHeight` and `QuickEntryRootView`.
    var hasVisibleContextStrip: Bool {
        !contextRefs.isEmpty
            || !selectedSkillIDs.isEmpty
            || (targetWorkerSlug?.isEmpty == false)
            || linkedLiveDoc != nil
            || capturedSelection != nil
            || showsInsertChip
            || totalAttachedFileCount > 0
    }

    func resetForNewMessage() {
        text = ""
        stagedAttachments = []
        capturedSelection = nil
        linkedLiveDoc = nil
        contextRefs = []
        selectedSkillIDs = []
        targetWorkerSlug = nil
        targetWorkerDisplayName = nil
        insertedWorkerMention = nil
        insertedWorkerMentionLength = nil
        suppressWorkerMentionFallback = false
    }
}
