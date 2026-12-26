import Foundation

public struct EngineIdentity: Sendable, Codable, Equatable {
    public static let verifiedServiceName = "youros-engine"
    public static let currentSupportedSchemaVersion = 1

    public let service: String
    public let installMethod: String
    public let version: String
    public let apiSchemaVersion: Int
    public let executablePath: String
    public let bundlePath: String?
    public let protocolScheme: String
    public let port: Int
    public let pid: Int
    public let instanceId: String
    public let startedAt: String
    public let uptimeSeconds: Double
    public let ownerRecordPresent: Bool

    public enum CodingKeys: String, CodingKey {
        case service
        case installMethod = "install_method"
        case version
        case apiSchemaVersion = "api_schema_version"
        case executablePath = "executable_path"
        case bundlePath = "bundle_path"
        case protocolScheme = "protocol"
        case port
        case pid
        case instanceId = "instance_id"
        case startedAt = "started_at"
        case uptimeSeconds = "uptime_seconds"
        case ownerRecordPresent = "owner_record_present"
    }

    public init(
        service: String = EngineIdentity.verifiedServiceName,
        installMethod: String,
        version: String,
        apiSchemaVersion: Int = EngineIdentity.currentSupportedSchemaVersion,
        executablePath: String = "",
        bundlePath: String? = nil,
        protocolScheme: String = "http",
        port: Int,
        pid: Int,
        instanceId: String,
        startedAt: String = "",
        uptimeSeconds: Double = 0,
        ownerRecordPresent: Bool = false
    ) {
        self.service = service
        self.installMethod = installMethod
        self.version = version
        self.apiSchemaVersion = apiSchemaVersion
        self.executablePath = executablePath
        self.bundlePath = bundlePath
        self.protocolScheme = protocolScheme
        self.port = port
        self.pid = pid
        self.instanceId = instanceId
        self.startedAt = startedAt
        self.uptimeSeconds = uptimeSeconds
        self.ownerRecordPresent = ownerRecordPresent
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.service = try container.decode(String.self, forKey: .service)
        self.installMethod = try container.decode(String.self, forKey: .installMethod)
        self.version = try container.decodeIfPresent(String.self, forKey: .version) ?? "0.1.0"
        self.apiSchemaVersion = try container.decode(Int.self, forKey: .apiSchemaVersion)
        self.executablePath = try container.decodeIfPresent(String.self, forKey: .executablePath) ?? ""
        self.bundlePath = try container.decodeIfPresent(String.self, forKey: .bundlePath)
        self.protocolScheme = try container.decodeIfPresent(String.self, forKey: .protocolScheme) ?? "http"
        self.port = try container.decode(Int.self, forKey: .port)
        self.pid = try container.decode(Int.self, forKey: .pid)
        self.instanceId = try container.decode(String.self, forKey: .instanceId)
        self.startedAt = try container.decodeIfPresent(String.self, forKey: .startedAt) ?? ""
        self.uptimeSeconds = try container.decodeIfPresent(Double.self, forKey: .uptimeSeconds) ?? 0
        self.ownerRecordPresent = try container.decodeIfPresent(Bool.self, forKey: .ownerRecordPresent) ?? false
    }
}

public struct ChallengeVerificationRequest: Sendable, Codable, Equatable {
    public let nonce: String

    public init(nonce: String) {
        self.nonce = nonce
    }
}

public struct ChallengeVerificationResponse: Sendable, Codable, Equatable {
    public let service: String
    public let instanceId: String
    public let pid: Int
    public let port: Int
    public let protocolScheme: String
    public let apiSchemaVersion: Int
    public let hmacSha256: String

    public enum CodingKeys: String, CodingKey {
        case service
        case instanceId = "instance_id"
        case pid
        case port
        case protocolScheme = "protocol"
        case apiSchemaVersion = "api_schema_version"
        case hmacSha256 = "hmac_sha256"
    }

    public init(
        service: String = EngineIdentity.verifiedServiceName,
        instanceId: String,
        pid: Int,
        port: Int,
        protocolScheme: String = "http",
        apiSchemaVersion: Int = EngineIdentity.currentSupportedSchemaVersion,
        hmacSha256: String
    ) {
        self.service = service
        self.instanceId = instanceId
        self.pid = pid
        self.port = port
        self.protocolScheme = protocolScheme
        self.apiSchemaVersion = apiSchemaVersion
        self.hmacSha256 = hmacSha256
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.service = try container.decodeIfPresent(String.self, forKey: .service) ?? EngineIdentity.verifiedServiceName
        self.instanceId = try container.decode(String.self, forKey: .instanceId)
        self.pid = try container.decode(Int.self, forKey: .pid)
        self.port = try container.decode(Int.self, forKey: .port)
        self.protocolScheme = try container.decodeIfPresent(String.self, forKey: .protocolScheme) ?? "http"
        self.apiSchemaVersion = try container.decode(Int.self, forKey: .apiSchemaVersion)
        self.hmacSha256 = try container.decode(String.self, forKey: .hmacSha256)
    }
}

public typealias ChallengeResponse = ChallengeVerificationResponse

public struct AdoptCheckDecision: Sendable, Codable, Equatable {
    public let status: String
    public let canAdopt: Bool
    public let reversibleMigrationAvailable: Bool
    public let protocolMismatch: Bool
    public let recommendedAction: String
    public let recommendedProtocol: String?
    public let reason: String
    public let summary: String

    public enum CodingKeys: String, CodingKey {
        case status
        case canAdopt = "can_adopt"
        case reversibleMigrationAvailable = "reversible_migration_available"
        case protocolMismatch = "protocol_mismatch"
        case recommendedAction = "recommended_action"
        case recommendedProtocol = "recommended_protocol"
        case reason
        case summary
    }

    public init(
        status: String,
        canAdopt: Bool,
        reversibleMigrationAvailable: Bool,
        protocolMismatch: Bool,
        recommendedAction: String,
        recommendedProtocol: String?,
        reason: String,
        summary: String
    ) {
        self.status = status
        self.canAdopt = canAdopt
        self.reversibleMigrationAvailable = reversibleMigrationAvailable
        self.protocolMismatch = protocolMismatch
        self.recommendedAction = recommendedAction
        self.recommendedProtocol = recommendedProtocol
        self.reason = reason
        self.summary = summary
    }
}

public struct MenubarSummary: Sendable, Codable, Equatable {
    public let engineStatus: String
    public let runningAgents: Int
    public let pendingApprovals: Int
    public let tasksCompletedToday: Int
    public let badgeCount: Int
    public let badgeKind: String
    public let summaryLine: String
    public let checkedAt: String

    public enum CodingKeys: String, CodingKey {
        case engineStatus = "engine_status"
        case runningAgents = "running_agents"
        case pendingApprovals = "pending_approvals"
        case tasksCompletedToday = "tasks_completed_today"
        case badgeCount = "badge_count"
        case badgeKind = "badge_kind"
        case summaryLine = "summary_line"
        case checkedAt = "checked_at"
    }

    public init(
        engineStatus: String,
        runningAgents: Int,
        pendingApprovals: Int,
        tasksCompletedToday: Int,
        badgeCount: Int,
        badgeKind: String,
        summaryLine: String,
        checkedAt: String
    ) {
        self.engineStatus = engineStatus
        self.runningAgents = runningAgents
        self.pendingApprovals = pendingApprovals
        self.tasksCompletedToday = tasksCompletedToday
        self.badgeCount = badgeCount
        self.badgeKind = badgeKind
        self.summaryLine = summaryLine
        self.checkedAt = checkedAt
    }
}

public struct LifecycleCheck: Sendable, Codable, Equatable {
    public let safe: Bool
    public let requiresConfirmation: Bool
    public let runningAgents: Int
    public let pendingApprovals: Int
    public let warning: String?

    public enum CodingKeys: String, CodingKey {
        case safe
        case requiresConfirmation = "requires_confirmation"
        case runningAgents = "running_agents"
        case pendingApprovals = "pending_approvals"
        case warning
    }

    public init(
        safe: Bool,
        requiresConfirmation: Bool,
        runningAgents: Int,
        pendingApprovals: Int,
        warning: String?
    ) {
        self.safe = safe
        self.requiresConfirmation = requiresConfirmation
        self.runningAgents = runningAgents
        self.pendingApprovals = pendingApprovals
        self.warning = warning
    }
}

public struct WorkspaceSaveResult: Sendable, Codable, Equatable {
    public let configured: Bool
    public let needsFolderChoice: Bool
    public let workspaceRoot: String?
    public let created: Bool
    public let source: String

    public enum CodingKeys: String, CodingKey {
        case configured
        case needsFolderChoice = "needs_folder_choice"
        case workspaceRoot = "workspace_root"
        case created
        case source
    }

    public init(
        configured: Bool,
        needsFolderChoice: Bool,
        workspaceRoot: String?,
        created: Bool = false,
        source: String
    ) {
        self.configured = configured
        self.needsFolderChoice = needsFolderChoice
        self.workspaceRoot = workspaceRoot
        self.created = created
        self.source = source
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.configured = try container.decode(Bool.self, forKey: .configured)
        self.needsFolderChoice = try container.decode(Bool.self, forKey: .needsFolderChoice)
        self.workspaceRoot = try container.decodeIfPresent(String.self, forKey: .workspaceRoot)
        self.created = try container.decodeIfPresent(Bool.self, forKey: .created) ?? false
        self.source = try container.decodeIfPresent(String.self, forKey: .source) ?? "settings"
    }
}

public struct SemanticVersion: Sendable, Equatable, Comparable {
    public let major: Int
    public let minor: Int
    public let patch: Int

    public init(major: Int, minor: Int, patch: Int) {
        self.major = major
        self.minor = minor
        self.patch = patch
    }

    public init?(parsing raw: String) {
        var cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.hasPrefix("v") || cleaned.hasPrefix("V") {
            cleaned.removeFirst()
        }
        if let dashIndex = cleaned.firstIndex(of: "-") {
            cleaned = String(cleaned[..<dashIndex])
        }
        if let plusIndex = cleaned.firstIndex(of: "+") {
            cleaned = String(cleaned[..<plusIndex])
        }
        let parts = cleaned.split(separator: ".", omittingEmptySubsequences: false)
        guard !parts.isEmpty, parts.count <= 4 else {
            return nil
        }
        guard let major = Int(parts[0]) else {
            return nil
        }
        let minor: Int
        if parts.count >= 2 {
            guard let parsedMinor = Int(parts[1]) else { return nil }
            minor = parsedMinor
        } else {
            minor = 0
        }
        let patch: Int
        if parts.count >= 3 {
            guard let parsedPatch = Int(parts[2]) else { return nil }
            patch = parsedPatch
        } else {
            patch = 0
        }
        self.major = major
        self.minor = minor
        self.patch = patch
    }

    public static func < (lhs: SemanticVersion, rhs: SemanticVersion) -> Bool {
        if lhs.major != rhs.major { return lhs.major < rhs.major }
        if lhs.minor != rhs.minor { return lhs.minor < rhs.minor }
        return lhs.patch < rhs.patch
    }

    public static func compare(_ lhsRaw: String, _ rhsRaw: String) -> ComparisonResult {
        guard let lhs = SemanticVersion(parsing: lhsRaw),
              let rhs = SemanticVersion(parsing: rhsRaw) else {
            return lhsRaw.compare(rhsRaw, options: .numeric)
        }
        if lhs < rhs { return .orderedAscending }
        if lhs > rhs { return .orderedDescending }
        return .orderedSame
    }
}
