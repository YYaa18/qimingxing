import Foundation
import WebKit

struct SheetOpenRequest: Equatable, Sendable {
    let id: UUID
    let sheetPath: String
    let focusRowId: String
    let viewId: String

    init(sheetPath: String, focusRowId: String = "", viewId: String = "") {
        self.id = UUID()
        self.sheetPath = sheetPath
        self.focusRowId = focusRowId
        self.viewId = viewId
    }
}

/// Coordinates the offline `sheet_web` Smart Table surface with `BrainClient`.
@MainActor
final class LiveSheetSurfaceBridge: ObservableObject {
    @Published var pendingOpenRequest: SheetOpenRequest?
    @Published private(set) var activeSheetPath: String = ""
    @Published var toolbarState = SheetToolbarState()
    private(set) var lastInPlaceSyncedPath: String = ""
    private(set) var lastInPlaceSyncedRevision: String = ""

    private weak var webView: WKWebView?
    private var sheetReady = false
    private var outboundQueue: [[String: Any]] = []
    private var lastLoadPayload: [String: Any]?

    var onSendSurfaceContext: (([String: Any]) -> Void)?

    var hasAttachedWebView: Bool {
        webView != nil
    }

    func isAttached(to candidate: WKWebView) -> Bool {
        webView === candidate
    }

    func attach(webView: WKWebView) {
        if self.webView !== webView {
            self.webView = webView
            sheetReady = false
            outboundQueue.removeAll { ($0["type"] as? String) != "sheet.load" }
        }
    }

    func detach(webView: WKWebView) {
        if self.webView === webView {
            self.webView = nil
            sheetReady = false
            outboundQueue.removeAll()
        }
    }

    func markSheetReady(from sourceWebView: WKWebView? = nil) {
        if let sourceWebView, self.webView !== sourceWebView {
            return
        }
        guard self.webView != nil else { return }
        sheetReady = true
        var queued = outboundQueue
        outboundQueue.removeAll()
        let hasQueuedLoad = queued.contains { ($0["type"] as? String) == "sheet.load" }
        if !hasQueuedLoad,
           let lastLoad = lastLoadPayload,
           (lastLoad["sheet_path"] as? String) == activeSheetPath,
           !activeSheetPath.isEmpty {
            queued.insert(lastLoad, at: 0)
        }
        for message in queued {
            dispatchToWebView(message)
        }
    }

    func loadSheet(_ payload: [String: Any]) {
        if let path = payload["sheet_path"] as? String {
            activeSheetPath = path
        }
        lastInPlaceSyncedPath = ""
        lastInPlaceSyncedRevision = ""
        var message = payload
        message["type"] = "sheet.load"
        lastLoadPayload = message
        sendToSheet(message)
    }

    func syncRows(sheetPath: String, revision: String, rows: [[String: Any]]) {
        lastInPlaceSyncedPath = sheetPath
        lastInPlaceSyncedRevision = revision
        sendToSheet([
            "type": "sheet.sync_rows",
            "sheet_path": sheetPath,
            "revision": revision,
            "rows": rows,
        ])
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

    func setView(_ viewId: String) {
        guard !viewId.isEmpty else { return }
        sendToSheet([
            "type": "sheet.set_view",
            "view_id": viewId,
        ])
    }

    func sendToolbarAction(_ action: String, data: [String: Any] = [:]) {
        var message = data
        message["type"] = "sheet.toolbar_action"
        message["action"] = action
        sendToSheet(message)
    }

    func updateToolbarState(_ raw: [String: Any]) {
        var next = toolbarState
        if let kind = raw["kind"] as? String, !kind.isEmpty { next.kind = kind }
        if let vId = raw["active_view_id"] as? String { next.activeViewId = vId }
        if let vName = raw["active_view_name"] as? String, !vName.isEmpty { next.activeViewName = vName }
        if let rawViews = raw["views"] as? [[String: Any]] {
            let parsed = rawViews.compactMap { item -> SheetToolbarViewItem? in
                guard let id = item["view_id"] as? String, !id.isEmpty else { return nil }
                let name = (item["name"] as? String) ?? id
                return SheetToolbarViewItem(id: id, name: name)
            }
            if !parsed.isEmpty { next.views = parsed }
        }
        if let mode = raw["render_mode"] as? String, !mode.isEmpty { next.renderMode = mode }
        if let modeLabel = raw["render_mode_label"] as? String, !modeLabel.isEmpty { next.renderModeLabel = modeLabel }
        if let cols = raw["column_count"] as? Int { next.columnCount = cols }
        if let props = raw["proposal_count"] as? Int { next.proposalCount = props }
        if let scripts = raw["script_count"] as? Int { next.scriptCount = scripts }
        if let canUndo = raw["can_undo"] as? Bool { next.canUndo = canUndo }
        if let canRedo = raw["can_redo"] as? Bool { next.canRedo = canRedo }
        if let aiFilter = raw["ai_filter_active"] as? Bool { next.aiFilterActive = aiFilter }
        if let aiLabel = raw["ai_filter_label"] as? String { next.aiFilterLabel = aiLabel }
        if let ro = raw["read_only"] as? Bool { next.readOnly = ro }
        if let dirty = raw["dirty"] as? Bool { next.dirty = dirty }
        if let mergeLabel = raw["merge_label"] as? String, !mergeLabel.isEmpty { next.mergeLabel = mergeLabel }
        if let wbHL = raw["highlight_active"] as? Bool { next.wbHighlightActive = wbHL }
        if let wbHLLabel = raw["highlight_label"] as? String { next.wbHighlightLabel = wbHLLabel }
        if next != toolbarState {
            toolbarState = next
        }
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

    func sendAIDone(
        requestId: String,
        text: String,
        diffStaged: Bool,
        presentation: [String: Any]? = nil,
        revision: String = ""
    ) {
        var payload: [String: Any] = [
            "type": "sheet.ai_done",
            "request_id": requestId,
            "text": text,
            "diff_staged": diffStaged,
        ]
        if !revision.isEmpty {
            payload["revision"] = revision
        }
        if let presentation {
            payload["presentation"] = presentation
        }
        sendToSheet(payload)
    }

    func sendAIError(requestId: String, message: String) {
        sendToSheet([
            "type": "sheet.ai_error",
            "request_id": requestId,
            "message": message,
        ])
    }

    func toggleAIPanel() {
        sendToSheet(["type": "sheet.toggle_ai_panel"])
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

    func sendRowTaskResult(
        action: String,
        rowId: String,
        ok: Bool,
        message: String,
        bgTaskId: String = ""
    ) {
        sendToSheet([
            "type": "sheet.row_task_result",
            "action": action,
            "row_id": rowId,
            "ok": ok,
            "message": message,
            "bg_task_id": bgTaskId,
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
        if action.hasPrefix("sheet.") {
            return handleSheetAction(action, args: args)
        }
        if action.hasPrefix("workbook.") {
            return handleWorkbookAction(action, args: args)
        }
        return .failure(
            errorCode: "not_supported",
            message: "不支持的智能表动作：\(action)"
        )
    }

    private func handleWorkbookAction(
        _ action: String,
        args: [String: Any]
    ) -> SurfaceActionOutcome {
        switch action {
        case "workbook.highlight":
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开自由电子表格。")
            }
            var message = args
            message["type"] = "workbook.highlight"
            sendToSheet(message)
            return .success(
                status: "highlighted",
                data: ["sheet_path": .string(activeSheetPath)]
            )

        case "workbook.clear_highlight":
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开自由电子表格。")
            }
            sendToSheet(["type": "workbook.clear_highlight"])
            return .success(
                status: "cleared",
                data: ["sheet_path": .string(activeSheetPath)]
            )

        default:
            return .failure(
                errorCode: "not_supported",
                message: "不支持的自由表格动作：\(action)"
            )
        }
    }

    private func handleSheetAction(
        _ action: String,
        args: [String: Any]
    ) -> SurfaceActionOutcome {
        switch action {
        case "sheet.open":
            let sheetPath = ((args["sheet_path"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !sheetPath.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "sheet_path 不能为空。")
            }
            let focusRowId = ((args["focus_row_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let viewId = ((args["view_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            pendingOpenRequest = SheetOpenRequest(
                sheetPath: sheetPath,
                focusRowId: focusRowId,
                viewId: viewId
            )
            return .success(
                status: "opened",
                data: ["sheet_path": .string(sheetPath)]
            )

        case "sheet.reload":
            let requestedPath = ((args["sheet_path"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let sheetPath = requestedPath.isEmpty ? activeSheetPath : requestedPath
            guard !sheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前没有激活的智能表。")
            }
            let viewId = ((args["view_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            pendingOpenRequest = SheetOpenRequest(
                sheetPath: sheetPath,
                focusRowId: "",
                viewId: viewId
            )
            return .success(
                status: "reloaded",
                data: [
                    "sheet_path": .string(sheetPath),
                    "view_id": .string(viewId),
                ]
            )

        case "sheet.focus_row":
            let rowId = ((args["row_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !rowId.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "row_id 不能为空。")
            }
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            focusRow(rowId)
            return .success(
                status: "focused",
                data: ["row_id": .string(rowId)]
            )

        case "sheet.apply_filter":
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            var message = args
            message["type"] = "sheet.apply_filter"
            sendToSheet(message)
            return .success(
                status: "applied",
                data: ["sheet_path": .string(activeSheetPath)]
            )

        case "sheet.clear_filter":
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            sendToSheet(["type": "sheet.clear_filter"])
            return .success(
                status: "cleared",
                data: ["sheet_path": .string(activeSheetPath)]
            )

        case "sheet.set_view":
            let viewId = ((args["view_id"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !viewId.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "view_id 不能为空。")
            }
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            setView(viewId)
            return .success(
                status: "switched",
                data: ["sheet_path": .string(activeSheetPath), "view_id": .string(viewId)]
            )

        case "sheet.set_render_mode":
            let renderMode = ((args["render_mode"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !renderMode.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "render_mode 不能为空。")
            }
            guard webView != nil, sheetReady, !activeSheetPath.isEmpty else {
                return .failure(errorCode: "not_open", message: "当前未打开智能表格，请先打开目标表格。")
            }
            sendToSheet(["type": "sheet.set_render_mode", "render_mode": renderMode])
            return .success(
                status: "switched",
                data: ["sheet_path": .string(activeSheetPath), "render_mode": .string(renderMode)]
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
