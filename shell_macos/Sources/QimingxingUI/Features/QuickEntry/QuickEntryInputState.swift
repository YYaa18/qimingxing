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

@MainActor
final class QuickEntryInputState: ObservableObject {
    @Published var text: String = ""
    @Published var includeScreen: Bool = false
    @Published var stagedAttachments: [StagedAttachment] = []
    @Published var uploadingNames: [String] = []
    @Published var capturedSelection: CapturedSelectionContext? = nil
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
