import AppKit
import SwiftUI
import WebKit
import YourOSCore

/// Observable controller driving WKWebView navigation, zoom, reload, and
/// narrowly-scoped native bridge invocations.
@MainActor
public final class WebShellNavigationModel: ObservableObject {
    @Published public var currentRelativePath: String = "/"
    @Published public var pageZoom: Double = 1.0

    fileprivate weak var webView: WKWebView?
    private var verifiedOrigin: URL?

    public init() {}

    public func bind(webView: WKWebView, verifiedOrigin: URL) {
        self.webView = webView
        self.verifiedOrigin = verifiedOrigin
        webView.pageZoom = CGFloat(pageZoom)
    }

    public func navigate(to relativePath: String) {
        let cleaned = relativePath.hasPrefix("/") ? relativePath : "/\(relativePath)"
        currentRelativePath = cleaned
        guard let origin = verifiedOrigin,
              let targetURL = URL(string: cleaned, relativeTo: origin)?.absoluteURL
        else { return }
        webView?.load(URLRequest(url: targetURL))
    }

    public func reload() {
        webView?.reload()
    }

    public func zoomIn() {
        pageZoom = min(2.0, pageZoom + 0.1)
        webView?.pageZoom = CGFloat(pageZoom)
    }

    public func zoomOut() {
        pageZoom = max(0.7, pageZoom - 0.1)
        webView?.pageZoom = CGFloat(pageZoom)
    }

    public func resetZoom() {
        pageZoom = 1.0
        webView?.pageZoom = 1.0
    }
}

public struct WebShellView: NSViewRepresentable {
    public static let bridgeHandlerName = "yourOSNative"

    let profile: RuntimeProfile
    let verifiedOrigin: URL
    let bridgeGate: NativeBridgeGate
    @ObservedObject var navigationModel: WebShellNavigationModel
    let onPickWorkspaceFolder: (_ createIfMissing: Bool) async -> String?
    let onFocusMainWindow: () -> Void

    public init(
        profile: RuntimeProfile,
        verifiedOrigin: URL,
        bridgeGate: NativeBridgeGate,
        navigationModel: WebShellNavigationModel,
        onPickWorkspaceFolder: @escaping (_ createIfMissing: Bool) async -> String?,
        onFocusMainWindow: @escaping () -> Void
    ) {
        self.profile = profile
        self.verifiedOrigin = verifiedOrigin
        self.bridgeGate = bridgeGate
        self.navigationModel = navigationModel
        self.onPickWorkspaceFolder = onPickWorkspaceFolder
        self.onFocusMainWindow = onFocusMainWindow
    }

    public func makeCoordinator() -> Coordinator {
        Coordinator(
            profile: profile,
            verifiedOrigin: verifiedOrigin,
            bridgeGate: bridgeGate,
            navigationModel: navigationModel,
            onPickWorkspaceFolder: onPickWorkspaceFolder,
            onFocusMainWindow: onFocusMainWindow
        )
    }

    public func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()

        // Isolate development browser storage (cookies, localStorage, IndexedDB)
        // from production so dev builds never mutate or share user web storage.
        if let storeID = profile.webDataStoreIdentifier {
            config.websiteDataStore = WKWebsiteDataStore(forIdentifier: storeID)
        } else {
            config.websiteDataStore = .default()
        }

        let userContent = WKUserContentController()
        if let bootstrapJS = try? bridgeGate.mainFrameBootstrapScript() {
            let script = WKUserScript(
                source: bootstrapJS,
                injectionTime: .atDocumentStart,
                forMainFrameOnly: true
            )
            userContent.addUserScript(script)
        }
        userContent.add(WeakScriptMessageHandler(target: context.coordinator), name: Self.bridgeHandlerName)
        config.userContentController = userContent

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = true

        navigationModel.bind(webView: webView, verifiedOrigin: verifiedOrigin)
        let initialPath = navigationModel.currentRelativePath.hasPrefix("/")
            ? navigationModel.currentRelativePath
            : "/"
        if let startURL = URL(string: initialPath, relativeTo: verifiedOrigin)?.absoluteURL {
            webView.load(URLRequest(url: startURL))
        } else {
            webView.load(URLRequest(url: verifiedOrigin))
        }
        return webView
    }

    public func updateNSView(_ nsView: WKWebView, context: Context) {
        context.coordinator.verifiedOrigin = verifiedOrigin
        context.coordinator.bridgeGate = bridgeGate
    }

    public static func dismantleNSView(_ nsView: WKWebView, coordinator: Coordinator) {
        nsView.configuration.userContentController.removeScriptMessageHandler(forName: bridgeHandlerName)
    }

    // Avoid WKUserContentController strong retain cycles.
    private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
        weak var target: WKScriptMessageHandler?
        init(target: WKScriptMessageHandler) {
            self.target = target
        }
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            target?.userContentController(userContentController, didReceive: message)
        }
    }

    @MainActor
    public final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKDownloadDelegate {
        let profile: RuntimeProfile
        var verifiedOrigin: URL
        var bridgeGate: NativeBridgeGate
        weak var navigationModel: WebShellNavigationModel?
        let onPickWorkspaceFolder: (_ createIfMissing: Bool) async -> String?
        let onFocusMainWindow: () -> Void
        private var pinnedTLSDelegate: PinnedLocalhostTLSDelegate

        init(
            profile: RuntimeProfile,
            verifiedOrigin: URL,
            bridgeGate: NativeBridgeGate,
            navigationModel: WebShellNavigationModel,
            onPickWorkspaceFolder: @escaping (_ createIfMissing: Bool) async -> String?,
            onFocusMainWindow: @escaping () -> Void
        ) {
            self.profile = profile
            self.verifiedOrigin = verifiedOrigin
            self.bridgeGate = bridgeGate
            self.navigationModel = navigationModel
            self.onPickWorkspaceFolder = onPickWorkspaceFolder
            self.onFocusMainWindow = onFocusMainWindow
            self.pinnedTLSDelegate = PinnedLocalhostTLSDelegate(yourosHomeDirectory: profile.yourosHomeDirectory)
        }

        // MARK: - WKScriptMessageHandler (5-Gate Enforced)

        public func userContentController(
            _ userContentController: WKUserContentController,
            didReceive message: WKScriptMessage
        ) {
            guard message.name == WebShellView.bridgeHandlerName else { return }
            let secOrigin = message.frameInfo.securityOrigin
            let effectivePort: Int = {
                if secOrigin.port > 0 { return secOrigin.port }
                return secOrigin.protocol == "https" ? 443 : 80
            }()

            guard let bodyDict = message.body as? [String: Any] else { return }
            let envelope = BridgeMessageEnvelope(
                isMainFrame: message.frameInfo.isMainFrame,
                originProtocol: secOrigin.protocol,
                originHost: secOrigin.host,
                originPort: effectivePort,
                body: bodyDict
            )

            guard let command = try? bridgeGate.validate(envelope) else {
                // Silently reject unauthorized, subframe, wrong-origin, or malformed calls.
                return
            }

            let callbackID = bodyDict["requestId"] as? String
            weak let targetWebView = message.webView

            switch command {
            case .openExternalURL(let url):
                NSWorkspace.shared.open(url)
                replyToBridge(webView: targetWebView, requestId: callbackID, payload: ["ok": true])

            case .focusMainWindow:
                onFocusMainWindow()
                replyToBridge(webView: targetWebView, requestId: callbackID, payload: ["ok": true])

            case .getShellCapabilities:
                replyToBridge(
                    webView: targetWebView,
                    requestId: callbackID,
                    payload: [
                        "ok": true,
                        "platform": "macos",
                        "nativeFolderPicker": true,
                        "nativeNotifications": true,
                        "menuBar": true,
                    ]
                )

            case .pickWorkspaceFolder(let createIfMissing):
                Task { @MainActor in
                    let selected = await onPickWorkspaceFolder(createIfMissing)
                    replyToBridge(
                        webView: targetWebView,
                        requestId: callbackID,
                        payload: [
                            "ok": selected != nil,
                            "workspaceRoot": selected as Any,
                        ]
                    )
                }
            }
        }

        private func replyToBridge(webView: WKWebView?, requestId: String?, payload: [String: Any]) {
            guard let webView = webView,
                  let requestId = requestId,
                  requestId.range(of: "^[A-Za-z0-9_-]{1,64}$", options: .regularExpression) != nil,
                  let jsonData = try? JSONSerialization.data(withJSONObject: payload),
                  let jsonString = String(data: jsonData, encoding: .utf8)
            else { return }
            let js = "window.__yourOSMacBridgeResolve && window.__yourOSMacBridgeResolve(\"\(requestId)\", \(jsonString));"
            webView.evaluateJavaScript(js, completionHandler: nil)
        }

        // MARK: - WKNavigationDelegate

        public func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let url = navigationAction.request.url else {
                decisionHandler(.cancel)
                return
            }

            if navigationAction.shouldPerformDownload {
                decisionHandler(.download)
                return
            }

            let scheme = (url.scheme ?? "").lowercased()
            if scheme == "blob" || scheme == "about" {
                decisionHandler(.allow)
                return
            }

            if isSameVerifiedOrigin(url) {
                if navigationAction.targetFrame?.isMainFrame == true {
                    let rel = url.path.isEmpty ? "/" : url.path + (url.query.map { "?\($0)" } ?? "")
                    navigationModel?.currentRelativePath = rel
                }
                decisionHandler(.allow)
                return
            }

            // External http/https links open cleanly in the user's default browser
            // rather than loading untrusted external pages inside WKWebView.
            if scheme == "http" || scheme == "https" || scheme == "mailto" {
                if navigationAction.targetFrame?.isMainFrame == true || navigationAction.targetFrame == nil {
                    NSWorkspace.shared.open(url)
                }
                decisionHandler(.cancel)
                return
            }

            decisionHandler(.cancel)
        }

        public func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationResponse: WKNavigationResponse,
            decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
        ) {
            if !navigationResponse.canShowMIMEType {
                decisionHandler(.download)
                return
            }
            if let httpResponse = navigationResponse.response as? HTTPURLResponse,
               let disposition = httpResponse.value(forHTTPHeaderField: "Content-Disposition"),
               disposition.lowercased().contains("attachment") {
                decisionHandler(.download)
                return
            }
            decisionHandler(.allow)
        }

        // Scoped legacy localhost.crt TLS pinning ONLY when verifiedOrigin uses https.
        public func webView(
            _ webView: WKWebView,
            didReceive challenge: URLAuthenticationChallenge,
            completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
        ) {
            pinnedTLSDelegate.handleChallenge(challenge, completionHandler: completionHandler)
        }

        public func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            download.delegate = self
        }

        public func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            download.delegate = self
        }

        // MARK: - WKUIDelegate (target="_blank" & Native File Upload Panel)

        public func webView(
            _ webView: WKWebView,
            createWebViewWith configuration: WKWebViewConfiguration,
            for navigationAction: WKNavigationAction,
            windowFeatures: WKWindowFeatures
        ) -> WKWebView? {
            if let url = navigationAction.request.url {
                if isSameVerifiedOrigin(url) {
                    webView.load(URLRequest(url: url))
                } else if let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                    NSWorkspace.shared.open(url)
                }
            }
            return nil
        }

        public func webView(
            _ webView: WKWebView,
            runOpenPanelWith parameters: WKOpenPanelParameters,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping ([URL]?) -> Void
        ) {
            // Only allow native file upload dialogs initiated from the verified top-level local app.
            guard frame.isMainFrame,
                  frame.securityOrigin.host == (verifiedOrigin.host ?? "127.0.0.1")
            else {
                completionHandler(nil)
                return
            }

            let panel = NSOpenPanel()
            panel.canChooseFiles = true
            panel.canChooseDirectories = parameters.allowsDirectories
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.resolvesAliases = true

            panel.begin { response in
                if response == .OK {
                    completionHandler(panel.urls)
                } else {
                    completionHandler(nil)
                }
            }
        }

        public func webView(
            _ webView: WKWebView,
            requestMediaCapturePermissionFor origin: WKSecurityOrigin,
            initiatedByFrame frame: WKFrameInfo,
            type: WKMediaCaptureType,
            decisionHandler: @escaping (WKPermissionDecision) -> Void
        ) {
            let expectedScheme = (verifiedOrigin.scheme ?? "http").lowercased()
            let expectedHost = (verifiedOrigin.host ?? "127.0.0.1").lowercased()
            let expectedPort = verifiedOrigin.port ?? (expectedScheme == "https" ? 443 : 80)
            let originPort = origin.port > 0 ? origin.port : (origin.protocol == "https" ? 443 : 80)

            if frame.isMainFrame,
               type == .microphone,
               origin.protocol.lowercased() == expectedScheme,
               origin.host.lowercased() == expectedHost,
               originPort == expectedPort {
                decisionHandler(.grant)
            } else {
                decisionHandler(.deny)
            }
        }

        // MARK: - WKDownloadDelegate

        public func download(
            _ download: WKDownload,
            decideDestinationUsing response: URLResponse,
            suggestedFilename: String,
            completionHandler: @escaping (URL?) -> Void
        ) {
            let safeName = (suggestedFilename as NSString).lastPathComponent
            let cleanName = safeName.isEmpty ? "yourOS-download" : safeName
            let downloadsDir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            var candidate = downloadsDir.appendingPathComponent(cleanName)
            var suffix = 1
            let ext = candidate.pathExtension
            let stem = candidate.deletingPathExtension().lastPathComponent
            while FileManager.default.fileExists(atPath: candidate.path) {
                let nextName = ext.isEmpty ? "\(stem)-\(suffix)" : "\(stem)-\(suffix).\(ext)"
                candidate = downloadsDir.appendingPathComponent(nextName)
                suffix += 1
            }
            completionHandler(candidate)
        }

        private func isSameVerifiedOrigin(_ url: URL) -> Bool {
            let expectedScheme = (verifiedOrigin.scheme ?? "http").lowercased()
            let expectedHost = (verifiedOrigin.host ?? "127.0.0.1").lowercased()
            let expectedPort = verifiedOrigin.port ?? (expectedScheme == "https" ? 443 : 80)

            let candidateScheme = (url.scheme ?? "").lowercased()
            let candidateHost = (url.host ?? "").lowercased()
            let candidatePort = url.port ?? (candidateScheme == "https" ? 443 : 80)
            return candidateScheme == expectedScheme
                && candidateHost == expectedHost
                && candidatePort == expectedPort
        }
    }
}
