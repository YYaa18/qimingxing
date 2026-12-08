import Foundation
import WebKit

/// Outcome returned by a Surface Action (`doc.open`, `doc.propose_diff`).
struct SurfaceActionOutcome: Sendable {
    let ok: Bool
    let status: String
    let data: [String: HostCapabilityJSON]
    let errorCode: String
    let errorMessage: String

    static func success(
        status: String,
        data: [String: HostCapabilityJSON] = [:]
    ) -> SurfaceActionOutcome {
        SurfaceActionOutcome(
            ok: true,
            status: status,
            data: data,
            errorCode: "",
            errorMessage: ""
        )
    }

    static func failure(
        errorCode: String,
        message: String,
        data: [String: HostCapabilityJSON] = [:]
    ) -> SurfaceActionOutcome {
        SurfaceActionOutcome(
            ok: false,
            status: "",
            data: data,
            errorCode: errorCode,
            errorMessage: message
        )
    }

    func toResultPayload(
        requestId: String,
        surfaceType: String,
        action: String
    ) -> [String: Any] {
        [
            "request_id": requestId,
            "surface_type": surfaceType,
            "action": action,
            "ok": ok,
            "status": status,
            "data": data.mapValues(\.foundationObject),
            "error_code": errorCode,
            "error_message": errorMessage,
        ]
    }
}

struct LiveDocOpenRequest: Equatable, Sendable {
    let id: UUID
    let docPath: String
    let focusHeading: String

    init(docPath: String, focusHeading: String = "") {
        self.id = UUID()
        self.docPath = docPath
        self.focusHeading = focusHeading
    }
}

/// Coordinates the offline TipTap `WKWebView` Live Document surface with `BrainClient`.
@MainActor
final class LiveDocSurfaceBridge: ObservableObject {
    @Published var pendingOpenRequest: LiveDocOpenRequest?
    @Published private(set) var activeDocPath: String = ""

    private weak var webView: WKWebView?
    private var editorReady = false
    private var outboundQueue: [[String: Any]] = []
    private var lastLoadPayload: [String: Any]?
    private var selfSavedRevisions: Set<String> = []
    private var pendingDiffContinuations: [String: CheckedContinuation<SurfaceActionOutcome, Never>] = [:]
    private var pendingDiffTimeouts: [String: Task<Void, Never>] = [:]
    private var inlineAITasks: [String: Task<Void, Never>] = [:]
    private var apiBaseURL = ""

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
            self.editorReady = false
            // Drop stale non-load commands targeted at a previous WebView instance.
            self.outboundQueue.removeAll { ($0["type"] as? String) != "editor.load" }
        }
    }

    func detach(webView: WKWebView) {
        if self.webView === webView {
            self.webView = nil
            self.editorReady = false
            self.outboundQueue.removeAll()
            cancelAllInlineAI()
            failAllPendingDiffs(
                errorCode: "not_open",
                message: "活文档编辑器已关闭。"
            )
        }
    }

    func markEditorReady(from sourceWebView: WKWebView? = nil) {
        if let sourceWebView, self.webView !== sourceWebView {
            return
        }
        guard self.webView != nil else { return }
        editorReady = true
        var queued = outboundQueue
        outboundQueue.removeAll()
        let hasQueuedLoad = queued.contains { ($0["type"] as? String) == "editor.load" }
        if !hasQueuedLoad,
           let lastLoad = lastLoadPayload,
           (lastLoad["doc_path"] as? String) == activeDocPath,
           !activeDocPath.isEmpty {
            queued.insert(lastLoad, at: 0)
        }
        for msg in queued {
            dispatchToWebView(msg)
        }
    }

    func loadDocument(
        docPath: String,
        title: String,
        markdown: String,
        revision: String,
        theme: String,
        readOnly: Bool = false,
        linkedTopicsCount: Int = 0,
        linkedSourcesCount: Int = 0,
        assetBaseURL: String = ""
    ) {
        cancelAllInlineAI()
        activeDocPath = docPath
        var payload: [String: Any] = [
            "type": "editor.load",
            "doc_path": docPath,
            "title": title,
            "markdown": markdown,
            "revision": revision,
            "theme": theme,
            "read_only": readOnly,
            "linked_topics_count": linkedTopicsCount,
            "linked_sources_count": linkedSourcesCount,
        ]
        if !assetBaseURL.isEmpty {
            payload["asset_base_url"] = assetBaseURL
            apiBaseURL = Self.apiOrigin(from: assetBaseURL)
        }
        lastLoadPayload = payload
        sendToEditor(payload)
    }

    func insertMedia(mediaType: String, src: String, title: String = "") {
        guard !src.isEmpty else { return }
        sendToEditor([
            "type": "editor.insert_media",
            "media_type": mediaType,
            "src": src,
            "title": title,
        ])
    }

    func openMediaPopover(kind: String) {
        sendToEditor([
            "type": "editor.open_media_popover",
            "kind": kind,
        ])
    }

    func openInlineAI(preset: String? = nil, autoRun: Bool = false) {
        var payload: [String: Any] = [
            "type": "editor.open_inline_ai",
            "auto_run": autoRun,
        ]
        if let preset, !preset.isEmpty {
            payload["preset"] = preset
        }
        sendToEditor(payload)
    }

    func setTitle(_ title: String) {
        sendToEditor([
            "type": "editor.set_title",
            "title": title,
        ])
    }

    func flushSave() {
        sendToEditor([
            "type": "editor.flush_save",
        ])
    }

    func registerInlineAITask(requestId: String, task: Task<Void, Never>) {
        inlineAITasks[requestId]?.cancel()
        inlineAITasks[requestId] = task
    }

    func cancelInlineAI(requestId: String) {
        inlineAITasks.removeValue(forKey: requestId)?.cancel()
    }

    func cancelAllInlineAI() {
        for (_, task) in inlineAITasks {
            task.cancel()
        }
        inlineAITasks.removeAll()
    }

    func sendInlineAIMeta(
        requestId: String,
        factsCount: Int,
        memoriesCount: Int,
        wikiCount: Int,
        toolsEnabled: Bool
    ) {
        dispatchToWebView([
            "type": "editor.inline_ai_meta",
            "request_id": requestId,
            "facts_count": factsCount,
            "memories_count": memoriesCount,
            "wiki_count": wikiCount,
            "tools_enabled": toolsEnabled,
        ])
    }

    func sendInlineAIStatus(
        requestId: String,
        status: String,
        tool: String,
        label: String
    ) {
        dispatchToWebView([
            "type": "editor.inline_ai_status",
            "request_id": requestId,
            "status": status,
            "tool": tool,
            "label": label,
        ])
    }

    func sendInlineAIChunk(requestId: String, text: String) {
        dispatchToWebView([
            "type": "editor.inline_ai_chunk",
            "request_id": requestId,
            "text": text,
        ])
    }

    func sendInlineAIDone(requestId: String, text: String, diffStaged: Bool = false) {
        inlineAITasks.removeValue(forKey: requestId)
        dispatchToWebView([
            "type": "editor.inline_ai_done",
            "request_id": requestId,
            "text": text,
            "diff_staged": diffStaged,
        ])
    }

    func sendInlineAIError(requestId: String, message: String) {
        inlineAITasks.removeValue(forKey: requestId)
        dispatchToWebView([
            "type": "editor.inline_ai_error",
            "request_id": requestId,
            "message": message,
        ])
    }

    func setTheme(_ theme: String) {
        sendToEditor([
            "type": "editor.set_theme",
            "theme": theme,
        ])
    }

    func setSourceMode(_ enabled: Bool) {
        sendToEditor([
            "type": "editor.set_source_mode",
            "enabled": enabled,
        ])
    }

    func focusHeading(_ heading: String) {
        guard !heading.isEmpty else { return }
        sendToEditor([
            "type": "editor.focus_heading",
            "heading": heading,
        ])
    }

    func markSaved(revision: String) {
        guard !revision.isEmpty else { return }
        selfSavedRevisions.insert(revision)
        sendToEditor([
            "type": "editor.mark_saved",
            "revision": revision,
        ])
    }

    func consumeSelfSavedRevision(_ revision: String) -> Bool {
        guard !revision.isEmpty else { return false }
        return selfSavedRevisions.remove(revision) != nil
    }

    func prepareForExplicitOpen() {
        // An explicit navigation must not mistake an externally updated revision
        // for the editor's own autosave and skip reloading the document.
        selfSavedRevisions.removeAll()
    }

    func sendContextChanged(_ raw: [String: Any]) {
        if let docPath = raw["doc_path"] as? String {
            activeDocPath = docPath
        }
        var payload = raw
        payload["surface_id"] = "workspace_live_doc"
        payload["surface_type"] = "live_doc"
        payload["active"] = true
        payload.removeValue(forKey: "type")
        onSendSurfaceContext?(payload)
    }

    func sendClearContext() {
        activeDocPath = ""
        onSendSurfaceContext?([
            "surface_id": "workspace_live_doc",
            "surface_type": "live_doc",
            "active": false,
            "doc_path": "",
        ])
    }

    static func apiOrigin(from assetBaseURL: String) -> String {
        let clean = assetBaseURL.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "/+$", with: "", options: .regularExpression)
        guard let url = URL(string: clean), let scheme = url.scheme, let host = url.host else {
            return clean.replacingOccurrences(of: "/api/wiki/asset", with: "")
        }
        let port = url.port.map { ":\($0)" } ?? ""
        return "\(scheme)://\(host)\(port)"
    }

    static func isAllowedSheetAPIURL(_ rawURL: String, baseURL: String) -> Bool {
        guard let target = URL(string: rawURL), let base = URL(string: baseURL) else {
            return false
        }
        guard target.scheme == base.scheme,
              target.host == base.host,
              (target.port ?? 0) == (base.port ?? 0)
        else {
            return false
        }
        return [
            "/api/sheet/index",
            "/api/sheet/embed",
            "/api/sheet/metric",
            "/api/sheet/embed/cell",
        ].contains(target.path)
    }

    func handleAPIRequest(_ message: [String: Any]) {
        guard let requestId = message["request_id"] as? String,
              !requestId.isEmpty,
              requestId.count <= 80,
              let rawURL = message["url"] as? String,
              Self.isAllowedSheetAPIURL(rawURL, baseURL: apiBaseURL),
              let url = URL(string: rawURL)
        else {
            return
        }
        let method = ((message["method"] as? String) ?? "GET").uppercased()
        guard method == "GET" || (method == "POST" && url.path == "/api/sheet/embed/cell") else {
            return
        }
        let body = (message["body"] as? String) ?? ""
        guard body.utf8.count <= 1024 * 1024 else { return }

        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 12
        if method == "POST" {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = Data(body.utf8)
        }

        URLSession.shared.dataTask(with: request) { [weak self] data, response, error in
            Task { @MainActor in
                guard let self else { return }
                var payload: [String: Any] = [
                    "type": "editor.api_response",
                    "request_id": requestId,
                    "ok": false,
                    "status": 0,
                ]
                if let error {
                    payload["error"] = error.localizedDescription
                    self.dispatchToWebView(payload)
                    return
                }
                let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                payload["status"] = status
                payload["ok"] = status >= 200 && status < 300
                if let data, data.count <= 4 * 1024 * 1024,
                   let json = try? JSONSerialization.jsonObject(with: data) {
                    payload["data"] = json
                }
                if !(payload["ok"] as? Bool ?? false) {
                    var message = "本地表格请求失败 (\(status))"
                    if let data,
                       let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                       let detail = json["detail"] as? String,
                       !detail.isEmpty {
                        message = detail
                    }
                    payload["error"] = message
                }
                self.dispatchToWebView(payload)
            }
        }.resume()
    }

    func resolveDiffResult(from message: [String: Any]) {
        guard let requestId = message["request_id"] as? String, !requestId.isEmpty else {
            return
        }
        pendingDiffTimeouts.removeValue(forKey: requestId)?.cancel()
        guard let cont = pendingDiffContinuations.removeValue(forKey: requestId) else {
            return
        }
        let ok = (message["ok"] as? Bool) ?? false
        let status = (message["status"] as? String) ?? ""
        let rawData = (message["data"] as? [String: Any]) ?? [:]
        let errorCode = (message["error_code"] as? String) ?? (ok ? "" : "execution_failed")
        let errorMessage = (message["error_message"] as? String) ?? ""
        let outcome = SurfaceActionOutcome(
            ok: ok,
            status: status,
            data: HostCapabilityJSON.fromDictionary(rawData),
            errorCode: errorCode,
            errorMessage: errorMessage
        )
        cont.resume(returning: outcome)
    }

    func handleSurfaceAction(
        action: String,
        args: [String: Any],
        timeoutMs: Int
    ) async -> SurfaceActionOutcome {
        switch action {
        case "doc.open":
            let docPath = ((args["doc_path"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !docPath.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "doc_path 不能为空。")
            }
            let focusHeading = ((args["focus_heading"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            NotificationCenter.default.post(name: .qmxOpenWorkspace, object: nil)
            pendingOpenRequest = LiveDocOpenRequest(docPath: docPath, focusHeading: focusHeading)
            return .success(
                status: "opened",
                data: ["doc_path": .string(docPath)]
            )

        case "doc.propose_diff":
            let docPath = ((args["doc_path"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !docPath.isEmpty else {
                return .failure(errorCode: "invalid_args", message: "doc_path 不能为空。")
            }
            guard webView != nil, editorReady else {
                return .failure(
                    errorCode: "not_open",
                    message: "当前未打开活文档编辑器，请先打开目标文档。"
                )
            }
            if !activeDocPath.isEmpty && activeDocPath != docPath {
                return .failure(
                    errorCode: "not_open",
                    message: "当前打开的文档是 \(activeDocPath)，与目标 \(docPath) 不一致。",
                    data: ["current_path": .string(activeDocPath)]
                )
            }

            let internalReqId = "diff_\(UUID().uuidString.prefix(12).lowercased())"
            let clampedTimeoutMs = max(500, min(30_000, timeoutMs))
            var jsMsg = args
            jsMsg["type"] = "editor.stage_diff"
            jsMsg["request_id"] = internalReqId

            return await withCheckedContinuation { continuation in
                pendingDiffContinuations[internalReqId] = continuation
                pendingDiffTimeouts[internalReqId] = Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: UInt64(clampedTimeoutMs) * 1_000_000)
                    guard let self else { return }
                    self.pendingDiffTimeouts.removeValue(forKey: internalReqId)
                    if let cont = self.pendingDiffContinuations.removeValue(forKey: internalReqId) {
                        cont.resume(
                            returning: .failure(
                                errorCode: "timeout",
                                message: "活文档编辑器响应 Inline Diff 超时。"
                            )
                        )
                    }
                }
                self.dispatchToWebView(jsMsg)
            }

        default:
            return .failure(
                errorCode: "not_supported",
                message: "不支持的活文档动作：\(action)"
            )
        }
    }

    private func sendToEditor(_ message: [String: Any]) {
        if editorReady && webView != nil {
            dispatchToWebView(message)
        } else {
            // Keep only latest editor.load to avoid stale flashes before ready
            if (message["type"] as? String) == "editor.load" {
                outboundQueue.removeAll { ($0["type"] as? String) == "editor.load" }
            }
            outboundQueue.append(message)
        }
    }

    private func dispatchToWebView(_ message: [String: Any]) {
        guard let webView,
              let data = try? JSONSerialization.data(withJSONObject: message),
              let json = String(data: data, encoding: .utf8)
        else { return }
        let js = "window.QMXEditor && window.QMXEditor.receive(\(json));"
        webView.evaluateJavaScript(js, completionHandler: nil)
    }

    private func failAllPendingDiffs(errorCode: String, message: String) {
        for (_, task) in pendingDiffTimeouts {
            task.cancel()
        }
        pendingDiffTimeouts.removeAll()
        let continuations = pendingDiffContinuations
        pendingDiffContinuations.removeAll()
        for (_, cont) in continuations {
            cont.resume(returning: .failure(errorCode: errorCode, message: message))
        }
    }
}
