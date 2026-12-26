import AppKit
import Foundation
import UserNotifications
import YourOSCore

/// Connects read-only to /api/ws/notifications (with HTTP fallback while
/// reconnecting), deduplicates historical snapshots vs live events, and
/// delivers native macOS notifications via UNUserNotificationCenter.
@MainActor
public final class NotificationBridge: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    @Published public private(set) var unreadCount: Int = 0
    @Published public private(set) var socketConnected: Bool = false

    private let profile: RuntimeProfile
    private var deduplicator: NotificationDeduplicator
    private let onNavigateToRoute: (String) -> Void
    private let activePathProvider: () -> String

    private var wsTask: URLSessionWebSocketTask?
    private var listenTask: Task<Void, Never>?
    private var urlSession: URLSession?
    private var currentOrigin: URL?

    public init(
        profile: RuntimeProfile,
        deduplicator: NotificationDeduplicator,
        activePathProvider: @escaping () -> String,
        onNavigateToRoute: @escaping (String) -> Void
    ) {
        self.profile = profile
        self.deduplicator = deduplicator
        self.activePathProvider = activePathProvider
        self.onNavigateToRoute = onNavigateToRoute
        super.init()
    }

    public func configureNotificationCenterIfAvailable() {
        // UNUserNotificationCenter requires a valid bundled .app context.
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    public func start(verifiedOrigin: URL) {
        if currentOrigin == verifiedOrigin, listenTask != nil {
            return
        }
        stop()
        currentOrigin = verifiedOrigin

        let tlsDelegate = PinnedLocalhostTLSDelegate(yourosHomeDirectory: profile.yourosHomeDirectory)
        let session = URLSession(configuration: .default, delegate: tlsDelegate, delegateQueue: nil)
        self.urlSession = session

        listenTask = Task { @MainActor [weak self] in
            guard let self = self else { return }
            var backoffSeconds: Double = 2.0
            while !Task.isCancelled {
                let connected = await self.connectAndConsumeLoop(origin: verifiedOrigin, session: session)
                self.socketConnected = false
                if Task.isCancelled { break }
                if connected {
                    backoffSeconds = 2.0
                } else {
                    await self.pollHTTPFallbackOnce(origin: verifiedOrigin, session: session)
                    backoffSeconds = min(30.0, backoffSeconds * 2.0)
                }
                try? await Task.sleep(nanoseconds: UInt64(backoffSeconds * 1_000_000_000))
            }
        }
    }

    public func reconnectNow() {
        guard let origin = currentOrigin else { return }
        stop()
        start(verifiedOrigin: origin)
    }

    public func stop() {
        listenTask?.cancel()
        listenTask = nil
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
        urlSession?.invalidateAndCancel()
        urlSession = nil
        socketConnected = false
    }

    private func connectAndConsumeLoop(origin: URL, session: URLSession) async -> Bool {
        guard var components = URLComponents(url: origin, resolvingAgainstBaseURL: false) else {
            return false
        }
        components.scheme = (origin.scheme?.lowercased() == "https") ? "wss" : "ws"
        components.path = "/api/ws/notifications"
        guard let wsURL = components.url else { return false }

        let task = session.webSocketTask(with: wsURL)
        self.wsTask = task
        task.resume()
        var receivedAnyFrame = false

        while !Task.isCancelled {
            do {
                let message = try await task.receive()
                receivedAnyFrame = true
                self.socketConnected = true
                switch message {
                case .string(let text):
                    if let data = text.data(using: .utf8) {
                        handleFrameData(data)
                    }
                case .data(let data):
                    handleFrameData(data)
                @unknown default:
                    break
                }
            } catch {
                break
            }
        }
        task.cancel(with: .normalClosure, reason: nil)
        return receivedAnyFrame
    }

    private func pollHTTPFallbackOnce(origin: URL, session: URLSession) async {
        guard let url = URL(string: "/api/notifications", relativeTo: origin)?.absoluteURL else { return }
        do {
            let (data, response) = try await session.data(from: url)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200,
                  let list = try JSONSerialization.jsonObject(with: data) as? [[String: Any]]
            else { return }
            processSnapshotList(list)
        } catch {
            return
        }
    }

    private func handleFrameData(_ data: Data) {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let frameType = obj["type"] as? String
        else { return }

        if frameType == "ping" {
            return
        }
        if frameType == "snapshot", let items = obj["notifications"] as? [[String: Any]] {
            processSnapshotList(items)
            return
        }
        if (frameType == "notification_added" || frameType == "notification_updated"),
           let item = obj["notification"] as? [String: Any] {
            processLiveNotification(item)
        }
    }

    private func processSnapshotList(_ items: [[String: Any]]) {
        var unread = 0
        for item in items {
            let isRead = (item["read"] as? Bool) ?? false
            if !isRead { unread += 1 }
            if let id = item["id"] as? String {
                let createdAt = item["created_at"] as? String
                deduplicator.recordSnapshotItem(id: id, createdAt: createdAt)
            }
        }
        self.unreadCount = unread
    }

    private func processLiveNotification(_ item: [String: Any]) {
        guard let id = item["id"] as? String else { return }
        let title = (item["title"] as? String) ?? "yourOS"
        let body = (item["body"] as? String) ?? ""
        let nType = (item["type"] as? String) ?? "info"
        let isRead = (item["read"] as? Bool) ?? false
        let createdAt = item["created_at"] as? String
        let actionURL = item["action_url"] as? String

        if !isRead {
            unreadCount += 1
        }

        let isFocused = NSApplication.shared.isActive && (NSApplication.shared.keyWindow != nil)
        let activePath = activePathProvider()

        let shouldAlert = deduplicator.shouldDeliverLiveEvent(
            id: id,
            notificationType: nType,
            isRead: isRead,
            createdAt: createdAt,
            isMainWindowFocused: isFocused,
            activeFrontendPath: activePath
        )
        guard shouldAlert else { return }

        deliverSystemNotification(id: id, title: title, body: body, notificationType: nType, actionURL: actionURL)
    }

    private func deliverSystemNotification(
        id: String,
        title: String,
        body: String,
        notificationType: String,
        actionURL: String?
    ) {
        guard Bundle.main.bundleURL.pathExtension == "app" else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let targetRoute = resolveSafeRoute(notificationType: notificationType, actionURL: actionURL)
        content.userInfo = ["route": targetRoute, "notificationId": id]

        let request = UNNotificationRequest(identifier: "youros-\(id)", content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request, withCompletionHandler: nil)
    }

    private func resolveSafeRoute(notificationType: String, actionURL: String?) -> String {
        let lowerType = notificationType.lowercased()
        if lowerType.contains("approval") || lowerType.contains("agent") {
            return NavigationContract.path(for: .reviewApprovals)
        }
        if let raw = actionURL, raw.hasPrefix("/tasks") || raw.hasPrefix("/agents") || raw.hasPrefix("/specs") || raw.hasPrefix("/settings") {
            return String(raw.prefix(256))
        }
        return NavigationContract.path(for: .openWorkspace)
    }

    nonisolated public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .sound])
    }

    nonisolated public func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse,
        withCompletionHandler completionHandler: @escaping () -> Void
    ) {
        let route = (response.notification.request.content.userInfo["route"] as? String) ?? "/"
        Task { @MainActor in
            self.onNavigateToRoute(route)
        }
        completionHandler()
    }
}
