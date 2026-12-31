import AppKit
import Foundation
import YourOSCore

/// Coordinates safe application updates (Sparkle feed checks, active-agent
/// deferral, selective pre-update data backup, transactional engine restart,
/// and automatic rollback if the updated engine fails post-update auth).
@MainActor
public final class SparkleUpdaterController: ObservableObject {
    public typealias UpdateState = AppUpdateState

    @Published public private(set) var state: UpdateState = .idle

    private let profile: RuntimeProfile
    private let apiClient: EngineProbing
    private let backupRunner: PreUpdateBackupRunning
    private let coordinator: AppUpdateCoordinator

    public init(
        profile: RuntimeProfile,
        apiClient: EngineProbing,
        backupRunner: PreUpdateBackupRunning
    ) {
        self.profile = profile
        self.apiClient = apiClient
        self.backupRunner = backupRunner
        self.coordinator = AppUpdateCoordinator(
            profile: profile,
            apiClient: apiClient,
            backupRunner: backupRunner
        )
    }

    /// Evaluates whether an available update can be installed right now or must
    /// defer until running agents and pending approvals finish (fail-closed if
    /// engine status cannot be verified).
    public func evaluateAndPrepareUpdate(
        targetVersion: String,
        currentVersion: String,
        verifiedOrigin: URL?,
        userConfirmedOverride: Bool = false
    ) async -> UpdateDecision {
        let decision = await coordinator.evaluateAndPrepareUpdate(
            targetVersion: targetVersion,
            currentVersion: currentVersion,
            verifiedOrigin: verifiedOrigin,
            userConfirmedOverride: userConfirmedOverride
        )
        state = coordinator.state
        return decision
    }

    /// Applies a staged candidate `.app` bundle using `CoordinatedUpgradeManager`
    /// reusing the single verified snapshot from `evaluateAndPrepareUpdate` when
    /// present, so any startup or authentication failure restores both the previous
    /// `.app` bundle and the verified selective data snapshot automatically.
    public func applyStagedUpgradeWithRollback(
        installedAppURL: URL,
        candidateAppURL: URL,
        currentVersion: String,
        targetVersion: String,
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void
    ) async {
        await coordinator.applyStagedUpgradeWithRollback(
            installedAppURL: installedAppURL,
            candidateAppURL: candidateAppURL,
            currentVersion: currentVersion,
            targetVersion: targetVersion,
            stopEngine: stopEngine,
            startAndVerifyEngine: startAndVerifyEngine
        )
        state = coordinator.state
    }

    /// Checks a Sparkle appcast feed or staged local release, enforces fail-closed
    /// active-work deferral, takes one verified snapshot, and installs with rollback.
    public func checkForUpdatesFromMenu(
        currentVersion: String,
        verifiedOrigin: URL?,
        installedAppURL: URL,
        fetchFeedXML: () async throws -> String,
        stageCandidateBundle: (AppcastUpdateItem) async throws -> URL,
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void,
        userConfirmedOverride: Bool = false
    ) async {
        await coordinator.checkForUpdatesAndInstall(
            currentVersion: currentVersion,
            verifiedOrigin: verifiedOrigin,
            installedAppURL: installedAppURL,
            fetchFeedXML: fetchFeedXML,
            stageCandidateBundle: stageCandidateBundle,
            stopEngine: stopEngine,
            startAndVerifyEngine: startAndVerifyEngine,
            userConfirmedOverride: userConfirmedOverride
        )
        state = coordinator.state
    }

    /// Recovers on startup if power loss or crash interrupted an earlier upgrade
    /// between app bundle replacement and startup health verification.
    public func recoverInterruptedUpgradeOnStartup(
        stopEngine: @escaping () async throws -> Void,
        startAndVerifyEngine: @escaping (URL) async throws -> Void
    ) async {
        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { [backupRunner] version, home in
                try await backupRunner.createPreUpdateBackup(appVersion: version, yourosHome: home)
            },
            restoreBackup: { [backupRunner] snap, home in
                try await backupRunner.restorePreUpdateBackup(snapshotDirectory: snap, yourosHome: home)
            },
            stopEngine: stopEngine,
            startAndVerifyEngine: startAndVerifyEngine
        )
        do {
            if let recovery = try await manager.recoverInterruptedUpgradeIfNeeded() {
                switch recovery {
                case .completedPendingVerification(let version):
                    state = .upToDate(currentVersion: version)
                case .rolledBack(_, _, let reason):
                    state = .rolledBackAfterFailure(
                        reason: "Recovered from an interrupted update (\(reason)). Previous app and data snapshot were restored."
                    )
                }
            }
        } catch {
            state = .failed(reason: "Interrupted update recovery failed: \(error.localizedDescription)")
        }
    }

    /// Executes automatic rollback of user state from a verified selective snapshot
    /// if a newly installed version fails post-update startup verification.
    /// Always stops the running engine before restoring any files.
    public func rollbackFailedUpgrade(
        snapshotDirectory: URL,
        failureReason: String,
        stopEngine: @escaping () async throws -> Void
    ) async {
        await coordinator.rollbackFailedUpgrade(
            snapshotDirectory: snapshotDirectory,
            failureReason: failureReason,
            stopEngine: stopEngine
        )
        state = coordinator.state
    }
}
