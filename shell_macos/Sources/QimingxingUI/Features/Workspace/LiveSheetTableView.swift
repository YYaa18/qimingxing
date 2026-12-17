import AppKit
import SwiftUI
import WebKit

/// Resolves the bundled offline `sheet_web` single-file Smart Table HTML.
enum LiveSheetTableResources {
    static func indexHTMLURL() -> URL? {
        if let mainURL = Bundle.main.url(
            forResource: "index",
            withExtension: "html",
            subdirectory: "LiveSheetTable"
        ) {
            return mainURL
        }
        if let modURL = Bundle.module.url(
            forResource: "index",
            withExtension: "html",
            subdirectory: "LiveSheetTable"
        ) {
            return modURL
        }
        return nil
    }
}

typealias SheetSaveOpsHandler = @MainActor (
    _ sheetPath: String,
    _ baseRevision: String,
    _ ops: [[String: Any]]
) async -> (ok: Bool, message: String, revision: String)

typealias SheetSaveTableHandler = @MainActor (
    _ sheetPath: String,
    _ baseRevision: String,
    _ table: [String: Any]
) async -> (ok: Bool, message: String, revision: String)

typealias SheetAIFillHandler = @MainActor (
    _ sheetPath: String,
    _ baseRevision: String,
    _ columnId: String,
    _ rowIds: [String],
    _ limit: Int
) async -> (ok: Bool, message: String, proposalId: String, filled: Int)

typealias SheetApproveScriptHandler = @MainActor (
    _ sheetPath: String,
    _ scriptId: String,
    _ recipeSlug: String
) async -> (ok: Bool, message: String)

typealias SheetSaveScriptHandler = @MainActor (
    _ sheetPath: String,
    _ scriptId: String,
    _ name: String,
    _ code: String,
    _ description: String,
    _ expectedColumns: [String]
) async -> (ok: Bool, message: String)

typealias SheetDeleteScriptHandler = @MainActor (
    _ sheetPath: String,
    _ scriptId: String,
    _ recipeSlug: String
) async -> (ok: Bool, message: String)

typealias SheetUploadAttachmentHandler = @MainActor (
    _ fileURL: URL,
    _ sheetPath: String
) async -> (ok: Bool, message: String, asset: [String: Any]?)

typealias SheetDownloadAttachmentHandler = @MainActor (
    _ assetId: String
) async -> (ok: Bool, message: String, data: Data)

typealias SheetAskAIHandler = @MainActor (
    _ requestId: String,
    _ sheetPath: String,
    _ baseRevision: String,
    _ prompt: String,
    _ selection: [String: Any],
    _ dataScope: [String: Any],
    _ activeView: String,
    _ history: [[String: String]]
) async -> Void

/// Workspace main-stage wrapper that injects the current SwiftUI color scheme.
struct WorkspaceSmartTablePane: View {
    let payload: [String: Any]
    let bridge: LiveSheetSurfaceBridge
    let onFetchProposals: @MainActor (String) async -> [[String: Any]]
    let onApplyProposal: @MainActor (String) async -> (Bool, String)
    let onRejectProposal: @MainActor (String) async -> (Bool, String)
    let onFetchScripts: @MainActor (String) async -> [String: Any]
    let onRunScript: @MainActor (String, String, String, String, [String: Any]) async -> [String: Any]
    let onPromoteScript: @MainActor (String, String, String, [String]) async -> (Bool, String)
    let onAskAI: SheetAskAIHandler
    let onSaveOps: SheetSaveOpsHandler
    let onAIFill: SheetAIFillHandler
    let onApproveScript: SheetApproveScriptHandler
    let onSaveScript: SheetSaveScriptHandler
    let onDeleteScript: SheetDeleteScriptHandler
    let onUploadAttachment: SheetUploadAttachmentHandler
    let onDownloadAttachment: SheetDownloadAttachmentHandler
    let onProposalApplied: @MainActor () -> Void
    var onSaveTable: SheetSaveTableHandler? = nil
    var onOpenAIDrawer: (@MainActor (_ prefillPrompt: String?, _ toggle: Bool) -> Void)? = nil
    var onOpenDoc: (@MainActor (_ docPath: String, _ title: String) -> Void)? = nil
    var onConvertMode: (@MainActor (_ direction: String, _ sourcePath: String, _ sheet: String, _ range: String) -> Void)? = nil
    var onRunRowTask: (@MainActor (_ sheetPath: String, _ rowId: String) -> Void)? = nil
    var onCancelRowTask: (@MainActor (_ sheetPath: String, _ rowId: String) -> Void)? = nil

    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        if QMXTheme.isHeadlessDump || LiveSheetTableResources.indexHTMLURL() == nil {
            sheetFallback
        } else {
            LiveSheetWebViewRepresentable(
                payload: payload,
                theme: colorScheme == .dark ? "dark" : "light",
                bridge: bridge,
                onFetchProposals: onFetchProposals,
                onApplyProposal: onApplyProposal,
                onRejectProposal: onRejectProposal,
                onFetchScripts: onFetchScripts,
                onRunScript: onRunScript,
                onPromoteScript: onPromoteScript,
                onAskAI: onAskAI,
                onSaveOps: onSaveOps,
                onAIFill: onAIFill,
                onApproveScript: onApproveScript,
                onSaveScript: onSaveScript,
                onDeleteScript: onDeleteScript,
                onUploadAttachment: onUploadAttachment,
                onDownloadAttachment: onDownloadAttachment,
                onProposalApplied: onProposalApplied,
                onSaveTable: onSaveTable,
                onOpenAIDrawer: onOpenAIDrawer,
                onOpenDoc: onOpenDoc,
                onConvertMode: onConvertMode,
                onRunRowTask: onRunRowTask,
                onCancelRowTask: onCancelRowTask
            )
        }
    }

    private var sheetFallback: some View {
        let title = (payload["title"] as? String) ?? "智能表"
        let rows = (payload["rows"] as? [[String: Any]])?.count ?? 0
        let columns = ((payload["schema"] as? [String: Any])?["columns"] as? [[String: Any]])?.count ?? 0
        return VStack(alignment: .leading, spacing: 12) {
            Text(title)
                .font(.system(size: 24, weight: .bold))
                .foregroundStyle(QMXTheme.textPrimary)
            Text("\(rows) 行 · \(columns) 列")
                .font(.system(size: 13, design: .monospaced))
                .foregroundStyle(QMXTheme.textTertiary)
            Text("智能表 WebView 资源不可用，已回退为静态摘要。")
                .font(.system(size: 14))
                .foregroundStyle(QMXTheme.textSecondary)
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(QMXTheme.surface)
    }
}

private final class SheetScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?

    init(target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(
        _ userContentController: WKUserContentController,
        didReceive message: WKScriptMessage
    ) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

private struct LiveSheetWebViewRepresentable: NSViewRepresentable {
    let payload: [String: Any]
    let theme: String
    let bridge: LiveSheetSurfaceBridge
    let onFetchProposals: @MainActor (String) async -> [[String: Any]]
    let onApplyProposal: @MainActor (String) async -> (Bool, String)
    let onRejectProposal: @MainActor (String) async -> (Bool, String)
    let onFetchScripts: @MainActor (String) async -> [String: Any]
    let onRunScript: @MainActor (String, String, String, String, [String: Any]) async -> [String: Any]
    let onPromoteScript: @MainActor (String, String, String, [String]) async -> (Bool, String)
    let onAskAI: SheetAskAIHandler
    let onSaveOps: SheetSaveOpsHandler
    let onAIFill: SheetAIFillHandler
    let onApproveScript: SheetApproveScriptHandler
    let onSaveScript: SheetSaveScriptHandler
    let onDeleteScript: SheetDeleteScriptHandler
    let onUploadAttachment: SheetUploadAttachmentHandler
    let onDownloadAttachment: SheetDownloadAttachmentHandler
    let onProposalApplied: @MainActor () -> Void
    let onSaveTable: SheetSaveTableHandler?
    let onOpenAIDrawer: (@MainActor (_ prefillPrompt: String?, _ toggle: Bool) -> Void)?
    let onOpenDoc: (@MainActor (_ docPath: String, _ title: String) -> Void)?
    let onConvertMode: (@MainActor (_ direction: String, _ sourcePath: String, _ sheet: String, _ range: String) -> Void)?
    let onRunRowTask: (@MainActor (_ sheetPath: String, _ rowId: String) -> Void)?
    let onCancelRowTask: (@MainActor (_ sheetPath: String, _ rowId: String) -> Void)?

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeNSView(context: Context) -> WKWebView {
        let controller = WKUserContentController()
        controller.add(
            SheetScriptMessageHandler(target: context.coordinator),
            name: "qmxSheet"
        )

        let config = WKWebViewConfiguration()
        config.userContentController = controller
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.setValue(false, forKey: "drawsBackground")
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        context.coordinator.webView = webView

        bridge.attach(webView: webView)

        if let htmlURL = LiveSheetTableResources.indexHTMLURL() {
            webView.loadFileURL(
                htmlURL,
                allowingReadAccessTo: htmlURL.deletingLastPathComponent()
            )
        }
        context.coordinator.syncSheetIfNeeded(payload: payload, theme: theme)
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        guard !context.coordinator.isDismantled else { return }
        context.coordinator.parent = self
        if !bridge.hasAttachedWebView {
            bridge.attach(webView: webView)
        }
        guard bridge.isAttached(to: webView) else { return }
        context.coordinator.syncSheetIfNeeded(payload: payload, theme: theme)
    }

    static func dismantleNSView(_ webView: WKWebView, coordinator: Coordinator) {
        coordinator.isDismantled = true
        coordinator.aiAssistTask?.cancel()
        coordinator.aiAssistTask = nil
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "qmxSheet")
        coordinator.parent.bridge.detach(webView: webView)
    }

    @MainActor
    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate {
        var parent: LiveSheetWebViewRepresentable
        weak var webView: WKWebView?
        var isDismantled = false

        private var loadedPath = ""
        private var loadedRevision = ""
        private var appliedTheme = ""
        var aiAssistTask: Task<Void, Never>? = nil
        private var activeAIRequestId = ""

        init(parent: LiveSheetWebViewRepresentable) {
            self.parent = parent
        }

        func syncSheetIfNeeded(payload: [String: Any], theme: String) {
            guard !isDismantled, let webView, parent.bridge.isAttached(to: webView) else { return }
            let path = (payload["sheet_path"] as? String) ?? ""
            let revision = (payload["revision"] as? String) ?? ""
            if path == loadedPath,
               !revision.isEmpty,
               revision != loadedRevision,
               parent.bridge.lastInPlaceSyncedPath == path,
               parent.bridge.lastInPlaceSyncedRevision == revision {
                loadedRevision = revision
                if theme != appliedTheme {
                    appliedTheme = theme
                    parent.bridge.setTheme(theme)
                }
                return
            }
            if path != loadedPath || revision != loadedRevision {
                loadedPath = path
                loadedRevision = revision
                appliedTheme = theme
                var themedPayload = payload
                themedPayload["theme"] = theme
                parent.bridge.loadSheet(themedPayload)
                requestProposals()
                requestScripts()
            } else if theme != appliedTheme {
                appliedTheme = theme
                parent.bridge.setTheme(theme)
            }
        }

        private func requestProposals() {
            let path = (parent.payload["sheet_path"] as? String) ?? ""
            guard !path.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                let items = await self.parent.onFetchProposals(path)
                self.parent.bridge.sendProposals(items)
            }
        }

        private func requestScripts() {
            let path = (parent.payload["sheet_path"] as? String) ?? ""
            guard !path.isEmpty else { return }
            Task { @MainActor [weak self] in
                guard let self else { return }
                let payload = await self.parent.onFetchScripts(path)
                self.parent.bridge.sendScripts(payload)
            }
        }

        func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            guard !isDismantled,
                  message.name == "qmxSheet",
                  let dict = message.body as? [String: Any],
                  let type = dict["type"] as? String
            else { return }

            switch type {
            case "sheet.ready":
                guard let webView else { return }
                parent.bridge.markSheetReady(from: webView)
                requestProposals()
                requestScripts()
            case "sheet.context_changed":
                parent.bridge.sendContextChanged(dict)
            case "sheet.toolbar_state":
                parent.bridge.updateToolbarState(dict)
            case "sheet.open_ai_drawer":
                if (dict["handled_locally"] as? Bool) == true {
                    return
                }
                let prefill = (dict["prompt"] as? String)?
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let toggle = (dict["toggle"] as? Bool) ?? false
                parent.onOpenAIDrawer?(prefill?.isEmpty == false ? prefill : nil, toggle)
            case "sheet.open_doc":
                let docPath = ((dict["doc_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let title = ((dict["title"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !docPath.isEmpty else { return }
                parent.onOpenDoc?(docPath, title)
            case "sheet.convert_mode":
                let direction = ((dict["direction"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let sourcePath = ((dict["source_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let sheet = ((dict["sheet"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let range = ((dict["range"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !direction.isEmpty, !sourcePath.isEmpty else { return }
                parent.onConvertMode?(direction, sourcePath, sheet, range)
            case "sheet.run_row_task":
                let path = ((dict["sheet_path"] as? String) ?? (parent.payload["sheet_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let rowId = ((dict["row_id"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !path.isEmpty, !rowId.isEmpty else { return }
                parent.onRunRowTask?(path, rowId)
            case "sheet.cancel_row_task":
                let path = ((dict["sheet_path"] as? String) ?? (parent.payload["sheet_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let rowId = ((dict["row_id"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !path.isEmpty, !rowId.isEmpty else { return }
                parent.onCancelRowTask?(path, rowId)
            case "sheet.cancel_ai":
                let cancelReqId = (dict["request_id"] as? String) ?? ""
                if cancelReqId.isEmpty || cancelReqId == activeAIRequestId {
                    aiAssistTask?.cancel()
                    aiAssistTask = nil
                    activeAIRequestId = ""
                }
            case "sheet.ask_ai":
                let requestId = (dict["request_id"] as? String) ?? ""
                let prompt = ((dict["prompt"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let path = ((dict["sheet_path"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)).flatMap { $0.isEmpty ? nil : $0 }
                    ?? (parent.payload["sheet_path"] as? String) ?? ""
                let revision = ((dict["base_revision"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)).flatMap { $0.isEmpty ? nil : $0 }
                    ?? (parent.payload["revision"] as? String) ?? ""
                let selection = (dict["selection"] as? [String: Any]) ?? [:]
                let dataScope = (dict["data_scope"] as? [String: Any]) ?? [:]
                let activeView = (dict["active_view"] as? String) ?? ""
                let rawHistory = (dict["history"] as? [[String: Any]]) ?? []
                let history: [[String: String]] = rawHistory.compactMap { entry in
                    guard let role = entry["role"] as? String,
                          let content = entry["content"] as? String,
                          role == "user" || role == "assistant",
                          !content.isEmpty
                    else { return nil }
                    return ["role": role, "content": content]
                }
                guard !requestId.isEmpty, !prompt.isEmpty, !path.isEmpty else { return }
                aiAssistTask?.cancel()
                activeAIRequestId = requestId
                aiAssistTask = Task { @MainActor [weak self] in
                    guard let self else { return }
                    await self.parent.onAskAI(
                        requestId,
                        path,
                        revision,
                        prompt,
                        selection,
                        dataScope,
                        activeView,
                        history
                    )
                    if self.activeAIRequestId == requestId {
                        self.aiAssistTask = nil
                        self.activeAIRequestId = ""
                    }
                }
            case "sheet.refresh_proposals":
                requestProposals()
            case "sheet.save":
                let path = ((dict["sheet_path"] as? String) ?? (parent.payload["sheet_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let revision = (dict["base_revision"] as? String)
                    ?? (parent.payload["revision"] as? String)
                    ?? ""
                let tablePayload = (dict["table"] as? [String: Any])
                    ?? (dict["workbook"] as? [String: Any])
                guard !path.isEmpty, let tablePayload, let onSaveTable = parent.onSaveTable else {
                    parent.bridge.sendSaveResult(
                        ok: false,
                        message: "无法保存工作簿内容。",
                        revision: revision
                    )
                    return
                }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await onSaveTable(path, revision, tablePayload)
                    if result.ok, !result.revision.isEmpty, self.loadedPath == path {
                        self.loadedRevision = result.revision
                    }
                    self.parent.bridge.sendSaveResult(
                        ok: result.ok,
                        message: result.message,
                        revision: result.revision
                    )
                }
            case "sheet.save_ops":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let revision = (dict["base_revision"] as? String)
                    ?? (parent.payload["revision"] as? String)
                    ?? ""
                let ops = (dict["ops"] as? [[String: Any]]) ?? []
                guard !path.isEmpty, !ops.isEmpty else {
                    parent.bridge.sendSaveResult(
                        ok: false,
                        message: "没有可保存的修改。",
                        revision: revision
                    )
                    return
                }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onSaveOps(path, revision, ops)
                    self.parent.bridge.sendSaveResult(
                        ok: result.ok,
                        message: result.message,
                        revision: result.revision
                    )
                }
            case "sheet.ai_fill":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let revision = (dict["base_revision"] as? String)
                    ?? (parent.payload["revision"] as? String)
                    ?? ""
                let columnId = (dict["column_id"] as? String) ?? ""
                let rowIds = (dict["row_ids"] as? [String]) ?? []
                let limit = (dict["limit"] as? Int) ?? 20
                guard !path.isEmpty, !columnId.isEmpty else {
                    parent.bridge.sendAIFillResult(
                        ok: false,
                        message: "缺少表格或列信息。",
                        proposalId: "",
                        filled: 0
                    )
                    return
                }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onAIFill(
                        path,
                        revision,
                        columnId,
                        rowIds,
                        limit
                    )
                    self.parent.bridge.sendAIFillResult(
                        ok: result.ok,
                        message: result.message,
                        proposalId: result.proposalId,
                        filled: result.filled
                    )
                }
            case "sheet.approve_script":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let scriptId = (dict["script_id"] as? String) ?? ""
                let recipeSlug = (dict["recipe_slug"] as? String) ?? ""
                guard !path.isEmpty, !scriptId.isEmpty || !recipeSlug.isEmpty else {
                    return
                }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onApproveScript(
                        path,
                        scriptId,
                        recipeSlug
                    )
                    self.parent.bridge.sendScriptResult([
                        "ok": result.0,
                        "message": result.1,
                        "metadata": ["action": "approve"],
                    ])
                }
            case "sheet.save_script":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let scriptId = (dict["script_id"] as? String) ?? ""
                let name = (dict["name"] as? String) ?? ""
                let code = (dict["code"] as? String) ?? ""
                let description = (dict["description"] as? String) ?? ""
                let expectedColumns = (dict["expected_columns"] as? [String]) ?? []
                guard !path.isEmpty, !scriptId.isEmpty, !code.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onSaveScript(
                        path,
                        scriptId,
                        name,
                        code,
                        description,
                        expectedColumns
                    )
                    self.parent.bridge.sendScriptResult([
                        "ok": result.0,
                        "message": result.1,
                        "metadata": ["action": "save_script"],
                    ])
                }
            case "sheet.delete_script":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let scriptId = (dict["script_id"] as? String) ?? ""
                let recipeSlug = (dict["recipe_slug"] as? String) ?? ""
                guard !scriptId.isEmpty || !recipeSlug.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onDeleteScript(
                        path,
                        scriptId,
                        recipeSlug
                    )
                    self.parent.bridge.sendScriptResult([
                        "ok": result.0,
                        "message": result.1,
                        "metadata": ["action": "delete_script"],
                    ])
                }
            case "sheet.pick_attachment":
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let rowId = (dict["row_id"] as? String) ?? ""
                let columnId = (dict["column_id"] as? String) ?? ""
                guard !path.isEmpty, !rowId.isEmpty, !columnId.isEmpty else {
                    return
                }
                let panel = NSOpenPanel()
                panel.title = "选择附件"
                panel.canChooseFiles = true
                panel.canChooseDirectories = false
                panel.allowsMultipleSelection = false
                guard panel.runModal() == .OK, let url = panel.url else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onUploadAttachment(url, path)
                    self.parent.bridge.sendAttachmentPicked(
                        ok: result.ok,
                        message: result.message,
                        rowId: rowId,
                        columnId: columnId,
                        asset: result.asset
                    )
                }
            case "sheet.open_attachment":
                let assetId = (dict["asset_id"] as? String) ?? ""
                let name = (dict["name"] as? String) ?? ""
                guard !assetId.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onDownloadAttachment(assetId)
                    guard result.ok else {
                        self.parent.bridge.sendAttachmentResult(
                            ok: false,
                            message: result.message
                        )
                        return
                    }
                    let directory = FileManager.default.temporaryDirectory
                        .appendingPathComponent("qmx_sheet_assets", isDirectory: true)
                    try? FileManager.default.createDirectory(
                        at: directory,
                        withIntermediateDirectories: true
                    )
                    let safeName = URL(fileURLWithPath: name.isEmpty ? assetId : name)
                        .lastPathComponent
                    let target = directory.appendingPathComponent(
                        safeName.isEmpty ? assetId : safeName
                    )
                    do {
                        try result.data.write(to: target, options: .atomic)
                        NSWorkspace.shared.open(target)
                        self.parent.bridge.sendAttachmentResult(ok: true, message: "")
                    } catch {
                        self.parent.bridge.sendAttachmentResult(
                            ok: false,
                            message: error.localizedDescription
                        )
                    }
                }
            case "sheet.refresh_scripts":
                requestScripts()
            case "sheet.run_script":
                let scriptId = (dict["script_id"] as? String) ?? ""
                let recipeSlug = (dict["recipe_slug"] as? String) ?? ""
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                let revision = (parent.payload["revision"] as? String) ?? ""
                let parameters = (dict["parameters"] as? [String: Any]) ?? [:]
                guard !path.isEmpty, !scriptId.isEmpty || !recipeSlug.isEmpty else {
                    return
                }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    var result = await self.parent.onRunScript(
                        path,
                        revision,
                        scriptId,
                        recipeSlug,
                        parameters
                    )
                    if result["message"] == nil {
                        result["message"] = (result["output"] as? String)
                            ?? (result["summary"] as? String)
                            ?? ""
                    }
                    self.parent.bridge.sendScriptResult(result)
                    if (result["ok"] as? Bool) == true {
                        self.requestProposals()
                    }
                }
            case "sheet.promote_script":
                let scriptId = (dict["script_id"] as? String) ?? ""
                let recipeSlug = (dict["recipe_slug"] as? String) ?? ""
                let expectedColumns = (dict["expected_columns"] as? [String]) ?? []
                let path = (parent.payload["sheet_path"] as? String) ?? ""
                guard !path.isEmpty, !scriptId.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onPromoteScript(
                        path,
                        scriptId,
                        recipeSlug,
                        expectedColumns
                    )
                    self.parent.bridge.sendScriptResult([
                        "ok": result.0,
                        "message": result.1,
                        "metadata": ["action": "promote"],
                    ])
                    if result.0 {
                        self.requestScripts()
                    }
                }
            case "sheet.apply_proposal":
                let proposalId = (dict["proposal_id"] as? String) ?? ""
                guard !proposalId.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onApplyProposal(proposalId)
                    self.parent.bridge.sendProposalResult(
                        proposalId: proposalId,
                        ok: result.0,
                        message: result.1
                    )
                    if result.0 {
                        self.parent.onProposalApplied()
                        self.requestProposals()
                    }
                }
            case "sheet.reject_proposal":
                let proposalId = (dict["proposal_id"] as? String) ?? ""
                guard !proposalId.isEmpty else { return }
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    let result = await self.parent.onRejectProposal(proposalId)
                    self.parent.bridge.sendProposalResult(
                        proposalId: proposalId,
                        ok: result.0,
                        message: result.1
                    )
                    if result.0 {
                        self.requestProposals()
                    }
                }
            default:
                break
            }
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
        ) {
            if let url = navigationAction.request.url,
               let scheme = url.scheme?.lowercased(),
               scheme == "http" || scheme == "https" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        // MARK: WKUIDelegate (window.alert / confirm / prompt)

        func webView(
            _ webView: WKWebView,
            runJavaScriptAlertPanelWithMessage message: String,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping @MainActor @Sendable () -> Void
        ) {
            let alert = NSAlert()
            alert.alertStyle = .informational
            alert.messageText = message
            alert.addButton(withTitle: "好")
            if let window = webView.window {
                alert.beginSheetModal(for: window) { _ in
                    completionHandler()
                }
            } else {
                alert.runModal()
                completionHandler()
            }
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptConfirmPanelWithMessage message: String,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping @MainActor @Sendable (Bool) -> Void
        ) {
            let alert = NSAlert()
            alert.alertStyle = .warning
            alert.messageText = message
            alert.addButton(withTitle: "确认")
            alert.addButton(withTitle: "取消")
            if let window = webView.window {
                alert.beginSheetModal(for: window) { response in
                    completionHandler(response == .alertFirstButtonReturn)
                }
            } else {
                let response = alert.runModal()
                completionHandler(response == .alertFirstButtonReturn)
            }
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptTextInputPanelWithPrompt prompt: String,
            defaultText: String?,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping @MainActor @Sendable (String?) -> Void
        ) {
            let alert = NSAlert()
            alert.alertStyle = .informational
            alert.messageText = prompt
            let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
            field.stringValue = defaultText ?? ""
            alert.accessoryView = field
            alert.addButton(withTitle: "确认")
            alert.addButton(withTitle: "取消")
            if let window = webView.window {
                alert.beginSheetModal(for: window) { response in
                    completionHandler(
                        response == .alertFirstButtonReturn ? field.stringValue : nil
                    )
                }
            } else {
                let response = alert.runModal()
                completionHandler(
                    response == .alertFirstButtonReturn ? field.stringValue : nil
                )
            }
        }
    }
}
