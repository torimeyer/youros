import Darwin
import Foundation
import XCTest
@testable import YourOSCore

private final class SimulatedClock: CoordinatorClock, @unchecked Sendable {
    private let lock = NSLock()
    private var currentSeconds: TimeInterval = 0

    func monotonicSeconds() -> TimeInterval {
        lock.withLock { currentSeconds }
    }

    func sleep(seconds: TimeInterval) async {
        lock.withLock {
            currentSeconds += max(0, seconds)
        }
    }
}

private final class MockCoordinatorCommandRunner: CommandRunning, @unchecked Sendable {
    private let lock = NSLock()
    var commands: [[String]] = []
    var loadedLabels: Set<String> = []
    var onStartCount: ((Int) -> Void)?
    private var startCalls = 0
    var failFirstBootstrap = false
    var failAllBootstraps = false

    func run(_ arguments: [String]) async throws -> CommandExecutionResult {
        let (result, callbackArg) = lock.withLock { () -> (CommandExecutionResult, (Int, (Int) -> Void)?) in
            commands.append(arguments)
            let verb = arguments.count > 1 ? arguments[1] : ""

            switch verb {
            case "enable", "disable":
                return (CommandExecutionResult(command: arguments, exitCode: 0), nil)

            case "bootstrap":
                let plist = arguments.last ?? ""
                if plist.contains("backend") {
                    startCalls += 1
                    let count = startCalls
                    if failAllBootstraps || (failFirstBootstrap && count == 1) {
                        return (
                            CommandExecutionResult(
                                command: arguments,
                                exitCode: 1,
                                stderr: "bootstrap error"
                            ),
                            nil
                        )
                    }
                    loadedLabels.insert(
                        plist.contains(".dev.") ? RuntimeProfile.developmentBackendLabel : RuntimeProfile.releaseBackendLabel
                    )
                    let cbPair = onStartCount.map { (count, $0) }
                    return (CommandExecutionResult(command: arguments, exitCode: 0), cbPair)
                } else {
                    loadedLabels.insert(
                        plist.contains(".dev.") ? RuntimeProfile.developmentWatchdogLabel : RuntimeProfile.releaseWatchdogLabel
                    )
                    return (CommandExecutionResult(command: arguments, exitCode: 0), nil)
                }

            case "bootout":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                _ = loadedLabels.remove(label)
                return (CommandExecutionResult(command: arguments, exitCode: 0), nil)

            case "kickstart":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                if label.contains("backend") {
                    startCalls += 1
                    let count = startCalls
                    loadedLabels.insert(label)
                    let cbPair = onStartCount.map { (count, $0) }
                    return (CommandExecutionResult(command: arguments, exitCode: 0), cbPair)
                } else {
                    loadedLabels.insert(label)
                    return (CommandExecutionResult(command: arguments, exitCode: 0), nil)
                }

            case "print":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                let loaded = loadedLabels.contains(label)
                return (
                    CommandExecutionResult(
                        command: arguments,
                        exitCode: loaded ? 0 : 113,
                        stderr: loaded ? "" : "Could not find service"
                    ),
                    nil
                )

            default:
                return (CommandExecutionResult(command: arguments, exitCode: 0), nil)
            }
        }
        if let (count, cb) = callbackArg {
            cb(count)
        }
        return result
    }
}

private final class MockEngineProbe: EngineProbing, @unchecked Sendable {
    private let lock = NSLock()
    var probeOutcome: PortProbeOutcome = .unreachable
    var secret: String
    var tamperHMAC = false
    var lifecycleCheckError: Error?
    var lifecycleCheck = LifecycleCheck(
        safe: true,
        requiresConfirmation: false,
        runningAgents: 0,
        pendingApprovals: 0,
        warning: nil
    )

    init(secret: String) {
        self.secret = secret
    }

    func setOutcome(_ outcome: PortProbeOutcome) {
        lock.withLock {
            probeOutcome = outcome
        }
    }

    func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome {
        lock.withLock { probeOutcome }
    }

    func verifyChallenge(
        scheme: String,
        port: Int,
        nonce: String
    ) async throws -> ChallengeVerificationResponse {
        let (current, activeSecret, shouldTamper) = lock.withLock {
            (probeOutcome, secret, tamperHMAC)
        }

        guard case .yourosIdentity(let identity, _) = current else {
            throw EngineAPIError.transportFailed("Engine not reachable")
        }
        var digest = EngineAuthenticator.computeExpectedHMAC(
            secret: activeSecret,
            nonce: nonce,
            instanceId: identity.instanceId,
            port: identity.port
        )
        if shouldTamper {
            digest = String(repeating: "0", count: 64)
        }
        return ChallengeVerificationResponse(
            service: identity.service,
            instanceId: identity.instanceId,
            pid: identity.pid,
            port: identity.port,
            protocolScheme: scheme,
            apiSchemaVersion: identity.apiSchemaVersion,
            hmacSha256: digest
        )
    }

    func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary {
        MenubarSummary(
            engineStatus: "running",
            runningAgents: 0,
            pendingApprovals: 0,
            tasksCompletedToday: 3,
            badgeCount: 0,
            badgeKind: "idle",
            summaryLine: "All quiet",
            checkedAt: "2026-12-25T18:00:00Z"
        )
    }

    func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
        let (err, check) = lock.withLock { (lifecycleCheckError, lifecycleCheck) }
        if let err {
            throw err
        }
        return check
    }

    func saveWorkspace(
        origin: URL,
        folderPath: String,
        createIfMissing: Bool
    ) async throws -> WorkspaceSaveResult {
        WorkspaceSaveResult(
            configured: true,
            needsFolderChoice: false,
            workspaceRoot: folderPath,
            created: createIfMissing,
            source: "settings"
        )
    }
}

private final class MockPreUpdateBackupRunner: PreUpdateBackupRunning, @unchecked Sendable {
    private let lock = NSLock()
    private(set) var calls: [(previous: String, target: String)] = []
    var shouldFail = false
    var onBackupCompleted: (() -> Void)?

    func runPreUpdateBackup(
        previousVersion: String,
        targetVersion: String,
        profile: RuntimeProfile,
        bundleURL: URL
    ) async throws -> PreUpdateBackupReceipt {
        let (fail, cb) = lock.withLock { () -> (Bool, (() -> Void)?) in
            calls.append((previousVersion, targetVersion))
            return (shouldFail, onBackupCompleted)
        }

        if fail {
            throw PreUpdateBackupError.backupCommandFailed(exitCode: 1, stderr: "disk full")
        }
        cb?()
        let dir = profile.yourosHomeDirectory.appendingPathComponent("backups/test-backup")
        return PreUpdateBackupReceipt(
            backupDirectory: dir,
            previousVersion: previousVersion,
            targetVersion: targetVersion
        )
    }
}

@MainActor
final class EngineCoordinatorTests: XCTestCase {
    private var tempDir: URL!
    private var profile: RuntimeProfile!
    private var bundleURL: URL!
    private let testSecret = "a9f8e7d6c5b4a39281706f5e4d3c2b1a0f9e8d7c6b5a4938271605f4e3d2c1b0"

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-coord-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)

        profile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop.dev",
            environment: [
                "YOUROS_HOME": tempDir.appendingPathComponent("youros-home").path,
                "YOUROS_DEV_APP_SUPPORT_DIR": tempDir.appendingPathComponent("app-support").path,
                "YOUROS_DEV_LAUNCH_AGENTS_DIR": tempDir.appendingPathComponent("launch-agents").path,
            ],
            homeDirectory: tempDir
        )
        try FileManager.default.createDirectory(
            at: profile.yourosHomeDirectory,
            withIntermediateDirectories: true
        )
        try Data(testSecret.utf8).write(to: profile.engineAuthSecretURL)

        bundleURL = tempDir.appendingPathComponent("Applications/yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(
            at: bundleURL.appendingPathComponent("Contents/MacOS", isDirectory: true),
            withIntermediateDirectories: true
        )
    }

    override func tearDownWithError() throws {
        if let tempDir, FileManager.default.fileExists(atPath: tempDir.path) {
            try? FileManager.default.removeItem(at: tempDir)
        }
        try super.tearDownWithError()
    }

    private func makeCoordinator(
        bundleOverride: URL? = nil,
        appVersion: String = "0.2.0",
        probe: MockEngineProbe,
        runner: MockCoordinatorCommandRunner,
        backupRunner: MockPreUpdateBackupRunner = MockPreUpdateBackupRunner(),
        clock: SimulatedClock = SimulatedClock()
    ) -> EngineCoordinator {
        let auth = EngineAuthenticator(
            profile: profile,
            checkLocalPID: true,
            pidAliveChecker: { $0 > 0 }
        )
        let launchd = LaunchdController(profile: profile, runner: runner)
        let installer = TrampolineInstaller(profile: profile)
        return EngineCoordinator(
            profile: profile,
            bundleURL: bundleOverride ?? bundleURL,
            appVersion: appVersion,
            probe: probe,
            authenticator: auth,
            launchdController: launchd,
            trampolineInstaller: installer,
            preUpdateBackupRunner: backupRunner,
            clock: clock
        )
    }

    func testMountedDMGBundleBlocksStartupWithoutTouchingLaunchd() async {
        let probe = MockEngineProbe(secret: testSecret)
        let runner = MockCoordinatorCommandRunner()
        let dmgBundle = URL(fileURLWithPath: "/Volumes/yourOS-Installer/yourOS.app")
        let coordinator = makeCoordinator(bundleOverride: dmgBundle, probe: probe, runner: runner)

        await coordinator.bootstrap()
        XCTAssertEqual(
            coordinator.state,
            .launchedFromMountedDMG(bundlePath: "/Volumes/yourOS-Installer/yourOS.app")
        )
        XCTAssertFalse(coordinator.bridgeGate.isEngineAuthenticated)
        XCTAssertTrue(runner.commands.isEmpty)
    }

    func testTranslocatedBundleAlsoAsksToMoveToApplicationsWithoutTouchingLaunchd() async {
        let probe = MockEngineProbe(secret: testSecret)
        let runner = MockCoordinatorCommandRunner()
        let path = "/private/var/folders/ab/T/AppTranslocation/1234/d/yourOS.app"
        let coordinator = makeCoordinator(
            bundleOverride: URL(fileURLWithPath: path),
            probe: probe,
            runner: runner
        )

        await coordinator.bootstrap()
        guard case .launchedFromMountedDMG = coordinator.state else {
            return XCTFail("expected the move-to-Applications screen, got \(coordinator.state)")
        }
        XCTAssertTrue(runner.commands.isEmpty)
    }

    func testHealthySameVersionMacAppEngineIsAdoptedWithoutRestartAndUnlocksBridge() async {
        let probe = MockEngineProbe(secret: testSecret)
        let identity = EngineIdentity(
            installMethod: "mac_app",
            version: "0.2.0",
            apiSchemaVersion: 1,
            protocolScheme: "http",
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-healthy-mac"
        )
        probe.setOutcome(.yourosIdentity(identity, scheme: "http"))
        let runner = MockCoordinatorCommandRunner()
        let coordinator = makeCoordinator(appVersion: "0.2.0", probe: probe, runner: runner)

        await coordinator.bootstrap()
        XCTAssertEqual(
            coordinator.state,
            .ready(identity: identity, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        XCTAssertTrue(coordinator.bridgeGate.isEngineAuthenticated)
        XCTAssertTrue(runner.commands.isEmpty)
    }

    func testForeignPortAndFailedHMACChallengeTransitionToPortOccupiedAndKeepBridgeLocked() async {
        let probe = MockEngineProbe(secret: testSecret)
        probe.setOutcome(.foreignService(detail: "HTTP 404 from Node server"))
        let runner = MockCoordinatorCommandRunner()
        let coordinator = makeCoordinator(probe: probe, runner: runner)

        await coordinator.bootstrap()
        if case .portOccupiedByForeignApp(let port, _) = coordinator.state {
            XCTAssertEqual(port, 18765)
        } else {
            XCTFail("Expected portOccupiedByForeignApp, got \(coordinator.state)")
        }
        XCTAssertFalse(coordinator.bridgeGate.isEngineAuthenticated)

        // Now test a spoofed service claiming to be youros-engine with a bad HMAC response.
        let spoofed = EngineIdentity(
            installMethod: "mac_app",
            version: "0.2.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "spoofed-inst"
        )
        probe.setOutcome(.yourosIdentity(spoofed, scheme: "http"))
        probe.tamperHMAC = true

        await coordinator.bootstrap()
        if case .portOccupiedByForeignApp(let port, let detail) = coordinator.state {
            XCTAssertEqual(port, 18765)
            XCTAssertTrue(detail.contains("cryptographic"))
        } else {
            XCTFail("Expected portOccupiedByForeignApp on tampered HMAC, got \(coordinator.state)")
        }
        XCTAssertFalse(coordinator.bridgeGate.isEngineAuthenticated)
    }

    func testColdStartPerformsOneTimeTrampolineRepairAndHonors12SecondBudget() async {
        let probe = MockEngineProbe(secret: testSecret)
        let runner = MockCoordinatorCommandRunner()
        runner.failFirstBootstrap = true

        let expectedIdentity = EngineIdentity(
            installMethod: "mac_app",
            version: "0.2.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-repaired"
        )
        runner.onStartCount = { attempt in
            if attempt >= 2 {
                probe.setOutcome(.yourosIdentity(expectedIdentity, scheme: "http"))
            }
        }

        let clock = SimulatedClock()
        let coordinator = makeCoordinator(probe: probe, runner: runner, clock: clock)
        await coordinator.bootstrap()

        XCTAssertEqual(
            coordinator.state,
            .ready(identity: expectedIdentity, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        XCTAssertTrue(coordinator.stateHistory.contains(.freshInstallStarting(attempt: 1)))
        XCTAssertTrue(coordinator.stateHistory.contains(.freshInstallStarting(attempt: 2)))
        XCTAssertTrue(coordinator.bridgeGate.isEngineAuthenticated)

        // Now test the bounded timeout when the engine never becomes reachable. The first
        // open on a new Mac is slow while macOS checks the app, so it must allow a minute.
        let deadProbe = MockEngineProbe(secret: testSecret)
        let deadRunner = MockCoordinatorCommandRunner()
        let timeoutClock = SimulatedClock()
        let failingCoordinator = makeCoordinator(probe: deadProbe, runner: deadRunner, clock: timeoutClock)
        await failingCoordinator.bootstrap()

        if case .startupFailed(_, let logPath, let canRepair) = failingCoordinator.state {
            XCTAssertTrue(logPath.hasSuffix("backend.err"))
            XCTAssertTrue(canRepair)
        } else {
            XCTFail("Expected startupFailed after the startup budget, got \(failingCoordinator.state)")
        }
        XCTAssertGreaterThanOrEqual(timeoutClock.monotonicSeconds(), 60.0)
        XCTAssertFalse(failingCoordinator.bridgeGate.isEngineAuthenticated)
    }

    func testTerminalMigrationPromptCancelAndAutomaticRollbackOnFailedMigration() async throws {
        let probe = MockEngineProbe(secret: testSecret)
        let terminalIdentity = EngineIdentity(
            installMethod: "terminal",
            version: "0.2.0",
            apiSchemaVersion: 1,
            protocolScheme: "https",
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-terminal-https"
        )
        probe.setOutcome(.yourosIdentity(terminalIdentity, scheme: "https"))

        let runner = MockCoordinatorCommandRunner()
        let clock = SimulatedClock()
        let coordinator = makeCoordinator(probe: probe, runner: runner, clock: clock)

        // Seed existing Terminal plist so we can prove automatic rollback restores it.
        try FileManager.default.createDirectory(
            at: profile.launchAgentsDirectory,
            withIntermediateDirectories: true
        )
        let originalTerminalPlist = "<?xml version=\"1.0\"?><plist><string>original-terminal-service</string></plist>"
        try Data(originalTerminalPlist.utf8).write(to: profile.backendPlistURL)

        await coordinator.bootstrap()
        if case .terminalMigrationPrompt(let promptedIdentity, let decision) = coordinator.state {
            XCTAssertEqual(promptedIdentity.installMethod, "terminal")
            XCTAssertTrue(decision.protocolMismatch)
            XCTAssertTrue(decision.reversibleMigrationAvailable)
        } else {
            return XCTFail("Expected terminalMigrationPrompt, got \(coordinator.state)")
        }

        // User cancels migration -> leaves Terminal untouched.
        coordinator.cancelMigration()
        XCTAssertEqual(
            coordinator.state,
            .migrationCancelled(terminalOrigin: "https://127.0.0.1:18765")
        )

        // Re-bootstrap into migration prompt, then confirm migration when Mac engine fails to boot -> automatic rollback!
        await coordinator.bootstrap()
        runner.onStartCount = { _ in
            // Simulate Mac engine failing to come up so rollback triggers.
            probe.setOutcome(.unreachable)
        }
        await coordinator.confirmReversibleMigration()

        if case .startupFailed(let summary, _, _) = coordinator.state {
            XCTAssertTrue(summary.contains("restored"))
        } else {
            XCTFail("Expected startupFailed with rollback summary, got \(coordinator.state)")
        }

        let restoredPlistText = try String(contentsOf: profile.backendPlistURL, encoding: .utf8)
        XCTAssertEqual(restoredPlistText, originalTerminalPlist)
        XCTAssertFalse(coordinator.bridgeGate.isEngineAuthenticated)
    }

    func testDowngradeGuardAndManualUpdateSelectiveBackupBeforeRestart() async throws {
        let probe = MockEngineProbe(secret: testSecret)
        let runner = MockCoordinatorCommandRunner()
        let backupRunner = MockPreUpdateBackupRunner()

        // 1. Downgrade blocked when running or recorded engine version (0.5.0) is newer than launched .app (0.2.0).
        let newerOwner = EngineIdentity(
            installMethod: "mac_app",
            version: "0.5.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-newer"
        )
        try JSONEncoder().encode(newerOwner).write(to: profile.engineOwnerRecordURL)

        let olderAppCoordinator = makeCoordinator(
            appVersion: "0.2.0",
            probe: probe,
            runner: runner,
            backupRunner: backupRunner
        )
        await olderAppCoordinator.bootstrap()
        if case .incompatibleVersion(_, _, let isDowngrade) = olderAppCoordinator.state {
            XCTAssertTrue(isDowngrade)
        } else {
            XCTFail("Expected downgrade incompatibleVersion block, got \(olderAppCoordinator.state)")
        }

        // 2. Manual update (running 0.1.0 mac_app engine -> launched 0.3.0 .app): runs selective backup BEFORE restart!
        try FileManager.default.removeItem(at: profile.engineOwnerRecordURL)
        let olderRunning = EngineIdentity(
            installMethod: "mac_app",
            version: "0.1.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-010"
        )
        let upgradedRunning = EngineIdentity(
            installMethod: "mac_app",
            version: "0.3.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-030"
        )
        probe.setOutcome(.yourosIdentity(olderRunning, scheme: "http"))

        // If busy with active agents and not forced, adopts running engine without killing work!
        probe.lifecycleCheck = LifecycleCheck(
            safe: false,
            requiresConfirmation: true,
            runningAgents: 2,
            pendingApprovals: 0,
            warning: "2 agents are still running."
        )
        let upgradedCoordinator = makeCoordinator(
            appVersion: "0.3.0",
            probe: probe,
            runner: runner,
            backupRunner: backupRunner
        )
        await upgradedCoordinator.bootstrap(forceManualUpdateWhenBusy: false)
        XCTAssertEqual(
            upgradedCoordinator.state,
            .ready(identity: olderRunning, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        XCTAssertEqual(upgradedCoordinator.deferredManualUpdateReason, "2 agents are still running.")
        XCTAssertTrue(backupRunner.calls.isEmpty)

        // If lifecycle status check fails/is unreadable, must ALSO fail closed (defer, zero backups)!
        probe.lifecycleCheckError = EngineAPIError.unexpectedHTTPStatus(503, "engine busy")
        await upgradedCoordinator.bootstrap(forceManualUpdateWhenBusy: false)
        XCTAssertEqual(
            upgradedCoordinator.state,
            .ready(identity: olderRunning, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        XCTAssertTrue(upgradedCoordinator.deferredManualUpdateReason?.localizedCaseInsensitiveContains("engine status") == true)
        XCTAssertTrue(backupRunner.calls.isEmpty)
        probe.lifecycleCheckError = nil

        // Once idle (or forced), stops the old engine FIRST, creates selective backup AFTER stop,
        // and starts the new engine with the full start step (enable + bootstrap, not kickstart -k).
        probe.lifecycleCheck = LifecycleCheck(
            safe: true,
            requiresConfirmation: false,
            runningAgents: 0,
            pendingApprovals: 0,
            warning: nil
        )
        runner.loadedLabels.insert(profile.backendLabel)
        runner.commands.removeAll()
        var stopWasCompletedBeforeBackup = false
        backupRunner.onBackupCompleted = {
            // At the moment backup runs, bootout must already have been issued and backend unloaded.
            stopWasCompletedBeforeBackup = !runner.loadedLabels.contains(self.profile.backendLabel)
        }
        runner.onStartCount = { _ in
            probe.setOutcome(.yourosIdentity(upgradedRunning, scheme: "http"))
        }

        await upgradedCoordinator.bootstrap()
        XCTAssertTrue(stopWasCompletedBeforeBackup, "Backup must run only after the engine is fully stopped")
        XCTAssertEqual(backupRunner.calls.count, 1)
        XCTAssertEqual(backupRunner.calls.first?.previous, "0.1.0")
        XCTAssertEqual(backupRunner.calls.first?.target, "0.3.0")
        XCTAssertTrue(
            runner.commands.contains { $0.count >= 2 && $0[1] == "bootstrap" },
            "Starting after stopEngine must use full bootstrap, not kickstart -k"
        )
        XCTAssertFalse(
            runner.commands.contains { $0.contains("kickstart") && $0.contains("-k") },
            "Manual update after stopEngine must not use kickstart -k"
        )
        XCTAssertEqual(
            upgradedCoordinator.state,
            .ready(identity: upgradedRunning, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )

        // 3. If pre-update backup fails on manual update, the old engine is started again via
        //    full startEngine() (bootstrap) and the trampoline is NOT updated to the new version.
        let failingBackupRunner = MockPreUpdateBackupRunner()
        failingBackupRunner.shouldFail = true
        let recoveryRunner = MockCoordinatorCommandRunner()
        recoveryRunner.loadedLabels.insert(profile.backendLabel)
        probe.setOutcome(.yourosIdentity(olderRunning, scheme: "http"))

        let failedBackupCoordinator = makeCoordinator(
            appVersion: "0.4.0",
            probe: probe,
            runner: recoveryRunner,
            backupRunner: failingBackupRunner
        )
        await failedBackupCoordinator.bootstrap()
        XCTAssertTrue(
            recoveryRunner.commands.contains { $0.count >= 2 && $0[1] == "bootout" },
            "Engine must be stopped before backup"
        )
        XCTAssertTrue(
            recoveryRunner.commands.contains { $0.count >= 2 && $0[1] == "bootstrap" },
            "Failed backup must restart the old engine with full startEngine (bootstrap)"
        )
        if case .startupFailed(let summary, _, _) = failedBackupCoordinator.state {
            XCTAssertTrue(summary.localizedCaseInsensitiveContains("backup"))
        } else {
            XCTFail("Expected startupFailed when backup fails, got \(failedBackupCoordinator.state)")
        }

        // Stop engine locks bridge and transitions to .stopped
        try await upgradedCoordinator.stopEngine(reason: "Paused by user")
        XCTAssertEqual(upgradedCoordinator.state, .stopped(reason: "Paused by user"))
        XCTAssertFalse(upgradedCoordinator.bridgeGate.isEngineAuthenticated)

        // Ambiguous relocation transitions to .relocationConfirmationNeeded
        let candA = tempDir.appendingPathComponent("LocA/yourOS.app")
        let candB = tempDir.appendingPathComponent("LocB/yourOS.app")
        await upgradedCoordinator.resolveRelocation(
            candidates: [candA, candB],
            expectedTeamID: "TEAM123",
            signatureChecker: { _ in
                CodeSignatureInfo(
                    isValidStrictSignature: true,
                    bundleIdentifier: "com.getyouros.desktop.dev",
                    teamIdentifier: "TEAM123",
                    shortVersionString: "0.3.0"
                )
            }
        )
        XCTAssertEqual(
            upgradedCoordinator.state,
            .relocationConfirmationNeeded(candidates: [candA.standardizedFileURL, candB.standardizedFileURL])
        )
    }

    /// Compiled files left inside the signed app break its signature, so every
    /// backup and restore step must start the bundled Python with -B.
    func testBackupStepsNeverWriteCompiledFilesIntoTheSignedApp() async throws {
        let bundle = tempDir.appendingPathComponent("Signed/yourOS.app", isDirectory: true)
        let binDir = bundle.appendingPathComponent("Contents/Resources/runtime/python/bin", isDirectory: true)
        try FileManager.default.createDirectory(at: binDir, withIntermediateDirectories: true)
        let python = binDir.appendingPathComponent("python3.13")
        try Data("#!/bin/bash\nexit 0\n".utf8).write(to: python)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: python.path)

        final class RecordingJSONCommandRunner: CommandRunning, @unchecked Sendable {
            let stdout: String
            private let lock = NSLock()
            var commands: [[String]] = []
            init(stdout: String) { self.stdout = stdout }
            func run(_ arguments: [String]) async throws -> CommandExecutionResult {
                lock.withLock { commands.append(arguments) }
                return CommandExecutionResult(command: arguments, exitCode: 0, stdout: stdout, stderr: "")
            }
        }

        let snapPath = tempDir.appendingPathComponent("snap-py-b", isDirectory: true).path
        let recorder = RecordingJSONCommandRunner(
            stdout: "{\"snapshot_dir\":\"\(snapPath)\",\"skipped_oversized\":[],\"skipped_budget\":[],\"skipped_critical\":[],\"skipped_count\":0}"
        )
        let backupRunner = BundledPythonBackupRunner(appBundleURL: bundle, commandRunner: recorder)
        _ = try await backupRunner.runPreUpdateBackup(
            previousVersion: "0.1.0",
            targetVersion: "0.2.0",
            profile: profile,
            bundleURL: bundle
        )
        let firstCmd = try XCTUnwrap(recorder.commands.first)
        let pyIdx = try XCTUnwrap(firstCmd.firstIndex(of: python.path))
        XCTAssertEqual(Array(firstCmd[pyIdx..<(pyIdx + 3)]), [python.path, "-B", "-c"])

        try await backupRunner.restorePreUpdateBackup(
            snapshotDirectory: tempDir.appendingPathComponent("snap", isDirectory: true),
            yourosHome: profile.yourosHomeDirectory
        )
        let secondCmd = try XCTUnwrap(recorder.commands.last)
        let pyIdx2 = try XCTUnwrap(secondCmd.firstIndex(of: python.path))
        XCTAssertEqual(Array(secondCmd[pyIdx2..<(pyIdx2 + 3)]), [python.path, "-B", "-c"])
    }

    func testConfirmReversibleMigrationSuccessAndRestartRotatesBridgeToken() async throws {
        let probe = MockEngineProbe(secret: testSecret)
        let terminalIdentity = EngineIdentity(
            installMethod: "terminal",
            version: "0.2.0",
            apiSchemaVersion: 1,
            protocolScheme: "http",
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-terminal-http"
        )
        let migratedMacIdentity = EngineIdentity(
            installMethod: "mac_app",
            version: "0.2.0",
            apiSchemaVersion: 1,
            protocolScheme: "http",
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-mac-after-migration"
        )
        probe.setOutcome(.yourosIdentity(terminalIdentity, scheme: "http"))

        let runner = MockCoordinatorCommandRunner()
        let coordinator = makeCoordinator(appVersion: "0.2.0", probe: probe, runner: runner)

        await coordinator.bootstrap()
        guard case .terminalMigrationPrompt = coordinator.state else {
            return XCTFail("Expected terminalMigrationPrompt, got \(coordinator.state)")
        }

        runner.onStartCount = { _ in
            probe.setOutcome(.yourosIdentity(migratedMacIdentity, scheme: "http"))
        }
        await coordinator.confirmReversibleMigration()

        XCTAssertEqual(
            coordinator.state,
            .ready(identity: migratedMacIdentity, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        XCTAssertTrue(coordinator.bridgeGate.isEngineAuthenticated)

        let migrationBackupFile = profile.yourosHomeDirectory
            .appendingPathComponent("engine_migration_backup.json")
        XCTAssertTrue(FileManager.default.fileExists(atPath: migrationBackupFile.path))
        let attrs = try FileManager.default.attributesOfItem(atPath: migrationBackupFile.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        XCTAssertEqual(perms & 0o777, 0o600)

        let firstScript = try coordinator.bridgeGate.makeBootstrapUserScriptSource()
        await coordinator.restartEngine()
        XCTAssertEqual(
            coordinator.state,
            .ready(identity: migratedMacIdentity, verifiedOrigin: URL(string: "http://127.0.0.1:18765")!)
        )
        let secondScript = try coordinator.bridgeGate.makeBootstrapUserScriptSource()
        XCTAssertNotEqual(firstScript, secondScript)
    }

    func testEngineAPIClientAgainstEphemeralLoopbackSocketNeverTouchesPort8000() async throws {
        // Bind an ephemeral loopback TCP socket on 127.0.0.1:0 to exercise real URLSession requests safely.
        let serverFD = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        XCTAssertGreaterThanOrEqual(serverFD, 0)
        defer { Darwin.close(serverFD) }

        var reuse: Int32 = 1
        _ = Darwin.setsockopt(serverFD, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = 0
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")

        let bindRC = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(serverFD, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        XCTAssertEqual(bindRC, 0)
        XCTAssertEqual(Darwin.listen(serverFD, 8), 0)

        var boundAddr = sockaddr_in()
        var boundLen = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &boundAddr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.getsockname(serverFD, $0, &boundLen)
            }
        }
        let ephemeralPort = Int(UInt16(bigEndian: boundAddr.sin_port))
        XCTAssertNotEqual(ephemeralPort, 8000)

        let secret = testSecret
        let pid = Int(Darwin.getpid())

        DispatchQueue.global().async {
            for _ in 0..<2 {
                let clientFD = Darwin.accept(serverFD, nil, nil)
                if clientFD < 0 { break }

                var accumulated = Data()
                var expectedTotalBytes: Int?
                var buf = [UInt8](repeating: 0, count: 4096)
                while true {
                    let readCount = Darwin.read(clientFD, &buf, buf.count)
                    if readCount <= 0 { break }
                    accumulated.append(contentsOf: buf.prefix(readCount))

                    if expectedTotalBytes == nil,
                       let textSoFar = String(data: accumulated, encoding: .utf8),
                       let headerEndRange = textSoFar.range(of: "\r\n\r\n") {
                        let headerPart = String(textSoFar[..<headerEndRange.lowerBound])
                        let headerByteLen = Data(String(textSoFar[..<headerEndRange.upperBound]).utf8).count
                        var contentLen = 0
                        for line in headerPart.components(separatedBy: "\r\n") {
                            if line.lowercased().hasPrefix("content-length:") {
                                let rawNum = line.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)
                                contentLen = Int(rawNum) ?? 0
                            }
                        }
                        expectedTotalBytes = headerByteLen + contentLen
                    }
                    if let expectedTotalBytes, accumulated.count >= expectedTotalBytes {
                        break
                    }
                }

                let reqText = String(decoding: accumulated, as: UTF8.self)

                let bodyJSON: String
                if reqText.contains("POST /api/engine/verify-challenge") {
                    let parts = reqText.components(separatedBy: "\r\n\r\n")
                    let rawBody = parts.count > 1 ? parts[1] : "{}"
                    let reqObj = (try? JSONDecoder().decode(ChallengeVerificationRequest.self, from: Data(rawBody.utf8)))
                        ?? ChallengeVerificationRequest(nonce: "")
                    let mac = EngineAuthenticator.computeExpectedHMAC(
                        secret: secret,
                        nonce: reqObj.nonce,
                        instanceId: "ephemeral-inst",
                        port: ephemeralPort
                    )
                    bodyJSON = """
                    {"service":"youros-engine","instance_id":"ephemeral-inst","pid":\(pid),"port":\(ephemeralPort),"protocol":"http","api_schema_version":1,"hmac_sha256":"\(mac)"}
                    """
                } else {
                    bodyJSON = """
                    {"service":"youros-engine","install_method":"mac_app","version":"0.2.0","api_schema_version":1,"executable_path":"/bin/python","protocol":"http","port":\(ephemeralPort),"pid":\(pid),"instance_id":"ephemeral-inst","started_at":"2026-12-25T18:00:00Z","uptime_seconds":1.2,"owner_record_present":false}
                    """
                }

                let bodyBytes = Array(bodyJSON.utf8)
                let header = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: \(bodyBytes.count)\r\nConnection: close\r\n\r\n"
                let fullResponse = Array(header.utf8) + bodyBytes
                _ = fullResponse.withUnsafeBytes { ptr in
                    Darwin.write(clientFD, ptr.baseAddress!, fullResponse.count)
                }
                Darwin.close(clientFD)
            }
        }

        let ephemeralProfile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop.dev",
            environment: [
                "YOUROS_DEV_PORT": String(ephemeralPort),
                "YOUROS_HOME": profile.yourosHomeDirectory.path,
                "YOUROS_DEV_APP_SUPPORT_DIR": profile.appSupportDirectory.path,
            ],
            homeDirectory: tempDir
        )
        let client = EngineAPIClient(profile: ephemeralProfile)
        let outcome = await client.probeIdentity(preferredScheme: "http")
        guard case .yourosIdentity(let fetchedIdentity, let fetchedScheme) = outcome else {
            return XCTFail("Expected yourosIdentity from real EngineAPIClient, got \(outcome)")
        }
        XCTAssertEqual(fetchedScheme, "http")
        XCTAssertEqual(fetchedIdentity.instanceId, "ephemeral-inst")

        let nonce = try EngineAuthenticator.generateNonce()
        let challenge = try await client.verifyChallenge(
            scheme: "http",
            port: ephemeralPort,
            nonce: nonce
        )
        let realAuth = EngineAuthenticator(profile: ephemeralProfile)
        XCTAssertNoThrow(
            try realAuth.verify(identity: fetchedIdentity, nonce: nonce, challenge: challenge)
        )
    }

    func testBundledPythonBackupRunnerSurfacesSkipsAndFailsOnCriticalSkips() async throws {
        final class StaticOutputCommandRunner: CommandRunning, @unchecked Sendable {
            var stdout: String
            init(stdout: String) { self.stdout = stdout }
            func run(_ arguments: [String]) async throws -> CommandExecutionResult {
                CommandExecutionResult(command: arguments, exitCode: 0, stdout: stdout, stderr: "")
            }
        }

        let bundle = tempDir.appendingPathComponent("SignedSkips/yourOS.app", isDirectory: true)
        let snapPath = tempDir.appendingPathComponent("snap-skips", isDirectory: true).path

        // 1. Non-critical skipped files are surfaced in PreUpdateBackupReceipt instead of ignored.
        let warnJSON = """
        {"snapshot_dir":"\(snapPath)","skipped_oversized":["files/big.bin"],"skipped_budget":["specs/extra.bin"],"skipped_critical":[],"skipped_count":2}
        """
        let warnRunner = BundledPythonBackupRunner(
            appBundleURL: bundle,
            commandRunner: StaticOutputCommandRunner(stdout: warnJSON)
        )
        let receipt = try await warnRunner.runPreUpdateBackup(
            previousVersion: "0.1.0",
            targetVersion: "0.2.0",
            profile: profile,
            bundleURL: bundle
        )
        XCTAssertEqual(receipt.backupDirectory.path, snapPath)
        XCTAssertEqual(receipt.skippedOversized, ["files/big.bin"])
        XCTAssertEqual(receipt.skippedBudget, ["specs/extra.bin"])

        // 2. Skipped critical user data (e.g. primitives.db) fails the backup loudly.
        let criticalJSON = """
        {"snapshot_dir":"\(snapPath)","skipped_oversized":["primitives.db"],"skipped_budget":[],"skipped_critical":["primitives.db"],"skipped_count":1}
        """
        let criticalRunner = BundledPythonBackupRunner(
            appBundleURL: bundle,
            commandRunner: StaticOutputCommandRunner(stdout: criticalJSON)
        )
        do {
            _ = try await criticalRunner.runPreUpdateBackup(
                previousVersion: "0.1.0",
                targetVersion: "0.2.0",
                profile: profile,
                bundleURL: bundle
            )
            XCTFail("Expected criticalFilesSkipped error when primitives.db was skipped")
        } catch let err as PreUpdateBackupError {
            XCTAssertEqual(
                err,
                .criticalFilesSkipped(
                    skippedCritical: ["primitives.db"],
                    skippedOversized: ["primitives.db"],
                    skippedBudget: []
                )
            )
        }

        // 3. Invalid/non-JSON output from backup script throws invalidBackupOutput instead of
        //    silently treating raw stdout as a snapshot path with zero skipped files.
        for badStdout in ["/tmp/plain-path-not-json", "{invalid-json", ""] {
            let badRunner = BundledPythonBackupRunner(
                appBundleURL: bundle,
                commandRunner: StaticOutputCommandRunner(stdout: badStdout)
            )
            do {
                _ = try await badRunner.runPreUpdateBackup(
                    previousVersion: "0.1.0",
                    targetVersion: "0.2.0",
                    profile: profile,
                    bundleURL: bundle
                )
                XCTFail("Expected invalidBackupOutput error for stdout '\(badStdout)'")
            } catch let err as PreUpdateBackupError {
                XCTAssertEqual(err, .invalidBackupOutput(badStdout))
            }
        }
    }

    func testBackupFailureAndRestartFailureReportsAccurateError() async throws {
        let probe = MockEngineProbe(secret: testSecret)
        let oldIdentity = EngineIdentity(
            installMethod: "mac_app",
            version: "0.1.0",
            apiSchemaVersion: 1,
            protocolScheme: "http",
            port: 18765,
            pid: Int(Darwin.getpid()),
            instanceId: "inst-old-010"
        )
        probe.setOutcome(.yourosIdentity(oldIdentity, scheme: "http"))

        let runner = MockCoordinatorCommandRunner()
        runner.failAllBootstraps = true
        let backupRunner = MockPreUpdateBackupRunner()
        backupRunner.shouldFail = true

        let coordinator = makeCoordinator(
            appVersion: "0.2.0",
            probe: probe,
            runner: runner,
            backupRunner: backupRunner
        )
        await coordinator.bootstrap()

        if case .startupFailed(let summary, _, _) = coordinator.state {
            XCTAssertTrue(
                summary.localizedCaseInsensitiveContains("restarting the previous engine also failed"),
                "Expected accurate restart-failure message, got: \(summary)"
            )
            XCTAssertFalse(
                summary.localizedCaseInsensitiveContains("restarted unchanged"),
                "Must not falsely claim previous engine restarted unchanged when restart failed: \(summary)"
            )
        } else {
            XCTFail("Expected startupFailed, got \(coordinator.state)")
        }
    }
}
