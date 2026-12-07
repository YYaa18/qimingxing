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
    private var selfSavedRevisions: Set<String> = []
    private var pendingDiffContinuations: [String: CheckedContinuation<SurfaceActionOutcome, Never>] = [:]
    private var pendingDiffTimeouts: [String: Task<Void, Never>] = [:]
    private var inlineAITasks: [String: Task<Void, Never>] = [:]

    var onSendSurfaceContext: (([String: Any]) -> Void)?

    func attach(webView: WKWebView) {
        if self.webView !== webView {
            self.webView = webView
            self.editorReady = false
        }
    }

    func detach(webView: WKWebView) {
        if self.webView === webView {
            self.webView = nil
            self.editorReady = false
            cancelAllInlineAI()
            failAllPendingDiffs(
                errorCode: "not_open",
                message: "活文档编辑器已关闭。"
            )
        }
    }

    func markEditorReady() {
        editorReady = true
        let queued = outboundQueue
        outboundQueue.removeAll()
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
        }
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
