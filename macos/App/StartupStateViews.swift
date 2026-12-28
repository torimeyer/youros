import AppKit
import SwiftUI
import YourOSCore

public struct StartupStateCardView: View {
    let state: EngineLaunchState
    let isMovingToApplications: Bool
    let onMoveToApplications: () -> Void
    let onStartEngine: () -> Void
    let onConfirmMigration: () -> Void
    let onCancelMigration: () -> Void
    let onRetry: () -> Void
    let onRepair: () -> Void
    let onChooseAppLocation: () -> Void
    let onOpenLogs: () -> Void

    public init(
        state: EngineLaunchState,
        isMovingToApplications: Bool,
        onMoveToApplications: @escaping () -> Void,
        onStartEngine: @escaping () -> Void,
        onConfirmMigration: @escaping () -> Void,
        onCancelMigration: @escaping () -> Void,
        onRetry: @escaping () -> Void,
        onRepair: @escaping () -> Void,
        onChooseAppLocation: @escaping () -> Void,
        onOpenLogs: @escaping () -> Void
    ) {
        self.state = state
        self.isMovingToApplications = isMovingToApplications
        self.onMoveToApplications = onMoveToApplications
        self.onStartEngine = onStartEngine
        self.onConfirmMigration = onConfirmMigration
        self.onCancelMigration = onCancelMigration
        self.onRetry = onRetry
        self.onRepair = onRepair
        self.onChooseAppLocation = onChooseAppLocation
        self.onOpenLogs = onOpenLogs
    }

    public var body: some View {
        ZStack {
            Color(nsColor: .windowBackgroundColor)
                .ignoresSafeArea()

            VStack(spacing: 18) {
                switch state {
                case .checking(let message):
                    ProgressView()
                        .controlSize(.large)
                    Text("Starting yourOS")
                        .font(.title2.weight(.semibold))
                    Text(message)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)

                case .freshInstallStarting(let attempt):
                    ProgressView()
                        .controlSize(.large)
                    Text("Setting up your local yourOS engine")
                        .font(.title2.weight(.semibold))
                    Text(attempt > 1
                         ? "Verifying local engine startup (attempt \(attempt))..."
                         : "Preparing your local workspace service on this Mac...")
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)

                case .launchedFromMountedDMG:
                    Image(systemName: "arrow.down.doc.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.blue)
                    Text("Finish installing yourOS")
                        .font(.title2.weight(.semibold))
                    Text("yourOS will move itself to your Applications folder and open from there. This takes a few seconds.")
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    if isMovingToApplications {
                        ProgressView("Moving yourOS...")
                    } else {
                        Button("Move to Applications and Open", action: onMoveToApplications)
                            .buttonStyle(.borderedProminent)
                            .keyboardShortcut(.defaultAction)
                    }

                case .stopped(let reason):
                    Image(systemName: "pause.circle.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.secondary)
                    Text("yourOS engine is paused")
                        .font(.title2.weight(.semibold))
                    Text(reason.isEmpty
                         ? "Background agents and scheduled tasks are paused."
                         : reason)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Start Engine", action: onStartEngine)
                            .buttonStyle(.borderedProminent)
                        Button("View Engine Logs", action: onOpenLogs)
                            .buttonStyle(.bordered)
                    }

                case .terminalMigrationPrompt(let identity, let decision):
                    Image(systemName: "arrow.triangle.2.circlepath.circle.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.orange)
                    Text("Switch to the Mac app engine?")
                        .font(.title2.weight(.semibold))
                    Text(decision.summary.isEmpty
                         ? "An existing Terminal yourOS engine (version \(identity.version)) is running on port \(identity.port). Switching lets the menu bar and updates manage it cleanly, and saves a reversible backup so you can switch back anytime."
                         : decision.summary)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Switch to Mac App Engine (Reversible)", action: onConfirmMigration)
                            .buttonStyle(.borderedProminent)
                        Button("Keep Terminal Engine", action: onCancelMigration)
                            .buttonStyle(.bordered)
                    }

                case .migrationCancelled(let terminalOrigin):
                    Image(systemName: "terminal.fill")
                        .font(.system(size: 36))
                        .foregroundStyle(.secondary)
                    Text("Keeping your Terminal engine untouched")
                        .font(.title2.weight(.semibold))
                    Text("yourOS left your existing Terminal engine running at \(terminalOrigin) without starting a duplicate background engine. You can switch to the Mac app engine anytime.")
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Open in Browser") {
                            if let url = URL(string: terminalOrigin) {
                                NSWorkspace.shared.open(url)
                            }
                        }
                        .buttonStyle(.bordered)
                        Button("Check Again", action: onRetry)
                            .buttonStyle(.borderedProminent)
                    }

                case .portOccupiedByForeignApp(let port, let detail):
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.orange)
                    Text("Port \(port) is in use by another app")
                        .font(.title2.weight(.semibold))
                    Text("Another program on this Mac is listening on port \(port). yourOS never terminates unrelated apps. Close or move the program using port \(port), then click Retry. (\(detail))")
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Retry", action: onRetry)
                            .buttonStyle(.borderedProminent)
                        Button("View Engine Logs", action: onOpenLogs)
                            .buttonStyle(.bordered)
                    }

                case .incompatibleVersion(_, let reason, let isDowngrade):
                    Image(systemName: isDowngrade ? "lock.shield.fill" : "arrow.up.circle.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.orange)
                    Text(isDowngrade ? "Newer yourOS data detected" : "Engine version mismatch")
                        .font(.title2.weight(.semibold))
                    Text(reason)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        if !isDowngrade {
                            Button("Restart into Bundled Engine", action: onRepair)
                                .buttonStyle(.borderedProminent)
                        }
                        Button("View Engine Logs", action: onOpenLogs)
                            .buttonStyle(.bordered)
                    }

                case .relocationConfirmationNeeded(let candidates):
                    Image(systemName: "folder.badge.questionmark")
                        .font(.system(size: 38))
                        .foregroundStyle(.orange)
                    Text("Confirm yourOS application location")
                        .font(.title2.weight(.semibold))
                    Text(candidates.isEmpty
                         ? "yourOS was moved or renamed and could not verify its new location automatically. Choose yourOS.app to update the background service safely."
                         : "Multiple copies of yourOS were found on this Mac. Choose which yourOS.app should run your background service.")
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Locate yourOS.app...", action: onChooseAppLocation)
                            .buttonStyle(.borderedProminent)
                        Button("View Engine Logs", action: onOpenLogs)
                            .buttonStyle(.bordered)
                    }

                case .startupFailed(let summary, _, let canRepair):
                    Image(systemName: "wrench.and.screwdriver.fill")
                        .font(.system(size: 38))
                        .foregroundStyle(.red)
                    Text("yourOS engine could not start")
                        .font(.title2.weight(.semibold))
                    Text(summary)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 12) {
                        Button("Retry Start", action: onRetry)
                            .buttonStyle(.borderedProminent)
                        if canRepair {
                            Button("Repair Engine Service", action: onRepair)
                                .buttonStyle(.bordered)
                        }
                        Button("View Engine Logs", action: onOpenLogs)
                            .buttonStyle(.bordered)
                    }

                case .ready:
                    EmptyView()
                }
            }
            .padding(32)
            .frame(maxWidth: 540)
            .background(
                RoundedRectangle(cornerRadius: 16)
                    .fill(Color(nsColor: .controlBackgroundColor))
                    .shadow(color: .black.opacity(0.08), radius: 16, y: 6)
            )
            .padding(24)
        }
    }
}
