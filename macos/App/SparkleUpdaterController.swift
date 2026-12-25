import AppKit
import Foundation
import YourOSCore

/// Coordinates safe application updates (Sparkle feed checks, active-agent
/// deferral, selective pre-update data backup, transactional engine restart,
/// and automatic rollback if the updated engine fails post-update auth).
@MainActor
public final class SparkleUpdaterController: ObservableObject {
    public enum UpdateState: Sendable, Equatable {
        case idle
        case checking
        case upToDate(currentVersion: String)
        case updateAvailable(version: String, downloadURL: URL, releaseNotes: String)
        case deferredForActiveWork(version: String, reason: String)
        case backingUpAndApplying(version: String)
        case rolledBackAfterFailure(reason: String)
        case failed(reason: String)
    }

    @Published public private(set) var state: UpdateState = .idle

    private let profile: RuntimeProfile
    private let apiClient: EngineProbing
    private let backupRunner: PreUpdateBackupRunning

    public init(
        profile: RuntimeProfile,
        apiClient: EngineProbing,
        backupRunner: PreUpdateBackupRunning
    ) {
        self.profile = profile
        self.apiClient = apiClient
        self.backupRunner = backupRunner
    }

    /// Evaluates whether an available update can be installed right now or must
    /// defer until running agents and pending approvals finish.
    public func evaluateAndPrepareUpdate(
        targetVersion: String,
        currentVersion: String,
        verifiedOrigin: URL?,
        userConfirmedOverride: Bool = false
    ) async -> UpdateDecision {
        var lifecycle = LifecycleCheck(
            safe: true,
            requiresConfirmation: false,
            runningAgents: 0,
            pendingApprovals: 0,
            warning: nil
        )
        if let origin = verifiedOrigin,
           let liveCheck = try? await apiClient.fetchLifecycleCheck(baseURL: origin) {
            lifecycle = liveCheck
        }

        let decision = UpdateDeferralPolicy.evaluate(
            lifecycleCheck: lifecycle,
            userConfirmedOverride: userConfirmedOverride
        )

        switch decision {
        case .deferUpdate(let reason):
            state = .deferredForActiveWork(version: targetVersion, reason: reason)
            return decision

        case .proceedWithSelectiveBackup:
            state = .backingUpAndApplying(version: targetVersion)
            do {
                _ = try await backupRunner.createPreUpdateBackup(
                    appVersion: currentVersion,
                    yourosHome: profile.yourosHomeDirectory
                )
                return .proceedWithSelectiveBackup
            } catch {
                let msg = "Update aborted because pre-update backup failed: \(error.localizedDescription)"
                state = .failed(reason: msg)
                return .deferUpdate(reason: msg)
            }
        }
    }

    /// Executes automatic rollback of user state from a verified selective snapshot
    /// if a newly installed version fails post-update startup verification.
    public func rollbackFailedUpgrade(snapshotDirectory: URL, failureReason: String) async {
        do {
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
