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

struct QuickEntryLaunchPayload: Sendable {
    let prefillText: String
    let linkedLiveDoc: LinkedLiveDocContext?

    init(prefillText: String, linkedLiveDoc: LinkedLiveDocContext? = nil) {
        self.prefillText = prefillText
        self.linkedLiveDoc = linkedLiveDoc
    }
}

@MainActor
final class QuickEntryInputState: ObservableObject {
    @Published var text: String = ""
    @Published var includeScreen: Bool = false
    @Published var stagedAttachments: [StagedAttachment] = []
    @Published var uploadingNames: [String] = []
    @Published var capturedSelection: CapturedSelectionContext? = nil
    @Published var linkedLiveDoc: LinkedLiveDocContext? = nil
    @Published var sourceContext: TurnSourceContext? = nil
    @Published var ghostWriteTurnId: String? = nil
    @Published var activeTurnMode: TurnMode? = nil
    @Published var activeSourceText: String? = nil
    @Published var activeSourceAt: Date? = nil
    @Published var focusRequestToken: UUID = UUID()
    @Published var isExpanded: Bool = false
    @Published var forceExpanded: Bool = false
    @Published var isWorkspaceWingOpen: Bool = false
    @Published var auxiliaryTab: AuxiliaryWingTab = .workspace
    @Published var layoutToken: UUID = UUID()
}
