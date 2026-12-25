import Foundation

public enum UpdateDecision: Sendable, Equatable {
    case proceedWithSelectiveBackup
    case deferUpdate(reason: String)
}

public struct UpdateDeferralPolicy: Sendable, Equatable {
    public init() {}

    public func evaluate(
        lifecycleCheck: LifecycleCheck,
        override: Bool = false
    ) -> UpdateDecision {
        Self.evaluate(lifecycleCheck: lifecycleCheck, override: override)
    }

    public static func evaluate(
        lifecycleCheck: LifecycleCheck,
        userConfirmedOverride: Bool
    ) -> UpdateDecision {
        evaluate(lifecycleCheck: lifecycleCheck, override: userConfirmedOverride)
    }

    public static func evaluate(
        lifecycleCheck: LifecycleCheck,
        override: Bool = false
    ) -> UpdateDecision {
        if override {
            return .proceedWithSelectiveBackup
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
