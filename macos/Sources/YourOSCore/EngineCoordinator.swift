import Combine
import Foundation

public enum EngineLaunchState: Sendable, Equatable {
    case checking(message: String)
    case launchedFromMountedDMG(bundlePath: String)
    case freshInstallStarting(attempt: Int)
    case stopped(reason: String)
    case ready(identity: EngineIdentity, verifiedOrigin: URL)
    case terminalMigrationPrompt(identity: EngineIdentity, decision: AdoptCheckDecision)
    case migrationCancelled(terminalOrigin: String)
    case portOccupiedByForeignApp(port: Int, detail: String)
    case incompatibleVersion(identity: EngineIdentity, reason: String, isDowngrade: Bool)
    case relocationConfirmationNeeded(candidates: [URL])
    case startupFailed(summary: String, logPath: String, canRepair: Bool)
}

public enum PortProbeOutcome: Sendable, Equatable {
    case unreachable
    case yourosIdentity(EngineIdentity, scheme: String)
    case foreignService(detail: String)
}

public enum EngineAPIError: Error, LocalizedError, Sendable, Equatable {
    case invalidURL(String)
    case unexpectedHTTPStatus(Int, String)
    case decodingFailed(String)
    case transportFailed(String)

    public var errorDescription: String? {
        switch self {
        case .invalidURL(let raw):
            return "Invalid engine API URL '\(raw)'."
        case .unexpectedHTTPStatus(let code, let detail):
            if detail.isEmpty {
                return "Engine API returned HTTP \(code)."
            }
            return "Engine API returned HTTP \(code): \(detail)"
        case .decodingFailed(let detail):
            return "Could not decode engine API response: \(detail)"
        case .transportFailed(let detail):
            return "Engine API network request failed: \(detail)"
        }
    }
}

public protocol EngineProbing: Sendable {
    func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome
    func verifyChallenge(
        scheme: String,
        port: Int,
        nonce: String
    ) async throws -> ChallengeVerificationResponse
    func checkAdoption(
        scheme: String,
        port: Int,
        identity: EngineIdentity,
        expectedMinSchema: Int,
        expectedMaxSchema: Int,
        callerInstallMethod: String,
        callerProtocol: String
    ) async throws -> AdoptCheckDecision
    func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary
    func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck
    func saveWorkspace(
        origin: URL,
        folderPath: String,
        createIfMissing: Bool
    ) async throws -> WorkspaceSaveResult
}

public extension EngineProbing {
    func checkAdoption(
        scheme: String,
        port: Int,
        identity: EngineIdentity,
        expectedMinSchema: Int,
        expectedMaxSchema: Int,
        callerInstallMethod: String,
        callerProtocol: String
    ) async throws -> AdoptCheckDecision {
        EngineCoordinator.evaluateLocalAdoption(
            identity: identity,
            expectedMinSchema: expectedMinSchema,
            expectedMaxSchema: expectedMaxSchema,
            callerInstallMethod: callerInstallMethod,
            callerProtocol: callerProtocol
        )
    }

    func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
        LifecycleCheck(
            safe: true,
            requiresConfirmation: false,
            runningAgents: 0,
            pendingApprovals: 0,
            warning: nil
        )
    }

    func fetchMenubarSummary(baseURL: URL) async throws -> MenubarSummary {
        try await fetchMenubarSummary(origin: baseURL)
    }

    func fetchLifecycleCheck(baseURL: URL) async throws -> LifecycleCheck {
        try await fetchLifecycleCheck(origin: baseURL)
    }

    func saveWorkspace(
        baseURL: URL,
        folderPath: String,
        createIfMissing: Bool = false
    ) async throws -> WorkspaceSaveResult {
        try await saveWorkspace(
            origin: baseURL,
            folderPath: folderPath,
            createIfMissing: createIfMissing
        )
    }
}

public final class EngineAPIClient: EngineProbing, @unchecked Sendable {
    public let profile: RuntimeProfile
    public let session: URLSession
    private let tlsDelegate: PinnedLocalhostTLSDelegate

    public init(
        profile: RuntimeProfile,
        requestTimeoutSeconds: TimeInterval = 3.0,
        resourceTimeoutSeconds: TimeInterval = 5.0
    ) {
        self.profile = profile
        self.tlsDelegate = PinnedLocalhostTLSDelegate(profile: profile)
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = requestTimeoutSeconds
        config.timeoutIntervalForResource = resourceTimeoutSeconds
        config.waitsForConnectivity = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        self.session = URLSession(configuration: config, delegate: tlsDelegate, delegateQueue: nil)
    }

    public func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome {
        let certExists = FileManager.default.fileExists(atPath: profile.localhostCertificateURL.path)
        let normalizedPreferred = preferredScheme?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        var schemesToTry: [String] = []
        if normalizedPreferred == "https" || certExists {
            schemesToTry = ["https", "http"]
        } else {
            schemesToTry = ["http"]
        }

        var foreignDetail: String?

        for scheme in schemesToTry {
            let identityURL = profile.originURL(scheme: scheme).appendingPathComponent("api/engine/identity")
            var request = URLRequest(url: identityURL)
            request.httpMethod = "GET"
            request.setValue("application/json", forHTTPHeaderField: "Accept")

            do {
                let (data, response) = try await session.data(for: request)
                guard let http = response as? HTTPURLResponse else {
                    foreignDetail = "Non-HTTP response on \(scheme)://\(profile.host):\(profile.port)"
                    continue
                }
                if http.statusCode == 200,
                   let decoded = try? JSONDecoder().decode(EngineIdentity.self, from: data),
                   decoded.service == EngineIdentity.verifiedServiceName,
                   !decoded.instanceId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    return .yourosIdentity(decoded, scheme: scheme)
                }
                foreignDetail = "Unrecognized service responded with HTTP \(http.statusCode) on \(scheme)://\(profile.host):\(profile.port)."
            } catch let urlError as URLError {
                switch urlError.code {
                case .serverCertificateUntrusted,
                     .serverCertificateHasBadDate,
                     .serverCertificateHasUnknownRoot,
                     .serverCertificateNotYetValid,
                     .secureConnectionFailed,
                     .clientCertificateRejected:
                    if scheme == "https" {
                        foreignDetail = "An untrusted TLS service is listening on \(profile.host):\(profile.port)."
                    }
                case .cannotConnectToHost,
                     .cannotFindHost,
                     .networkConnectionLost,
                     .notConnectedToInternet,
                     .timedOut:
                    continue
                default:
                    continue
                }
            } catch {
                continue
            }
        }

        if let foreignDetail {
            return .foreignService(detail: foreignDetail)
        }
        return .unreachable
    }

    public func verifyChallenge(
        scheme: String,
        port: Int,
        nonce: String
    ) async throws -> ChallengeVerificationResponse {
        let url = profile.originURL(scheme: scheme, portOverride: port)
            .appendingPathComponent("api/engine/verify-challenge")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONEncoder().encode(ChallengeVerificationRequest(nonce: nonce))

        let (data, response) = try await performRequest(request)
        guard response.statusCode == 200 else {
            let bodyText = String(data: data.prefix(256), encoding: .utf8) ?? ""
            throw EngineAPIError.unexpectedHTTPStatus(response.statusCode, bodyText)
        }
        do {
            return try JSONDecoder().decode(ChallengeVerificationResponse.self, from: data)
        } catch {
            throw EngineAPIError.decodingFailed(error.localizedDescription)
        }
    }

    public func checkAdoption(
        scheme: String,
        port: Int,
        identity: EngineIdentity,
        expectedMinSchema: Int,
        expectedMaxSchema: Int,
        callerInstallMethod: String,
        callerProtocol: String
    ) async throws -> AdoptCheckDecision {
        struct AdoptRequestPayload: Encodable {
            let candidate_identity: EngineIdentity
            let expected_min_schema: Int
            let expected_max_schema: Int
            let caller_install_method: String
            let caller_protocol: String
        }

        let url = profile.originURL(scheme: scheme, portOverride: port)
            .appendingPathComponent("api/engine/adopt-check")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONEncoder().encode(
            AdoptRequestPayload(
                candidate_identity: identity,
                expected_min_schema: expectedMinSchema,
                expected_max_schema: expectedMaxSchema,
                caller_install_method: callerInstallMethod,
                caller_protocol: callerProtocol
            )
        )

        do {
            let (data, response) = try await performRequest(request)
            if response.statusCode == 200,
               let decoded = try? JSONDecoder().decode(AdoptCheckDecision.self, from: data) {
                return decoded
            }
        } catch {
            // Fall back to deterministic local evaluation if endpoint is unreachable during transition.
        }

        return EngineCoordinator.evaluateLocalAdoption(
            identity: identity,
            expectedMinSchema: expectedMinSchema,
            expectedMaxSchema: expectedMaxSchema,
            callerInstallMethod: callerInstallMethod,
            callerProtocol: callerProtocol
        )
    }

    public func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary {
        let url = origin.appendingPathComponent("api/menubar/summary")
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await performRequest(request)
        guard response.statusCode == 200 else {
            throw EngineAPIError.unexpectedHTTPStatus(response.statusCode, "")
        }
        do {
            return try JSONDecoder().decode(MenubarSummary.self, from: data)
        } catch {
            throw EngineAPIError.decodingFailed(error.localizedDescription)
        }
    }

    public func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
        let url = origin.appendingPathComponent("api/menubar/lifecycle-check")
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await performRequest(request)
        guard response.statusCode == 200 else {
            throw EngineAPIError.unexpectedHTTPStatus(response.statusCode, "")
        }
        do {
            return try JSONDecoder().decode(LifecycleCheck.self, from: data)
        } catch {
            throw EngineAPIError.decodingFailed(error.localizedDescription)
        }
    }

    public func saveWorkspace(
        origin: URL,
        folderPath: String,
        createIfMissing: Bool
    ) async throws -> WorkspaceSaveResult {
        struct SaveWorkspacePayload: Encodable {
            let path: String
            let create_if_missing: Bool
        }
        let url = origin.appendingPathComponent("api/onboarding/workspace")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONEncoder().encode(
            SaveWorkspacePayload(
                path: folderPath,
                create_if_missing: createIfMissing
            )
        )
        let (data, response) = try await performRequest(request)
        guard (200...299).contains(response.statusCode) else {
            let bodyText = String(data: data.prefix(256), encoding: .utf8) ?? ""
            throw EngineAPIError.unexpectedHTTPStatus(response.statusCode, bodyText)
        }
        do {
            return try JSONDecoder().decode(WorkspaceSaveResult.self, from: data)
        } catch {
            throw EngineAPIError.decodingFailed(error.localizedDescription)
        }
    }

    private func performRequest(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                throw EngineAPIError.transportFailed("Non-HTTP URLResponse")
            }
            return (data, http)
        } catch let apiError as EngineAPIError {
            throw apiError
        } catch {
            throw EngineAPIError.transportFailed(error.localizedDescription)
        }
    }
}

public struct PreUpdateBackupReceipt: Sendable, Equatable {
    public let backupDirectory: URL
    public let previousVersion: String
    public let targetVersion: String
    public let skippedOversized: [String]
    public let skippedBudget: [String]

    public init(
        backupDirectory: URL,
        previousVersion: String,
        targetVersion: String,
        skippedOversized: [String] = [],
        skippedBudget: [String] = []
    ) {
        self.backupDirectory = backupDirectory
        self.previousVersion = previousVersion
        self.targetVersion = targetVersion
        self.skippedOversized = skippedOversized
        self.skippedBudget = skippedBudget
    }
}

public enum PreUpdateBackupError: Error, LocalizedError, Sendable, Equatable {
    case pythonRuntimeNotFound(String)
    case backupCommandFailed(exitCode: Int32, stderr: String)
    case invalidBackupOutput(String)
    case criticalFilesSkipped(skippedCritical: [String], skippedOversized: [String], skippedBudget: [String])

    public var errorDescription: String? {
        switch self {
        case .pythonRuntimeNotFound(let path):
            return "Bundled Python runtime for pre-update backup was not found at '\(path)'."
        case .backupCommandFailed(let code, let stderr):
            let cleaned = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
            return "Pre-update selective backup failed with code \(code): \(cleaned)"
        case .invalidBackupOutput(let output):
            let preview = output.trimmingCharacters(in: .whitespacesAndNewlines).prefix(200)
            return "Pre-update selective backup returned unexpected output: \(preview)"
        case .criticalFilesSkipped(let skippedCritical, _, _):
            let joined = skippedCritical.joined(separator: ", ")
            return "Pre-update selective backup skipped critical user data (\(joined)) due to size or budget limits."
        }
    }
}

public protocol PreUpdateBackupRunning: Sendable {
    func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL
    func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws
    func runPreUpdateBackup(
        previousVersion: String,
        targetVersion: String,
        profile: RuntimeProfile,
        bundleURL: URL
    ) async throws -> PreUpdateBackupReceipt
}

public extension PreUpdateBackupRunning {
    func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
        let syntheticProfile = RuntimeProfile(
            mode: .development,
            bundleIdentifier: RuntimeProfile.developmentBundleIdentifier,
            port: RuntimeProfile.defaultDevelopmentPort,
            yourosHomeDirectory: yourosHome,
            defaultWorkspaceDirectory: nil,
            appSupportDirectory: yourosHome.appendingPathComponent("app-support", isDirectory: true),
            launchAgentsDirectory: yourosHome.appendingPathComponent("launch-agents", isDirectory: true),
            backendLabel: RuntimeProfile.developmentBackendLabel,
            watchdogLabel: RuntimeProfile.developmentWatchdogLabel,
            disableExternalDispatch: true,
            webDataStoreIdentifier: RuntimeProfile.developmentWebDataStoreUUID
        )
        let receipt = try await runPreUpdateBackup(
            previousVersion: appVersion,
            targetVersion: appVersion,
            profile: syntheticProfile,
            bundleURL: Bundle.main.bundleURL
        )
        return receipt.backupDirectory
    }

    func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {
        _ = snapshotDirectory
        _ = yourosHome
    }

    func runPreUpdateBackup(
        previousVersion: String,
        targetVersion: String,
        profile: RuntimeProfile,
        bundleURL: URL
    ) async throws -> PreUpdateBackupReceipt {
        _ = bundleURL
        let snapshotURL = try await createPreUpdateBackup(
            appVersion: previousVersion,
            yourosHome: profile.yourosHomeDirectory
        )
        return PreUpdateBackupReceipt(
            backupDirectory: snapshotURL,
            previousVersion: previousVersion,
            targetVersion: targetVersion
        )
    }
}

/// Invokes bundled Python selective_backup.py for pre-update snapshots and rollbacks.
public struct BundledPythonBackupRunner: PreUpdateBackupRunning, Sendable {
    private struct BackupJSONResult: Decodable {
        let snapshotDir: String
        let skippedOversized: [String]
        let skippedBudget: [String]
        let skippedCritical: [String]

        enum CodingKeys: String, CodingKey {
            case snapshotDir = "snapshot_dir"
            case skippedOversized = "skipped_oversized"
            case skippedBudget = "skipped_budget"
            case skippedCritical = "skipped_critical"
        }

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            let rawSnapshotDir = try container.decode(String.self, forKey: .snapshotDir)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !rawSnapshotDir.isEmpty else {
                throw DecodingError.dataCorruptedError(
                    forKey: .snapshotDir,
                    in: container,
                    debugDescription: "snapshot_dir must be non-empty"
                )
            }
            snapshotDir = rawSnapshotDir
            skippedOversized = try container.decode([String].self, forKey: .skippedOversized)
            skippedBudget = try container.decode([String].self, forKey: .skippedBudget)
            skippedCritical = try container.decode([String].self, forKey: .skippedCritical)
        }
    }

    public let appBundleURL: URL
    public let commandRunner: any CommandRunning

    public init(
        appBundleURL: URL,
        commandRunner: any CommandRunning = ProcessCommandRunner()
    ) {
        self.appBundleURL = appBundleURL
        self.commandRunner = commandRunner
    }

    private func createPreUpdateBackupDetailed(
        appVersion: String,
        yourosHome: URL
    ) async throws -> (snapshotURL: URL, skippedOversized: [String], skippedBudget: [String]) {
        let output = try await runPython(
            yourosHome: yourosHome,
            script: """
            import json, sys
            from pathlib import Path
            from services.selective_backup import create_selective_backup
            res = create_selective_backup(Path(sys.argv[1]), app_version=sys.argv[2])
            print(json.dumps({
                "snapshot_dir": res["snapshot_dir"],
                "skipped_oversized": res.get("skipped_oversized", []),
                "skipped_budget": res.get("skipped_budget", []),
                "skipped_critical": res.get("skipped_critical", []),
                "skipped_count": res.get("skipped_count", len(res.get("skipped_oversized", [])) + len(res.get("skipped_budget", []))),
            }))
            """,
            arguments: [yourosHome.path, appVersion]
        )
        let trimmed = output.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("{"),
              let data = trimmed.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(BackupJSONResult.self, from: data) else {
            throw PreUpdateBackupError.invalidBackupOutput(trimmed)
        }
        if !parsed.skippedCritical.isEmpty {
            throw PreUpdateBackupError.criticalFilesSkipped(
                skippedCritical: parsed.skippedCritical,
                skippedOversized: parsed.skippedOversized,
                skippedBudget: parsed.skippedBudget
            )
        }
        if !parsed.skippedOversized.isEmpty || !parsed.skippedBudget.isEmpty {
            let message = "[yourOS] Pre-update backup warning: skipped \(parsed.skippedOversized.count) oversized file(s) (\(parsed.skippedOversized.joined(separator: ", "))) and \(parsed.skippedBudget.count) over-budget file(s) (\(parsed.skippedBudget.joined(separator: ", "))).\n"
            if let msgData = message.data(using: .utf8) {
                FileHandle.standardError.write(msgData)
            }
        }
        return (URL(fileURLWithPath: parsed.snapshotDir), parsed.skippedOversized, parsed.skippedBudget)
    }

    public func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
        let detailed = try await createPreUpdateBackupDetailed(
            appVersion: appVersion,
            yourosHome: yourosHome
        )
        return detailed.snapshotURL
    }

    public func runPreUpdateBackup(
        previousVersion: String,
        targetVersion: String,
        profile: RuntimeProfile,
        bundleURL: URL
    ) async throws -> PreUpdateBackupReceipt {
        _ = bundleURL
        let detailed = try await createPreUpdateBackupDetailed(
            appVersion: previousVersion,
            yourosHome: profile.yourosHomeDirectory
        )
        return PreUpdateBackupReceipt(
            backupDirectory: detailed.snapshotURL,
            previousVersion: previousVersion,
            targetVersion: targetVersion,
            skippedOversized: detailed.skippedOversized,
            skippedBudget: detailed.skippedBudget
        )
    }

    public func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {
        _ = try await runPython(
            yourosHome: yourosHome,
            script: """
            import sys
            from pathlib import Path
            from services.selective_backup import restore_selective_backup
            restore_selective_backup(Path(sys.argv[1]), target_data_dir=Path(sys.argv[2]))
            """,
            arguments: [snapshotDirectory.path, yourosHome.path]
        )
    }

    private func runPython(yourosHome: URL, script: String, arguments: [String]) async throws -> String {
        let fm = FileManager.default
        let resources = appBundleURL.appendingPathComponent("Contents/Resources")
        let bundledPy313 = resources.appendingPathComponent("runtime/python/bin/python3.13")
        let bundledPy3 = resources.appendingPathComponent("runtime/python/bin/python3")
        let pythonExec: String
        if fm.isExecutableFile(atPath: bundledPy313.path) {
            pythonExec = bundledPy313.path
        } else if fm.isExecutableFile(atPath: bundledPy3.path) {
            pythonExec = bundledPy3.path
        } else {
            pythonExec = "/usr/bin/python3"
        }

        let apiDir = resources.appendingPathComponent("api").path
        let siteDir = resources.appendingPathComponent("runtime/site-packages").path
        let cmdArgs = [
            "YOUROS_HOME=\(yourosHome.path)",
            "PYTHONPATH=\(apiDir):\(siteDir)",
            "PYTHONDONTWRITEBYTECODE=1",
            pythonExec,
            // -B: never leave compiled files inside the signed app, which breaks its signature.
            "-B",
            "-c",
            script,
        ] + arguments
        let out = try await commandRunner.run("/usr/bin/env", arguments: cmdArgs)
        if out.exitCode != 0 {
            throw PreUpdateBackupError.backupCommandFailed(
                exitCode: out.exitCode,
                stderr: out.stderr.isEmpty ? "Selective backup helper failed" : out.stderr
            )
        }
        return out.stdout
    }
}

public protocol CoordinatorClock: Sendable {
    func monotonicSeconds() -> TimeInterval
    func sleep(seconds: TimeInterval) async
}

public struct SystemCoordinatorClock: CoordinatorClock, Sendable {
    public init() {}

    public func monotonicSeconds() -> TimeInterval {
        ProcessInfo.processInfo.systemUptime
    }

    public func sleep(seconds: TimeInterval) async {
        guard seconds > 0 else { return }
        let nanos = UInt64(seconds * 1_000_000_000)
        try? await Task.sleep(nanoseconds: nanos)
    }
}

@MainActor
public final class EngineCoordinator: ObservableObject {
    nonisolated public static let defaultStartupBudgetSeconds: TimeInterval = 60.0
    nonisolated public static let defaultPollIntervalSeconds: TimeInterval = 0.25

    @Published public private(set) var state: EngineLaunchState = .checking(
        message: "Checking local yourOS engine..."
    )
    @Published public private(set) var stateHistory: [EngineLaunchState] = []
    @Published public private(set) var lastPreUpdateBackup: PreUpdateBackupReceipt?
    @Published public private(set) var deferredManualUpdateReason: String?

    public let profile: RuntimeProfile
    public private(set) var bundleURL: URL
    public var appVersion: String
    public let supportedMinSchemaVersion: Int
    public let supportedMaxSchemaVersion: Int
    public let startupBudgetSeconds: TimeInterval
    public let pollIntervalSeconds: TimeInterval

    public let probe: any EngineProbing
    public let authenticator: EngineAuthenticator
    public let launchdController: LaunchdController
    public let trampolineInstaller: TrampolineInstaller
    public let preUpdateBackupRunner: any PreUpdateBackupRunning
    public let bridgeGate: NativeBridgeGate
    public let clock: any CoordinatorClock

    public convenience init(
        profile: RuntimeProfile,
        prober: any EngineProbing,
        authenticator: EngineAuthenticator,
        launchd: LaunchdController,
        trampoline: TrampolineInstaller,
        backupRunner: any PreUpdateBackupRunning,
        appBundleURL: URL,
        appVersion: String? = nil
    ) {
        let detectedVersion: String
        if let explicitVersion = appVersion, !explicitVersion.isEmpty {
            detectedVersion = explicitVersion
        } else {
            let infoPlist = appBundleURL.appendingPathComponent("Contents/Info.plist")
            if let data = try? Data(contentsOf: infoPlist),
               let dict = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
               let shortVersion = dict["CFBundleShortVersionString"] as? String,
               !shortVersion.isEmpty {
                detectedVersion = shortVersion
            } else {
                detectedVersion = "0.1.0"
            }
        }
        self.init(
            profile: profile,
            bundleURL: appBundleURL,
            appVersion: detectedVersion,
            probe: prober,
            authenticator: authenticator,
            launchdController: launchd,
            trampolineInstaller: trampoline,
            preUpdateBackupRunner: backupRunner
        )
    }

    public init(
        profile: RuntimeProfile,
        bundleURL: URL,
        appVersion: String = "0.1.0",
        supportedMinSchemaVersion: Int = EngineIdentity.currentSupportedSchemaVersion,
        supportedMaxSchemaVersion: Int = EngineIdentity.currentSupportedSchemaVersion,
        startupBudgetSeconds: TimeInterval = EngineCoordinator.defaultStartupBudgetSeconds,
        pollIntervalSeconds: TimeInterval = EngineCoordinator.defaultPollIntervalSeconds,
        probe: (any EngineProbing)? = nil,
        authenticator: EngineAuthenticator? = nil,
        launchdController: LaunchdController? = nil,
        trampolineInstaller: TrampolineInstaller? = nil,
        preUpdateBackupRunner: (any PreUpdateBackupRunning)? = nil,
        bridgeGate: NativeBridgeGate = NativeBridgeGate(),
        clock: any CoordinatorClock = SystemCoordinatorClock()
    ) {
        self.profile = profile
        self.bundleURL = bundleURL
        self.appVersion = appVersion
        self.supportedMinSchemaVersion = supportedMinSchemaVersion
        self.supportedMaxSchemaVersion = supportedMaxSchemaVersion
        self.startupBudgetSeconds = max(0.5, startupBudgetSeconds)
        self.pollIntervalSeconds = max(0.01, pollIntervalSeconds)
        self.probe = probe ?? EngineAPIClient(profile: profile)
        self.authenticator = authenticator ?? EngineAuthenticator(profile: profile)
        self.launchdController = launchdController ?? LaunchdController(profile: profile)
        self.trampolineInstaller = trampolineInstaller ?? TrampolineInstaller(profile: profile)
        self.preUpdateBackupRunner = preUpdateBackupRunner ?? BundledPythonBackupRunner(appBundleURL: bundleURL)
        self.bridgeGate = bridgeGate
        self.clock = clock
    }

    public var backendErrorLogPath: String {
        profile.logsDirectory.appendingPathComponent("backend.err", isDirectory: false).path
    }

    public func bootstrap(forceManualUpdateWhenBusy: Bool = false) async {
        transition(to: .checking(message: "Checking local yourOS engine..."))
        deferredManualUpdateReason = nil

        // 1. Refuse execution directly from a mounted .dmg under /Volumes/.
        do {
            _ = try TrampolineInstaller.validateBundleLocation(bundleURL)
        } catch TrampolineError.mountedDiskImageLocation(let mountedPath) {
            bridgeGate.lock()
            transition(to: .launchedFromMountedDMG(bundlePath: mountedPath))
            return
        } catch TrampolineError.invalidBundleLocation(let path) where path.contains("/AppTranslocation/") {
            // macOS runs a freshly downloaded app from a hidden read-only copy.
            // Moving it to Applications is the same fix as for the disk image.
            bridgeGate.lock()
            transition(to: .launchedFromMountedDMG(bundlePath: path))
            return
        } catch {
            bridgeGate.lock()
            transition(
                to: .startupFailed(
                    summary: error.localizedDescription,
                    logPath: backendErrorLogPath,
                    canRepair: false
                )
            )
            return
        }

        // 2. Check disk ownership record for downgrade protection before touching launchd.
        let diskOwner = authenticator.readOwnerRecord()
        if let diskOwner {
            if let downgradeState = evaluateDowngradeOrSchemaMismatch(for: diskOwner) {
                bridgeGate.lock()
                transition(to: downgradeState)
                return
            }
        }

        let preferredScheme = diskOwner?.protocolScheme

        // 3. Probe local loopback port.
        let probeResult = await probe.probeIdentity(preferredScheme: preferredScheme)
        switch probeResult {
        case .foreignService(let detail):
            bridgeGate.lock()
            transition(to: .portOccupiedByForeignApp(port: profile.port, detail: detail))
            return

        case .yourosIdentity(let remoteIdentity, let activeScheme):
            await handleDetectedRunningEngine(
                remoteIdentity,
                scheme: activeScheme,
                forceManualUpdateWhenBusy: forceManualUpdateWhenBusy
            )
            return

        case .unreachable:
            await handleColdStart(previousDiskOwner: diskOwner)
            return
        }
    }

    public func cancelMigration() {
        if case .terminalMigrationPrompt(let identity, _) = state {
            let origin = profile.originURL(
                scheme: identity.protocolScheme,
                portOverride: identity.port
            ).absoluteString
            bridgeGate.lock()
            transition(to: .migrationCancelled(terminalOrigin: origin))
        } else {
            bridgeGate.lock()
            transition(to: .migrationCancelled(terminalOrigin: profile.originURL().absoluteString))
        }
    }

    public func confirmReversibleMigration() async {
        var previousTerminalOwner: EngineIdentity?
        if case .terminalMigrationPrompt(let identity, _) = state {
            previousTerminalOwner = identity
        } else if let diskOwner = authenticator.readOwnerRecord(), diskOwner.installMethod == "terminal" {
            previousTerminalOwner = diskOwner
        }

        bridgeGate.lock()
        transition(to: .checking(message: "Backing up Terminal service configuration..."))

        let plistBackup: TerminalPlistBackup
        do {
            plistBackup = try trampolineInstaller.backupExistingTerminalPlists()
            if let previousTerminalOwner {
                try persistMigrationSnapshotRecord(previousOwner: previousTerminalOwner)
            }
        } catch {
            transition(
                to: .startupFailed(
                    summary: "Could not back up existing Terminal LaunchAgents before migration: \(error.localizedDescription)",
                    logPath: backendErrorLogPath,
                    canRepair: false
                )
            )
            return
        }

        do {
            try await launchdController.stopEngine()
            transition(to: .freshInstallStarting(attempt: 1))
            try trampolineInstaller.installTrampoline(bundleURL: bundleURL, version: appVersion)
            try await launchdController.startEngine()
        } catch {
            await rollbackFailedMigration(
                plistBackup: plistBackup,
                failureReason: error.localizedDescription
            )
            return
        }

        if let authenticated = await waitForAuthenticatedMacEngine(
            budgetSeconds: startupBudgetSeconds,
            minimumVersion: appVersion
        ) {
            completeReadyTransition(identity: authenticated.identity, scheme: authenticated.scheme)
            return
        }

        await rollbackFailedMigration(
            plistBackup: plistBackup,
            failureReason: "Bundled Mac engine did not pass cryptographic verification within \(Int(startupBudgetSeconds)) seconds."
        )
    }

    public func stopEngine(reason: String = "Engine is stopped.") async throws {
        bridgeGate.lock()
        try await launchdController.stopEngine()
        transition(to: .stopped(reason: reason))
    }

    public func startEngineFromStopped() async {
        await bootstrap()
    }

    public func restartEngine() async {
        bridgeGate.lock()
        transition(to: .checking(message: "Restarting yourOS engine..."))
        do {
            try trampolineInstaller.refreshBundleLocation(bundleURL: bundleURL, version: appVersion)
            try await launchdController.restartEngine()
        } catch {
            transition(
                to: .startupFailed(
                    summary: "Could not restart the yourOS engine: \(error.localizedDescription)",
                    logPath: backendErrorLogPath,
                    canRepair: true
                )
            )
            return
        }

        if let authenticated = await waitForAuthenticatedMacEngine(
            budgetSeconds: startupBudgetSeconds,
            minimumVersion: nil
        ) {
            completeReadyTransition(identity: authenticated.identity, scheme: authenticated.scheme)
        } else {
            transition(
                to: .startupFailed(
                    summary: "yourOS engine did not respond with verified identity within \(Int(startupBudgetSeconds)) seconds after restart.",
                    logPath: backendErrorLogPath,
                    canRepair: true
                )
            )
        }
    }

    public func repairAndRetry() async {
        bridgeGate.lock()
        transition(to: .checking(message: "Repairing background service scripts..."))
        try? await launchdController.stopEngine()
        await handleColdStart(previousDiskOwner: authenticator.readOwnerRecord())
    }

    public func resolveRelocation(
        candidates: [URL],
        expectedTeamID: String?,
        signatureChecker: (URL) -> CodeSignatureInfo? = TrampolineInstaller.inspectLiveBundleSignature
    ) async {
        let resolution = trampolineInstaller.evaluateRelocationCandidates(
            candidates,
            expectedBundleID: profile.bundleIdentifier,
            expectedTeamID: expectedTeamID,
            minimumVersion: appVersion,
            signatureChecker: signatureChecker
        )
        switch resolution {
        case .uniqueVerified(let verifiedURL):
            self.bundleURL = verifiedURL
            await bootstrap()
        case .ambiguous(let urls):
            bridgeGate.lock()
            transition(to: .relocationConfirmationNeeded(candidates: urls))
        case .noneFound:
            bridgeGate.lock()
            transition(to: .relocationConfirmationNeeded(candidates: []))
        }
    }

    public func selectRelocatedBundle(_ chosenBundleURL: URL) async {
        self.bundleURL = chosenBundleURL
        await bootstrap()
    }

    public func confirmRelocatedBundle(_ chosenBundleURL: URL) async {
        await selectRelocatedBundle(chosenBundleURL)
    }

    public func startEngineExplicitly() async {
        await bootstrap()
    }

    public func stopEngineExplicitly() async {
        do {
            try await stopEngine(reason: "Background agents and scheduled tasks are paused.")
        } catch {
            bridgeGate.lock()
            transition(
                to: .startupFailed(
                    summary: "Could not stop the yourOS engine: \(error.localizedDescription)",
                    logPath: backendErrorLogPath,
                    canRepair: true
                )
            )
        }
    }

    public func repairAndRestart() async {
        await repairAndRetry()
    }

    public func reverifyAfterWake() async {
        if case .stopped = state {
            return
        }
        if case .launchedFromMountedDMG = state {
            return
        }
        await bootstrap()
    }

    public func revertToTerminalEngine() async {
        bridgeGate.lock()
        transition(to: .checking(message: "Restoring previous Terminal engine setup..."))
        try? await launchdController.stopEngine()
        do {
            let restored = try trampolineInstaller.restoreTerminalPlists()
            if restored.backedUpBackendPlistPath != nil {
                try? await launchdController.startEngine(
                    includeWatchdog: restored.backedUpWatchdogPlistPath != nil
                )
            }
            let backupFile = profile.yourosHomeDirectory.appendingPathComponent("engine_migration_backup.json")
            try? FileManager.default.removeItem(at: backupFile)
            transition(to: .migrationCancelled(terminalOrigin: profile.originURL().absoluteString))
        } catch {
            transition(
                to: .startupFailed(
                    summary: "Could not restore previous Terminal LaunchAgent setup: \(error.localizedDescription)",
                    logPath: backendErrorLogPath,
                    canRepair: true
                )
            )
        }
    }

    nonisolated public static func evaluateLocalAdoption(
        identity: EngineIdentity,
        expectedMinSchema: Int = EngineIdentity.currentSupportedSchemaVersion,
        expectedMaxSchema: Int = EngineIdentity.currentSupportedSchemaVersion,
        callerInstallMethod: String = "mac_app",
        callerProtocol: String = "http"
    ) -> AdoptCheckDecision {
        let remoteProto = identity.protocolScheme.lowercased()
        let expectedProto = callerProtocol.lowercased()
        let protocolMismatch = (remoteProto != expectedProto)

        guard identity.service == EngineIdentity.verifiedServiceName,
              !identity.instanceId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            let reason = "The service listening on this port is not a verified yourOS engine."
            return AdoptCheckDecision(
                status: "not_youros",
                canAdopt: false,
                reversibleMigrationAvailable: false,
                protocolMismatch: false,
                recommendedAction: "refuse",
                recommendedProtocol: nil,
                reason: reason,
                summary: reason
            )
        }

        if identity.apiSchemaVersion < expectedMinSchema || identity.apiSchemaVersion > expectedMaxSchema {
            let reason = "The running yourOS engine uses API schema version \(identity.apiSchemaVersion), which is incompatible with supported version \(expectedMinSchema)."
            return AdoptCheckDecision(
                status: "incompatible_version",
                canAdopt: false,
                reversibleMigrationAvailable: false,
                protocolMismatch: protocolMismatch,
                recommendedAction: "upgrade_required",
                recommendedProtocol: remoteProto,
                reason: reason,
                summary: reason
            )
        }

        if identity.installMethod.lowercased() == callerInstallMethod.lowercased() {
            let reason = "A compatible yourOS engine is already running and can be adopted directly."
            return AdoptCheckDecision(
                status: "compatible_same_method",
                canAdopt: true,
                reversibleMigrationAvailable: false,
                protocolMismatch: protocolMismatch,
                recommendedAction: "adopt",
                recommendedProtocol: remoteProto,
                reason: reason,
                summary: reason
            )
        }

        let reason: String
        if protocolMismatch {
            reason = "An existing Terminal yourOS engine is running over \(remoteProto.uppercased()), while the Mac app uses \(expectedProto.uppercased()). Switch to the Mac app engine with a reversible backup so you can revert anytime."
        } else {
            reason = "An existing Terminal yourOS engine is running. Switch to the Mac app engine with a reversible backup so updates and menu bar controls stay in sync."
        }

        return AdoptCheckDecision(
            status: "migration_recommended",
            canAdopt: false,
            reversibleMigrationAvailable: true,
            protocolMismatch: protocolMismatch,
            recommendedAction: "switch_to_mac_app",
            recommendedProtocol: remoteProto,
            reason: reason,
            summary: reason
        )
    }

    // MARK: - Internal State Machine Helpers

    private func handleDetectedRunningEngine(
        _ remoteIdentity: EngineIdentity,
        scheme: String,
        forceManualUpdateWhenBusy: Bool
    ) async {
        // Authenticate cryptographic engine ownership challenge BEFORE trusting any field.
        do {
            let nonce = try EngineAuthenticator.generateNonce(byteCount: 32)
            let challenge = try await probe.verifyChallenge(
                scheme: scheme,
                port: remoteIdentity.port,
                nonce: nonce
            )
            try authenticator.verify(
                identity: remoteIdentity,
                nonce: nonce,
                challenge: challenge
            )
        } catch {
            bridgeGate.lock()
            transition(
                to: .portOccupiedByForeignApp(
                    port: profile.port,
                    detail: "Service on port \(profile.port) failed cryptographic yourOS ownership verification (\(error.localizedDescription))."
                )
            )
            return
        }

        // Check schema and version compatibility (including downgrade safety).
        if let incompatible = evaluateDowngradeOrSchemaMismatch(for: remoteIdentity) {
            bridgeGate.lock()
            transition(to: incompatible)
            return
        }

        let decision: AdoptCheckDecision
        do {
            decision = try await probe.checkAdoption(
                scheme: scheme,
                port: remoteIdentity.port,
                identity: remoteIdentity,
                expectedMinSchema: supportedMinSchemaVersion,
                expectedMaxSchema: supportedMaxSchemaVersion,
                callerInstallMethod: "mac_app",
                callerProtocol: profile.defaultScheme
            )
        } catch {
            decision = Self.evaluateLocalAdoption(
                identity: remoteIdentity,
                expectedMinSchema: supportedMinSchemaVersion,
                expectedMaxSchema: supportedMaxSchemaVersion,
                callerInstallMethod: "mac_app",
                callerProtocol: profile.defaultScheme
            )
        }

        if decision.status == "not_youros" {
            bridgeGate.lock()
            transition(
                to: .portOccupiedByForeignApp(
                    port: profile.port,
                    detail: decision.reason
                )
            )
            return
        }

        if decision.status == "incompatible_version" {
            let isDowngrade = remoteIdentity.apiSchemaVersion > supportedMaxSchemaVersion
            bridgeGate.lock()
            transition(
                to: .incompatibleVersion(
                    identity: remoteIdentity,
                    reason: decision.reason,
                    isDowngrade: isDowngrade
                )
            )
            return
        }

        if remoteIdentity.installMethod.lowercased() == "terminal" || decision.status == "migration_recommended" {
            bridgeGate.lock()
            transition(to: .terminalMigrationPrompt(identity: remoteIdentity, decision: decision))
            return
        }

        // Running engine is a verified mac_app engine. Check if .app binary was manually updated.
        if SemanticVersion.compare(appVersion, remoteIdentity.version) == .orderedDescending {
            let activeOrigin = profile.originURL(scheme: scheme, portOverride: remoteIdentity.port)
            let lifecycle = try? await probe.fetchLifecycleCheck(origin: activeOrigin)
            let updateDecision = UpdateDeferralPolicy.evaluate(
                lifecycleCheck: lifecycle,
                override: forceManualUpdateWhenBusy
            )

            switch updateDecision {
            case .deferUpdate(let reason):
                // Keep active agents alive and adopt the running compatible engine until idle or confirmed.
                deferredManualUpdateReason = reason
                completeReadyTransition(identity: remoteIdentity, scheme: scheme)
                return

            case .proceedWithSelectiveBackup:
                bridgeGate.lock()
                transition(
                    to: .checking(
                        message: "Stopping engine before backing up data for update from \(remoteIdentity.version) to \(appVersion)..."
                    )
                )
                do {
                    try await launchdController.stopEngine()
                } catch {
                    transition(
                        to: .startupFailed(
                            summary: "Could not stop the running engine before pre-update backup: \(error.localizedDescription)",
                            logPath: backendErrorLogPath,
                            canRepair: true
                        )
                    )
                    return
                }

                transition(
                    to: .checking(
                        message: "Creating selective data backup before updating engine from \(remoteIdentity.version) to \(appVersion)..."
                    )
                )
                do {
                    let backupReceipt = try await preUpdateBackupRunner.runPreUpdateBackup(
                        previousVersion: remoteIdentity.version,
                        targetVersion: appVersion,
                        profile: profile,
                        bundleURL: bundleURL
                    )
                    lastPreUpdateBackup = backupReceipt
                } catch let backupError {
                    // Backup failed after stopping the old engine: start the old version again
                    // using the full start step and leave the trampoline untouched.
                    do {
                        try await launchdController.startEngine()
                        transition(
                            to: .startupFailed(
                                summary: "Pre-update selective backup failed; previous engine was restarted unchanged: \(backupError.localizedDescription)",
                                logPath: backendErrorLogPath,
                                canRepair: true
                            )
                        )
                    } catch let restartError {
                        transition(
                            to: .startupFailed(
                                summary: "Pre-update selective backup failed (\(backupError.localizedDescription)), and restarting the previous engine also failed: \(restartError.localizedDescription)",
                                logPath: backendErrorLogPath,
                                canRepair: true
                            )
                        )
                    }
                    return
                }

                do {
                    try trampolineInstaller.installTrampoline(bundleURL: bundleURL, version: appVersion)
                    try await launchdController.startEngine()
                } catch {
                    transition(
                        to: .startupFailed(
                            summary: "Could not start updated yourOS engine (\(appVersion)): \(error.localizedDescription)",
                            logPath: backendErrorLogPath,
                            canRepair: true
                        )
                    )
                    return
                }

                if let upgraded = await waitForAuthenticatedMacEngine(
                    budgetSeconds: startupBudgetSeconds,
                    minimumVersion: appVersion
                ) {
                    completeReadyTransition(identity: upgraded.identity, scheme: upgraded.scheme)
                } else {
                    transition(
                        to: .startupFailed(
                            summary: "Updated yourOS engine (\(appVersion)) did not verify within \(Int(startupBudgetSeconds)) seconds.",
                            logPath: backendErrorLogPath,
                            canRepair: true
                        )
                    )
                }
                return
            }
        }

        // Healthy same-version mac_app engine: adopt in place without restarting.
        completeReadyTransition(identity: remoteIdentity, scheme: scheme)
    }

    private func handleColdStart(previousDiskOwner: EngineIdentity?) async {
        bridgeGate.lock()

        // If a previous mac_app run recorded an older version on disk, run selective backup before booting newer version.
        if let previousDiskOwner,
           previousDiskOwner.installMethod.lowercased() == "mac_app",
           SemanticVersion.compare(appVersion, previousDiskOwner.version) == .orderedDescending {
            transition(
                to: .checking(
                    message: "Creating selective data backup before upgrading from \(previousDiskOwner.version) to \(appVersion)..."
                )
            )
            do {
                let receipt = try await preUpdateBackupRunner.runPreUpdateBackup(
                    previousVersion: previousDiskOwner.version,
                    targetVersion: appVersion,
                    profile: profile,
                    bundleURL: bundleURL
                )
                lastPreUpdateBackup = receipt
            } catch {
                transition(
                    to: .startupFailed(
                        summary: "Pre-update selective backup failed before starting version \(appVersion): \(error.localizedDescription)",
                        logPath: backendErrorLogPath,
                        canRepair: true
                    )
                )
                return
            }
        }

        let overallStart = clock.monotonicSeconds()
        let firstAttemptBudget = startupBudgetSeconds / 2.0

        // Attempt 1: Install/refresh trampoline and start cleanly (never kickstart -k).
        transition(to: .freshInstallStarting(attempt: 1))
        var attemptOneLaunchError: String?
        do {
            try trampolineInstaller.installTrampoline(bundleURL: bundleURL, version: appVersion)
            try await launchdController.startEngine()
        } catch {
            attemptOneLaunchError = error.localizedDescription
        }

        if attemptOneLaunchError == nil {
            if let verified = await waitForAuthenticatedMacEngine(
                budgetSeconds: firstAttemptBudget,
                minimumVersion: nil
            ) {
                completeReadyTransition(identity: verified.identity, scheme: verified.scheme)
                return
            }
        }

        // 1-time automatic trampoline repair within the bounded startup budget.
        let elapsed = max(0, clock.monotonicSeconds() - overallStart)
        let remainingBudget = max(pollIntervalSeconds, startupBudgetSeconds - elapsed)

        transition(to: .freshInstallStarting(attempt: 2))
        try? await launchdController.stopEngine()

        do {
            try trampolineInstaller.installTrampoline(bundleURL: bundleURL, version: appVersion)
            try await launchdController.startEngine()
        } catch {
            transition(
                to: .startupFailed(
                    summary: "Automatic service repair failed to start the yourOS engine: \(error.localizedDescription)",
                    logPath: backendErrorLogPath,
                    canRepair: true
                )
            )
            return
        }

        if let verified = await waitForAuthenticatedMacEngine(
            budgetSeconds: remainingBudget,
            minimumVersion: nil
        ) {
            completeReadyTransition(identity: verified.identity, scheme: verified.scheme)
            return
        }

        // Check whether a foreign process grabbed the port during startup.
        if case .foreignService(let detail) = await probe.probeIdentity(preferredScheme: profile.defaultScheme) {
            transition(to: .portOccupiedByForeignApp(port: profile.port, detail: detail))
            return
        }

        transition(
            to: .startupFailed(
                summary: "yourOS did not finish starting. Click Retry Start. If this keeps happening, click View Engine Logs to see why.",
                logPath: backendErrorLogPath,
                canRepair: true
            )
        )
    }

    private func waitForAuthenticatedMacEngine(
        budgetSeconds: TimeInterval,
        minimumVersion: String?
    ) async -> (identity: EngineIdentity, scheme: String)? {
        let start = clock.monotonicSeconds()
        let deadline = start + max(0.01, budgetSeconds)

        while true {
            let probeResult = await probe.probeIdentity(preferredScheme: profile.defaultScheme)
            if case .yourosIdentity(let candidate, let scheme) = probeResult,
               candidate.installMethod.lowercased() == "mac_app" {
                let versionOK: Bool
                if let minimumVersion {
                    versionOK = SemanticVersion.compare(candidate.version, minimumVersion) != .orderedAscending
                } else {
                    versionOK = true
                }

                if versionOK,
                   candidate.apiSchemaVersion >= supportedMinSchemaVersion,
                   candidate.apiSchemaVersion <= supportedMaxSchemaVersion,
                   let nonce = try? EngineAuthenticator.generateNonce(byteCount: 32),
                   let challenge = try? await probe.verifyChallenge(
                       scheme: scheme,
                       port: candidate.port,
                       nonce: nonce
                   ),
                   (try? authenticator.verify(identity: candidate, nonce: nonce, challenge: challenge)) != nil {
                    return (candidate, scheme)
                }
            }

            if clock.monotonicSeconds() >= deadline {
                break
            }
            await clock.sleep(seconds: pollIntervalSeconds)
        }
        return nil
    }

    private func rollbackFailedMigration(
        plistBackup: TerminalPlistBackup,
        failureReason: String
    ) async {
        bridgeGate.lock()
        try? await launchdController.stopEngine()
        var rollbackNote = "Your previous Terminal LaunchAgent configuration was restored."
        do {
            let restored = try trampolineInstaller.restoreTerminalPlists()
            if restored.backedUpBackendPlistPath != nil {
                try? await launchdController.startEngine(
                    includeWatchdog: restored.backedUpWatchdogPlistPath != nil
                )
            }
        } catch {
            rollbackNote = "Automatic plist restore also encountered an error (\(error.localizedDescription)); backup remains in \(plistBackup.originalBackendPlistPath)."
        }

        transition(
            to: .startupFailed(
                summary: "Migration to the Mac app engine failed (\(failureReason)) \(rollbackNote)",
                logPath: backendErrorLogPath,
                canRepair: true
            )
        )
    }

    private func evaluateDowngradeOrSchemaMismatch(for identity: EngineIdentity) -> EngineLaunchState? {
        if identity.apiSchemaVersion > supportedMaxSchemaVersion {
            return .incompatibleVersion(
                identity: identity,
                reason: "Local yourOS data uses newer API schema version \(identity.apiSchemaVersion), while this app build only supports version \(supportedMaxSchemaVersion). Install the latest yourOS app so newer data is not downgraded.",
                isDowngrade: true
            )
        }
        if identity.apiSchemaVersion < supportedMinSchemaVersion {
            return .incompatibleVersion(
                identity: identity,
                reason: "Running yourOS engine uses older API schema version \(identity.apiSchemaVersion), below minimum required version \(supportedMinSchemaVersion).",
                isDowngrade: false
            )
        }
        if identity.installMethod.lowercased() == "mac_app",
           SemanticVersion.compare(appVersion, identity.version) == .orderedAscending {
            return .incompatibleVersion(
                identity: identity,
                reason: "This yourOS app (\(appVersion)) is older than the installed Mac engine (\(identity.version)). Launching an older app version is blocked to protect your data.",
                isDowngrade: true
            )
        }
        return nil
    }

    private func completeReadyTransition(identity: EngineIdentity, scheme: String) {
        _ = try? trampolineInstaller.refreshBundleLocation(bundleURL: bundleURL, version: appVersion)
        let verifiedOrigin = profile.originURL(scheme: scheme, portOverride: identity.port)
        _ = bridgeGate.unlock(verifiedOrigin: verifiedOrigin)
        transition(to: .ready(identity: identity, verifiedOrigin: verifiedOrigin))
    }

    private func persistMigrationSnapshotRecord(previousOwner: EngineIdentity) throws {
        struct MigrationSnapshotPayload: Encodable {
            let schema_version: Int
            let created_at: String
            let reversible: Bool
            let previous_owner: EngineIdentity
            let target_install_method: String
            let target_version: String
        }
        let fm = FileManager.default
        try fm.createDirectory(
            at: profile.yourosHomeDirectory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        let backupRecordURL = profile.yourosHomeDirectory
            .appendingPathComponent("engine_migration_backup.json", isDirectory: false)
        let payload = MigrationSnapshotPayload(
            schema_version: 1,
            created_at: ISO8601DateFormatter().string(from: Date()),
            reversible: true,
            previous_owner: previousOwner,
            target_install_method: "mac_app",
            target_version: appVersion
        )
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(payload)
        try data.write(to: backupRecordURL, options: .atomic)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: backupRecordURL.path)
    }

    private func transition(to newState: EngineLaunchState) {
        state = newState
        stateHistory.append(newState)
    }
}
