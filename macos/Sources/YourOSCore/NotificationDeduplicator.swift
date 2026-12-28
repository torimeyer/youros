import Foundation

public struct EngineNotificationItem: Sendable, Codable, Equatable {
    public let id: String
    public let type: String
    public let title: String
    public let body: String
    public let actionLabel: String?
    public let actionUrl: String?
    public let read: Bool
    public let createdAt: String
    public let expiresAt: String?
    public let isExplicitlyExpiredOrHandled: Bool

    public enum CodingKeys: String, CodingKey {
        case id
        case type
        case title
        case body
        case actionLabel = "action_label"
        case actionUrl = "action_url"
        case read
        case createdAt = "created_at"
        case expiresAt = "expires_at"
        case expired
        case approved
        case metadata
    }

    private enum MetadataKeys: String, CodingKey {
        case expiresAt = "expires_at"
        case expired
        case approved
        case status
    }

    public init(
        id: String,
        type: String,
        title: String,
        body: String,
        actionLabel: String? = nil,
        actionUrl: String? = nil,
        read: Bool = false,
        createdAt: String,
        expiresAt: String? = nil,
        isExplicitlyExpiredOrHandled: Bool = false
    ) {
        self.id = id
        self.type = type
        self.title = title
        self.body = body
        self.actionLabel = actionLabel
        self.actionUrl = actionUrl
        self.read = read
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.isExplicitlyExpiredOrHandled = isExplicitlyExpiredOrHandled
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try container.decode(String.self, forKey: .id)
        self.type = try container.decodeIfPresent(String.self, forKey: .type) ?? "info"
        self.title = try container.decodeIfPresent(String.self, forKey: .title) ?? ""
        self.body = try container.decodeIfPresent(String.self, forKey: .body) ?? ""
        self.actionLabel = try container.decodeIfPresent(String.self, forKey: .actionLabel)
        self.actionUrl = try container.decodeIfPresent(String.self, forKey: .actionUrl)
        self.read = try container.decodeIfPresent(Bool.self, forKey: .read) ?? false
        self.createdAt = try container.decodeIfPresent(String.self, forKey: .createdAt) ?? ""

        let topExpires = try container.decodeIfPresent(String.self, forKey: .expiresAt)
        let topExpiredFlag = try container.decodeIfPresent(Bool.self, forKey: .expired) ?? false
        let topApprovedFlag = try container.decodeIfPresent(Bool.self, forKey: .approved) ?? false

        var metaExpires: String?
        var metaExpiredFlag = false
        var metaApprovedFlag = false
        if container.contains(.metadata),
           let meta = try? container.nestedContainer(keyedBy: MetadataKeys.self, forKey: .metadata) {
            metaExpires = try? meta.decodeIfPresent(String.self, forKey: .expiresAt)
            metaExpiredFlag = (try? meta.decodeIfPresent(Bool.self, forKey: .expired)) ?? false
            metaApprovedFlag = (try? meta.decodeIfPresent(Bool.self, forKey: .approved)) ?? false
            if let status = (try? meta.decodeIfPresent(String.self, forKey: .status))?.lowercased(),
               status == "expired" || status == "approved" || status == "dismissed" {
                metaExpiredFlag = true
            }
        }

        self.expiresAt = topExpires ?? metaExpires
        self.isExplicitlyExpiredOrHandled =
            topExpiredFlag || topApprovedFlag || metaExpiredFlag || metaApprovedFlag
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(id, forKey: .id)
        try container.encode(type, forKey: .type)
        try container.encode(title, forKey: .title)
        try container.encode(body, forKey: .body)
        try container.encodeIfPresent(actionLabel, forKey: .actionLabel)
        try container.encodeIfPresent(actionUrl, forKey: .actionUrl)
        try container.encode(read, forKey: .read)
        try container.encode(createdAt, forKey: .createdAt)
        try container.encodeIfPresent(expiresAt, forKey: .expiresAt)
        if isExplicitlyExpiredOrHandled {
            try container.encode(true, forKey: .expired)
        }
    }
}

public enum NotificationStreamEvent: Sendable, Equatable {
    case snapshot([EngineNotificationItem])
    case notificationAdded(EngineNotificationItem)
    case notificationUpdated(EngineNotificationItem)
    case ping
    case unknown(String)
}

public struct NotificationDeduplicator: Sendable {
    public static let urgentNotificationTypes: Set<String> = [
        "approval_needed",
        "approval_required",
        "agent_failed",
    ]

    public static let approvalNotificationTypes: Set<String> = [
        "approval_needed",
        "approval_required",
    ]

    public let ringBufferCapacity: Int
    public let approvalTTLSeconds: TimeInterval

    public private(set) var hasSeededSnapshot: Bool = false
    public private(set) var highWaterCreatedAt: Date?
    private var ringBufferOrder: [String] = []
    private var ringBufferSet: Set<String> = []

    public init(
        ringBufferCapacity: Int = 256,
        approvalTTLSeconds: TimeInterval = 15 * 60
    ) {
        self.ringBufferCapacity = max(16, ringBufferCapacity)
        self.approvalTTLSeconds = max(1, approvalTTLSeconds)
    }

    public init(
        suiteName: String?,
        ringBufferCapacity: Int = 256,
        approvalTTLSeconds: TimeInterval = 15 * 60
    ) {
        _ = suiteName
        self.ringBufferCapacity = max(16, ringBufferCapacity)
        self.approvalTTLSeconds = max(1, approvalTTLSeconds)
    }

    public mutating func recordSnapshotItem(id: String, createdAt: String?) {
        hasSeededSnapshot = true
        let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        recordSeenID(trimmed)
        if let createdAt, let itemDate = Self.parseISO8601(createdAt) {
            advanceHighWater(to: itemDate)
        }
    }

    public mutating func shouldDeliverLiveEvent(
        id: String,
        notificationType: String,
        isRead: Bool,
        createdAt: String?,
        expiresAt: String? = nil,
        isMainWindowFocused: Bool,
        activeFrontendPath: String,
        referenceNow: Date? = nil
    ) -> Bool {
        let candidate = EngineNotificationItem(
            id: id,
            type: notificationType,
            title: "",
            body: "",
            read: isRead,
            createdAt: createdAt ?? "",
            expiresAt: expiresAt
        )
        return evaluateLiveCandidate(
            candidate,
            isMainWindowFocused: isMainWindowFocused,
            activeFrontendPath: activeFrontendPath,
            referenceNow: referenceNow
        ) != nil
    }

    public var trackedNotificationIDs: Set<String> {
        ringBufferSet
    }

    public static func decodeWebSocketFrame(_ data: Data) throws -> NotificationStreamEvent {
        struct Envelope: Decodable {
            let type: String
            let notifications: [EngineNotificationItem]?
            let notification: EngineNotificationItem?
        }

        let decoder = JSONDecoder()
        let envelope = try decoder.decode(Envelope.self, from: data)
        switch envelope.type {
        case "snapshot":
            return .snapshot(envelope.notifications ?? [])
        case "notification_added":
            if let nested = envelope.notification {
                return .notificationAdded(nested)
            }
            let flat = try decoder.decode(EngineNotificationItem.self, from: data)
            return .notificationAdded(flat)
        case "notification_updated":
            if let nested = envelope.notification {
                return .notificationUpdated(nested)
            }
            let flat = try decoder.decode(EngineNotificationItem.self, from: data)
            return .notificationUpdated(flat)
        case "ping":
            return .ping
        default:
            return .unknown(envelope.type)
        }
    }

    @discardableResult
    public mutating func processJSONFrame(
        _ data: Data,
        isMainWindowFocused: Bool,
        activeFrontendPath: String,
        referenceNow: Date? = nil
    ) throws -> [EngineNotificationItem] {
        let event = try Self.decodeWebSocketFrame(data)
        return process(
            event: event,
            isMainWindowFocused: isMainWindowFocused,
            activeFrontendPath: activeFrontendPath,
            referenceNow: referenceNow
        )
    }

    @discardableResult
    public mutating func process(
        event: NotificationStreamEvent,
        isMainWindowFocused: Bool,
        activeFrontendPath: String,
        referenceNow: Date? = nil
    ) -> [EngineNotificationItem] {
        switch event {
        case .snapshot(let items):
            hasSeededSnapshot = true
            for item in items {
                recordSeenID(item.id)
                if let itemDate = Self.parseISO8601(item.createdAt) {
                    advanceHighWater(to: itemDate)
                }
            }
            // Initial snapshot must never trigger native banners.
            return []

        case .notificationAdded(let item), .notificationUpdated(let item):
            guard let deliverable = evaluateLiveCandidate(
                item,
                isMainWindowFocused: isMainWindowFocused,
                activeFrontendPath: activeFrontendPath,
                referenceNow: referenceNow
            ) else {
                return []
            }
            return [deliverable]

        case .ping, .unknown:
            return []
        }
    }

    private mutating func evaluateLiveCandidate(
        _ item: EngineNotificationItem,
        isMainWindowFocused: Bool,
        activeFrontendPath: String,
        referenceNow: Date?
    ) -> EngineNotificationItem? {
        guard !item.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }

        // Suppress already-seen IDs in the deduplication ring buffer.
        if ringBufferSet.contains(item.id) {
            return nil
        }

        // Read notifications never surface as banners; still record ID so subsequent updates stay silent.
        if item.read {
            recordSeenID(item.id)
            return nil
        }

        let itemDate = Self.parseISO8601(item.createdAt)
        if let itemDate, let currentHighWater = highWaterCreatedAt, itemDate < currentHighWater {
            recordSeenID(item.id)
            return nil
        }

        let normalizedType = item.type.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        // Suppress expired or already-handled approval prompts.
        if Self.approvalNotificationTypes.contains(normalizedType) {
            if isApprovalExpired(item, createdAtDate: itemDate, referenceNow: referenceNow) {
                recordSeenID(item.id)
                return nil
            }
        }

        // Record as seen and advance high-water mark before focus filtering so routine focused items do not replay later.
        recordSeenID(item.id)
        if let itemDate {
            advanceHighWater(to: itemDate)
        }

        if isMainWindowFocused {
            let isUrgent = Self.urgentNotificationTypes.contains(normalizedType)
            if !isUrgent {
                return nil
            }
            if Self.normalizedBasePath(activeFrontendPath) == "/agents" {
                return nil
            }
        }

        return item
    }

    private func isApprovalExpired(
        _ item: EngineNotificationItem,
        createdAtDate: Date?,
        referenceNow: Date?
    ) -> Bool {
        if item.isExplicitlyExpiredOrHandled {
            return true
        }
        let clockNow = referenceNow ?? Date()
        if let expiresRaw = item.expiresAt,
           let expiresDate = Self.parseISO8601(expiresRaw),
           expiresDate <= clockNow {
            return true
        }
        if let explicitNow = referenceNow,
           let createdAtDate,
           explicitNow.timeIntervalSince(createdAtDate) > approvalTTLSeconds {
            return true
        }
        return false
    }

    private mutating func advanceHighWater(to date: Date) {
        if let existing = highWaterCreatedAt {
            if date > existing {
                highWaterCreatedAt = date
            }
        } else {
            highWaterCreatedAt = date
        }
    }

    private mutating func recordSeenID(_ id: String) {
        guard !ringBufferSet.contains(id) else {
            return
        }
        if ringBufferOrder.count >= ringBufferCapacity {
            let evicted = ringBufferOrder.removeFirst()
            ringBufferSet.remove(evicted)
        }
        ringBufferOrder.append(id)
        ringBufferSet.insert(id)
    }

    public static func normalizedBasePath(_ rawPath: String) -> String {
        let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return "/"
        }
        let withoutQuery = trimmed.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? trimmed
        let withoutFragment = withoutQuery.split(separator: "#", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? withoutQuery
        if withoutFragment == "/" {
            return "/"
        }
        var result = withoutFragment.hasPrefix("/") ? withoutFragment : "/\(withoutFragment)"
        while result.count > 1 && result.hasSuffix("/") {
            result.removeLast()
        }
        return result
    }

    public static func parseISO8601(_ raw: String) -> Date? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return nil
        }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let parsed = fractional.date(from: trimmed) {
            return parsed
        }
        let standard = ISO8601DateFormatter()
        standard.formatOptions = [.withInternetDateTime]
        return standard.date(from: trimmed)
    }
}
