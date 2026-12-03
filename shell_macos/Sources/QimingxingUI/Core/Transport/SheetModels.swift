import Foundation

/// Lightweight row shown in the Workspace sheet list.
struct SheetSummary: Identifiable, Equatable, Sendable {
    let path: String
    let title: String
    let revision: String
    let rowCount: Int
    let columnCount: Int

    var id: String { path }
}
