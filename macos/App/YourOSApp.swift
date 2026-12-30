import AppKit
import SwiftUI
import YourOSCore

@MainActor
final class YourOSAppDelegate: NSObject, NSApplicationDelegate {
    var onOpenURLs: (([URL]) -> Void)?
    var onSystemDidWake: (() -> Void)?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSWorkspace.shared.notificationCenter.addObserver(
            self,
            selector: #selector(handleSystemDidWake(_:)),
            name: NSWorkspace.didWakeNotification,
            object: nil
        )
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        // Closing the window keeps the menu-bar app and notifications alive.
        false
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        onOpenURLs?(urls)
    }

    @objc private func handleSystemDidWake(_ notification: Notification) {
        onSystemDidWake?()
    }
}

/// Invokes bundled Python selective_backup.py for pre-update snapshots and rollbacks.
struct BundledPythonBackupRunner: PreUpdateBackupRunning {
    let appBundleURL: URL

    func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
        let output = try await runPython(
            yourosHome: yourosHome,
            script: """
            import json, sys
            from pathlib import Path
            from services.selective_backup import create_selective_backup
            res = create_selective_backup(Path(sys.argv[1]), app_version=sys.argv[2])
            print(res["snapshot_dir"])
            """,
            arguments: [yourosHome.path, appVersion]
        )
        let path = output.trimmingCharacters(in: .whitespacesAndNewlines)
        return URL(fileURLWithPath: path)
    }

    func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {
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
        let resources = appBundleURL.appendingPathComponent("Contents/Resources")
        let bundledPy = resources.appendingPathComponent("runtime/python/bin/python3.13")
        let pythonExec = FileManager.default.isExecutableFile(atPath: bundledPy.path)
            ? bundledPy.path
            : "/usr/bin/python3"

        let runner = ProcessCommandRunner()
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
        let out = try await runner.run("/usr/bin/env", arguments: cmdArgs)
        if out.exitCode != 0 {
            throw NSError(
                domain: "com.getyouros.desktop.backup",
                code: Int(out.exitCode),
                userInfo: [NSLocalizedDescriptionKey: out.stderr.isEmpty ? "Selective backup helper failed" : out.stderr]
            )
        }
        return out.stdout
    }
}

@MainActor
final class YourOSShellState: ObservableObject {
    let profile: RuntimeProfile
    let apiClient: EngineAPIClient
    let preferencesStore: MacPreferencesStore
    let coordinator: EngineCoordinator
    let menuBarController: MenuBarController
    let navigationModel: WebShellNavigationModel
    let notificationBridge: NotificationBridge
    let updaterController: SparkleUpdaterController

    @Published var bridgeGate: NativeBridgeGate
    @Published var hasTerminalMigrationBackup: Bool = false
    @Published var isMovingToApplications = false

    init() {
        let resolvedProfile = RuntimeProfile.resolve(bundleIdentifier: Bundle.main.bundleIdentifier)
        let client = EngineAPIClient(profile: resolvedProfile)
        let prefsStore = MacPreferencesStore(yourosHomeDirectory: resolvedProfile.yourosHomeDirectory)
        let launchd = LaunchdController(profile: resolvedProfile)
        let trampoline = TrampolineInstaller(profile: resolvedProfile)
        let auth = EngineAuthenticator(profile: resolvedProfile)
        let backupRunner = BundledPythonBackupRunner(appBundleURL: Bundle.main.bundleURL)

        let engineCoordinator = EngineCoordinator(
            profile: resolvedProfile,
            prober: client,
            authenticator: auth,
            launchd: launchd,
            trampoline: trampoline,
            backupRunner: backupRunner,
            appBundleURL: Bundle.main.bundleURL
        )
        let navModel = WebShellNavigationModel()
        let menuController = MenuBarController(apiClient: client)
        let dedup = NotificationDeduplicator(
            suiteName: resolvedProfile.mode == .development
                ? "com.getyouros.desktop.dev.notifications"
                : "com.getyouros.desktop.notifications"
        )

        self.profile = resolvedProfile
        self.apiClient = client
        self.preferencesStore = prefsStore
        self.coordinator = engineCoordinator
        self.menuBarController = menuController
        self.navigationModel = navModel
        self.bridgeGate = NativeBridgeGate(profile: resolvedProfile)
        self.updaterController = SparkleUpdaterController(
            profile: resolvedProfile,
            apiClient: client,
            backupRunner: backupRunner
        )

        var weakSelfRef: YourOSShellState?
        self.notificationBridge = NotificationBridge(
            profile: resolvedProfile,
            deduplicator: dedup,
            activePathProvider: { navModel.currentRelativePath },
            onNavigateToRoute: { route in
                weakSelfRef?.focusMainWindow()
                navModel.navigate(to: route)
            }
        )
        weakSelfRef = self

        refreshMigrationBackupFlag()
        applyPreferences(prefsStore.load())
        notificationBridge.configureNotificationCenterIfAvailable()

        menuController.startPolling { [weak self] in
            guard let self = self else { return (nil, .stopped(reason: "")) }
            if case .ready(_, let origin) = self.coordinator.state {
                return (origin, self.coordinator.state)
            }
            return (nil, self.coordinator.state)
        }

        Task { @MainActor in
            await startOrVerifyEngine()
        }
    }

    func startOrVerifyEngine() async {
        await updaterController.recoverInterruptedUpgradeOnStartup(
            stopEngine: { [weak self] in
                guard let self else { return }
                try await self.coordinator.launchdController.stopEngine()
            },
            startAndVerifyEngine: { [weak self] bundleURL in
                guard let self else { return }
                try self.coordinator.trampolineInstaller.installTrampoline(
                    bundleURL: bundleURL,
                    version: self.coordinator.appVersion
                )
                try await self.coordinator.launchdController.restartEngine()
            }
        )
        await coordinator.bootstrap()
        syncPostCoordinatorState()
    }

    func syncPostCoordinatorState() {
        refreshMigrationBackupFlag()
        if case .ready(_, let verifiedOrigin) = coordinator.state {
            bridgeGate.unlock(verifiedOrigin: verifiedOrigin)
            notificationBridge.start(verifiedOrigin: verifiedOrigin)
            Task { @MainActor in
                await menuBarController.refreshImmediately(origin: verifiedOrigin, launchState: coordinator.state)
            }
        } else {
            bridgeGate.lock()
            notificationBridge.stop()
            Task { @MainActor in
                await menuBarController.refreshImmediately(origin: nil, launchState: coordinator.state)
            }
        }
    }

    func handleSystemWake() {
        Task { @MainActor in
            await coordinator.reverifyAfterWake()
            syncPostCoordinatorState()
            notificationBridge.reconnectNow()
        }
    }

    func handleIncomingURLs(_ urls: [URL]) {
        for url in urls {
            guard let validated = try? NavigationContract.validate(url: url) else { continue }
            focusMainWindow()
            navigationModel.navigate(to: validated.frontendPath)
        }
    }

    func applyPreferences(_ prefs: MacPreferences) {
        GlobalHotkeyManager.shared.configure(
            enabled: prefs.hotkeyEnabled,
            keyCode: prefs.hotkeyKeyCode,
            carbonModifiers: prefs.hotkeyModifiers
        ) { [weak self] in
            guard let self = self else { return }
            self.focusMainWindow()
            if prefs.hotkeyAction == "quick_capture" {
                self.navigationModel.navigate(to: NavigationContract.path(for: .quickCapture))
            }
        }
    }

    func focusMainWindow() {
        NSApplication.shared.activate(ignoringOtherApps: true)
        if let mainWin = NSApplication.shared.windows.first(where: { $0.canBecomeMain }) {
            mainWin.makeKeyAndOrderFront(nil)
        }
    }

    func chooseProjectFolderInteractive(createIfMissing: Bool = false) async -> String? {
        let panel = NSOpenPanel()
        panel.title = "Choose Your Project Folder"
        panel.message = "Select the folder where your projects or git repositories live."
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false

        let response = panel.runModal()
        guard response == .OK, let folderURL = panel.url else { return nil }
        guard case .ready(_, let origin) = coordinator.state else { return nil }

        do {
            let saved = try await apiClient.saveWorkspace(
                baseURL: origin,
                folderPath: folderURL.path,
                createIfMissing: createIfMissing
            )
            navigationModel.reload()
            return saved.workspaceRoot
        } catch {
            let alert = NSAlert()
            alert.alertStyle = .warning
            alert.messageText = "Could not use that folder"
            alert.informativeText = error.localizedDescription
            alert.runModal()
            return nil
        }
    }

    func requestRestartEngineWithConfirmation() {
        Task { @MainActor in
            if !(await confirmLifecycleActionIfBusy(actionTitle: "Restart Engine")) {
                return
            }
            await coordinator.restartEngine()
            syncPostCoordinatorState()
        }
    }

    func requestStopEngineWithConfirmation() {
        Task { @MainActor in
            if !(await confirmLifecycleActionIfBusy(actionTitle: "Stop Engine")) {
                return
            }
            await coordinator.stopEngineExplicitly()
            syncPostCoordinatorState()
        }
    }

    private func confirmLifecycleActionIfBusy(actionTitle: String) async -> Bool {
        guard case .ready(_, let origin) = coordinator.state,
              let check = try? await apiClient.fetchLifecycleCheck(baseURL: origin),
              check.requiresConfirmation
        else {
            return true
        }
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "\(actionTitle) while work is active?"
        alert.informativeText = check.warning ?? "Agents are currently running or waiting for approval."
        alert.addButton(withTitle: actionTitle)
        alert.addButton(withTitle: "Cancel")
        return alert.runModal() == .alertFirstButtonReturn
    }

    /// Copies this app into Applications, opens that copy, and closes this one.
    func moveToApplicationsAndReopen() {
        guard !isMovingToApplications else { return }
        isMovingToApplications = true
        let source = Bundle.main.bundleURL
        Task { @MainActor in
            defer { isMovingToApplications = false }
            do {
                let ownPID = ProcessInfo.processInfo.processIdentifier
                let otherCopies = NSRunningApplication
                    .runningApplications(withBundleIdentifier: profile.bundleIdentifier)
                    .filter { $0.processIdentifier != ownPID }
                for copy in otherCopies { copy.terminate() }

                let installed = try await Task.detached(priority: .userInitiated) {
                    try ApplicationsInstaller().install(from: source)
                }.value

                let configuration = NSWorkspace.OpenConfiguration()
                configuration.createsNewApplicationInstance = true
                _ = try await NSWorkspace.shared.openApplication(at: installed, configuration: configuration)
                NSApplication.shared.terminate(nil)
            } catch {
                let alert = NSAlert()
                alert.alertStyle = .warning
                alert.messageText = "Could not move yourOS to Applications"
                alert.informativeText = "\(error.localizedDescription) You can also drag yourOS into Applications yourself."
                alert.runModal()
            }
        }
    }

    func chooseRelocatedAppBundle() {
        let panel = NSOpenPanel()
        panel.title = "Locate yourOS.app"
        panel.allowedContentTypes = [.applicationBundle]
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let appURL = panel.url {
            Task { @MainActor in
                await coordinator.confirmRelocatedBundle(appURL)
                syncPostCoordinatorState()
            }
        }
    }

    func revertToTerminalEngine() {
        Task { @MainActor in
            await coordinator.revertToTerminalEngine()
            syncPostCoordinatorState()
        }
    }

    func checkForUpdatesFromMenu() {
        Task { @MainActor [weak self] in
            guard let self else { return }
            let currentVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String
                ?? coordinator.appVersion
            let verifiedOrigin: URL?
            if case .ready(_, let origin) = coordinator.state {
                verifiedOrigin = origin
            } else {
                verifiedOrigin = nil
            }

            let stagedDir = profile.yourosHomeDirectory.appendingPathComponent("staged_updates", isDirectory: true)
            let localFeedURL = stagedDir.appendingPathComponent("appcast.xml")
            let plistFeedURLString = Bundle.main.infoDictionary?["SUFeedURL"] as? String
            let installedAppURL = Bundle.main.bundleURL

            // Until signed automatic Sparkle updates are configured (SUFeedURL),
            // open the official GitHub Releases page so users get honest manual updates.
            if !FileManager.default.fileExists(atPath: localFeedURL.path),
               (plistFeedURLString?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true) {
                if let releasesURL = URL(string: "https://github.com/torimeyer/youros/releases/latest") {
                    NSWorkspace.shared.open(releasesURL)
                }
                return
            }

            await updaterController.checkForUpdatesFromMenu(
                currentVersion: currentVersion,
                verifiedOrigin: verifiedOrigin,
                installedAppURL: installedAppURL,
                fetchFeedXML: { [apiClient] in
                    if FileManager.default.fileExists(atPath: localFeedURL.path) {
                        return try String(contentsOf: localFeedURL, encoding: .utf8)
                    }
                    if let raw = plistFeedURLString, let url = URL(string: raw) {
                        let (data, _) = try await apiClient.session.data(from: url)
                        return String(data: data, encoding: .utf8) ?? ""
                    }
                    return "<rss version=\"2.0\"><channel></channel></rss>"
                },
                stageCandidateBundle: { item in
                    if item.downloadURL.isFileURL {
                        return item.downloadURL
                    }
                    let candidate = stagedDir.appendingPathComponent("yourOS-\(item.version).app", isDirectory: true)
                    if FileManager.default.fileExists(atPath: candidate.path) {
                        return candidate
                    }
                    throw CoordinatedUpgradeError.candidateNotFound(candidate.path)
                },
                stopEngine: {
                    try await self.coordinator.launchdController.stopEngine()
                },
                startAndVerifyEngine: { appURL in
                    let candidateInfo = Bundle(url: appURL)?.infoDictionary
                    let targetVer = candidateInfo?["CFBundleShortVersionString"] as? String ?? currentVersion
                    try self.coordinator.trampolineInstaller.installTrampoline(bundleURL: appURL, version: targetVer)
                    try await self.coordinator.launchdController.restartEngine()
                    await self.coordinator.bootstrap()
                    guard case .ready = self.coordinator.state else {
                        throw NSError(
                            domain: "com.getyouros.desktop.update",
                            code: 1,
                            userInfo: [NSLocalizedDescriptionKey: "Updated engine failed startup verification."]
                        )
                    }
                }
            )
            syncPostCoordinatorState()
            presentUpdateResultAlert()
        }
    }

    private func presentUpdateResultAlert() {
        let alert = NSAlert()
        switch updaterController.state {
        case .upToDate(let version):
            alert.alertStyle = .informational
            alert.messageText = "yourOS is up to date"
            alert.informativeText = "Version \(version) is the newest version available."
        case .deferredForActiveWork(let version, let reason):
            alert.alertStyle = .informational
            alert.messageText = "Update \(version) is waiting"
            alert.informativeText = reason
        case .rolledBackAfterFailure(let reason):
            alert.alertStyle = .warning
            alert.messageText = "Update rolled back safely"
            alert.informativeText = reason
        case .failed(let reason):
            alert.alertStyle = .warning
            alert.messageText = "Could not complete update"
            alert.informativeText = reason
        case .updateAvailable(let version, _, let notes):
            alert.alertStyle = .informational
            alert.messageText = "Update \(version) available"
            alert.informativeText = notes.isEmpty ? "A new version of yourOS is ready." : notes
        case .idle, .checking, .backingUpAndApplying:
            return
        }
        alert.addButton(withTitle: "OK")
        alert.runModal()
    }

    private func refreshMigrationBackupFlag() {
        let backupFile = profile.yourosHomeDirectory.appendingPathComponent("engine_migration_backup.json")
        hasTerminalMigrationBackup = FileManager.default.fileExists(atPath: backupFile.path)
    }
}

@main
struct YourOSApp: App {
    @NSApplicationDelegateAdaptor(YourOSAppDelegate.self) private var appDelegate
    @StateObject private var shell = YourOSShellState()
    @Environment(\.openWindow) private var openWindow

    var body: some Scene {
        WindowGroup("yourOS", id: "main") {
            Group {
                if case .ready(_, let verifiedOrigin) = shell.coordinator.state {
                    WebShellView(
                        profile: shell.profile,
                        verifiedOrigin: verifiedOrigin,
                        bridgeGate: shell.bridgeGate,
                        navigationModel: shell.navigationModel,
                        onPickWorkspaceFolder: { createIfMissing in
                            await shell.chooseProjectFolderInteractive(createIfMissing: createIfMissing)
                        },
                        onFocusMainWindow: {
                            shell.focusMainWindow()
                        }
                    )
                } else {
                    StartupStateCardView(
                        state: shell.coordinator.state,
                        isMovingToApplications: shell.isMovingToApplications,
                        onMoveToApplications: {
                            shell.moveToApplicationsAndReopen()
                        },
                        onStartEngine: {
                            Task { @MainActor in
                                await shell.coordinator.startEngineExplicitly()
                                shell.syncPostCoordinatorState()
                            }
                        },
                        onConfirmMigration: {
                            Task { @MainActor in
                                await shell.coordinator.confirmReversibleMigration()
                                shell.syncPostCoordinatorState()
                            }
                        },
                        onCancelMigration: {
                            shell.coordinator.cancelMigration()
                            shell.syncPostCoordinatorState()
                        },
                        onRetry: {
                            Task { @MainActor in
                                await shell.startOrVerifyEngine()
                            }
                        },
                        onRepair: {
                            Task { @MainActor in
                                await shell.coordinator.repairAndRestart()
                                shell.syncPostCoordinatorState()
                            }
                        },
                        onChooseAppLocation: {
                            shell.chooseRelocatedAppBundle()
                        },
                        onOpenLogs: {
                            openWindow(id: "engine-logs")
                        }
                    )
                }
            }
            .frame(minWidth: 920, minHeight: 620)
            .onAppear {
                appDelegate.onOpenURLs = { urls in
                    shell.handleIncomingURLs(urls)
                }
                appDelegate.onSystemDidWake = {
                    shell.handleSystemWake()
                }
            }
            .onOpenURL { url in
                shell.handleIncomingURLs([url])
            }
        }
        .defaultSize(width: 1360, height: 860)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Check for Updates...") {
                    shell.focusMainWindow()
                    shell.checkForUpdatesFromMenu()
                }
            }

            CommandGroup(after: .newItem) {
                Button("Quick Capture") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: NavigationContract.path(for: .quickCapture))
                }
                .keyboardShortcut("k", modifiers: [.command, .shift])

                Button("New Task") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: "/tasks?new=1")
                }
                .keyboardShortcut("n", modifiers: [.command])

                Button("Choose Project Folder...") {
                    Task { @MainActor in
                        _ = await shell.chooseProjectFolderInteractive()
                    }
                }
                .keyboardShortcut("o", modifiers: [.command, .shift])
            }

            CommandMenu("Navigate") {
                Button("Mission Control") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: "/")
                }
                .keyboardShortcut("1", modifiers: [.command])

                Button("Tasks") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: "/tasks")
                }
                .keyboardShortcut("2", modifiers: [.command])

                Button("Agents & Approvals") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: "/agents")
                }
                .keyboardShortcut("3", modifiers: [.command])

                Button("Specs") {
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: "/specs")
                }
                .keyboardShortcut("4", modifiers: [.command])
            }

            CommandGroup(after: .toolbar) {
                Button("Reload Page") {
                    shell.navigationModel.reload()
                }
                .keyboardShortcut("r", modifiers: [.command])

                Divider()

                Button("Zoom In") {
                    shell.navigationModel.zoomIn()
                }
                .keyboardShortcut("+", modifiers: [.command])

                Button("Zoom Out") {
                    shell.navigationModel.zoomOut()
                }
                .keyboardShortcut("-", modifiers: [.command])

                Button("Actual Size") {
                    shell.navigationModel.resetZoom()
                }
                .keyboardShortcut("0", modifiers: [.command])

                Divider()

                Button("View Engine Logs") {
                    openWindow(id: "engine-logs")
                }
                .keyboardShortcut("l", modifiers: [.command, .option])
            }
        }

        Window("yourOS Engine Logs", id: "engine-logs") {
            EngineLogViewerView(
                logsDirectory: shell.profile.yourosHomeDirectory.appendingPathComponent("logs")
            )
        }

        Settings {
            PreferencesView(
                profile: shell.profile,
                preferencesStore: shell.preferencesStore,
                hotkeyManager: GlobalHotkeyManager.shared,
                hasTerminalMigrationBackup: shell.hasTerminalMigrationBackup,
                onPreferencesChanged: { prefs in
                    shell.applyPreferences(prefs)
                },
                onRevertToTerminalEngine: {
                    shell.revertToTerminalEngine()
                }
            )
        }

        MenuBarExtra {
            MenuBarContentView(
                menuBarController: shell.menuBarController,
                onOpenMainWindow: {
                    openWindow(id: "main")
                    shell.focusMainWindow()
                },
                onQuickCapture: {
                    openWindow(id: "main")
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: NavigationContract.path(for: .quickCapture))
                },
                onReviewApprovals: {
                    openWindow(id: "main")
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: NavigationContract.path(for: .reviewApprovals))
                },
                onMobileAccess: {
                    openWindow(id: "main")
                    shell.focusMainWindow()
                    shell.navigationModel.navigate(to: NavigationContract.path(for: .mobileAccess))
                },
                onChooseProjectFolder: {
                    Task { @MainActor in
                        _ = await shell.chooseProjectFolderInteractive()
                    }
                },
                onOpenPreferences: {
                    NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
                    NSApplication.shared.activate(ignoringOtherApps: true)
                },
                onOpenLogs: {
                    openWindow(id: "engine-logs")
                    NSApplication.shared.activate(ignoringOtherApps: true)
                },
                onCheckForUpdates: {
                    shell.focusMainWindow()
                    shell.checkForUpdatesFromMenu()
                },
                onStartEngine: {
                    Task { @MainActor in
                        await shell.coordinator.startEngineExplicitly()
                        shell.syncPostCoordinatorState()
                    }
                },
                onRestartEngine: {
                    shell.requestRestartEngineWithConfirmation()
                },
                onStopEngine: {
                    shell.requestStopEngineWithConfirmation()
                },
                onQuitInterface: {
                    // Quits ONLY the desktop window and menu bar; launchd engine keeps running.
                    NSApplication.shared.terminate(nil)
                }
            )
        } label: {
            HStack(spacing: 3) {
                Image(systemName: shell.menuBarController.menuBarSymbolName)
                if let badge = shell.menuBarController.menuBarBadgeText {
                    Text(badge)
                        .font(.caption2.monospacedDigit())
                }
            }
        }
    }
}
