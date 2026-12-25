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

        // Verify bootstrap JS never exposes token on window, document, localStorage, or sessionStorage.
        let jsSource = try gate.makeBootstrapUserScriptSource()
        XCTAssertTrue(jsSource.hasPrefix("(function()"))
        XCTAssertTrue(jsSource.contains("const bridgeToken = \"\(token)\";"))
        XCTAssertFalse(jsSource.contains("localStorage"))
        XCTAssertFalse(jsSource.contains("sessionStorage"))
        XCTAssertFalse(jsSource.contains("window.bridgeToken"))
        XCTAssertFalse(jsSource.contains("window.token"))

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
            string: "youros://capture?text=\(hugeText)&url=https%3A%2F%2Fexample.com%2Fspec&autosubmit=1&submit=true"
        )!
        let captureLink = try NavigationContract.validate(url: captureURL)
        XCTAssertEqual(captureLink.route, .quickCapture)
        XCTAssertEqual(captureLink.frontendPath, "/tasks?new=1")
        XCTAssertEqual(captureLink.clampedText?.count, 2000)
        XCTAssertEqual(captureLink.attachedURL, URL(string: "https://example.com/spec"))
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
                actionURL: "javascript:alert(1)"
            ),
            .openWorkspace
        )
    }
}
