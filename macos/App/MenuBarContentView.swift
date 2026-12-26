import AppKit
import ServiceManagement
import SwiftUI
import YourOSCore

public struct MenuBarContentView: View {
    @ObservedObject var menuBarController: MenuBarController
    let onOpenMainWindow: () -> Void
    let onQuickCapture: () -> Void
    let onReviewApprovals: () -> Void
    let onMobileAccess: () -> Void
    let onChooseProjectFolder: () -> Void
    let onOpenPreferences: () -> Void
    let onOpenLogs: () -> Void
    let onCheckForUpdates: () -> Void
    let onStartEngine: () -> Void
    let onRestartEngine: () -> Void
    let onStopEngine: () -> Void
    let onQuitInterface: () -> Void

    @State private var launchAtLoginEnabled: Bool = (SMAppService.mainApp.status == .enabled)

    public init(
        menuBarController: MenuBarController,
        onOpenMainWindow: @escaping () -> Void,
        onQuickCapture: @escaping () -> Void,
        onReviewApprovals: @escaping () -> Void,
        onMobileAccess: @escaping () -> Void,
        onChooseProjectFolder: @escaping () -> Void,
        onOpenPreferences: @escaping () -> Void,
        onOpenLogs: @escaping () -> Void,
        onCheckForUpdates: @escaping () -> Void,
        onStartEngine: @escaping () -> Void,
        onRestartEngine: @escaping () -> Void,
        onStopEngine: @escaping () -> Void,
        onQuitInterface: @escaping () -> Void
    ) {
        self.menuBarController = menuBarController
        self.onOpenMainWindow = onOpenMainWindow
        self.onQuickCapture = onQuickCapture
        self.onReviewApprovals = onReviewApprovals
        self.onMobileAccess = onMobileAccess
        self.onChooseProjectFolder = onChooseProjectFolder
        self.onOpenPreferences = onOpenPreferences
        self.onOpenLogs = onOpenLogs
        self.onCheckForUpdates = onCheckForUpdates
        self.onStartEngine = onStartEngine
        self.onRestartEngine = onRestartEngine
        self.onStopEngine = onStopEngine
        self.onQuitInterface = onQuitInterface
    }

    public var body: some View {
        switch menuBarController.statusState {
        case .running(let summary):
            Text("yourOS running")
                .font(.headline)
            Text("\(summary.runningAgents) active \(summary.runningAgents == 1 ? "agent" : "agents")")
            if summary.pendingApprovals > 0 {
                Text("\(summary.pendingApprovals) pending \(summary.pendingApprovals == 1 ? "approval" : "approvals")")
            }
            Text("\(summary.tasksCompletedToday) completed today")

            Divider()

            Button("Open yourOS", action: onOpenMainWindow)
                .keyboardShortcut("o", modifiers: [.command])

            Button("Quick Capture", action: onQuickCapture)
                .keyboardShortcut("k", modifiers: [.command, .shift])

            if summary.pendingApprovals > 0 {
                Button("Review Approvals (\(summary.pendingApprovals))", action: onReviewApprovals)
            } else {
                Button("Agents & Approvals", action: onReviewApprovals)
            }

            Button("Mobile Access", action: onMobileAccess)
            Button("Choose Project Folder...", action: onChooseProjectFolder)

            Divider()

            Toggle("Start Interface at Login", isOn: Binding(
                get: { launchAtLoginEnabled },
                set: { newValue in
                    setLaunchAtLogin(newValue)
                }
            ))

            Button("Preferences...", action: onOpenPreferences)
                .keyboardShortcut(",", modifiers: [.command])
            Button("Check for Updates...", action: onCheckForUpdates)
            Button("View Engine Logs", action: onOpenLogs)

            Divider()

            Button("Restart Engine", action: onRestartEngine)
            Button("Stop Engine", action: onStopEngine)

            Divider()

            Button("Quit Interface (Keep Agents Running)", action: onQuitInterface)
                .keyboardShortcut("q", modifiers: [.command])

        case .stopped(let reason):
            Text("Engine stopped")
                .font(.headline)
            Text(reason.isEmpty ? "Background agents and scheduled tasks are paused." : reason)

            Divider()

            Button("Start Engine", action: onStartEngine)
            Button("Open yourOS Window", action: onOpenMainWindow)
            Button("View Engine Logs", action: onOpenLogs)
            Button("Preferences...", action: onOpenPreferences)

            Divider()

            Toggle("Start Interface at Login", isOn: Binding(
                get: { launchAtLoginEnabled },
                set: { newValue in
                    setLaunchAtLogin(newValue)
                }
            ))

            Divider()

            Button("Quit Interface", action: onQuitInterface)
                .keyboardShortcut("q", modifiers: [.command])

        case .failed(let summary):
            Text("Engine startup issue")
                .font(.headline)
            Text(summary)

            Divider()

            Button("Retry Start Engine", action: onStartEngine)
            Button("View Engine Logs", action: onOpenLogs)
            Button("Open Diagnostics Window", action: onOpenMainWindow)
            Button("Preferences...", action: onOpenPreferences)

            Divider()

            Button("Quit Interface", action: onQuitInterface)
                .keyboardShortcut("q", modifiers: [.command])
        }
    }

    private func setLaunchAtLogin(_ enabled: Bool) {
        do {
            if enabled {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
            launchAtLoginEnabled = (SMAppService.mainApp.status == .enabled)
        } catch {
            launchAtLoginEnabled = (SMAppService.mainApp.status == .enabled)
        }
    }
}
