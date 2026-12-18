import AppKit
import SwiftUI
import WebKit

/// Builds the CSP-hardened, theme-synced HTML document and theme CSS token
/// payload for `qmx.interactive_html` surfaces. Pure value logic so unit tests
/// can validate CSP, bridge injection, and light/dark CSS tokens without WebKit.
enum QMXInteractiveHTMLDocumentBuilder {
    static let cspPolicy =
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:;"

    static func themeTokensCSS(isDark: Bool) -> String {
        if isDark {
            return """
            :root {
              color-scheme: dark;
              --qmx-bg: #18181A;
              --qmx-surface: #202024;
              --qmx-surface-raised: #27272C;
              --qmx-surface-muted: #2F2F36;
              --qmx-text: #F2F2F4;
              --qmx-text-secondary: #A1A1AA;
              --qmx-text-tertiary: #71717A;
              --qmx-border: rgba(255, 255, 255, 0.11);
              --qmx-accent: #5E9EFF;
              --qmx-accent-soft: rgba(94, 158, 255, 0.16);
              --qmx-success: #34D399;
              --qmx-warning: #FBBF24;
              --qmx-danger: #F87171;
              --qmx-radius: 10px;
              --qmx-font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
              --qmx-font-mono: ui-monospace, "SF Mono", Menlo, monospace;
            }
            """
        }
        return """
        :root {
          color-scheme: light;
          --qmx-bg: #FFFFFF;
          --qmx-surface: #F7F7F8;
          --qmx-surface-raised: #FFFFFF;
          --qmx-surface-muted: #EFEFF2;
          --qmx-text: #18181B;
          --qmx-text-secondary: #52525B;
          --qmx-text-tertiary: #8E8E93;
          --qmx-border: rgba(0, 0, 0, 0.09);
          --qmx-accent: #2563EB;
          --qmx-accent-soft: rgba(37, 99, 235, 0.10);
          --qmx-success: #059669;
          --qmx-warning: #D97706;
          --qmx-danger: #DC2626;
          --qmx-radius: 10px;
          --qmx-font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
          --qmx-font-mono: ui-monospace, "SF Mono", Menlo, monospace;
        }
        """
    }

    static func escapeForScriptJSON(_ rawJSON: String) -> String {
        let trimmed = rawJSON.trimmingCharacters(in: .whitespacesAndNewlines)
        let base = trimmed.isEmpty ? "{}" : trimmed
        return base
            .replacingOccurrences(of: "</", with: "<\\/")
            .replacingOccurrences(of: "\u{2028}", with: "\\u2028")
            .replacingOccurrences(of: "\u{2029}", with: "\\u2029")
    }

    static func buildDocument(
        cardId: String,
        bodyHTML: String,
        initialDataModelJSON: String,
        isDark: Bool
    ) -> String {
        let safeCardId = cardId
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        let safeModelJSON = escapeForScriptJSON(initialDataModelJSON)
        let themeCSS = themeTokensCSS(isDark: isDark)

        return """
        <!doctype html>
        <html lang="zh-CN">
        <head>
        <meta charset="utf-8" />
        <meta http-equiv="Content-Security-Policy" content="\(cspPolicy)" />
        <meta name="viewport" content="width=device-width, initial-scale=1.0" />
        <style id="qmx-theme-tokens">
        \(themeCSS)
        </style>
        <style id="qmx-base-styles">
        *, *::before, *::after { box-sizing: border-box; }
        :root { --qmx-muted: var(--qmx-text-secondary); --qmx-font: var(--qmx-font-sans); }
        html, body {
          margin: 0;
          padding: 0;
          background: transparent;
          color: var(--qmx-text);
          font-family: var(--qmx-font-sans);
          font-size: 13px;
          line-height: 1.5;
          -webkit-font-smoothing: antialiased;
          overflow-x: hidden;
        }
        #qmx-root {
          padding: 2px 1px;
        }
        h1, h2, h3, h4 { margin: 0 0 8px 0; color: var(--qmx-text); font-weight: 600; }
        p { margin: 0 0 8px 0; color: var(--qmx-text-secondary); }
        button {
          font: inherit;
          color: var(--qmx-text);
          background: var(--qmx-surface-muted);
          border: 1px solid var(--qmx-border);
          border-radius: 7px;
          padding: 5px 11px;
          cursor: pointer;
          transition: opacity 0.12s ease;
        }
        button:hover { opacity: 0.86; }
        button.primary {
          background: var(--qmx-accent);
          color: #FFFFFF;
          border-color: transparent;
        }
        input, select, textarea {
          font: inherit;
          color: var(--qmx-text);
          background: var(--qmx-surface);
          border: 1px solid var(--qmx-border);
          border-radius: 7px;
          padding: 5px 8px;
          outline: none;
        }
        input[type="range"] {
          padding: 0;
          border: none;
          background: transparent;
          accent-color: var(--qmx-accent);
        }
        input[type="checkbox"], input[type="radio"] {
          accent-color: var(--qmx-accent);
        }
        table {
          width: 100%;
          border-collapse: collapse;
          font-size: 12.5px;
        }
        th, td {
          text-align: left;
          padding: 6px 8px;
          border-bottom: 1px solid var(--qmx-border);
        }
        th { color: var(--qmx-text-secondary); font-weight: 600; }
        code {
          font-family: var(--qmx-font-mono);
          font-size: 12px;
          background: var(--qmx-surface-muted);
          padding: 1px 4px;
          border-radius: 4px;
        }
        </style>
        <script>
        (function() {
          var _initialModel = {};
          try { _initialModel = JSON.parse(\(jsonStringLiteral(safeModelJSON))); } catch (e) { _initialModel = {}; }
          var _state = (_initialModel && typeof _initialModel === 'object') ? Object.assign({}, _initialModel) : {};
          function _post(name, payload) {
            try {
              if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers[name]) {
                window.webkit.messageHandlers[name].postMessage(payload);
              }
            } catch (e) {}
          }
          window.qmx = {
            cardId: "\(safeCardId)",
            get dataModel() { return _state; },
            saveState: function(patch) {
              if (patch && typeof patch === 'object') {
                _state = Object.assign({}, _state, patch);
                _post('qmxState', _state);
              }
            },
            sendAction: function(actionId, data) {
              _post('qmxAction', {
                action: String(actionId || ''),
                data: (data && typeof data === 'object') ? data : _state
              });
            },
            copy: function(text) {
              _post('qmxCopy', String(text || ''));
            }
          };
          window.__qmxSetTheme = function(cssText) {
            var el = document.getElementById('qmx-theme-tokens');
            if (el) el.textContent = cssText;
          };
          function _reportHeight() {
            var root = document.getElementById('qmx-root');
            var h = root ? Math.ceil(root.getBoundingClientRect().height + 8) : Math.ceil(document.documentElement.scrollHeight);
            if (h > 0) _post('qmxResize', h);
          }
          window.addEventListener('DOMContentLoaded', function() {
            _reportHeight();
            if (typeof ResizeObserver !== 'undefined') {
              var root = document.getElementById('qmx-root') || document.body;
              new ResizeObserver(function() { _reportHeight(); }).observe(root);
            }
            setTimeout(_reportHeight, 120);
          });
          window.addEventListener('load', _reportHeight);
        })();
        </script>
        </head>
        <body>
        <div id="qmx-root">
        \(bodyHTML)
        </div>
        </body>
        </html>
        """
    }

    private static func jsonStringLiteral(_ value: String) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: [value]),
              let arr = String(data: data, encoding: .utf8),
              arr.count >= 2 else {
            return "\"{}\""
        }
        return String(arr.dropFirst().dropLast())
    }
}

/// Persists lightweight interactive surface state per `cardId` in UserDefaults
/// so checkboxes, sliders, and filters survive view reloads within the app.
enum QMXInteractiveSurfaceStateStore {
    private static let keyPrefix = "qmx.surfaceState."

    static func mergedInitialJSON(cardId: String, serverJSON: String) -> String {
        guard let saved = UserDefaults.standard.string(forKey: keyPrefix + cardId),
              let savedData = saved.data(using: .utf8),
              let savedDict = try? JSONSerialization.jsonObject(with: savedData) as? [String: Any]
        else {
            return serverJSON
        }
        var merged: [String: Any] = [:]
        if let serverData = serverJSON.data(using: .utf8),
           let serverDict = try? JSONSerialization.jsonObject(with: serverData) as? [String: Any] {
            merged = serverDict
        }
        for (k, v) in savedDict {
            merged[k] = v
        }
        guard let outData = try? JSONSerialization.data(withJSONObject: merged, options: [.sortedKeys]),
              let outText = String(data: outData, encoding: .utf8) else {
            return serverJSON
        }
        return outText
    }

    static func save(cardId: String, stateObject: Any) {
        guard JSONSerialization.isValidJSONObject(stateObject),
              let data = try? JSONSerialization.data(withJSONObject: stateObject, options: [.sortedKeys]),
              data.count <= 16_384,
              let text = String(data: data, encoding: .utf8) else { return }
        UserDefaults.standard.set(text, forKey: keyPrefix + cardId)
    }
}

/// Subclass that forwards scroll-wheel events to the enclosing SwiftUI ScrollView
/// so embedded interactive surfaces never trap scrolling inside chat threads.
private final class QMXSandboxWebView: WKWebView {
    override func scrollWheel(with event: NSEvent) {
        nextResponder?.scrollWheel(with: event)
    }
}

/// Sandboxed `qmx.interactive_html` renderer: offline CSP, dynamic QMXTheme
/// CSS variables, auto-sizing height, and controlled `window.qmx` JS bridge.
struct QMXInteractiveHTMLView: View {
    let cardId: String
    let htmlContent: String
    let dataModelJSON: String
    let heightHint: Double
    var onAction: ((String, [String: Any]) -> Void)? = nil
    var onCopy: ((String) -> Void)? = nil

    @Environment(\.colorScheme) private var colorScheme
    @State private var measuredHeight: CGFloat = 0

    private var effectiveHeight: CGFloat {
        let base = measuredHeight > 40 ? measuredHeight : CGFloat(heightHint)
        return min(max(base, 100), 680)
    }

    var body: some View {
        if QMXTheme.isHeadlessDump {
            VStack(alignment: .leading, spacing: 6) {
                Text("交互式界面预览（沙箱组件）")
                    .font(QMXTypography.label)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("支持主题同步、局部状态持久化与动作回传。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.surface)
            )
        } else {
            QMXInteractiveHTMLRepresentable(
                cardId: cardId,
                htmlContent: htmlContent,
                dataModelJSON: dataModelJSON,
                isDark: colorScheme == .dark,
                onResize: { newHeight in
                    let clamped = min(max(newHeight, 100), 680)
                    if abs(clamped - measuredHeight) >= 2 {
                        measuredHeight = clamped
                    }
                },
                onAction: onAction,
                onCopy: onCopy
            )
            .frame(maxWidth: .infinity)
            .frame(height: effectiveHeight)
        }
    }
}

private struct QMXInteractiveHTMLRepresentable: NSViewRepresentable {
    let cardId: String
    let htmlContent: String
    let dataModelJSON: String
    let isDark: Bool
    let onResize: (CGFloat) -> Void
    let onAction: ((String, [String: Any]) -> Void)?
    let onCopy: ((String) -> Void)?

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeNSView(context: Context) -> WKWebView {
        let contentController = WKUserContentController()
        let coordinator = context.coordinator
        contentController.add(coordinator, name: "qmxResize")
        contentController.add(coordinator, name: "qmxState")
        contentController.add(coordinator, name: "qmxAction")
        contentController.add(coordinator, name: "qmxCopy")

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        config.websiteDataStore = .nonPersistent()

        let webView = QMXSandboxWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = coordinator
        webView.setValue(false, forKey: "drawsBackground")
        webView.allowsBackForwardNavigationGestures = false
        webView.allowsMagnification = false

        coordinator.loadedCardId = cardId
        coordinator.loadedHTML = htmlContent
        coordinator.loadedIsDark = isDark
        let mergedModel = QMXInteractiveSurfaceStateStore.mergedInitialJSON(
            cardId: cardId,
            serverJSON: dataModelJSON
        )
        let doc = QMXInteractiveHTMLDocumentBuilder.buildDocument(
            cardId: cardId,
            bodyHTML: htmlContent,
            initialDataModelJSON: mergedModel,
            isDark: isDark
        )
        webView.loadHTMLString(doc, baseURL: nil)
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        let coordinator = context.coordinator
        coordinator.parent = self

        if coordinator.loadedCardId != cardId || coordinator.loadedHTML != htmlContent {
            coordinator.loadedCardId = cardId
            coordinator.loadedHTML = htmlContent
            coordinator.loadedIsDark = isDark
            let mergedModel = QMXInteractiveSurfaceStateStore.mergedInitialJSON(
                cardId: cardId,
                serverJSON: dataModelJSON
            )
            let doc = QMXInteractiveHTMLDocumentBuilder.buildDocument(
                cardId: cardId,
                bodyHTML: htmlContent,
                initialDataModelJSON: mergedModel,
                isDark: isDark
            )
            webView.loadHTMLString(doc, baseURL: nil)
        } else if coordinator.loadedIsDark != isDark {
            coordinator.loadedIsDark = isDark
            let css = QMXInteractiveHTMLDocumentBuilder.themeTokensCSS(isDark: isDark)
            if let data = try? JSONSerialization.data(withJSONObject: [css]),
               let arr = String(data: data, encoding: .utf8),
               arr.count >= 2 {
                let literal = String(arr.dropFirst().dropLast())
                webView.evaluateJavaScript("window.__qmxSetTheme && window.__qmxSetTheme(\(literal));", completionHandler: nil)
            }
        }
    }

    static func dismantleNSView(_ webView: WKWebView, coordinator: Coordinator) {
        let controller = webView.configuration.userContentController
        controller.removeScriptMessageHandler(forName: "qmxResize")
        controller.removeScriptMessageHandler(forName: "qmxState")
        controller.removeScriptMessageHandler(forName: "qmxAction")
        controller.removeScriptMessageHandler(forName: "qmxCopy")
        webView.navigationDelegate = nil
    }

    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate {
        var parent: QMXInteractiveHTMLRepresentable
        var loadedCardId: String = ""
        var loadedHTML: String = ""
        var loadedIsDark: Bool = false

        init(parent: QMXInteractiveHTMLRepresentable) {
            self.parent = parent
        }

        func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            switch message.name {
            case "qmxResize":
                if let num = message.body as? NSNumber {
                    let h = CGFloat(num.doubleValue)
                    DispatchQueue.main.async { [weak self] in
                        self?.parent.onResize(h)
                    }
                }
            case "qmxState":
                QMXInteractiveSurfaceStateStore.save(
                    cardId: parent.cardId,
                    stateObject: message.body
                )
            case "qmxAction":
                if let dict = message.body as? [String: Any],
                   let actionId = dict["action"] as? String,
                   !actionId.isEmpty {
                    let data = (dict["data"] as? [String: Any]) ?? [:]
                    DispatchQueue.main.async { [weak self] in
                        self?.parent.onAction?(actionId, data)
                    }
                }
            case "qmxCopy":
                if let text = message.body as? String, !text.isEmpty {
                    DispatchQueue.main.async { [weak self] in
                        if let onCopy = self?.parent.onCopy {
                            onCopy(text)
                        } else {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(text, forType: .string)
                        }
                    }
                }
            default:
                break
            }
        }
    }
}

extension QMXInteractiveHTMLRepresentable.Coordinator {
    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        // Allow only the initial in-memory HTML load (`about:blank`); block all external navigation.
        if navigationAction.navigationType == .other,
           let url = navigationAction.request.url,
           url.absoluteString == "about:blank" {
            decisionHandler(.allow)
            return
        }
        decisionHandler(.cancel)
    }
}
