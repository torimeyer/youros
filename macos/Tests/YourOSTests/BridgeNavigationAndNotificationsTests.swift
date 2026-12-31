import Foundation
import XCTest
@testable import YourOSCore

final class BridgeNavigationAndNotificationsTests: XCTestCase {
    private var tempDir: URL!
    private var profile: RuntimeProfile!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-bridge-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)

        profile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop.dev",
            environment: [
                "YOUROS_HOME": tempDir.appendingPathComponent("youros-home").path,
                "YOUROS_DEV_APP_SUPPORT_DIR": tempDir.appendingPathComponent("app-support").path,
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

    func testNativeBridgeGateEnforcesAllFiveGatesAndPrivateClosureBootstrap() throws {
        let gate = NativeBridgeGate()
        let verifiedOrigin = URL(string: "http://127.0.0.1:18765")!
        let validFrame = BridgeFrameContext(isMainFrame: true, originURL: verifiedOrigin)

        // Gate 1: Rejects everything while locked (pre-authentication).
        XCTAssertThrowsError(try gate.makeBootstrapUserScriptSource()) { error in
            XCTAssertEqual(error as? NativeBridgeRejection, .engineNotAuthenticated)
        }
        XCTAssertEqual(
            gate.validate(
                body: ["token": "anything", "command": "focusMainWindow"],
                frame: validFrame
            ),
            .failure(.engineNotAuthenticated)
        )

        // Unlock after cryptographic verification.
        let token = gate.unlock(verifiedOrigin: verifiedOrigin)
        XCTAssertEqual(token.count, 64)
        XCTAssertTrue(gate.isEngineAuthenticated)

        // Verify bootstrap JS gates on window.location.origin and never exposes token on window, document, localStorage, or sessionStorage.
        let jsSource = try gate.makeBootstrapUserScriptSource()
        XCTAssertTrue(jsSource.hasPrefix("(function()"))
        XCTAssertTrue(jsSource.contains("window.location.origin !== \"http://127.0.0.1:18765\""))
        XCTAssertTrue(jsSource.contains("const bridgeToken = \"\(token)\";"))
        XCTAssertFalse(jsSource.contains("localStorage"))
        XCTAssertFalse(jsSource.contains("sessionStorage"))
        XCTAssertFalse(jsSource.contains("window.bridgeToken"))
        XCTAssertFalse(jsSource.contains("window.token"))

        // Untrusted navigation origins (about:blank, file:, foreign https:) must be rejected even with the live token.
        for untrustedFrame in [
            BridgeFrameContext(isMainFrame: true, scheme: "about", host: "", port: 0),
            BridgeFrameContext(isMainFrame: true, scheme: "file", host: "", port: 0),
            BridgeFrameContext(isMainFrame: true, scheme: "https", host: "evil.example.com", port: 443),
        ] {
            if case .failure(.originMismatch) = gate.validate(
                body: ["token": token, "command": "getShellCapabilities"],
                frame: untrustedFrame
            ) {
                // Expected rejection
            } else {
                XCTFail("Expected originMismatch for untrusted navigation frame \(untrustedFrame)")
            }
        }

        // Gate 2: Subframe rejected.
        let iframeContext = BridgeFrameContext(
            isMainFrame: false,
            scheme: "http",
            host: "127.0.0.1",
            port: 18765
        )
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "focusMainWindow"],
                frame: iframeContext
            ),
            .failure(.subframeRejected)
        )

        // Gate 3: Origin mismatch (wrong scheme, wrong host, or wrong port).
        let wrongPortFrame = BridgeFrameContext(
            isMainFrame: true,
            scheme: "http",
            host: "127.0.0.1",
            port: 8000
        )
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "focusMainWindow"],
                frame: wrongPortFrame
            ),
            .failure(.originMismatch(expected: "http://127.0.0.1:18765", actual: "http://127.0.0.1:8000"))
        )

        let wrongHostFrame = BridgeFrameContext(
            isMainFrame: true,
            scheme: "http",
            host: "localhost",
            port: 18765
        )
        if case .failure(.originMismatch) = gate.validate(
            body: ["token": token, "command": "focusMainWindow"],
            frame: wrongHostFrame
        ) {
            // Expected mismatch
        } else {
            XCTFail("Expected originMismatch for localhost vs 127.0.0.1")
        }

        // Gate 4: Invalid token rejected.
        let badToken = String(repeating: "f", count: 64)
        XCTAssertEqual(
            gate.validate(
                body: ["token": badToken, "command": "focusMainWindow"],
                frame: validFrame
            ),
            .failure(.invalidToken)
        )

        // Gate 5: Disallowed command rejected.
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "executeShellCommand", "args": ["cmd": "whoami"]],
                frame: validFrame
            ),
            .failure(.disallowedCommand("executeShellCommand"))
        )

        // Gate 5 argument validation on openExternalURL: blocks javascript: and file: URLs, allows https:.
        if case .failure(.invalidArguments(let cmd, _)) = gate.validate(
            body: ["token": token, "command": "openExternalURL", "args": ["url": "javascript:alert(1)"]],
            frame: validFrame
        ) {
            XCTAssertEqual(cmd, "openExternalURL")
        } else {
            XCTFail("Expected invalidArguments for javascript: URL")
        }

        if case .failure(.invalidArguments) = gate.validate(
            body: ["token": token, "command": "openExternalURL", "args": ["url": "file:///etc/passwd"]],
            frame: validFrame
        ) {
            // Expected block
        } else {
            XCTFail("Expected invalidArguments for file: URL")
        }

        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "openExternalURL", "args": ["url": "https://getyouros.com/docs"]],
                frame: validFrame
            ),
            .success(.openExternalURL(URL(string: "https://getyouros.com/docs")!))
        )
        XCTAssertEqual(
            gate.validate(
                body: [
                    "token": token,
                    "command": "pickWorkspaceFolder",
                    "args": ["suggestedPath": "/Users/test/Projects", "createIfMissing": true],
                ],
                frame: validFrame
            ),
            .success(.pickWorkspaceFolder(createIfMissing: true))
        )
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "getShellCapabilities"],
                frame: validFrame
            ),
            .success(.getShellCapabilities)
        )
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "focusMainWindow"],
                frame: validFrame
            ),
            .success(.focusMainWindow)
        )

        // Locking immediately revokes access.
        gate.lock()
        XCTAssertFalse(gate.isEngineAuthenticated)
        XCTAssertEqual(
            gate.validate(
                body: ["token": token, "command": "focusMainWindow"],
                frame: validFrame
            ),
            .failure(.engineNotAuthenticated)
        )
    }

    func testNavigationContractValidatesClampsAndResolvesV1RoutesWithoutAutoSubmit() throws {
        let openLink = try NavigationContract.validate(url: URL(string: "youros://open")!)
        XCTAssertEqual(openLink.route, .openWorkspace)
        XCTAssertEqual(openLink.frontendPath, "/")
        XCTAssertFalse(openLink.autoSubmit)

        let hugeText = String(repeating: "A", count: 2500)
        let captureURL = URL(
            string: "youros://capture?text=\(hugeText)&url=https%3A%2F%2Fexample.com%2Fspec&app=Safari&autosubmit=1&submit=true"
        )!
        let captureLink = try NavigationContract.validate(url: captureURL)
        XCTAssertEqual(captureLink.route, .quickCapture)
        XCTAssertTrue(captureLink.frontendPath.hasPrefix("/capture?text="))
        XCTAssertTrue(captureLink.frontendPath.contains("&url=https%3A%2F%2Fexample.com%2Fspec"))
        XCTAssertTrue(captureLink.frontendPath.contains("&app=Safari"))
        XCTAssertFalse(captureLink.frontendPath.contains("autosubmit"))
        XCTAssertEqual(NavigationRoute.quickCapture.frontendPath, "/capture")
        XCTAssertEqual(captureLink.clampedText?.count, 2000)
        XCTAssertEqual(captureLink.attachedURL, URL(string: "https://example.com/spec"))
        XCTAssertEqual(captureLink.sourceApp, "Safari")
        XCTAssertFalse(captureLink.autoSubmit)

        let approvalsLink = try NavigationContract.validate(url: URL(string: "youros://approvals")!)
        XCTAssertEqual(approvalsLink.route, .reviewApprovals)
        XCTAssertEqual(approvalsLink.frontendPath, "/agents")

        let agentLink = try NavigationContract.validate(url: URL(string: "youros://agent/research-bot_1")!)
        XCTAssertEqual(agentLink.route, .openAgent("research-bot_1"))
        XCTAssertEqual(agentLink.frontendPath, "/agents")

        let taskLink = try NavigationContract.validate(url: URL(string: "youros://task/task:42")!)
        XCTAssertEqual(taskLink.route, .openTask("task:42"))
        XCTAssertEqual(taskLink.frontendPath, "/tasks?focus=task%3A42")

        let mobileLink = try NavigationContract.validate(url: URL(string: "youros://mobile")!)
        XCTAssertEqual(mobileLink.route, .mobileAccess)
        XCTAssertEqual(mobileLink.frontendPath, "/settings")

        // Reject unsupported actions, non-http/https embedded URLs, >1024 embedded URLs, and unsafe IDs.
        XCTAssertThrowsError(try NavigationContract.validate(url: URL(string: "youros://run-shell")!)) { error in
            XCTAssertEqual(error as? NavigationValidationError, .unsupportedAction("run-shell"))
        }
        XCTAssertThrowsError(
            try NavigationContract.validate(url: URL(string: "youros://capture?url=javascript:alert(1)")!)
        ) { error in
            XCTAssertEqual(error as? NavigationValidationError, .disallowedEmbeddedURLScheme("javascript"))
        }
        let oversizedURL = "https://example.com/" + String(repeating: "x", count: 1030)
        var comps = URLComponents(string: "youros://capture")!
        comps.queryItems = [URLQueryItem(name: "url", value: oversizedURL)]
        XCTAssertThrowsError(try NavigationContract.validate(url: comps.url!)) { error in
            guard case NavigationValidationError.embeddedURLTooLong = error else {
                return XCTFail("Expected embeddedURLTooLong, got \(error)")
            }
        }
        XCTAssertThrowsError(
            try NavigationContract.validate(url: URL(string: "youros://task/..%2Fetc%2Fpasswd")!)
        )
        let tooLongID = String(repeating: "z", count: 129)
        XCTAssertThrowsError(
            try NavigationContract.validate(url: URL(string: "youros://task/\(tooLongID)")!)
        )
    }

    func testNotificationDeduplicatorSnapshotSilenceExpirationAndFocusUrgencyBypass() throws {
        var deduplicator = NotificationDeduplicator(ringBufferCapacity: 32, approvalTTLSeconds: 900)
        let pinnedNow = try XCTUnwrap(NotificationDeduplicator.parseISO8601("2026-12-25T18:10:00Z"))

        let snapshotJSON = """
        {
            "type": "snapshot",
            "notifications": [
                {
                    "id": "n-1",
                    "type": "approval_needed",
                    "title": "Existing Approval",
                    "body": "Waiting prior to connect",
                    "read": false,
                    "created_at": "2026-12-25T18:05:00Z"
                },
                {
                    "id": "n-2",
                    "type": "info",
                    "title": "Welcome",
                    "body": "Hello",
                    "read": false,
                    "created_at": "2026-12-25T18:08:00Z"
                }
            ]
        }
        """
        let snapshotDelivered = try deduplicator.processJSONFrame(
            Data(snapshotJSON.utf8),
            isMainWindowFocused: false,
            activeFrontendPath: "/",
            referenceNow: pinnedNow
        )
        XCTAssertTrue(snapshotDelivered.isEmpty)
        XCTAssertTrue(deduplicator.hasSeededSnapshot)
        XCTAssertEqual(
            deduplicator.highWaterCreatedAt,
            NotificationDeduplicator.parseISO8601("2026-12-25T18:08:00Z")
        )

        // Duplicate ID from snapshot or older than highWaterCreatedAt -> suppressed.
        let replayOld = EngineNotificationItem(
            id: "n-old",
            type: "info",
            title: "Stale",
            body: "Before snapshot high-water",
            read: false,
            createdAt: "2026-12-25T18:07:00Z"
        )
        XCTAssertTrue(
            deduplicator.process(
                event: .notificationAdded(replayOld),
                isMainWindowFocused: false,
                activeFrontendPath: "/",
                referenceNow: pinnedNow
            ).isEmpty
        )

        // Expired approval -> suppressed even when unfocused.
        let expiredApproval = EngineNotificationItem(
            id: "n-expired-approval",
            type: "approval_needed",
            title: "Old Tool Approval",
            body: "Expired",
            read: false,
            createdAt: "2026-12-25T18:09:00Z",
            expiresAt: "2026-12-25T18:09:30Z"
        )
        XCTAssertTrue(
            deduplicator.process(
                event: .notificationAdded(expiredApproval),
                isMainWindowFocused: false,
                activeFrontendPath: "/",
                referenceNow: pinnedNow
            ).isEmpty
        )

        // Routine notification when main window IS focused -> suppressed.
        let routineFocused = EngineNotificationItem(
            id: "n-routine-1",
            type: "task_completed",
            title: "Task finished",
            body: "Routine update",
            read: false,
            createdAt: "2026-12-25T18:09:10Z"
        )
        XCTAssertTrue(
            deduplicator.process(
                event: .notificationAdded(routineFocused),
                isMainWindowFocused: true,
                activeFrontendPath: "/tasks",
                referenceNow: pinnedNow
            ).isEmpty
        )

        // Urgent approval_needed when main window IS focused on /tasks (NOT /agents) -> DELIVERED!
        let urgentOutsideAgents = EngineNotificationItem(
            id: "n-urgent-1",
            type: "approval_needed",
            title: "Approval Needed",
            body: "Agent needs confirmation",
            read: false,
            createdAt: "2026-12-25T18:09:20Z",
            expiresAt: "2026-12-25T18:24:20Z"
        )
        let deliveredUrgent = deduplicator.process(
            event: .notificationAdded(urgentOutsideAgents),
            isMainWindowFocused: true,
            activeFrontendPath: "/tasks",
            referenceNow: pinnedNow
        )
        XCTAssertEqual(deliveredUrgent, [urgentOutsideAgents])

        // Re-sending same urgent ID on notification_updated -> deduplicated!
        XCTAssertTrue(
            deduplicator.process(
                event: .notificationUpdated(urgentOutsideAgents),
                isMainWindowFocused: false,
                activeFrontendPath: "/",
                referenceNow: pinnedNow
            ).isEmpty
        )

        // Urgent agent_failed when main window IS focused AND activeFrontendPath == "/agents" -> SUPPRESSED!
        let urgentOnAgentsPage = EngineNotificationItem(
            id: "n-urgent-on-agents",
            type: "agent_failed",
            title: "Agent Failed",
            body: "Already visible on /agents",
            read: false,
            createdAt: "2026-12-25T18:09:40Z"
        )
        XCTAssertTrue(
            deduplicator.process(
                event: .notificationAdded(urgentOnAgentsPage),
                isMainWindowFocused: true,
                activeFrontendPath: "/agents?view=live",
                referenceNow: pinnedNow
            ).isEmpty
        )

        // Routine notification when main window is NOT focused -> DELIVERED!
        let unfocusedRoutine = EngineNotificationItem(
            id: "n-unfocused-ok",
            type: "info",
            title: "Background Task Done",
            body: "Completed while unfocused",
            read: false,
            createdAt: "2026-12-25T18:09:50Z"
        )
        XCTAssertEqual(
            deduplicator.process(
                event: .notificationAdded(unfocusedRoutine),
                isMainWindowFocused: false,
                activeFrontendPath: "/agents",
                referenceNow: pinnedNow
            ),
            [unfocusedRoutine]
        )
    }

    func testMacPreferencesStorePermissionsAndUpdateDeferralPolicy() throws {
        let store = MacPreferencesStore(profile: profile)

        // Defaults before file exists
        let defaults = store.load()
        XCTAssertTrue(defaults.hotkeyEnabled)
        XCTAssertEqual(defaults.hotkeyKeyCode, 49)
        XCTAssertEqual(defaults.hotkeyModifiers, 2048)
        XCTAssertEqual(defaults.hotkeyAction, "quick_capture")
        XCTAssertEqual(defaults.sleepPolicy, "allow_normal_sleep")

        // Save custom preferences and verify 0600 permissions inside profile.yourosHomeDirectory
        let updated = MacPreferences(
            hotkeyEnabled: false,
            hotkeyKeyCode: 49,
            hotkeyModifiers: 2048,
            hotkeyAction: "open_window",
            sleepPolicy: "prevent_idle_sleep_while_agents_run"
        )
        try store.save(updated)

        let attrs = try FileManager.default.attributesOfItem(atPath: store.preferencesFileURL.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        XCTAssertEqual(perms & 0o777, 0o600)

        let reloaded = store.load()
        XCTAssertEqual(reloaded, updated)

        // UpdateDeferralPolicy checks
        let idleCheck = LifecycleCheck(
            safe: true,
            requiresConfirmation: false,
            runningAgents: 0,
            pendingApprovals: 0,
            warning: nil
        )
        XCTAssertEqual(
            UpdateDeferralPolicy.evaluate(lifecycleCheck: idleCheck, override: false),
            .proceedWithSelectiveBackup
        )

        let busyCheck = LifecycleCheck(
            safe: false,
            requiresConfirmation: true,
            runningAgents: 1,
            pendingApprovals: 2,
            warning: "1 agent is still running and 2 approvals are waiting."
        )
        XCTAssertEqual(
            UpdateDeferralPolicy.evaluate(lifecycleCheck: busyCheck, override: false),
            .deferUpdate(reason: "1 agent is still running and 2 approvals are waiting.")
        )
        XCTAssertEqual(
            UpdateDeferralPolicy.evaluate(lifecycleCheck: busyCheck, override: true),
            .proceedWithSelectiveBackup
        )
    }

    func testNotificationRingBufferEvictionAndActionRouteResolution() {
        var smallDedup = NotificationDeduplicator(ringBufferCapacity: 16)
        for index in 0..<20 {
            let item = EngineNotificationItem(
                id: "id-\(index)",
                type: "info",
                title: "Item \(index)",
                body: "Body",
                read: false,
                createdAt: String(format: "2026-12-25T19:00:%02dZ", index)
            )
            let result = smallDedup.process(
                event: .notificationAdded(item),
                isMainWindowFocused: false,
                activeFrontendPath: "/"
            )
            XCTAssertEqual(result.count, 1)
        }
        XCTAssertEqual(smallDedup.trackedNotificationIDs.count, 16)
        XCTAssertFalse(smallDedup.trackedNotificationIDs.contains("id-0"))
        XCTAssertTrue(smallDedup.trackedNotificationIDs.contains("id-19"))

        XCTAssertEqual(
            NavigationContract.resolveNotificationActionRoute(
                notificationType: "approval_needed",
                actionURL: nil
            ),
            .reviewApprovals
        )
        XCTAssertEqual(
            NavigationContract.resolveNotificationActionRoute(
                notificationType: "info",
                actionURL: "/tasks?focus=task-99"
            ),
            .openTask("task-99")
        )
        XCTAssertEqual(
            NavigationContract.resolveNotificationActionRoute(
                notificationType: "info",
                actionURL: "/capture"
            ),
            .quickCapture
        )
        XCTAssertEqual(
            NavigationContract.resolveNotificationActionRoute(
                notificationType: "info",
                actionURL: "javascript:alert(1)"
            ),
            .openWorkspace
        )
    }

    func testCoordinatedUpgradeRollsBackAppBundleAndSelectiveSnapshotOnStartupFailure() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        let stagingDir = tempDir.appendingPathComponent("Staging", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: stagingDir, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        let liveMarker = liveAppURL.appendingPathComponent("version.txt")
        try "0.1.0-healthy".write(to: liveMarker, atomically: true, encoding: .utf8)

        let brokenCandidateAppURL = stagingDir.appendingPathComponent("yourOS-0.2.0-broken.app", isDirectory: true)
        try FileManager.default.createDirectory(at: brokenCandidateAppURL, withIntermediateDirectories: true)
        try "0.2.0-broken".write(
            to: brokenCandidateAppURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        let snapshotURL = tempDir.appendingPathComponent("snapshots/pre-update-0.1.0", isDirectory: true)
        var restoredSnapshots: [URL] = []
        var lifecycleEvents: [String] = []

        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { version, home in
                lifecycleEvents.append("backup:\(version):\(home.lastPathComponent)")
                try FileManager.default.createDirectory(at: snapshotURL, withIntermediateDirectories: true)
                return snapshotURL
            },
            restoreBackup: { snap, _ in
                lifecycleEvents.append("restoreSnapshot:\(snap.lastPathComponent)")
                restoredSnapshots.append(snap)
            },
            stopEngine: {
                lifecycleEvents.append("stopEngine")
            },
            startAndVerifyEngine: { installedApp in
                let marker = try String(
                    contentsOf: installedApp.appendingPathComponent("version.txt"),
                    encoding: .utf8
                )
                lifecycleEvents.append("verify:\(marker)")
                if marker.contains("broken") {
                    throw NSError(
                        domain: "test.upgrade",
                        code: 42,
                        userInfo: [NSLocalizedDescriptionKey: "Database migration failed during startup"]
                    )
                }
            }
        )

        let outcome = try await manager.performCoordinatedUpgrade(
            installedAppURL: liveAppURL,
            candidateAppURL: brokenCandidateAppURL,
            currentVersion: "0.1.0",
            targetVersion: "0.2.0"
        )

        if case .rolledBack(let reason) = outcome {
            XCTAssertTrue(reason.contains("Database migration failed"))
        } else {
            XCTFail("Expected rolledBack outcome, got \(outcome)")
        }

        // Previous 0.1.0 app bundle must be restored in place and verified again.
        let finalInstalledVersion = try String(contentsOf: liveMarker, encoding: .utf8)
        XCTAssertEqual(finalInstalledVersion, "0.1.0-healthy")
        XCTAssertEqual(restoredSnapshots, [snapshotURL])
        XCTAssertEqual(
            lifecycleEvents,
            [
                "stopEngine",
                "backup:0.1.0:youros-home",
                "verify:0.2.0-broken",
                "stopEngine",
                "restoreSnapshot:pre-update-0.1.0",
                "verify:0.1.0-healthy",
            ]
        )
    }

    func testCoordinatedUpgradeBackupFailureRestartsOldVersionAndLeavesLiveAppIntact() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        let stagingDir = tempDir.appendingPathComponent("Staging", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: stagingDir, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        let liveMarker = liveAppURL.appendingPathComponent("version.txt")
        try "0.1.0-healthy".write(to: liveMarker, atomically: true, encoding: .utf8)

        let candidateAppURL = stagingDir.appendingPathComponent("yourOS-0.2.0.app", isDirectory: true)
        try FileManager.default.createDirectory(at: candidateAppURL, withIntermediateDirectories: true)
        try "0.2.0-candidate".write(
            to: candidateAppURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        var events: [String] = []
        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { _, _ in
                events.append("backupFailed")
                throw NSError(domain: "test.backup", code: 28, userInfo: [NSLocalizedDescriptionKey: "Disk full"])
            },
            restoreBackup: { _, _ in
                events.append("restoreSnapshot")
            },
            stopEngine: {
                events.append("stopEngine")
            },
            startAndVerifyEngine: { appURL in
                let ver = try String(contentsOf: appURL.appendingPathComponent("version.txt"), encoding: .utf8)
                events.append("start:\(ver)")
            }
        )

        do {
            _ = try await manager.performCoordinatedUpgrade(
                installedAppURL: liveAppURL,
                candidateAppURL: candidateAppURL,
                currentVersion: "0.1.0",
                targetVersion: "0.2.0"
            )
            XCTFail("Expected backup failure to throw")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("Disk full"))
        }

        XCTAssertEqual(try String(contentsOf: liveMarker, encoding: .utf8), "0.1.0-healthy")
        XCTAssertEqual(events, ["stopEngine", "backupFailed", "start:0.1.0-healthy"])
    }

    func testRollbackRefusesToRestoreDataIfStopEngineFails() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        let stagingDir = tempDir.appendingPathComponent("Staging", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: stagingDir, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        try "0.1.0-healthy".write(
            to: liveAppURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        let brokenCandidateURL = stagingDir.appendingPathComponent("yourOS-0.2.0-broken.app", isDirectory: true)
        try FileManager.default.createDirectory(at: brokenCandidateURL, withIntermediateDirectories: true)
        try "0.2.0-broken".write(
            to: brokenCandidateURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        let snapshotURL = tempDir.appendingPathComponent("snapshots/snap-never-restore", isDirectory: true)
        var stopCalls = 0
        var restoreCalls = 0

        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { _, _ in
                try FileManager.default.createDirectory(at: snapshotURL, withIntermediateDirectories: true)
                return snapshotURL
            },
            restoreBackup: { _, _ in
                restoreCalls += 1
            },
            stopEngine: {
                stopCalls += 1
                if stopCalls >= 2 {
                    throw NSError(domain: "test.stop", code: 99, userInfo: [NSLocalizedDescriptionKey: "Engine refused to stop"])
                }
            },
            startAndVerifyEngine: { _ in
                throw NSError(domain: "test.verify", code: 500, userInfo: [NSLocalizedDescriptionKey: "Candidate crashed"])
            }
        )

        do {
            _ = try await manager.performCoordinatedUpgrade(
                installedAppURL: liveAppURL,
                candidateAppURL: brokenCandidateURL,
                currentVersion: "0.1.0",
                targetVersion: "0.2.0"
            )
            XCTFail("Expected rollback to throw when stopEngine fails before restore")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("Engine refused to stop"))
        }
        XCTAssertEqual(restoreCalls, 0, "Must NEVER restore backup data while engine is still running")
    }

    @MainActor
    func testUpdateDeferralFailsClosedWhenStatusUnavailableOrUnreadable() async throws {
        // 1. Nil lifecycleCheck must defer unless user explicitly overrides.
        if case .deferUpdate(let reason) = UpdateDeferralPolicy.evaluate(lifecycleCheck: nil, override: false) {
            XCTAssertTrue(reason.localizedCaseInsensitiveContains("engine status"))
        } else {
            XCTFail("Expected nil LifecycleCheck to fail closed and defer update")
        }
        XCTAssertEqual(
            UpdateDeferralPolicy.evaluate(lifecycleCheck: nil, override: true),
            .proceedWithSelectiveBackup
        )

        final class FailingLifecycleProbe: EngineProbing, @unchecked Sendable {
            func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome { .unreachable }
            func verifyChallenge(scheme: String, port: Int, nonce: String) async throws -> ChallengeVerificationResponse {
                throw EngineAPIError.transportFailed("not implemented")
            }
            func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary {
                throw EngineAPIError.transportFailed("not implemented")
            }
            func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
                throw EngineAPIError.unexpectedHTTPStatus(503, "unreadable status")
            }
            func saveWorkspace(origin: URL, folderPath: String, createIfMissing: Bool) async throws -> WorkspaceSaveResult {
                throw EngineAPIError.transportFailed("not implemented")
            }
        }

        final class CountingBackupRunner: PreUpdateBackupRunning, @unchecked Sendable {
            var createCalls = 0
            func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
                createCalls += 1
                return yourosHome.appendingPathComponent("snap-\(appVersion)", isDirectory: true)
            }
            func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {}
        }

        let probe = FailingLifecycleProbe()
        let backupRunner = CountingBackupRunner()
        let coordinator = AppUpdateCoordinator(profile: profile, apiClient: probe, backupRunner: backupRunner)
        let origin = URL(string: "http://127.0.0.1:18765")!

        // Failed status lookup -> must defer and create zero backups.
        let decisionOnError = await coordinator.evaluateAndPrepareUpdate(
            targetVersion: "0.2.0",
            currentVersion: "0.1.0",
            verifiedOrigin: origin,
            userConfirmedOverride: false
        )
        if case .deferUpdate = decisionOnError {
            // Expected fail-closed deferral
        } else {
            XCTFail("Expected deferUpdate when fetchLifecycleCheck fails")
        }
        XCTAssertEqual(backupRunner.createCalls, 0)
        if case .deferredForActiveWork(let ver, _) = coordinator.state {
            XCTAssertEqual(ver, "0.2.0")
        } else {
            XCTFail("Expected deferredForActiveWork state, got \(coordinator.state)")
        }

        // Nil origin -> must also defer and create zero backups.
        let decisionNoOrigin = await coordinator.evaluateAndPrepareUpdate(
            targetVersion: "0.2.0",
            currentVersion: "0.1.0",
            verifiedOrigin: nil,
            userConfirmedOverride: false
        )
        if case .deferUpdate = decisionNoOrigin {
            // Expected
        } else {
            XCTFail("Expected deferUpdate when verifiedOrigin is nil")
        }
        XCTAssertEqual(backupRunner.createCalls, 0)
    }

    func testCoordinatedUpgradeStagesCandidateAndLeavesLiveAppUsableOnStopFailure() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        let stagingDir = tempDir.appendingPathComponent("Staging", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: stagingDir, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        let liveMarker = liveAppURL.appendingPathComponent("version.txt")
        try "0.1.0-healthy".write(to: liveMarker, atomically: true, encoding: .utf8)

        let badCandidateURL = stagingDir.appendingPathComponent("yourOS-0.2.0-corrupt.app", isDirectory: true)
        try FileManager.default.createDirectory(at: badCandidateURL, withIntermediateDirectories: true)
        try "0.2.0-corrupt".write(
            to: badCandidateURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        var backupCount = 0
        var stopCount = 0
        var verifyEngineCount = 0

        // 1. Candidate verification failure aborts BEFORE backup, stopEngine, or touching live app.
        let candidateVerifyManager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { _, _ in
                backupCount += 1
                return self.tempDir.appendingPathComponent("snap")
            },
            restoreBackup: { _, _ in },
            stopEngine: { stopCount += 1 },
            startAndVerifyEngine: { _ in verifyEngineCount += 1 },
            verifyCandidate: { stagedURL in
                XCTAssertTrue(FileManager.default.fileExists(atPath: stagedURL.path))
                throw NSError(domain: "test", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid candidate signature"])
            }
        )

        do {
            _ = try await candidateVerifyManager.performCoordinatedUpgrade(
                installedAppURL: liveAppURL,
                candidateAppURL: badCandidateURL,
                currentVersion: "0.1.0",
                targetVersion: "0.2.0"
            )
            XCTFail("Expected candidate verification failure to throw")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("Invalid candidate signature"))
        }
        XCTAssertEqual(backupCount, 0)
        XCTAssertEqual(stopCount, 0)
        XCTAssertEqual(verifyEngineCount, 0)
        XCTAssertEqual(try String(contentsOf: liveMarker, encoding: .utf8), "0.1.0-healthy")

        // 2. Failed stopEngine leaves current app usable and cleans up rollback/staging dirs.
        let stopFailManager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { _, _ in
                backupCount += 1
                let snap = self.tempDir.appendingPathComponent("snap-stopfail", isDirectory: true)
                try FileManager.default.createDirectory(at: snap, withIntermediateDirectories: true)
                return snap
            },
            restoreBackup: { _, _ in },
            stopEngine: {
                stopCount += 1
                throw NSError(domain: "test", code: 2, userInfo: [NSLocalizedDescriptionKey: "launchd bootout timed out"])
            },
            startAndVerifyEngine: { _ in verifyEngineCount += 1 }
        )

        do {
            _ = try await stopFailManager.performCoordinatedUpgrade(
                installedAppURL: liveAppURL,
                candidateAppURL: badCandidateURL,
                currentVersion: "0.1.0",
                targetVersion: "0.2.0"
            )
            XCTFail("Expected engineStopFailed to throw")
        } catch {
            XCTAssertTrue(error.localizedDescription.contains("launchd bootout timed out"))
        }
        XCTAssertEqual(stopCount, 1)
        XCTAssertEqual(verifyEngineCount, 0)
        XCTAssertEqual(try String(contentsOf: liveMarker, encoding: .utf8), "0.1.0-healthy")
        let leftovers = try FileManager.default.contentsOfDirectory(atPath: installDir.path)
        XCTAssertEqual(leftovers, ["yourOS.app"])
        XCTAssertFalse(FileManager.default.fileExists(atPath: stopFailManager.recoveryMarkerURL.path))
    }

    func testInterruptedReplacementRecoveryFromReplacingAndVerifyingPhases() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: profile.yourosHomeDirectory, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        let rollbackAppURL = installDir.appendingPathComponent(".yourOS.app.rollback-powerloss", isDirectory: true)
        try FileManager.default.createDirectory(at: rollbackAppURL, withIntermediateDirectories: true)
        try "0.1.0-healthy".write(
            to: rollbackAppURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        let snapshotURL = tempDir.appendingPathComponent("snapshots/snap-0.1.0", isDirectory: true)
        try FileManager.default.createDirectory(at: snapshotURL, withIntermediateDirectories: true)
        try "{\"accent\":\"blue\"}".write(
            to: snapshotURL.appendingPathComponent("settings.json"),
            atomically: true,
            encoding: .utf8
        )
        let liveSettings = profile.yourosHomeDirectory.appendingPathComponent("settings.json")
        try "{\"accent\":\"corrupted\"}".write(to: liveSettings, atomically: true, encoding: .utf8)

        let manager = CoordinatedUpgradeManager(
            profile: profile,
            createBackup: { _, _ in snapshotURL },
            restoreBackup: { snap, home in
                let saved = try Data(contentsOf: snap.appendingPathComponent("settings.json"))
                try saved.write(to: home.appendingPathComponent("settings.json"), options: .atomic)
            },
            stopEngine: {},
            startAndVerifyEngine: { appURL in
                let ver = try String(contentsOf: appURL.appendingPathComponent("version.txt"), encoding: .utf8)
                if ver.contains("broken") {
                    throw NSError(domain: "test", code: 9, userInfo: [NSLocalizedDescriptionKey: "Corrupt update"])
                }
            }
        )

        // Scenario A: Power lost mid-replacement (phase = replacing, liveAppURL missing).
        let replacingMarker = UpgradeRecoveryMarker(
            installedAppPath: liveAppURL.path,
            rollbackBundlePath: rollbackAppURL.path,
            snapshotDirectoryPath: snapshotURL.path,
            stagedCandidatePath: nil,
            previousVersion: "0.1.0",
            targetVersion: "0.2.0",
            phase: .replacing,
            createdAt: "2026-12-25T20:00:00Z"
        )
        try JSONEncoder().encode(replacingMarker).write(to: manager.recoveryMarkerURL, options: .atomic)

        let recoveryA = try await manager.recoverInterruptedUpgradeIfNeeded()
        if case .rolledBack(let prev, let target, _) = recoveryA {
            XCTAssertEqual(prev, "0.1.0")
            XCTAssertEqual(target, "0.2.0")
        } else {
            XCTFail("Expected rolledBack recovery for .replacing phase, got \(String(describing: recoveryA))")
        }
        XCTAssertEqual(try String(contentsOf: liveAppURL.appendingPathComponent("version.txt"), encoding: .utf8), "0.1.0-healthy")
        XCTAssertEqual(try String(contentsOf: liveSettings, encoding: .utf8), "{\"accent\":\"blue\"}")
        XCTAssertFalse(FileManager.default.fileExists(atPath: manager.recoveryMarkerURL.path))

        // Scenario B: Power lost after replacement, during .verifying with broken candidate.
        try FileManager.default.moveItem(at: liveAppURL, to: rollbackAppURL)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        try "0.2.0-broken".write(
            to: liveAppURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )
        try "{\"accent\":\"migrated-bad\"}".write(to: liveSettings, atomically: true, encoding: .utf8)

        let verifyingMarker = UpgradeRecoveryMarker(
            installedAppPath: liveAppURL.path,
            rollbackBundlePath: rollbackAppURL.path,
            snapshotDirectoryPath: snapshotURL.path,
            stagedCandidatePath: nil,
            previousVersion: "0.1.0",
            targetVersion: "0.2.0",
            phase: .verifying,
            createdAt: "2026-12-25T20:05:00Z"
        )
        try JSONEncoder().encode(verifyingMarker).write(to: manager.recoveryMarkerURL, options: .atomic)

        let recoveryB = try await manager.recoverInterruptedUpgradeIfNeeded()
        if case .rolledBack(let prev, let target, _) = recoveryB {
            XCTAssertEqual(prev, "0.1.0")
            XCTAssertEqual(target, "0.2.0")
        } else {
            XCTFail("Expected rolledBack recovery for failed .verifying phase, got \(String(describing: recoveryB))")
        }
        XCTAssertEqual(try String(contentsOf: liveAppURL.appendingPathComponent("version.txt"), encoding: .utf8), "0.1.0-healthy")
        XCTAssertEqual(try String(contentsOf: liveSettings, encoding: .utf8), "{\"accent\":\"blue\"}")
        XCTAssertFalse(FileManager.default.fileExists(atPath: manager.recoveryMarkerURL.path))
    }

    @MainActor
    func testMenuUpdateFlowDiscoversFeedUsesSingleSnapshotAndRollsBackOnFailure() async throws {
        let installDir = tempDir.appendingPathComponent("Applications", isDirectory: true)
        let stagingDir = tempDir.appendingPathComponent("Staging", isDirectory: true)
        try FileManager.default.createDirectory(at: installDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: stagingDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: profile.yourosHomeDirectory, withIntermediateDirectories: true)

        let liveAppURL = installDir.appendingPathComponent("yourOS.app", isDirectory: true)
        try FileManager.default.createDirectory(at: liveAppURL, withIntermediateDirectories: true)
        let liveVersionFile = liveAppURL.appendingPathComponent("version.txt")
        try "0.1.0-healthy".write(to: liveVersionFile, atomically: true, encoding: .utf8)

        let brokenCandidateURL = stagingDir.appendingPathComponent("yourOS-0.2.0.app", isDirectory: true)
        try FileManager.default.createDirectory(at: brokenCandidateURL, withIntermediateDirectories: true)
        try "0.2.0-broken".write(
            to: brokenCandidateURL.appendingPathComponent("version.txt"),
            atomically: true,
            encoding: .utf8
        )

        let settingsFile = profile.yourosHomeDirectory.appendingPathComponent("settings.json")
        try "{\"model\":\"claude-sonnet-5-5\"}".write(to: settingsFile, atomically: true, encoding: .utf8)

        final class MockMenuUpdateProbe: EngineProbing, @unchecked Sendable {
            var lifecycleResult: Result<LifecycleCheck, Error> = .success(
                LifecycleCheck(safe: false, requiresConfirmation: true, runningAgents: 1, pendingApprovals: 1, warning: "1 agent running and 1 approval waiting.")
            )
            func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome { .unreachable }
            func verifyChallenge(scheme: String, port: Int, nonce: String) async throws -> ChallengeVerificationResponse {
                throw EngineAPIError.transportFailed("unused")
            }
            func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary {
                throw EngineAPIError.transportFailed("unused")
            }
            func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
                try lifecycleResult.get()
            }
            func saveWorkspace(origin: URL, folderPath: String, createIfMissing: Bool) async throws -> WorkspaceSaveResult {
                throw EngineAPIError.transportFailed("unused")
            }
        }

        final class SingleSnapshotBackupRunner: PreUpdateBackupRunning, @unchecked Sendable {
            var createCalls = 0
            var restoreCalls = 0
            var onCreate: (() -> Void)?
            func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
                createCalls += 1
                onCreate?()
                let snap = yourosHome.appendingPathComponent("snapshots/single-\(createCalls)-\(appVersion)", isDirectory: true)
                try FileManager.default.createDirectory(at: snap, withIntermediateDirectories: true)
                let currentSettings = try Data(contentsOf: yourosHome.appendingPathComponent("settings.json"))
                try currentSettings.write(to: snap.appendingPathComponent("settings.json"), options: .atomic)
                return snap
            }
            func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {
                restoreCalls += 1
                let saved = try Data(contentsOf: snapshotDirectory.appendingPathComponent("settings.json"))
                try saved.write(to: yourosHome.appendingPathComponent("settings.json"), options: .atomic)
            }
        }

        let probe = MockMenuUpdateProbe()
        let backupRunner = SingleSnapshotBackupRunner()
        let coordinator = AppUpdateCoordinator(profile: profile, apiClient: probe, backupRunner: backupRunner)
        let verifiedOrigin = URL(string: "http://127.0.0.1:18765")!

        let appcastXML = """
        <?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
          <channel>
            <item>
              <title>Version 0.2.0</title>
              <sparkle:version>20</sparkle:version>
              <sparkle:shortVersionString>0.2.0</sparkle:shortVersionString>
              <enclosure url="https://getyouros.com/downloads/yourOS-0.2.0.dmg" length="1024" type="application/octet-stream" />
            </item>
          </channel>
        </rss>
        """

        // 1. Busy agent + pending approval -> defers, zero backups, zero restarts.
        var engineStopCalls = 0
        await coordinator.checkForUpdatesAndInstall(
            currentVersion: "0.1.0",
            verifiedOrigin: verifiedOrigin,
            installedAppURL: liveAppURL,
            fetchFeedXML: { appcastXML },
            stageCandidateBundle: { _ in brokenCandidateURL },
            stopEngine: { engineStopCalls += 1 },
            startAndVerifyEngine: { _ in }
        )
        if case .deferredForActiveWork(let ver, let reason) = coordinator.state {
            XCTAssertEqual(ver, "0.2.0")
            XCTAssertTrue(reason.contains("1 agent running"))
        } else {
            XCTFail("Expected deferredForActiveWork, got \(coordinator.state)")
        }
        XCTAssertEqual(backupRunner.createCalls, 0)
        XCTAssertEqual(engineStopCalls, 0)

        // 2. Idle engine -> downloads/stages candidate first, stops engine, takes ONE verified snapshot AFTER stop,
        //    applies broken candidate, and rolls back app + data.
        var menuOrder: [String] = []
        backupRunner.onCreate = { menuOrder.append("backup") }
        probe.lifecycleResult = .success(
            LifecycleCheck(safe: true, requiresConfirmation: false, runningAgents: 0, pendingApprovals: 0, warning: nil)
        )
        await coordinator.checkForUpdatesAndInstall(
            currentVersion: "0.1.0",
            verifiedOrigin: verifiedOrigin,
            installedAppURL: liveAppURL,
            fetchFeedXML: { appcastXML },
            stageCandidateBundle: { _ in
                menuOrder.append("stageCandidate")
                return brokenCandidateURL
            },
            stopEngine: {
                engineStopCalls += 1
                menuOrder.append("stopEngine")
            },
            startAndVerifyEngine: { appURL in
                let ver = try String(contentsOf: appURL.appendingPathComponent("version.txt"), encoding: .utf8)
                if ver.contains("broken") {
                    // Simulate failed candidate corrupting settings before failing health check.
                    try "{\"model\":\"corrupted\"}".write(to: settingsFile, atomically: true, encoding: .utf8)
                    throw NSError(domain: "test.menu", code: 500, userInfo: [NSLocalizedDescriptionKey: "Engine auth failed"])
                }
            }
        )

        XCTAssertEqual(Array(menuOrder.prefix(3)), ["stageCandidate", "stopEngine", "backup"])
        XCTAssertEqual(backupRunner.createCalls, 1, "One verified snapshot must serve the entire update transaction")
        XCTAssertEqual(backupRunner.restoreCalls, 1)
        if case .rolledBackAfterFailure(let reason) = coordinator.state {
            XCTAssertTrue(reason.contains("Engine auth failed"))
        } else {
            XCTFail("Expected rolledBackAfterFailure, got \(coordinator.state)")
        }
        XCTAssertEqual(try String(contentsOf: liveVersionFile, encoding: .utf8), "0.1.0-healthy")
        XCTAssertEqual(try String(contentsOf: settingsFile, encoding: .utf8), "{\"model\":\"claude-sonnet-5-5\"}")
    }

    @MainActor
    func testRollbackFailedUpgradeStopsEngineBeforeRestoringAndRefusesIfStopFails() async throws {
        let tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-rollback-stop-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let yourosHome = tempDir.appendingPathComponent("youros-home", isDirectory: true)
        try FileManager.default.createDirectory(at: yourosHome, withIntermediateDirectories: true)
        let profile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop.dev",
            environment: [
                "YOUROS_HOME": yourosHome.path,
                "YOUROS_DEV_APP_SUPPORT_DIR": tempDir.appendingPathComponent("app-support").path,
                "YOUROS_DEV_LAUNCH_AGENTS_DIR": tempDir.appendingPathComponent("launch-agents").path,
            ],
            homeDirectory: tempDir
        )

        final class OrderTrackingBackupRunner: PreUpdateBackupRunning, @unchecked Sendable {
            var onRestore: (() -> Void)?
            var restoreCalls = 0
            func createPreUpdateBackup(appVersion: String, yourosHome: URL) async throws -> URL {
                yourosHome.appendingPathComponent("backups/snap")
            }
            func restorePreUpdateBackup(snapshotDirectory: URL, yourosHome: URL) async throws {
                restoreCalls += 1
                onRestore?()
            }
        }

        final class DummyProbe: EngineProbing, @unchecked Sendable {
            func probeIdentity(preferredScheme: String?) async -> PortProbeOutcome { .unreachable }
            func verifyChallenge(scheme: String, port: Int, nonce: String) async throws -> ChallengeVerificationResponse {
                throw EngineAPIError.transportFailed("unused")
            }
            func fetchMenubarSummary(origin: URL) async throws -> MenubarSummary {
                throw EngineAPIError.transportFailed("unused")
            }
            func fetchLifecycleCheck(origin: URL) async throws -> LifecycleCheck {
                LifecycleCheck(safe: true, requiresConfirmation: false, runningAgents: 0, pendingApprovals: 0, warning: nil)
            }
            func saveWorkspace(origin: URL, folderPath: String, createIfMissing: Bool) async throws -> WorkspaceSaveResult {
                throw EngineAPIError.transportFailed("unused")
            }
        }

        let snapshotDir = yourosHome.appendingPathComponent("backups/snap-1", isDirectory: true)
        let backupRunner = OrderTrackingBackupRunner()
        let coordinator = AppUpdateCoordinator(
            profile: profile,
            apiClient: DummyProbe(),
            backupRunner: backupRunner
        )

        // 1. Happy rollback: stopEngine MUST run before restorePreUpdateBackup.
        var order: [String] = []
        backupRunner.onRestore = { order.append("restoreBackup") }
        await coordinator.rollbackFailedUpgrade(
            snapshotDirectory: snapshotDir,
            failureReason: "Post-update health check failed",
            stopEngine: {
                order.append("stopEngine")
            }
        )
        XCTAssertEqual(order, ["stopEngine", "restoreBackup"])
        XCTAssertEqual(backupRunner.restoreCalls, 1)
        if case .rolledBackAfterFailure(let reason) = coordinator.state {
            XCTAssertTrue(reason.contains("Post-update health check failed"))
        } else {
            XCTFail("Expected rolledBackAfterFailure, got \(coordinator.state)")
        }

        // 2. If stopping the engine fails, rollback MUST NOT restore files while engine is still running.
        await coordinator.rollbackFailedUpgrade(
            snapshotDirectory: snapshotDir,
            failureReason: "Startup crashed",
            stopEngine: {
                throw NSError(domain: "test.stop", code: 1, userInfo: [NSLocalizedDescriptionKey: "launchd refused stop"])
            }
        )
        XCTAssertEqual(backupRunner.restoreCalls, 1, "Restore must not run if stopEngine fails")
        if case .failed(let reason) = coordinator.state {
            XCTAssertTrue(reason.contains("launchd refused stop"))
        } else {
            XCTFail("Expected failed state when stopEngine fails, got \(coordinator.state)")
        }
    }
}
