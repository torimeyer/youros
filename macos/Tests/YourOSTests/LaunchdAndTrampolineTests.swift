import Darwin
import Foundation
import XCTest
@testable import YourOSCore

private final class MockCommandRunner: CommandRunning, @unchecked Sendable {
    private let lock = NSLock()
    private(set) var recordedCommands: [[String]] = []
    var loadedLabels: Set<String> = []
    var customHandler: (([String]) -> CommandExecutionResult?)?

    func run(_ arguments: [String]) async throws -> CommandExecutionResult {
        return lock.withLock {
            recordedCommands.append(arguments)

            if let handler = customHandler, let custom = handler(arguments) {
                return custom
            }

            let verb = arguments.count > 1 ? arguments[1] : ""
            switch verb {
            case "enable", "disable":
                return CommandExecutionResult(command: arguments, exitCode: 0)

            case "bootstrap":
                let plistPath = arguments.last ?? ""
                if plistPath.contains("watchdog") {
                    loadedLabels.insert(
                        plistPath.contains(".dev.") ? RuntimeProfile.developmentWatchdogLabel : RuntimeProfile.releaseWatchdogLabel
                    )
                } else {
                    loadedLabels.insert(
                        plistPath.contains(".dev.") ? RuntimeProfile.developmentBackendLabel : RuntimeProfile.releaseBackendLabel
                    )
                }
                return CommandExecutionResult(command: arguments, exitCode: 0)

            case "bootout":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                let wasLoaded = loadedLabels.remove(label) != nil
                if wasLoaded {
                    return CommandExecutionResult(command: arguments, exitCode: 0)
                }
                return CommandExecutionResult(
                    command: arguments,
                    exitCode: 3,
                    stderr: "Boot-out failed: 3: No such process"
                )

            case "kickstart":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                let isLoaded = loadedLabels.contains(label)
                if isLoaded {
                    return CommandExecutionResult(command: arguments, exitCode: 0)
                }
                return CommandExecutionResult(
                    command: arguments,
                    exitCode: 113,
                    stderr: "Could not find service \"\(label)\" in domain"
                )

            case "print":
                let target = arguments.last ?? ""
                let label = target.split(separator: "/").last.map(String.init) ?? ""
                let isLoaded = loadedLabels.contains(label)
                return CommandExecutionResult(
                    command: arguments,
                    exitCode: isLoaded ? 0 : 113,
                    stdout: isLoaded ? "state = running" : "",
                    stderr: isLoaded ? "" : "Could not find service"
                )

            default:
                return CommandExecutionResult(command: arguments, exitCode: 0)
            }
        }
    }
}

final class LaunchdAndTrampolineTests: XCTestCase {
    private var tempDir: URL!
    private var profile: RuntimeProfile!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-launchd-tests-\(UUID().uuidString)", isDirectory: true)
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
    }

    override func tearDownWithError() throws {
        if let tempDir, FileManager.default.fileExists(atPath: tempDir.path) {
            try? FileManager.default.removeItem(at: tempDir)
        }
        try super.tearDownWithError()
    }

    func testFileLockEnforcesExclusiveFlockAnd0600Permissions() throws {
        let lockURL = profile.lifecycleLockURL
        let firstLock = FileLock(lockURL: lockURL)
        try firstLock.lock(timeoutSeconds: 1.0)
        XCTAssertTrue(firstLock.isLocked)

        let attrs = try FileManager.default.attributesOfItem(atPath: lockURL.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        XCTAssertEqual(perms & 0o777, 0o600)

        let competingLock = FileLock(lockURL: lockURL)
        XCTAssertThrowsError(try competingLock.lock(timeoutSeconds: 0.08)) { error in
            XCTAssertEqual(error as? LaunchdError, .lockTimedOut(path: lockURL.path))
        }

        firstLock.unlock()
        XCTAssertFalse(firstLock.isLocked)

        XCTAssertNoThrow(try competingLock.lock(timeoutSeconds: 0.5))
        XCTAssertTrue(competingLock.isLocked)
        competingLock.unlock()
    }

    func testLaunchdCommandBuildersPreserveExactOrderAndNeverUseKickstartKillOnStart() throws {
        let runner = MockCommandRunner()
        let controller = LaunchdController(profile: profile, runner: runner)

        let stopCommands = try controller.buildStopCommands(uid: 501)
        XCTAssertEqual(stopCommands, [
            ["/bin/launchctl", "disable", "gui/501/com.youros.dev.watchdog"],
            ["/bin/launchctl", "bootout", "gui/501/com.youros.dev.watchdog"],
            ["/bin/launchctl", "disable", "gui/501/com.youros.dev.backend"],
            ["/bin/launchctl", "bootout", "gui/501/com.youros.dev.backend"],
        ])

        let startCommands = try controller.buildStartCommands(
            uid: 501,
            backendPlistPath: "/tmp/com.youros.dev.backend.plist",
            watchdogPlistPath: "/tmp/com.youros.dev.watchdog.plist",
            includeWatchdog: true
        )
        XCTAssertEqual(startCommands, [
            ["/bin/launchctl", "enable", "gui/501/com.youros.dev.backend"],
            ["/bin/launchctl", "bootstrap", "gui/501", "/tmp/com.youros.dev.backend.plist"],
            ["/bin/launchctl", "enable", "gui/501/com.youros.dev.watchdog"],
            ["/bin/launchctl", "bootstrap", "gui/501", "/tmp/com.youros.dev.watchdog.plist"],
        ])
        for cmd in startCommands {
            XCTAssertFalse(cmd.contains("kickstart"))
            XCTAssertFalse(cmd.contains("-k"))
        }

        let restartCommands = try controller.buildRestartCommands(uid: 501, includeWatchdog: true)
        XCTAssertEqual(restartCommands, [
            ["/bin/launchctl", "kickstart", "-k", "gui/501/com.youros.dev.backend"],
            ["/bin/launchctl", "kickstart", "-k", "gui/501/com.youros.dev.watchdog"],
        ])
    }

    func testTransactionalStartStopAndRestartVerifyPostOperationState() async throws {
        let runner = MockCommandRunner()
        let controller = LaunchdController(profile: profile, runner: runner)

        try await controller.startEngine(
            uid: 501,
            backendPlistPath: profile.backendPlistURL.path,
            watchdogPlistPath: profile.watchdogPlistURL.path,
            includeWatchdog: true
        )
        let backendLoadedAfterStart = try await controller.isServiceLoaded(
            label: profile.backendLabel,
            uid: 501
        )
        let watchdogLoadedAfterStart = try await controller.isServiceLoaded(
            label: profile.watchdogLabel,
            uid: 501
        )
        XCTAssertTrue(backendLoadedAfterStart)
        XCTAssertTrue(watchdogLoadedAfterStart)

        try await controller.restartEngine(uid: 501, includeWatchdog: true)
        let backendLoadedAfterRestart = try await controller.isServiceLoaded(
            label: profile.backendLabel,
            uid: 501
        )
        XCTAssertTrue(backendLoadedAfterRestart)

        try await controller.stopEngine(uid: 501)
        let backendLoadedAfterStop = try await controller.isServiceLoaded(
            label: profile.backendLabel,
            uid: 501
        )
        let watchdogLoadedAfterStop = try await controller.isServiceLoaded(
            label: profile.watchdogLabel,
            uid: 501
        )
        XCTAssertFalse(backendLoadedAfterStop)
        XCTAssertFalse(watchdogLoadedAfterStop)
    }

    func testStopEnginePollsUntilAsyncBootoutUnloadsAndThrowsIfTimeoutExpires() async throws {
        // Case 1: launchctl bootout returns 0 immediately, then launchctl print returns 0 twice
        // before reporting exit 113 (unloaded) on the third poll.
        let asyncRunner = MockCommandRunner()
        asyncRunner.loadedLabels = [profile.backendLabel]
        var backendPrintPolls = 0
        asyncRunner.customHandler = { [profile] arguments in
            guard let profile, arguments.count >= 3, arguments[1] == "print" else {
                return nil
            }
            let target = arguments[2]
            if target.hasSuffix("/\(profile.backendLabel)") {
                backendPrintPolls += 1
                if backendPrintPolls <= 2 {
                    return CommandExecutionResult(
                        command: arguments,
                        exitCode: 0,
                        stdout: "state = exiting"
                    )
                }
                return CommandExecutionResult(
                    command: arguments,
                    exitCode: 113,
                    stderr: "Could not find service"
                )
            }
            return nil
        }

        let fastController = LaunchdController(
            profile: profile,
            runner: asyncRunner,
            stopUnloadTimeoutSeconds: 0.5,
            stopUnloadPollIntervalSeconds: 0.005
        )
        try await fastController.stopEngine(uid: 501)
        XCTAssertEqual(backendPrintPolls, 3)

        // Case 2: launchctl print keeps returning exit 0 past the timeout -> throws postStopVerificationFailed.
        let stuckRunner = MockCommandRunner()
        stuckRunner.loadedLabels = [profile.backendLabel]
        var stuckPolls = 0
        stuckRunner.customHandler = { [profile] arguments in
            guard let profile, arguments.count >= 3, arguments[1] == "print" else {
                return nil
            }
            if arguments[2].hasSuffix("/\(profile.backendLabel)") {
                stuckPolls += 1
                return CommandExecutionResult(
                    command: arguments,
                    exitCode: 0,
                    stdout: "state = running"
                )
            }
            return nil
        }

        let shortTimeoutController = LaunchdController(
            profile: profile,
            runner: stuckRunner,
            stopUnloadTimeoutSeconds: 0.03,
            stopUnloadPollIntervalSeconds: 0.005
        )
        do {
            try await shortTimeoutController.stopEngine(uid: 501)
            XCTFail("Expected stopEngine to throw postStopVerificationFailed when service stays loaded")
        } catch let error as LaunchdError {
            XCTAssertEqual(error, .postStopVerificationFailed(label: profile.backendLabel))
        }
        XCTAssertGreaterThanOrEqual(stuckPolls, 2)
    }

    func testTrampolineRejectsMountedDMGAndTrashAndGeneratesIsolatedScriptsWithoutMdfind() throws {
        let installer = TrampolineInstaller(profile: profile)

        XCTAssertThrowsError(
            try installer.installTrampoline(bundleURL: URL(fileURLWithPath: "/Volumes/yourOS/yourOS.app"))
        ) { error in
            XCTAssertEqual(
                error as? TrampolineError,
                .mountedDiskImageLocation("/Volumes/yourOS/yourOS.app")
            )
        }

        XCTAssertThrowsError(
            try installer.installTrampoline(bundleURL: URL(fileURLWithPath: "/Users/example/.Trash/yourOS.app"))
        ) { error in
            XCTAssertEqual(
                error as? TrampolineError,
                .invalidBundleLocation("/Users/example/.Trash/yourOS.app")
            )
        }

        let validAppURL = tempDir.appendingPathComponent("Applications/yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(
            at: validAppURL.appendingPathComponent("Contents/MacOS", isDirectory: true),
            withIntermediateDirectories: true
        )

        let receipts = try installer.installTrampoline(bundleURL: validAppURL, version: "0.3.1")
        XCTAssertTrue(FileManager.default.fileExists(atPath: receipts.bundleLocationJSONURL.path))
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: receipts.runEngineScriptURL.path))
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: receipts.runWatchdogScriptURL.path))
        XCTAssertTrue(FileManager.default.fileExists(atPath: receipts.backendPlistURL.path))
        // One background item, so people see one notice from macOS, not two.
        XCTAssertFalse(FileManager.default.fileExists(atPath: profile.watchdogPlistURL.path))

        let runEngineText = try String(contentsOf: receipts.runEngineScriptURL, encoding: .utf8)
        let runWatchdogText = try String(contentsOf: receipts.runWatchdogScriptURL, encoding: .utf8)

        // Never use blind mdfind inside run-engine.sh or run-watchdog.sh!
        XCTAssertFalse(runEngineText.lowercased().contains("mdfind"))
        XCTAssertFalse(runWatchdogText.lowercased().contains("mdfind"))

        // Verify required backend and watchdog environment exports.
        XCTAssertTrue(runEngineText.contains("export YOUROS_BUNDLE_MODE=1"))
        XCTAssertTrue(runEngineText.contains("export YOUROS_INSTALL_METHOD=mac_app"))
        XCTAssertTrue(runEngineText.contains("export MYOS_ENV=production"))
        XCTAssertTrue(runEngineText.contains("export PORT=18765"))
        XCTAssertTrue(runEngineText.contains("export YOUROS_PORT=18765"))
        XCTAssertTrue(runEngineText.contains("youros-backend-18765.pid"))
        XCTAssertTrue(runEngineText.contains("CORS_ALLOWED_ORIGINS='http://127.0.0.1:18765,http://localhost:18765'"))
        XCTAssertTrue(runEngineText.contains("export YOUROS_DISABLE_EXTERNAL_DISPATCH=1"))
        XCTAssertTrue(runEngineText.contains("export OSTK_PROJECT_ROOT="))
        XCTAssertTrue(runEngineText.contains("export PYTHONDONTWRITEBYTECODE=1"))
        XCTAssertTrue(runEngineText.contains("-m uvicorn main:app --host 127.0.0.1 --port 18765"))

        // A brand new Mac must not get a surprise "install developer tools" window.
        XCTAssertTrue(runEngineText.contains("/usr/bin/xcode-select -p"))
        XCTAssertTrue(runEngineText.contains("$BUNDLE_PATH/Contents/Resources/runtime/no-git:$PATH"))

        // Same server options as the Terminal install; request logging floods the log file.
        XCTAssertTrue(runEngineText.contains("--timeout-keep-alive 75 --timeout-graceful-shutdown 5 --no-access-log"))

        // Paths must match what scripts/build-mac-app.sh packages, or the engine never starts.
        XCTAssertTrue(runEngineText.contains(
            "PYTHONPATH=\"$BUNDLE_PATH/Contents/Resources/api:$BUNDLE_PATH/Contents/Resources/runtime/site-packages\""
        ))
        XCTAssertTrue(runEngineText.contains("YOUROS_DIST_DIR=\"$BUNDLE_PATH/Contents/Resources/dist\""))
        XCTAssertTrue(runEngineText.contains("YOUROS_MIGRATIONS_DIR=\"$BUNDLE_PATH/Contents/Resources/assets/migrations\""))
        XCTAssertTrue(runEngineText.contains("YOUROS_BIN_DIR=\"$BUNDLE_PATH/Contents/Resources/runtime/bin\""))
        XCTAssertTrue(runWatchdogText.contains(
            "$BUNDLE_PATH/Contents/Resources/assets/scripts/backend_watchdog.sh"
        ))

        XCTAssertTrue(runWatchdogText.contains("export YOUROS_WATCHDOG_KILL_ONLY=1"))
        XCTAssertTrue(runWatchdogText.contains("export YOUROS_WATCHDOG_BACKEND_PORT=18765"))
        XCTAssertTrue(runWatchdogText.contains("export YOUROS_WATCHDOG_HEALTH_URL='http://127.0.0.1:18765/api/health'"))

        let backendPlistData = try Data(contentsOf: receipts.backendPlistURL)
        let parsedPlist = try XCTUnwrap(
            PropertyListSerialization.propertyList(from: backendPlistData, format: nil) as? [String: Any]
        )
        XCTAssertEqual(parsedPlist["Label"] as? String, "com.youros.dev.backend")
        XCTAssertEqual(parsedPlist["AssociatedBundleIdentifiers"] as? [String], [profile.bundleIdentifier])
        XCTAssertEqual(parsedPlist["ProgramArguments"] as? [String], [receipts.runEngineScriptURL.path])
        XCTAssertTrue(runEngineText.contains(receipts.runWatchdogScriptURL.path))

        // With the signed helper in the app, macOS names the item after yourOS.
        let helper = validAppURL.appendingPathComponent("Contents/MacOS/yourOS-background")
        try Data().write(to: helper)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: helper.path)
        try installer.installTrampoline(bundleURL: validAppURL, version: "0.3.1")
        let namedPlist = try XCTUnwrap(
            PropertyListSerialization.propertyList(
                from: Data(contentsOf: receipts.backendPlistURL), format: nil
            ) as? [String: Any]
        )
        XCTAssertEqual(
            namedPlist["ProgramArguments"] as? [String],
            [helper.path, receipts.runEngineScriptURL.path]
        )

        // Opening the app again must not rewrite the file, or macOS repeats the notice.
        let before = try FileManager.default.attributesOfItem(atPath: receipts.backendPlistURL.path)[.systemFileNumber] as? Int
        try installer.installTrampoline(bundleURL: validAppURL, version: "0.3.1")
        let after = try FileManager.default.attributesOfItem(atPath: receipts.backendPlistURL.path)[.systemFileNumber] as? Int
        XCTAssertEqual(before, after)
    }

    func testGeneratedRunEngineScriptExecutesStubPythonAndRejectsMountedVolumesAtRuntime() async throws {
        let installer = TrampolineInstaller(profile: profile)
        let fakeApp = tempDir.appendingPathComponent("Apps/yourOS.app", isDirectory: true)
        let macOSDir = fakeApp.appendingPathComponent("Contents/MacOS", isDirectory: true)
        let pyBinDir = fakeApp.appendingPathComponent("Contents/Resources/runtime/python/bin", isDirectory: true)
        try FileManager.default.createDirectory(at: macOSDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: pyBinDir, withIntermediateDirectories: true)

        let appBinary = macOSDir.appendingPathComponent("yourOS")
        try Data("#!/bin/bash\nexit 0\n".utf8).write(to: appBinary)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: appBinary.path)

        let stubPython = pyBinDir.appendingPathComponent("python3.13")
        let stubScript = """
        #!/bin/bash
        echo "MODE=$YOUROS_BUNDLE_MODE"
        echo "METHOD=$YOUROS_INSTALL_METHOD"
        echo "MYOS_ENV=$MYOS_ENV"
        echo "PORT=$YOUROS_PORT"
        echo "DISPATCH=$YOUROS_DISABLE_EXTERNAL_DISPATCH"
        echo "ARGS=$*"
        """
        try Data(stubScript.utf8).write(to: stubPython)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: stubPython.path)

        let receipts = try installer.installTrampoline(bundleURL: fakeApp, version: "0.4.0")

        // Seed an oversized backend.err log before running run-engine.sh and verify it gets trimmed.
        let backendErrURL = profile.logsDirectory.appendingPathComponent("backend.err")
        let oversizedLog = String(repeating: "err line\n", count: 500) // 4500 bytes
        try Data(oversizedLog.utf8).write(to: backendErrURL)

        let realRunner = ProcessCommandRunner()
        let okResult = try await realRunner.run([
            "/usr/bin/env",
            "YOUROS_MAX_LOG_BYTES=1024",
            "/bin/bash",
            receipts.runEngineScriptURL.path,
        ])
        XCTAssertEqual(okResult.exitCode, 0, "stderr: \(okResult.stderr)")
        XCTAssertTrue(okResult.stdout.contains("MODE=1"))
        XCTAssertTrue(okResult.stdout.contains("METHOD=mac_app"))
        XCTAssertTrue(okResult.stdout.contains("MYOS_ENV=production"))
        XCTAssertTrue(okResult.stdout.contains("PORT=18765"))
        XCTAssertTrue(okResult.stdout.contains("DISPATCH=1"))
        XCTAssertTrue(okResult.stdout.contains("ARGS=-m uvicorn main:app --host 127.0.0.1 --port 18765"))

        // Launcher must have written the engine pidfile where backend_watchdog.sh looks for it.
        let expectedPidFile = profile.appSupportDirectory
            .appendingPathComponent("watchdog-state", isDirectory: true)
            .appendingPathComponent("youros-backend-18765.pid", isDirectory: false)
        XCTAssertTrue(FileManager.default.fileExists(atPath: expectedPidFile.path))
        let pidText = try String(contentsOf: expectedPidFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        XCTAssertNotNil(Int(pidText))

        // Oversized error log must be capped at or below YOUROS_MAX_LOG_BYTES.
        let trimmedAttrs = try FileManager.default.attributesOfItem(atPath: backendErrURL.path)
        let trimmedSize = (trimmedAttrs[.size] as? NSNumber)?.intValue ?? Int.max
        XCTAssertLessThanOrEqual(trimmedSize, 1024)

        // Tamper bundle-location.json to point into /Volumes/ and confirm run-engine.sh refuses with exit code 78.
        let tamperedRecord = BundleLocationRecord(
            bundlePath: "/Volumes/MountedImage/yourOS.app",
            bundleIdentifier: profile.bundleIdentifier,
            version: "0.4.0",
            updatedAt: "2026-12-25T18:00:00Z"
        )
        try JSONEncoder().encode(tamperedRecord).write(to: receipts.bundleLocationJSONURL)
        let blockedResult = try await realRunner.run(["/bin/bash", receipts.runEngineScriptURL.path])
        XCTAssertEqual(blockedResult.exitCode, 78)
    }

    func testReversibleTerminalPlistBackupAndRestore() throws {
        let installer = TrampolineInstaller(profile: profile)
        try FileManager.default.createDirectory(
            at: profile.launchAgentsDirectory,
            withIntermediateDirectories: true
        )

        let terminalBackendContent = "<?xml version=\"1.0\"?><plist><string>terminal-backend</string></plist>"
        try Data(terminalBackendContent.utf8).write(to: profile.backendPlistURL)
        XCTAssertFalse(FileManager.default.fileExists(atPath: profile.watchdogPlistURL.path))

        let backup = try installer.backupExistingTerminalPlists()
        XCTAssertNotNil(backup.backedUpBackendPlistPath)
        XCTAssertNil(backup.backedUpWatchdogPlistPath)

        // Overwrite with Mac trampoline plists (one background item).
        let fakeApp = tempDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try installer.installTrampoline(bundleURL: fakeApp, version: "0.2.0")
        XCTAssertFalse(FileManager.default.fileExists(atPath: profile.watchdogPlistURL.path))
        XCTAssertNotEqual(
            try String(contentsOf: profile.backendPlistURL, encoding: .utf8),
            terminalBackendContent
        )

        // Restore Terminal plists: restores original backend plist.
        try installer.restoreTerminalPlists()
        XCTAssertEqual(
            try String(contentsOf: profile.backendPlistURL, encoding: .utf8),
            terminalBackendContent
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: profile.watchdogPlistURL.path))
    }

    func testEvaluateRelocationCandidatesEnforcesSignatureTeamVersionAndLocation() {
        let dmgApp = URL(fileURLWithPath: "/Volumes/Installer/yourOS.app")
        let trashApp = URL(fileURLWithPath: "/Users/example/.Trash/yourOS.app")
        let unsignedApp = tempDir.appendingPathComponent("Unsigned/yourOS.app")
        let wrongTeamApp = tempDir.appendingPathComponent("WrongTeam/yourOS.app")
        let oldVersionApp = tempDir.appendingPathComponent("Old/yourOS.app")
        let validAppA = tempDir.appendingPathComponent("FolderA/yourOS.app")
        let validAppB = tempDir.appendingPathComponent("FolderB/yourOS.app")

        let sigMap: [String: CodeSignatureInfo] = [
            dmgApp.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.3.0"
            ),
            trashApp.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.3.0"
            ),
            unsignedApp.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: false,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.3.0"
            ),
            wrongTeamApp.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "EVILTEAM99",
                shortVersionString: "0.3.0"
            ),
            oldVersionApp.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.1.9"
            ),
            validAppA.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.3.0"
            ),
            validAppB.standardizedFileURL.path: CodeSignatureInfo(
                isValidStrictSignature: true,
                bundleIdentifier: "com.getyouros.desktop",
                teamIdentifier: "TEAM123456",
                shortVersionString: "0.3.1"
            ),
        ]

        let checker: (URL) -> CodeSignatureInfo? = { url in
            sigMap[url.standardizedFileURL.path]
        }

        // Only invalid/rejected candidates -> .noneFound
        let noneResult = TrampolineInstaller.evaluateRelocationCandidates(
            [dmgApp, trashApp, unsignedApp, wrongTeamApp, oldVersionApp],
            expectedBundleID: "com.getyouros.desktop",
            expectedTeamID: "TEAM123456",
            minimumVersion: "0.2.0",
            signatureChecker: checker
        )
        XCTAssertEqual(noneResult, .noneFound)

        // Single valid candidate (even when mixed with invalid ones and duplicate paths) -> .uniqueVerified
        let uniqueResult = TrampolineInstaller.evaluateRelocationCandidates(
            [dmgApp, unsignedApp, wrongTeamApp, oldVersionApp, validAppA, validAppA],
            expectedBundleID: "com.getyouros.desktop",
            expectedTeamID: "TEAM123456",
            minimumVersion: "0.2.0",
            signatureChecker: checker
        )
        XCTAssertEqual(uniqueResult, .uniqueVerified(validAppA.standardizedFileURL))

        // Multiple distinct valid candidates -> .ambiguous
        let ambiguousResult = TrampolineInstaller.evaluateRelocationCandidates(
            [validAppB, validAppA],
            expectedBundleID: "com.getyouros.desktop",
            expectedTeamID: "TEAM123456",
            minimumVersion: "0.2.0",
            signatureChecker: checker
        )
        XCTAssertEqual(
            ambiguousResult,
            .ambiguous([validAppA.standardizedFileURL, validAppB.standardizedFileURL])
        )
    }
}
