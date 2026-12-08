import AppKit
import SwiftUI
import WebKit

/// Resolves the bundled offline TipTap v2 single-file editor HTML.
enum LiveDocEditorResources {
    static func indexHTMLURL() -> URL? {
        if let mainURL = Bundle.main.url(
            forResource: "index",
            withExtension: "html",
            subdirectory: "LiveDocEditor"
        ) {
            return mainURL
        }
        if let modURL = Bundle.module.url(
            forResource: "index",
            withExtension: "html",
            subdirectory: "LiveDocEditor"
        ) {
            return modURL
        }
        return nil
    }
}

/// Notion-grade offline TipTap editor embedded in WorkspaceRootView, with a
/// deterministic static Markdown fallback for `--dump-ui` headless snapshots.
struct LiveDocEditorView: View {
    let page: WikiPageDetail
    let sourceMode: Bool
    let assetBaseURL: String
    let bridge: LiveDocSurfaceBridge
    let onSaveRequested: (String, String) -> Void
    let onDirtyChanged: (Bool) -> Void
    var onTitleChanged: (String) -> Void = { _ in }
    let onOpenWikiLink: (String) -> Void
    var onOpenSheet: (String, String) -> Void = { _, _ in }
    let onInlineAIRequest: (String, String, String, String, String, String, String, [[String: String]]) -> Void
    let onPickMedia: (String) -> Void
    let onUploadAsset: (String, String) -> Void
    let onOpenTable: (QMXMarkdownTable) -> Void

    @Environment(\.colorScheme) private var colorScheme

    var body: some View {
        if QMXTheme.isHeadlessDump || LiveDocEditorResources.indexHTMLURL() == nil {
            ScrollView {
                MarkdownMessageView(
                    text: page.markdown,
                    inlineMaxColumns: 4,
                    onOpenTable: onOpenTable
                )
                .padding(24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.hidden)
        } else {
            LiveDocWebViewRepresentable(
                page: page,
                sourceMode: sourceMode,
                theme: colorScheme == .dark ? "dark" : "light",
                assetBaseURL: assetBaseURL,
                bridge: bridge,
                onSaveRequested: onSaveRequested,
                onDirtyChanged: onDirtyChanged,
                onTitleChanged: onTitleChanged,
                onOpenWikiLink: onOpenWikiLink,
                onOpenSheet: onOpenSheet,
                onInlineAIRequest: onInlineAIRequest,
                onPickMedia: onPickMedia,
                onUploadAsset: onUploadAsset
            )
        }
    }
}

private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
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

private struct LiveDocWebViewRepresentable: NSViewRepresentable {
    let page: WikiPageDetail
    let sourceMode: Bool
    let theme: String
    let assetBaseURL: String
    let bridge: LiveDocSurfaceBridge
    let onSaveRequested: (String, String) -> Void
    let onDirtyChanged: (Bool) -> Void
    let onTitleChanged: (String) -> Void
    let onOpenWikiLink: (String) -> Void
    let onOpenSheet: (String, String) -> Void
    let onInlineAIRequest: (String, String, String, String, String, String, String, [[String: String]]) -> Void
    let onPickMedia: (String) -> Void
    let onUploadAsset: (String, String) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeNSView(context: Context) -> WKWebView {
        let controller = WKUserContentController()
        controller.add(WeakScriptMessageHandler(target: context.coordinator), name: "qmxEditor")

        let config = WKWebViewConfiguration()
        config.userContentController = controller
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.setValue(false, forKey: "drawsBackground")
        webView.navigationDelegate = context.coordinator
        context.coordinator.webView = webView

        bridge.attach(webView: webView)

        if let htmlURL = LiveDocEditorResources.indexHTMLURL() {
            webView.loadFileURL(htmlURL, allowingReadAccessTo: htmlURL.deletingLastPathComponent())
        }
        context.coordinator.syncDocumentIfNeeded(page: page, theme: theme, sourceMode: sourceMode)
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        guard !context.coordinator.isDismantled else { return }
        context.coordinator.parent = self
        if !bridge.hasAttachedWebView {
            bridge.attach(webView: webView)
        }
        guard bridge.isAttached(to: webView) else { return }
        context.coordinator.syncDocumentIfNeeded(page: page, theme: theme, sourceMode: sourceMode)
    }

    static func dismantleNSView(_ webView: WKWebView, coordinator: Coordinator) {
        coordinator.isDismantled = true
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "qmxEditor")
        coordinator.parent.bridge.detach(webView: webView)
    }

    @MainActor
    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate {
        var parent: LiveDocWebViewRepresentable
        weak var webView: WKWebView?
        var isDismantled = false

        private var loadedPath: String = ""
        private var loadedRevision: String = ""
        private var appliedTheme: String = ""
        private var appliedSourceMode: Bool = false

        init(parent: LiveDocWebViewRepresentable) {
            self.parent = parent
        }

        func syncDocumentIfNeeded(page: WikiPageDetail, theme: String, sourceMode: Bool) {
            guard !isDismantled, let webView, parent.bridge.isAttached(to: webView) else { return }
            if page.path == loadedPath && page.revision != loadedRevision
                && parent.bridge.consumeSelfSavedRevision(page.revision) {
                loadedRevision = page.revision
            }
            let needsLoad = (page.path != loadedPath) || (page.revision != loadedRevision)
            if needsLoad {
                loadedPath = page.path
                loadedRevision = page.revision
                appliedTheme = theme
                parent.bridge.loadDocument(
                    docPath: page.path,
                    title: page.title,
                    markdown: page.markdown,
                    revision: page.revision,
                    theme: theme,
                    linkedTopicsCount: page.topics.count,
                    linkedSourcesCount: page.sources.count,
                    assetBaseURL: parent.assetBaseURL
                )
            } else if theme != appliedTheme {
                appliedTheme = theme
                parent.bridge.setTheme(theme)
            }

            if sourceMode != appliedSourceMode {
                appliedSourceMode = sourceMode
                parent.bridge.setSourceMode(sourceMode)
            }
        }

        func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            guard !isDismantled,
                  message.name == "qmxEditor",
                  let dict = message.body as? [String: Any],
                  let type = dict["type"] as? String
            else { return }
            handleJSMessage(type: type, dict: dict)
        }

        private func handleJSMessage(type: String, dict: [String: Any]) {
            guard !isDismantled else { return }
            switch type {
            case "editor.ready":
                guard let webView else { return }
                parent.bridge.markEditorReady(from: webView)

            case "editor.context_changed":
                let dirty = (dict["dirty"] as? Bool) ?? false
                parent.onDirtyChanged(dirty)
                if let liveTitle = dict["doc_title"] as? String {
                    let trimmed = liveTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty {
                        parent.onTitleChanged(trimmed)
                    }
                }
                parent.bridge.sendContextChanged(dict)

            case "editor.save_requested":
                let docPath = (dict["doc_path"] as? String) ?? ""
                let markdown = (dict["markdown"] as? String) ?? ""
                guard !docPath.isEmpty else { return }
                parent.onSaveRequested(docPath, markdown)

            case "editor.diff_result":
                parent.bridge.resolveDiffResult(from: dict)

            case "editor.open_wikilink":
                let target = ((dict["target"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !target.isEmpty else { return }
                parent.onOpenWikiLink(target)

            case "editor.open_sheet":
                let sheetPath = ((dict["sheet_path"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let viewId = ((dict["view_id"] as? String) ?? "")
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                guard !sheetPath.isEmpty else { return }
                parent.onOpenSheet(sheetPath, viewId)

            case "editor.api_request":
                parent.bridge.handleAPIRequest(dict)

            case "editor.inline_ai_request":
                let reqId = (dict["request_id"] as? String) ?? ""
                guard !reqId.isEmpty else { return }
                let docPath = (dict["doc_path"] as? String) ?? parent.page.path
                let docTitle = (dict["doc_title"] as? String) ?? parent.page.title
                let markdown = (dict["markdown"] as? String) ?? parent.page.markdown
                let selectedText = (dict["selected_text"] as? String) ?? ""
                let instruction = (dict["instruction"] as? String) ?? ""
                let preset = (dict["preset"] as? String) ?? "custom"
                let rawHistory = (dict["history"] as? [[String: Any]]) ?? []
                let history: [[String: String]] = rawHistory.compactMap { entry in
                    guard let role = entry["role"] as? String,
                          let content = entry["content"] as? String else { return nil }
                    return ["role": role, "content": content]
                }
                parent.onInlineAIRequest(
                    reqId, docPath, docTitle, markdown, selectedText, instruction, preset, history
                )

            case "editor.inline_ai_cancel":
                if let reqId = dict["request_id"] as? String, !reqId.isEmpty {
                    parent.bridge.cancelInlineAI(requestId: reqId)
                }

            case "editor.pick_media":
                let kind = (dict["kind"] as? String) ?? "image"
                parent.onPickMedia(kind)

            case "editor.upload_asset":
                let filename = (dict["filename"] as? String) ?? "media.png"
                let b64 = (dict["data_base64"] as? String) ?? ""
                guard !b64.isEmpty else { return }
                parent.onUploadAsset(filename, b64)

            case "editor.open_external_url":
                if let raw = dict["url"] as? String,
                   let url = URL(string: raw),
                   let scheme = url.scheme?.lowercased(),
                   scheme == "http" || scheme == "https" {
                    NSWorkspace.shared.open(url)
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
            // Allow initial offline file:// bundle load; open external http(s) links in default browser.
            if let url = navigationAction.request.url,
               let scheme = url.scheme?.lowercased(),
               scheme == "http" || scheme == "https" {
                NSWorkspace.shared.open(url)
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }
    }
}
