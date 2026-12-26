import AppKit
import Foundation
import YourOSCore

/// Polls GET /api/menubar/summary with exponential offline backoff, updates
/// the MenuBarExtra status model, and shows a calm Dock badge ONLY when
/// approvals are waiting on the user.
@MainActor
public final class MenuBarController: ObservableObject {
    public enum StatusState: Sendable, Equatable {
        case running(MenubarSummary)
        case stopped(reason: String)
        case failed(summary: String)
    }

    @Published public private(set) var statusState: StatusState = .stopped(reason: "Checking engine...")
    @Published public private(set) var consecutiveFailures: Int = 0

    private let apiClient: EngineProbing
    private var pollTask: Task<Void, Never>?

    public init(apiClient: EngineProbing) {
        self.apiClient = apiClient
    }

    public func startPolling(originProvider: @escaping @MainActor () -> (URL?, EngineLaunchState)) {
        stopPolling()
        pollTask = Task { @MainActor [weak self] in
            guard let self = self else { return }
            while !Task.isCancelled {
                let (origin, launchState) = originProvider()
                await self.pollOnce(origin: origin, launchState: launchState)
                let delaySeconds = self.nextPollDelaySeconds()
                try? await Task.sleep(nanoseconds: UInt64(delaySeconds * 1_000_000_000))
            }
        }
    }

    public func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }

    public func refreshImmediately(origin: URL?, launchState: EngineLaunchState) async {
        await pollOnce(origin: origin, launchState: launchState)
    }

    private func pollOnce(origin: URL?, launchState: EngineLaunchState) async {
        switch launchState {
        case .stopped(let reason):
            consecutiveFailures = 0
            statusState = .stopped(reason: reason.isEmpty ? "Background agents and scheduled tasks are paused." : reason)
            updateDockApprovalBadge(pendingApprovals: 0)
            return

        case .startupFailed(let summary, _, _):
            consecutiveFailures += 1
            statusState = .failed(summary: summary)
            updateDockApprovalBadge(pendingApprovals: 0)
            return

        case .portOccupiedByForeignApp(let port, _):
            consecutiveFailures += 1
            statusState = .failed(summary: "Port \(port) is in use by another app.")
            updateDockApprovalBadge(pendingApprovals: 0)
            return

        default:
            break
        }

        guard let origin = origin else {
            statusState = .stopped(reason: "Starting local yourOS engine...")
            updateDockApprovalBadge(pendingApprovals: 0)
            return
        }

        do {
            let summary = try await apiClient.fetchMenubarSummary(baseURL: origin)
            consecutiveFailures = 0
            statusState = .running(summary)
            updateDockApprovalBadge(pendingApprovals: summary.pendingApprovals)
        } catch {
            consecutiveFailures += 1
            if consecutiveFailures >= 2 {
                statusState = .stopped(reason: "Engine is not responding. Click Start Engine or View Engine Logs.")
                updateDockApprovalBadge(pendingApprovals: 0)
            }
        }
    }

    public func nextPollDelaySeconds() -> Double {
        if consecutiveFailures == 0 {
            return 4.0
        }
        // Exponential backoff capped at 30 seconds when offline or stopped.
        return min(30.0, 4.0 * pow(2.0, Double(min(consecutiveFailures, 4))))
    }

    public var menuBarBadgeText: String? {
        guard case .running(let summary) = statusState else { return nil }
        if summary.pendingApprovals > 0 {
            return "\(summary.pendingApprovals)!"
        }
        if summary.runningAgents > 0 {
            return "\(summary.runningAgents)"
        }
        return nil
    }

    public var menuBarSymbolName: String {
        switch statusState {
        case .running(let summary):
            if summary.pendingApprovals > 0 {
                return "exclamationmark.bubble.fill"
            }
            if summary.runningAgents > 0 {
                return "bolt.horizontal.circle.fill"
            }
            return "sparkles"
        case .stopped:
            return "pause.circle"
        case .failed:
            return "exclamationmark.triangle"
        }
    }

    private func updateDockApprovalBadge(pendingApprovals: Int) {
        // Calm Dock badge: ONLY show a Dock badge when user approval is blocking work.
        let desired = pendingApprovals > 0 ? "\(pendingApprovals)" : nil
        if NSApplication.shared.dockTile.badgeLabel != desired {
            NSApplication.shared.dockTile.badgeLabel = desired
        }
    }
}
