import Foundation
import WebKit

struct SheetOpenRequest: Equatable, Sendable {
    let id: UUID
    let sheetPath: String
    let focusRowId: String

    init(sheetPath: String, focusRowId: String = "") {
        self.id = UUID()
        self.sheetPath = sheetPath
        self.focusRowId = focusRowId
    }
}

/// Coordinates the offline `sheet_web` Smart Table surface with `BrainClient`.
@MainActor
final class LiveSheetSurfaceBridge: ObservableObject {
    @Published var pendingOpenRequest: SheetOpenRequest?
    @Published private(set) var activeSheetPath: String = ""

    private weak var webView: WKWebView?
    private var sheetReady = false
    private var outboundQueue: [[String: Any]] = []

    var onSendSurfaceContext: (([String: Any]) -> Void)?

    func attach(webView: WKWebView) {
        if self.webView !== webView {
            self.webView = webView
            sheetReady = false
        }
    }

    func detach(webView: WKWebView) {
        if self.webView === webView {
            self.webView = nil
            sheetReady = false
            outboundQueue.removeAll()
        }
    }

    func markSheetReady() {
        sheetReady = true
        let queued = outboundQueue
        outboundQueue.removeAll()
        for message in queued {
            dispatchToWebView(message)
        }
    }

    func loadSheet(_ payload: [String: Any]) {
        if let path = payload["sheet_path"] as? String {
            activeSheetPath = path
        }
        var message = payload
        message["type"] = "sheet.load"
        sendToSheet(message)
    }

    func setTheme(_ theme: String) {
        sendToSheet([
            "type": "sheet.set_theme",
            "theme": theme,
        ])
    }

    func focusRow(_ rowId: String) {
        guard !rowId.isEmpty else { return }
        sendToSheet([
            "type": "sheet.focus_row",
            "row_id": rowId,
        ])
    }

    func setReadOnly(_ readOnly: Bool) {
        sendToSheet([
            "type": "sheet.set_read_only",
            "read_only": readOnly,
        ])
    }

    func sendProposals(_ items: [[String: Any]]) {
        sendToSheet([
            "type": "sheet.proposals",
            "proposals": items,
        ])
    }

    func sendProposalResult(proposalId: String, ok: Bool, message: String) {
        sendToSheet([
            "type": "sheet.proposal_result",
            "proposal_id": proposalId,
            "ok": ok,
            "message": message,
        ])
    }

    func sendScripts(_ payload: [String: Any]) {
        var message = payload
        message["type"] = "sheet.scripts"
        sendToSheet(message)
    }

    func sendScriptResult(_ payload: [String: Any]) {
        var message = payload
        message["type"] = "sheet.script_result"
        sendToSheet(message)
    }

    func sendAIMeta(
        requestId: String,
        factsCount: Int,
        memoriesCount: Int,
        wikiCount: Int,
        toolsEnabled: Bool
    ) {
        sendToSheet([
            "type": "sheet.ai_meta",
            "request_id": requestId,
            "facts_count": factsCount,
            "memories_count": memoriesCount,
            "wiki_count": wikiCount,
            "tools_enabled": toolsEnabled,
        ])
    }

    func sendAIStatus(requestId: String, status: String, tool: String, label: String) {
        sendToSheet([
            "type": "sheet.ai_status",
            "request_id": requestId,
            "status": status,
            "tool": tool,
            "label": label,
        ])
    }

    func sendAIChunk(requestId: String, text: String) {
        sendToSheet([
            "type": "sheet.ai_chunk",
            "request_id": requestId,
            "text": text,
        ])
    }

    func sendAIDone(requestId: String, text: String, diffStaged: Bool) {
        sendToSheet([
            "type": "sheet.ai_done",
            "request_id": requestId,
            "text": text,
            "diff_staged": diffStaged,
        ])
    }

    func sendAIError(requestId: String, message: String) {
        sendToSheet([
            "type": "sheet.ai_error",
            "request_id": requestId,
            "message": message,
        ])
    }

    func sendSaveResult(ok: Bool, message: String, revision: String) {
        sendToSheet([
            "type": "sheet.save_result",
            "ok": ok,
            "message": message,
            "revision": revision,
        ])
    }

    func sendAIFillResult(
        ok: Bool,
        message: String,
        proposalId: String,
        filled: Int
    ) {
        sendToSheet([
            "type": "sheet.ai_fill_result",
            "ok": ok,
            "message": message,
            "proposal_id": proposalId,
            "filled": filled,
        ])
    }

    func sendAttachmentPicked(
        ok: Bool,
        message: String,
        rowId: String,
        columnId: String,
        asset: [String: Any]?
    ) {
        sendToSheet([
            "type": "sheet.attachment_picked",
            "ok": ok,
            "message": message,
            "row_id": rowId,
            "column_id": columnId,
            "asset": asset as Any? ?? NSNull(),
        ])
    }

    func sendAttachmentResult(ok: Bool, message: String) {
        sendToSheet([
            "type": "sheet.attachment_result",
            "ok": ok,
            "message": message,
        ])
    }

    func sendContextChanged(_ raw: [String: Any]) {
        if let sheetPath = raw["sheet_path"] as? String {
            activeSheetPath = sheetPath
        }
        var payload = raw
        payload["surface_id"] = "workspace_live_sheet"
        payload["surface_type"] = "live_sheet"
        payload["active"] = true
        payload.removeValue(forKey: "type")
        onSendSurfaceContext?(payload)
    }

    func sendClearContext() {
        activeSheetPath = ""
        outboundQueue.removeAll()
        onSendSurfaceContext?([
            "surface_id": "workspace_live_sheet",
            "surface_type": "live_sheet",
            "active": false,
            "sheet_path": "",
        ])
    }

    func handleSurfaceAction(
        action: String,
        args: [String: Any],
        timeoutMs: Int
    ) async -> SurfaceActionOutcome {
        _ = timeoutMs
        switch action {
        case "sheet.open":
            let sheetPath = ((args["sheet_path"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !sheetPath.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "sheet_path 不能为空。")
            }
            let focusRowId = ((args["focus_row_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            pendingOpenRequest = SheetOpenRequest(
                sheetPath: sheetPath,
                focusRowId: focusRowId
            )
            return .success(
                status: "opened",
                data: ["sheet_path": .string(sheetPath)]
            )

        case "sheet.focus_row":
            let rowId = ((args["row_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !rowId.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "row_id 不能为空。")
            }
            guard webView != nil, sheetReady else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            guard !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前没有激活的智能表。")
            }
            focusRow(rowId)
            return .success(
                status: "focused",
                data: ["row_id": .string(rowId)]
            )

        case "sheet.propose_diff":
            return .failure(
                errorCode: "not_supported",
                message: "智能表提案由 sheet_propose_diff 工具进入提案队列；surface action 写回尚未启用。"
            )

        default:
            return .failure(
                errorCode: "not_supported",
                message: "不支持的智能表动作：\(action)"
            )
        }
    }

    private func sendToSheet(_ message: [String: Any]) {
        if sheetReady && webView != nil {
            dispatchToWebView(message)
        } else {
            // Keep only the latest sheet.load to avoid flashing stale tables.
            if (message["type"] as? String) == "sheet.load" {
                outboundQueue.removeAll { ($0["type"] as? String) == "sheet.load" }
            }
            outboundQueue.append(message)
        }
    }

    private func dispatchToWebView(_ message: [String: Any]) {
        guard let webView,
              let data = try? JSONSerialization.data(withJSONObject: message),
              let json = String(data: data, encoding: .utf8)
        else { return }
        let js = "window.QMXSheet && window.QMXSheet.receive(\(json));"
        webView.evaluateJavaScript(js, completionHandler: nil)
    }
}
