import Combine
import Foundation

public enum UpdateDecision: Sendable, Equatable {
    case proceedWithSelectiveBackup
    case deferUpdate(reason: String)
}

public struct UpdateDeferralPolicy: Sendable, Equatable {
    public init() {}

    public func evaluate(
        lifecycleCheck: LifecycleCheck?,
        override: Bool = false
    ) -> UpdateDecision {
        Self.evaluate(lifecycleCheck: lifecycleCheck, override: override)
    }

    public static func evaluate(
        lifecycleCheck: LifecycleCheck?,
        userConfirmedOverride: Bool
    ) -> UpdateDecision {
        evaluate(lifecycleCheck: lifecycleCheck, override: userConfirmedOverride)
    }

    public static func evaluate(
        lifecycleCheck: LifecycleCheck?,
        override: Bool = false
    ) -> UpdateDecision {
        if override {
            return .proceedWithSelectiveBackup
        }
        guard let lifecycleCheck else {
            return .deferUpdate(
                reason: "Cannot confirm whether agents or approvals are idle right now. Update is waiting until engine status is available."
            )
        }
        let isBusy =
            !lifecycleCheck.safe ||
            lifecycleCheck.requiresConfirmation ||
            lifecycleCheck.runningAgents > 0 ||
            lifecycleCheck.pendingApprovals > 0

        guard isBusy else {
            return .proceedWithSelectiveBackup
        }

        if let warning = lifecycleCheck.warning?.trimmingCharacters(in: .whitespacesAndNewlines),
           !warning.isEmpty {
            return .deferUpdate(reason: warning)
        }

        var parts: [String] = []
        if lifecycleCheck.runningAgents > 0 {
            let noun = lifecycleCheck.runningAgents == 1 ? "agent is" : "agents are"
            parts.append("\(lifecycleCheck.runningAgents) \(noun) still running")
        }
        if lifecycleCheck.pendingApprovals > 0 {
            let noun = lifecycleCheck.pendingApprovals == 1 ? "approval is" : "approvals are"
            parts.append("\(lifecycleCheck.pendingApprovals) \(noun) waiting")
        }
        let summary = parts.isEmpty
            ? "Active work is in progress. Update is deferred until the engine is idle."
            : "Update deferred while \(parts.joined(separator: " and "))."
        return .deferUpdate(reason: summary)
    }
}

public enum CoordinatedUpgradeOutcome: Sendable, Equatable {
    case upgraded(version: String)
    case rolledBack(reason: String)
}

public enum CoordinatedUpgradeError: Error, LocalizedError, Sendable, Equatable {
    case candidateNotFound(String)
    case candidateVerificationFailed(String)
    case engineStopFailed(String)
    case backupUnavailable(String)

    public var errorDescription: String? {
        switch self {
        case .candidateNotFound(let path):
            return "Staged update candidate was not found at '\(path)'."
        case .candidateVerificationFailed(let reason):
            return "Staged update failed verification before replacing the app: \(reason)"
        case .engineStopFailed(let reason):
            return "Could not stop the running engine before updating: \(reason)"
        case .backupUnavailable(let reason):
            return "Verified pre-update backup snapshot is unavailable: \(reason)"
        }
    }
}

public struct UpgradeRecoveryMarker: Codable, Sendable, Equatable {
    public enum Phase: String, Codable, Sendable, Equatable {
        case replacing
        case verifying
    }

    public let installedAppPath: String
    public let rollbackBundlePath: String
    public let snapshotDirectoryPath: String
    public let stagedCandidatePath: String?
    public let previousVersion: String
    public let targetVersion: String
    public let phase: Phase
    public let createdAt: String

    public init(
        installedAppPath: String,
        rollbackBundlePath: String,
        snapshotDirectoryPath: String,
        stagedCandidatePath: String?,
        previousVersion: String,
        targetVersion: String,
        phase: Phase,
        createdAt: String
    ) {
        self.installedAppPath = installedAppPath
        self.rollbackBundlePath = rollbackBundlePath
        self.snapshotDirectoryPath = snapshotDirectoryPath
        self.stagedCandidatePath = stagedCandidatePath
        self.previousVersion = previousVersion
        self.targetVersion = targetVersion
        self.phase = phase
        self.createdAt = createdAt
    }
}

public enum InterruptedUpgradeRecoveryResult: Sendable, Equatable {
    case completedPendingVerification(version: String)
    case rolledBack(previousVersion: String, targetVersion: String, reason: String)
}

/// Coordinates staging and verification of the candidate `.app`, a single verified
/// selective data backup, previous `.app` bundle backup, recovery markers for power
/// loss between replacement and verification, engine stop/start, and atomic rollback
/// of both `.app` and user data snapshot when startup or verification fails.
public struct CoordinatedUpgradeManager {
    public static let recoveryMarkerFilename = "pending_upgrade_recovery.json"

    public let profile: RuntimeProfile
    private let createBackup: (String, URL) async throws -> URL
    private let restoreBackup: (URL, URL) async throws -> Void
    private let stopEngine: () async throws -> Void
    private let startAndVerifyEngine: (URL) async throws -> Void
    private let verifyCandidate: (URL) async throws -> Void

    public init(
        profile: RuntimeProfile,
        createBackup: @escaping (String, URL) async throws -> URL,
        restoreBackup: @escaping (URL, URL) async throws -> Void,
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void,
        verifyCandidate: ((URL) async throws -> Void)? = nil
    ) {
        self.profile = profile
        self.createBackup = createBackup
        self.restoreBackup = restoreBackup
        self.stopEngine = stopEngine
        self.startAndVerifyEngine = startAndVerifyEngine
        self.verifyCandidate = verifyCandidate ?? Self.defaultVerifyCandidate
    }

    public var recoveryMarkerURL: URL {
        profile.yourosHomeDirectory.appendingPathComponent(Self.recoveryMarkerFilename)
    }

    public static func defaultVerifyCandidate(at candidateURL: URL) async throws {
        let fm = FileManager.default
        var isDir: ObjCBool = false
        guard fm.fileExists(atPath: candidateURL.path, isDirectory: &isDir), isDir.boolValue else {
            throw CoordinatedUpgradeError.candidateVerificationFailed(
                "Candidate bundle at '\(candidateURL.path)' is missing or not a directory."
            )
        }
        let entries = try fm.contentsOfDirectory(atPath: candidateURL.path)
        guard !entries.isEmpty else {
            throw CoordinatedUpgradeError.candidateVerificationFailed(
                "Candidate bundle at '\(candidateURL.path)' is empty."
            )
        }
        let contentsDir = candidateURL.appendingPathComponent("Contents", isDirectory: true)
        if fm.fileExists(atPath: contentsDir.path) {
            let plist = contentsDir.appendingPathComponent("Info.plist")
            let macOSDir = contentsDir.appendingPathComponent("MacOS", isDirectory: true)
            guard fm.fileExists(atPath: plist.path) else {
                throw CoordinatedUpgradeError.candidateVerificationFailed(
                    "Candidate bundle is missing Contents/Info.plist."
                )
            }
            guard fm.fileExists(atPath: macOSDir.path) else {
                throw CoordinatedUpgradeError.candidateVerificationFailed(
                    "Candidate bundle is missing Contents/MacOS."
                )
            }
        }
    }

    public func performCoordinatedUpgrade(
        installedAppURL: URL,
        candidateAppURL: URL,
        currentVersion: String,
        targetVersion: String,
        existingSnapshotURL: URL? = nil
    ) async throws -> CoordinatedUpgradeOutcome {
        let fm = FileManager.default
        guard fm.fileExists(atPath: candidateAppURL.path) else {
            throw CoordinatedUpgradeError.candidateNotFound(candidateAppURL.path)
        }

        // 1. Stage candidate alongside target and verify BEFORE stopping engine or touching live app.
        let parentDir = installedAppURL.deletingLastPathComponent()
        let stagedCandidateURL = parentDir.appendingPathComponent(
            ".\(installedAppURL.lastPathComponent).staged-\(UUID().uuidString)",
            isDirectory: true
        )
        if fm.fileExists(atPath: stagedCandidateURL.path) {
            try? fm.removeItem(at: stagedCandidateURL)
        }
        try fm.copyItem(at: candidateAppURL, to: stagedCandidateURL)

        do {
            try await verifyCandidate(stagedCandidateURL)
        } catch {
            try? fm.removeItem(at: stagedCandidateURL)
            if let upgradeError = error as? CoordinatedUpgradeError {
                throw upgradeError
            }
            throw CoordinatedUpgradeError.candidateVerificationFailed(error.localizedDescription)
        }

        // 2. Copy the currently healthy installed app to a rollback location before stopping engine.
        let rollbackBundleURL = parentDir.appendingPathComponent(
            ".\(installedAppURL.lastPathComponent).rollback-\(UUID().uuidString)",
            isDirectory: true
        )
        if fm.fileExists(atPath: rollbackBundleURL.path) {
            try? fm.removeItem(at: rollbackBundleURL)
        }
        do {
            try fm.copyItem(at: installedAppURL, to: rollbackBundleURL)
        } catch {
            try? fm.removeItem(at: rollbackBundleURL)
            try? fm.removeItem(at: stagedCandidateURL)
            throw error
        }

        // 3. Stop the running engine BEFORE taking the data backup so no work saved in between can be lost.
        do {
            try await stopEngine()
        } catch {
            try? fm.removeItem(at: rollbackBundleURL)
            try? fm.removeItem(at: stagedCandidateURL)
            throw CoordinatedUpgradeError.engineStopFailed(error.localizedDescription)
        }

        // 4. Take the single verified backup snapshot AFTER the engine has fully stopped.
        //    If backup fails, start the old version again and leave the installed app untouched.
        let snapshotURL: URL
        if let existingSnapshotURL {
            var isSnapDir: ObjCBool = false
            guard fm.fileExists(atPath: existingSnapshotURL.path, isDirectory: &isSnapDir), isSnapDir.boolValue else {
                try? fm.removeItem(at: rollbackBundleURL)
                try? fm.removeItem(at: stagedCandidateURL)
                try? await startAndVerifyEngine(installedAppURL)
                throw CoordinatedUpgradeError.backupUnavailable(existingSnapshotURL.path)
            }
            snapshotURL = existingSnapshotURL
        } else {
            do {
                snapshotURL = try await createBackup(currentVersion, profile.yourosHomeDirectory)
            } catch {
                try? fm.removeItem(at: rollbackBundleURL)
                try? fm.removeItem(at: stagedCandidateURL)
                try? await startAndVerifyEngine(installedAppURL)
                throw error
            }
        }

        // 5. Persist an atomic recovery marker before modifying installedAppURL so power loss mid-swap
        // or before startup verification completes can recover automatically on next launch.
        try writeRecoveryMarker(
            UpgradeRecoveryMarker(
                installedAppPath: installedAppURL.path,
                rollbackBundlePath: rollbackBundleURL.path,
                snapshotDirectoryPath: snapshotURL.path,
                stagedCandidatePath: stagedCandidateURL.path,
                previousVersion: currentVersion,
                targetVersion: targetVersion,
                phase: .replacing,
                createdAt: ISO8601DateFormatter().string(from: Date())
            )
        )

        do {
            if fm.fileExists(atPath: installedAppURL.path) {
                try fm.removeItem(at: installedAppURL)
            }
            try fm.moveItem(at: stagedCandidateURL, to: installedAppURL)

            try writeRecoveryMarker(
                UpgradeRecoveryMarker(
                    installedAppPath: installedAppURL.path,
                    rollbackBundlePath: rollbackBundleURL.path,
                    snapshotDirectoryPath: snapshotURL.path,
                    stagedCandidatePath: nil,
                    previousVersion: currentVersion,
                    targetVersion: targetVersion,
                    phase: .verifying,
                    createdAt: ISO8601DateFormatter().string(from: Date())
                )
            )

            try await startAndVerifyEngine(installedAppURL)
            removeRecoveryMarker()
            try? fm.removeItem(at: rollbackBundleURL)
            return .upgraded(version: targetVersion)
        } catch {
            let failureDetail = error.localizedDescription
            try await executeRollback(
                installedAppURL: installedAppURL,
                rollbackBundleURL: rollbackBundleURL,
                snapshotURL: snapshotURL,
                stagedCandidateURL: stagedCandidateURL
            )
            return .rolledBack(reason: failureDetail)
        }
    }

    /// Checks on startup whether a prior upgrade was interrupted (for example by power loss)
    /// between replacing the app bundle and completing startup verification.
    public func recoverInterruptedUpgradeIfNeeded() async throws -> InterruptedUpgradeRecoveryResult? {
        let fm = FileManager.default
        guard fm.fileExists(atPath: recoveryMarkerURL.path) else {
            return nil
        }

        let markerData = try Data(contentsOf: recoveryMarkerURL)
        let marker = try JSONDecoder().decode(UpgradeRecoveryMarker.self, from: markerData)
        let installedAppURL = URL(fileURLWithPath: marker.installedAppPath, isDirectory: true)
        let rollbackBundleURL = URL(fileURLWithPath: marker.rollbackBundlePath, isDirectory: true)
        let snapshotURL = URL(fileURLWithPath: marker.snapshotDirectoryPath, isDirectory: true)
        let stagedURL = marker.stagedCandidatePath.map { URL(fileURLWithPath: $0, isDirectory: true) }

        let installedExists = fm.fileExists(atPath: installedAppURL.path)
        let rollbackExists = fm.fileExists(atPath: rollbackBundleURL.path)

        if marker.phase == .replacing || !installedExists {
            guard rollbackExists else {
                removeRecoveryMarker()
                if let stagedURL {
                    try? fm.removeItem(at: stagedURL)
                }
                return nil
            }
            try await executeRollback(
                installedAppURL: installedAppURL,
                rollbackBundleURL: rollbackBundleURL,
                snapshotURL: snapshotURL,
                stagedCandidateURL: stagedURL
            )
            return .rolledBack(
                previousVersion: marker.previousVersion,
                targetVersion: marker.targetVersion,
                reason: "Recovered after interruption during app replacement"
            )
        }

        // Phase was .verifying: app bundle replacement finished, but verification did not.
        do {
            try await startAndVerifyEngine(installedAppURL)
            removeRecoveryMarker()
            if rollbackExists {
                try? fm.removeItem(at: rollbackBundleURL)
            }
            return .completedPendingVerification(version: marker.targetVersion)
        } catch {
            if rollbackExists {
                try await executeRollback(
                    installedAppURL: installedAppURL,
                    rollbackBundleURL: rollbackBundleURL,
                    snapshotURL: snapshotURL,
                    stagedCandidateURL: stagedURL
                )
                return .rolledBack(
                    previousVersion: marker.previousVersion,
                    targetVersion: marker.targetVersion,
                    reason: error.localizedDescription
                )
            }
            removeRecoveryMarker()
            throw error
        }
    }

    private func executeRollback(
        installedAppURL: URL,
        rollbackBundleURL: URL,
        snapshotURL: URL,
        stagedCandidateURL: URL?
    ) async throws {
        let fm = FileManager.default
        // Never restore data while the engine is still running.
        do {
            try await stopEngine()
        } catch {
            throw CoordinatedUpgradeError.engineStopFailed(
                "Could not stop engine before restoring backup: \(error.localizedDescription)"
            )
        }
        if let stagedCandidateURL, fm.fileExists(atPath: stagedCandidateURL.path) {
            try? fm.removeItem(at: stagedCandidateURL)
        }
        if fm.fileExists(atPath: installedAppURL.path) {
            try? fm.removeItem(at: installedAppURL)
        }
        if fm.fileExists(atPath: rollbackBundleURL.path) {
            try fm.moveItem(at: rollbackBundleURL, to: installedAppURL)
        }
        try await restoreBackup(snapshotURL, profile.yourosHomeDirectory)
        try await startAndVerifyEngine(installedAppURL)
        removeRecoveryMarker()
    }

    private func writeRecoveryMarker(_ marker: UpgradeRecoveryMarker) throws {
        let fm = FileManager.default
        try fm.createDirectory(at: profile.yourosHomeDirectory, withIntermediateDirectories: true)
        let encoded = try JSONEncoder().encode(marker)
        try encoded.write(to: recoveryMarkerURL, options: .atomic)
    }

    private func removeRecoveryMarker() {
        try? FileManager.default.removeItem(at: recoveryMarkerURL)
    }
}

public struct AppcastUpdateItem: Sendable, Equatable {
    public let version: String
    public let buildNumber: String
    public let downloadURL: URL
    public let edSignature: String?
    public let releaseNotes: String

    public init(
        version: String,
        buildNumber: String,
        downloadURL: URL,
        edSignature: String? = nil,
        releaseNotes: String = ""
    ) {
        self.version = version
        self.buildNumber = buildNumber
        self.downloadURL = downloadURL
        self.edSignature = edSignature
        self.releaseNotes = releaseNotes
    }
}

public enum AppcastFeedParser {
    public static func latestAvailableUpdate(
        fromXML xmlString: String,
        currentVersion: String
    ) -> AppcastUpdateItem? {
        let items = parseItems(fromXML: xmlString)
        let newer = items.filter { SemanticVersion.compare($0.version, currentVersion) == .orderedDescending }
        return newer.max { a, b in
            SemanticVersion.compare(a.version, b.version) == .orderedAscending
        }
    }

    public static func parseItems(fromXML xmlString: String) -> [AppcastUpdateItem] {
        guard let data = xmlString.data(using: .utf8) else { return [] }
        let delegate = ParserDelegate()
        let parser = XMLParser(data: data)
        parser.shouldProcessNamespaces = false
        parser.delegate = delegate
        guard parser.parse() else { return [] }
        return delegate.items
    }

    private final class ParserDelegate: NSObject, XMLParserDelegate {
        var items: [AppcastUpdateItem] = []
        private var inItem = false
        private var currentElement = ""
        private var buffer = ""
        private var shortVersion = ""
        private var buildNumber = ""
        private var enclosureURL: URL?
        private var edSignature: String?
        private var releaseNotes = ""

        func parser(
            _ parser: XMLParser,
            didStartElement elementName: String,
            namespaceURI: String?,
            qualifiedName qName: String?,
            attributes attributeDict: [String: String] = [:]
        ) {
            currentElement = elementName
            buffer = ""
            if elementName == "item" {
                inItem = true
                shortVersion = ""
                buildNumber = ""
                enclosureURL = nil
                edSignature = nil
                releaseNotes = ""
            } else if inItem, elementName == "enclosure" {
                if let rawURL = attributeDict["url"],
                   let url = URL(string: rawURL),
                   let scheme = url.scheme?.lowercased(),
                   scheme == "https" || (scheme == "http" && (url.host == "127.0.0.1" || url.host == "localhost")) {
                    enclosureURL = url
                }
                if let sig = attributeDict["sparkle:edSignature"], !sig.isEmpty {
                    edSignature = sig
                }
            }
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) {
            if inItem {
                buffer += string
            }
        }

        func parser(
            _ parser: XMLParser,
            didEndElement elementName: String,
            namespaceURI: String?,
            qualifiedName qName: String?
        ) {
            guard inItem else { return }
            let trimmed = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
            switch elementName {
            case "sparkle:shortVersionString":
                shortVersion = trimmed
            case "sparkle:version":
                buildNumber = trimmed
            case "description":
                releaseNotes = trimmed
            case "item":
                if let url = enclosureURL {
                    let resolvedVersion = shortVersion.isEmpty ? buildNumber : shortVersion
                    if !resolvedVersion.isEmpty {
                        items.append(
                            AppcastUpdateItem(
                                version: resolvedVersion,
                                buildNumber: buildNumber.isEmpty ? resolvedVersion : buildNumber,
                                downloadURL: url,
                                edSignature: edSignature,
                                releaseNotes: releaseNotes
                            )
                        )
                    }
                }
                inItem = false
            default:
                break
            }
            buffer = ""
            currentElement = ""
        }
    }
}

public enum AppUpdateState: Sendable, Equatable {
    case idle
    case checking
    case upToDate(currentVersion: String)
    case updateAvailable(version: String, downloadURL: URL, releaseNotes: String)
    case deferredForActiveWork(version: String, reason: String)
    case backingUpAndApplying(version: String)
    case rolledBackAfterFailure(reason: String)
    case failed(reason: String)
}

/// Pure core orchestrator for menu-triggered update discovery, fail-closed active-work
/// checks, single-snapshot pre-update backup, staged verification, and rollback.
@MainActor
public final class AppUpdateCoordinator: ObservableObject {
    @Published public private(set) var state: AppUpdateState = .idle

    private let profile: RuntimeProfile
    private let apiClient: EngineProbing
    private let backupRunner: PreUpdateBackupRunning

    private var preparedSnapshot: (targetVersion: String, snapshotURL: URL)?

    public init(
        profile: RuntimeProfile,
        apiClient: EngineProbing,
        backupRunner: PreUpdateBackupRunning
    ) {
        self.profile = profile
        self.apiClient = apiClient
        self.backupRunner = backupRunner
    }

    public func evaluateAndPrepareUpdate(
        targetVersion: String,
        currentVersion: String,
        verifiedOrigin: URL?,
        userConfirmedOverride: Bool = false
    ) async -> UpdateDecision {
        let liveCheck: LifecycleCheck?
        if let origin = verifiedOrigin {
            liveCheck = try? await apiClient.fetchLifecycleCheck(baseURL: origin)
        } else {
            liveCheck = nil
        }

        let decision = UpdateDeferralPolicy.evaluate(
            lifecycleCheck: liveCheck,
            userConfirmedOverride: userConfirmedOverride
        )

        switch decision {
        case .deferUpdate(let reason):
            preparedSnapshot = nil
            state = .deferredForActiveWork(version: targetVersion, reason: reason)
            return decision

        case .proceedWithSelectiveBackup:
            // Do not take the backup yet; CoordinatedUpgradeManager takes the single verified
            // snapshot AFTER downloading/staging the candidate and stopping the engine.
            preparedSnapshot = nil
            state = .backingUpAndApplying(version: targetVersion)
            return .proceedWithSelectiveBackup
        }
    }

    public func applyStagedUpgradeWithRollback(
        installedAppURL: URL,
        candidateAppURL: URL,
        currentVersion: String,
        targetVersion: String,
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void,
        verifyCandidate: ((URL) async throws -> Void)? = nil
    ) async {
        state = .backingUpAndApplying(version: targetVersion)
        let reusableSnapshot: URL?
        if let prepared = preparedSnapshot, prepared.targetVersion == targetVersion {
            reusableSnapshot = prepared.snapshotURL
        } else {
            reusableSnapshot = nil
        }
        preparedSnapshot = nil

        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { [backupRunner] version, home in
                try await backupRunner.createPreUpdateBackup(appVersion: version, yourosHome: home)
            },
            restoreBackup: { [backupRunner] snap, home in
                try await backupRunner.restorePreUpdateBackup(snapshotDirectory: snap, yourosHome: home)
            },
            stopEngine: stopEngine,
            startAndVerifyEngine: startAndVerifyEngine,
            verifyCandidate: verifyCandidate
        )

        do {
            let outcome = try await manager.performCoordinatedUpgrade(
                installedAppURL: installedAppURL,
                candidateAppURL: candidateAppURL,
                currentVersion: currentVersion,
                targetVersion: targetVersion,
                existingSnapshotURL: reusableSnapshot
            )
            switch outcome {
            case .upgraded(let version):
                state = .upToDate(currentVersion: version)
            case .rolledBack(let reason):
                state = .rolledBackAfterFailure(
                    reason: "The update did not pass startup verification (\(reason)). Previous app and data snapshot were restored."
                )
            }
        } catch {
            state = .failed(reason: error.localizedDescription)
        }
    }

    /// Discovers an available update from a Sparkle appcast feed, checks active engine
    /// work (fail-closed), creates ONE verified backup snapshot, stages and verifies the
    /// candidate bundle, and applies it with automatic rollback if startup fails.
    public func checkForUpdatesAndInstall(
        currentVersion: String,
        verifiedOrigin: URL?,
        installedAppURL: URL,
        fetchFeedXML: () async throws -> String,
        stageCandidateBundle: (AppcastUpdateItem) async throws -> URL,
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void,
        verifyCandidate: ((URL) async throws -> Void)? = nil,
        userConfirmedOverride: Bool = false
    ) async {
        state = .checking
        let feedXML: String
        do {
            feedXML = try await fetchFeedXML()
        } catch {
            state = .failed(reason: "Could not check update feed: \(error.localizedDescription)")
            return
        }

        guard let item = AppcastFeedParser.latestAvailableUpdate(fromXML: feedXML, currentVersion: currentVersion) else {
            state = .upToDate(currentVersion: currentVersion)
            return
        }

        state = .updateAvailable(
            version: item.version,
            downloadURL: item.downloadURL,
            releaseNotes: item.releaseNotes
        )

        let decision = await evaluateAndPrepareUpdate(
            targetVersion: item.version,
            currentVersion: currentVersion,
            verifiedOrigin: verifiedOrigin,
            userConfirmedOverride: userConfirmedOverride
        )
        guard case .proceedWithSelectiveBackup = decision else {
            return
        }

        let candidateURL: URL
        do {
            candidateURL = try await stageCandidateBundle(item)
        } catch {
            preparedSnapshot = nil
            state = .failed(reason: "Could not stage update \(item.version): \(error.localizedDescription)")
            return
        }

        await applyStagedUpgradeWithRollback(
            installedAppURL: installedAppURL,
            candidateAppURL: candidateURL,
            currentVersion: currentVersion,
            targetVersion: item.version,
            stopEngine: stopEngine,
            startAndVerifyEngine: startAndVerifyEngine,
            verifyCandidate: verifyCandidate
        )
    }

    public func rollbackFailedUpgrade(
        snapshotDirectory: URL,
        failureReason: String,
        stopEngine: (() async throws -> Void)? = nil
    ) async {
        do {
            if let stopEngine {
                try await stopEngine()
            }
            try await backupRunner.restorePreUpdateBackup(
                snapshotDirectory: snapshotDirectory,
                yourosHome: profile.yourosHomeDirectory
            )
            state = .rolledBackAfterFailure(
                reason: "The update did not pass startup verification (\(failureReason)). Your previous yourOS data snapshot was restored safely."
            )
        } catch {
            state = .failed(
                reason: "Update failed (\(failureReason)) and automatic snapshot restore reported an error: \(error.localizedDescription)"
            )
        }
    }
}
