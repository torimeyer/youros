import Foundation

public enum MacHotkeyAction: String, Sendable, Codable, Equatable, CaseIterable {
    case quickCapture = "quick_capture"
    case openWindow = "open_window"
}

public enum MacSleepPolicy: String, Sendable, Codable, Equatable, CaseIterable {
    case allowNormalSleep = "allow_normal_sleep"
    case preventIdleSleepWhileAgentsRun = "prevent_idle_sleep_while_agents_run"
}

public struct MacPreferences: Sendable, Codable, Equatable {
    public static let defaultSpaceKeyCode: UInt32 = 49
    public static let defaultOptionModifiers: UInt32 = 2048
    public static let defaultHotkeyAction = MacHotkeyAction.quickCapture.rawValue
    public static let defaultSleepPolicy = MacSleepPolicy.allowNormalSleep.rawValue

    public static let allowedHotkeyActions: Set<String> = [
        MacHotkeyAction.quickCapture.rawValue,
        MacHotkeyAction.openWindow.rawValue,
    ]

    public static let allowedSleepPolicies: Set<String> = [
        MacSleepPolicy.allowNormalSleep.rawValue,
        MacSleepPolicy.preventIdleSleepWhileAgentsRun.rawValue,
        "keep_awake_on_power",
        "keep_awake_while_agents_run",
    ]

    public var hotkeyEnabled: Bool
    public var hotkeyKeyCode: UInt32
    public var hotkeyModifiers: UInt32
    public var hotkeyAction: String
    public var sleepPolicy: String

    public enum CodingKeys: String, CodingKey {
        case hotkeyEnabled = "hotkey_enabled"
        case hotkeyKeyCode = "hotkey_key_code"
        case hotkeyModifiers = "hotkey_modifiers"
        case hotkeyAction = "hotkey_action"
        case sleepPolicy = "sleep_policy"
    }

    private enum CamelCaseFallbackKeys: String, CodingKey {
        case hotkeyEnabled
        case hotkeyKeyCode
        case hotkeyModifiers
        case hotkeyAction
        case sleepPolicy
    }

    public init(
        hotkeyEnabled: Bool = true,
        hotkeyKeyCode: UInt32 = MacPreferences.defaultSpaceKeyCode,
        hotkeyModifiers: UInt32 = MacPreferences.defaultOptionModifiers,
        hotkeyAction: String = MacPreferences.defaultHotkeyAction,
        sleepPolicy: String = MacPreferences.defaultSleepPolicy
    ) {
        self.hotkeyEnabled = hotkeyEnabled
        self.hotkeyKeyCode = hotkeyKeyCode
        self.hotkeyModifiers = hotkeyModifiers
        self.hotkeyAction = Self.sanitizeHotkeyAction(hotkeyAction)
        self.sleepPolicy = Self.sanitizeSleepPolicy(sleepPolicy)
    }

    public var parsedHotkeyAction: MacHotkeyAction {
        MacHotkeyAction(rawValue: hotkeyAction) ?? .quickCapture
    }

    public init(from decoder: Decoder) throws {
        let snake = try decoder.container(keyedBy: CodingKeys.self)
        let camel = try decoder.container(keyedBy: CamelCaseFallbackKeys.self)

        self.hotkeyEnabled =
            try snake.decodeIfPresent(Bool.self, forKey: .hotkeyEnabled)
            ?? camel.decodeIfPresent(Bool.self, forKey: .hotkeyEnabled)
            ?? true

        self.hotkeyKeyCode =
            try snake.decodeIfPresent(UInt32.self, forKey: .hotkeyKeyCode)
            ?? camel.decodeIfPresent(UInt32.self, forKey: .hotkeyKeyCode)
            ?? Self.defaultSpaceKeyCode

        self.hotkeyModifiers =
            try snake.decodeIfPresent(UInt32.self, forKey: .hotkeyModifiers)
            ?? camel.decodeIfPresent(UInt32.self, forKey: .hotkeyModifiers)
            ?? Self.defaultOptionModifiers

        let rawAction =
            try snake.decodeIfPresent(String.self, forKey: .hotkeyAction)
            ?? camel.decodeIfPresent(String.self, forKey: .hotkeyAction)
            ?? Self.defaultHotkeyAction
        self.hotkeyAction = Self.sanitizeHotkeyAction(rawAction)

        let rawSleep =
            try snake.decodeIfPresent(String.self, forKey: .sleepPolicy)
            ?? camel.decodeIfPresent(String.self, forKey: .sleepPolicy)
            ?? Self.defaultSleepPolicy
        self.sleepPolicy = Self.sanitizeSleepPolicy(rawSleep)
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(hotkeyEnabled, forKey: .hotkeyEnabled)
        try container.encode(hotkeyKeyCode, forKey: .hotkeyKeyCode)
        try container.encode(hotkeyModifiers, forKey: .hotkeyModifiers)
        try container.encode(Self.sanitizeHotkeyAction(hotkeyAction), forKey: .hotkeyAction)
        try container.encode(Self.sanitizeSleepPolicy(sleepPolicy), forKey: .sleepPolicy)
    }

    public static func sanitizeHotkeyAction(_ raw: String) -> String {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return allowedHotkeyActions.contains(cleaned) ? cleaned : defaultHotkeyAction
    }

    public static func sanitizeSleepPolicy(_ raw: String) -> String {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return allowedSleepPolicies.contains(cleaned) ? cleaned : defaultSleepPolicy
    }
}

public struct MacPreferencesStore: Sendable {
    public let preferencesFileURL: URL

    public init(profile: RuntimeProfile) {
        self.preferencesFileURL = profile.macPreferencesURL
    }

    public init(yourosHomeDirectory: URL) {
        self.preferencesFileURL = yourosHomeDirectory.appendingPathComponent("mac_preferences.json", isDirectory: false)
    }

    public func load() -> MacPreferences {
        let url = preferencesFileURL
        guard FileManager.default.fileExists(atPath: url.path),
              let data = try? Data(contentsOf: url),
              let decoded = try? JSONDecoder().decode(MacPreferences.self, from: data) else {
            return MacPreferences()
        }
        return decoded
    }

    @discardableResult
    public func save(_ preferences: MacPreferences) throws -> MacPreferences {
        let sanitized = MacPreferences(
            hotkeyEnabled: preferences.hotkeyEnabled,
            hotkeyKeyCode: preferences.hotkeyKeyCode,
            hotkeyModifiers: preferences.hotkeyModifiers,
            hotkeyAction: preferences.hotkeyAction,
            sleepPolicy: preferences.sleepPolicy
        )
        let fm = FileManager.default
        let destination = preferencesFileURL
        let parentDir = destination.deletingLastPathComponent()
        try fm.createDirectory(
            at: parentDir,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let payload = try encoder.encode(sanitized)

        let tempURL = parentDir.appendingPathComponent(".mac_preferences.\(UUID().uuidString).tmp")
        try payload.write(to: tempURL, options: .atomic)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: tempURL.path)

        if fm.fileExists(atPath: destination.path) {
            _ = try fm.replaceItemAt(destination, withItemAt: tempURL)
        } else {
            try fm.moveItem(at: tempURL, to: destination)
        }
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destination.path)
        return sanitized
    }
}
