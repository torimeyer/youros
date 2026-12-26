import Foundation

public enum RuntimeMode: String, Sendable, Codable, Equatable {
    case development
    case release
}

public enum RuntimeIsolationError: Error, LocalizedError, Sendable, Equatable {
    case forbiddenProductionTarget(String)
    case forbiddenProductionPort(Int)
    case forbiddenProductionHome(String)

    public var errorDescription: String? {
        switch self {
        case .forbiddenProductionTarget(let label):
            return "Development runtime profile refuses to target production service '\(label)'."
        case .forbiddenProductionPort(let port):
            return "Development runtime profile refuses to use production port \(port)."
        case .forbiddenProductionHome(let path):
            return "Development runtime profile refuses to use production data directory '\(path)'."
        }
    }
}

public struct RuntimeProfile: Sendable, Equatable {
    public static let releaseBundleIdentifier = "com.getyouros.desktop"
    public static let developmentBundleIdentifier = "com.getyouros.desktop.dev"

    public static let releasePort = 8000
    public static let defaultDevelopmentPort = 18765

    public static let releaseBackendLabel = "com.youros.backend"
    public static let releaseWatchdogLabel = "com.youros.watchdog"
    public static let developmentBackendLabel = "com.youros.dev.backend"
    public static let developmentWatchdogLabel = "com.youros.dev.watchdog"

    public static let developmentWebDataStoreUUID = UUID(
        uuidString: "5F6D3E1C-8A94-4F2B-9E3A-1D7B2C4E8F90"
    )!

    public let mode: RuntimeMode
    public let bundleIdentifier: String
    public let host: String
    public let port: Int
    public let defaultScheme: String
    public let yourosHomeDirectory: URL
    public let defaultWorkspaceDirectory: URL?
    public let appSupportDirectory: URL
    public let launchAgentsDirectory: URL
    public let backendLabel: String
    public let watchdogLabel: String
    public let disableExternalDispatch: Bool
    public let webDataStoreIdentifier: UUID?

    public init(
        mode: RuntimeMode,
        bundleIdentifier: String,
        host: String = "127.0.0.1",
        port: Int,
        defaultScheme: String = "http",
        yourosHomeDirectory: URL,
        defaultWorkspaceDirectory: URL?,
        appSupportDirectory: URL,
        launchAgentsDirectory: URL,
        backendLabel: String,
        watchdogLabel: String,
        disableExternalDispatch: Bool,
        webDataStoreIdentifier: UUID?
    ) {
        self.mode = mode
        self.bundleIdentifier = bundleIdentifier
        self.host = host
        self.port = port
        self.defaultScheme = defaultScheme
        self.yourosHomeDirectory = yourosHomeDirectory
        self.defaultWorkspaceDirectory = defaultWorkspaceDirectory
        self.appSupportDirectory = appSupportDirectory
        self.launchAgentsDirectory = launchAgentsDirectory
        self.backendLabel = backendLabel
        self.watchdogLabel = watchdogLabel
        self.disableExternalDispatch = disableExternalDispatch
        self.webDataStoreIdentifier = webDataStoreIdentifier
    }

    public var logsDirectory: URL {
        yourosHomeDirectory.appendingPathComponent("logs", isDirectory: true)
    }

    public var lifecycleLockURL: URL {
        appSupportDirectory.appendingPathComponent("lifecycle.lock", isDirectory: false)
    }

    public var backendPlistURL: URL {
        launchAgentsDirectory.appendingPathComponent("\(backendLabel).plist", isDirectory: false)
    }

    public var watchdogPlistURL: URL {
        launchAgentsDirectory.appendingPathComponent("\(watchdogLabel).plist", isDirectory: false)
    }

    public var engineAuthSecretURL: URL {
        yourosHomeDirectory.appendingPathComponent("engine_auth_secret", isDirectory: false)
    }

    public var engineOwnerRecordURL: URL {
        yourosHomeDirectory.appendingPathComponent("engine_owner.json", isDirectory: false)
    }

    public var localhostCertificateURL: URL {
        yourosHomeDirectory.appendingPathComponent("localhost.crt", isDirectory: false)
    }

    public var macPreferencesURL: URL {
        yourosHomeDirectory.appendingPathComponent("mac_preferences.json", isDirectory: false)
    }

    public func originURL(scheme: String? = nil, portOverride: Int? = nil) -> URL {
        let rawScheme = (scheme ?? defaultScheme).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let effectiveScheme = (rawScheme == "https") ? "https" : "http"
        let effectivePort = portOverride ?? port
        var components = URLComponents()
        components.scheme = effectiveScheme
        components.host = host
        components.port = effectivePort
        if let built = components.url {
            return built
        }
        return URL(string: "\(effectiveScheme)://\(host):\(effectivePort)")!
    }

    public static func resolve(
        bundleIdentifier: String?,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        homeDirectory: URL = FileManager.default.homeDirectoryForCurrentUser
    ) -> RuntimeProfile {
        let normalizedHome = homeDirectory.standardizedFileURL
        let requestedProfile = environment["YOUROS_RUNTIME_PROFILE"]?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        let devModeFlag = environment["YOUROS_DEV_MODE"]?
            .trimmingCharacters(in: .whitespacesAndNewlines) == "1"
        let trimmedBundleID = bundleIdentifier?.trimmingCharacters(in: .whitespacesAndNewlines)

        let selectDevelopment =
            (requestedProfile == "development") ||
            devModeFlag ||
            (trimmedBundleID != releaseBundleIdentifier)

        let launchAgentsDir: URL
        if selectDevelopment,
           let customLaunchAgents = environment["YOUROS_DEV_LAUNCH_AGENTS_DIR"]?
               .trimmingCharacters(in: .whitespacesAndNewlines),
           !customLaunchAgents.isEmpty {
            launchAgentsDir = expandTildePath(customLaunchAgents, homeDirectory: normalizedHome)
        } else {
            launchAgentsDir = normalizedHome
                .appendingPathComponent("Library", isDirectory: true)
                .appendingPathComponent("LaunchAgents", isDirectory: true)
        }

        if !selectDevelopment {
            let releaseAppSupport = normalizedHome
                .appendingPathComponent("Library", isDirectory: true)
                .appendingPathComponent("Application Support", isDirectory: true)
                .appendingPathComponent("yourOS", isDirectory: true)
            let releaseHome = normalizedHome
                .appendingPathComponent(".youros", isDirectory: true)

            return RuntimeProfile(
                mode: .release,
                bundleIdentifier: releaseBundleIdentifier,
                host: "127.0.0.1",
                port: releasePort,
                defaultScheme: "http",
                yourosHomeDirectory: releaseHome,
                defaultWorkspaceDirectory: nil,
                appSupportDirectory: releaseAppSupport,
                launchAgentsDirectory: launchAgentsDir,
                backendLabel: releaseBackendLabel,
                watchdogLabel: releaseWatchdogLabel,
                disableExternalDispatch: false,
                webDataStoreIdentifier: nil
            )
        }

        let devAppSupport: URL
        if let customAppSupport = environment["YOUROS_DEV_APP_SUPPORT_DIR"]?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !customAppSupport.isEmpty {
            devAppSupport = expandTildePath(customAppSupport, homeDirectory: normalizedHome)
        } else {
            devAppSupport = normalizedHome
                .appendingPathComponent("Library", isDirectory: true)
                .appendingPathComponent("Application Support", isDirectory: true)
                .appendingPathComponent("yourOS-Dev", isDirectory: true)
        }

        let productionHomePath = normalizedHome
            .appendingPathComponent(".youros", isDirectory: true)
            .standardizedFileURL
            .path

        let defaultDevHome = devAppSupport.appendingPathComponent("youros-home", isDirectory: true)
        let resolvedDevHome: URL
        if let rawOverrideHome = environment["YOUROS_HOME"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !rawOverrideHome.isEmpty {
            let candidate = expandTildePath(rawOverrideHome, homeDirectory: normalizedHome)
            let candidatePath = candidate.standardizedFileURL.path
            if candidatePath == productionHomePath || candidatePath.hasPrefix(productionHomePath + "/") {
                resolvedDevHome = defaultDevHome
            } else {
                resolvedDevHome = candidate
            }
        } else {
            resolvedDevHome = defaultDevHome
        }

        let resolvedDevPort: Int
        if let rawPort = environment["YOUROS_DEV_PORT"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           let parsedPort = Int(rawPort),
           (1024...65535).contains(parsedPort),
           parsedPort != releasePort {
            resolvedDevPort = parsedPort
        } else {
            resolvedDevPort = defaultDevelopmentPort
        }

        let devWorkspace = devAppSupport.appendingPathComponent("workspace", isDirectory: true)

        return RuntimeProfile(
            mode: .development,
            bundleIdentifier: developmentBundleIdentifier,
            host: "127.0.0.1",
            port: resolvedDevPort,
            defaultScheme: "http",
            yourosHomeDirectory: resolvedDevHome,
            defaultWorkspaceDirectory: devWorkspace,
            appSupportDirectory: devAppSupport,
            launchAgentsDirectory: launchAgentsDir,
            backendLabel: developmentBackendLabel,
            watchdogLabel: developmentWatchdogLabel,
            disableExternalDispatch: true,
            webDataStoreIdentifier: developmentWebDataStoreUUID
        )
    }

    public func validateTargetLabel(_ label: String) throws {
        if mode == .development {
            if label == Self.releaseBackendLabel ||
                label == Self.releaseWatchdogLabel ||
                port == Self.releasePort {
                throw RuntimeIsolationError.forbiddenProductionTarget(label)
            }
        }
    }

    private static func expandTildePath(_ rawPath: String, homeDirectory: URL) -> URL {
        if rawPath == "~" {
            return homeDirectory
        }
        if rawPath.hasPrefix("~/") {
            let suffix = String(rawPath.dropFirst(2))
            return homeDirectory.appendingPathComponent(suffix, isDirectory: true).standardizedFileURL
        }
        return URL(fileURLWithPath: rawPath, isDirectory: true).standardizedFileURL
    }
}
