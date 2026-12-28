import Foundation
import XCTest
@testable import YourOSCore

final class RuntimeProfileAndModelsTests: XCTestCase {
    private var tempRoot: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempRoot = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-profile-tests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempRoot, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let tempRoot, FileManager.default.fileExists(atPath: tempRoot.path) {
            try? FileManager.default.removeItem(at: tempRoot)
        }
        try super.tearDownWithError()
    }

    func testReleaseBundleResolvesReleaseProfileWhenNoDevFlagsAreSet() {
        let fakeHome = tempRoot.appendingPathComponent("fake-user-home", isDirectory: true)
        let profile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop",
            environment: [:],
            homeDirectory: fakeHome
        )

        XCTAssertEqual(profile.mode, .release)
        XCTAssertEqual(profile.bundleIdentifier, "com.getyouros.desktop")
        XCTAssertEqual(profile.host, "127.0.0.1")
        XCTAssertEqual(profile.port, 8000)
        XCTAssertEqual(profile.defaultScheme, "http")
        XCTAssertEqual(profile.yourosHomeDirectory.path, fakeHome.appendingPathComponent(".youros").path)
        XCTAssertNil(profile.defaultWorkspaceDirectory)
        XCTAssertEqual(
            profile.appSupportDirectory.path,
            fakeHome.appendingPathComponent("Library/Application Support/yourOS").path
        )
        XCTAssertEqual(
            profile.launchAgentsDirectory.path,
            fakeHome.appendingPathComponent("Library/LaunchAgents").path
        )
        XCTAssertEqual(profile.backendLabel, "com.youros.backend")
        XCTAssertEqual(profile.watchdogLabel, "com.youros.watchdog")
        XCTAssertFalse(profile.disableExternalDispatch)
        XCTAssertNil(profile.webDataStoreIdentifier)
        XCTAssertEqual(profile.originURL().absoluteString, "http://127.0.0.1:8000")
        XCTAssertEqual(profile.originURL(scheme: "https").absoluteString, "https://127.0.0.1:8000")
        XCTAssertNoThrow(try profile.validateTargetLabel("com.youros.backend"))
        XCTAssertNoThrow(try profile.validateTargetLabel("com.youros.watchdog"))
    }

    func testReleaseSignedBundleForcedIntoDevelopmentViaRuntimeEnvironment() {
        let fakeHome = tempRoot.appendingPathComponent("fake-user-home", isDirectory: true)
        let profile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop",
            environment: ["YOUROS_RUNTIME_PROFILE": "development"],
            homeDirectory: fakeHome
        )

        XCTAssertEqual(profile.mode, .development)
        XCTAssertEqual(profile.bundleIdentifier, "com.getyouros.desktop.dev")
        XCTAssertEqual(profile.port, 18765)
        XCTAssertEqual(
            profile.yourosHomeDirectory.path,
            fakeHome.appendingPathComponent("Library/Application Support/yourOS-Dev/youros-home").path
        )
        XCTAssertEqual(
            profile.defaultWorkspaceDirectory?.path,
            fakeHome.appendingPathComponent("Library/Application Support/yourOS-Dev/workspace").path
        )
        XCTAssertEqual(
            profile.appSupportDirectory.path,
            fakeHome.appendingPathComponent("Library/Application Support/yourOS-Dev").path
        )
        XCTAssertEqual(profile.backendLabel, "com.youros.dev.backend")
        XCTAssertEqual(profile.watchdogLabel, "com.youros.dev.watchdog")
        XCTAssertTrue(profile.disableExternalDispatch)
        XCTAssertEqual(profile.webDataStoreIdentifier, RuntimeProfile.developmentWebDataStoreUUID)
    }

    func testDevelopmentModeHonorsSafeOverridesAndRefusesPort8000AndLiveHome() {
        let fakeHome = tempRoot.appendingPathComponent("fake-user-home", isDirectory: true)
        let customHome = tempRoot.appendingPathComponent("custom-dev-home", isDirectory: true)

        let customProfile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop.dev",
            environment: [
                "YOUROS_DEV_PORT": "19444",
                "YOUROS_HOME": customHome.path,
            ],
            homeDirectory: fakeHome
        )
        XCTAssertEqual(customProfile.mode, .development)
        XCTAssertEqual(customProfile.port, 19444)
        XCTAssertEqual(customProfile.yourosHomeDirectory.path, customHome.standardizedFileURL.path)

        let refusedProdProfile = RuntimeProfile.resolve(
            bundleIdentifier: "com.getyouros.desktop",
            environment: [
                "YOUROS_DEV_MODE": "1",
                "YOUROS_DEV_PORT": "8000",
                "YOUROS_HOME": "~/.youros",
            ],
            homeDirectory: fakeHome
        )
        XCTAssertEqual(refusedProdProfile.mode, .development)
        XCTAssertEqual(refusedProdProfile.port, 18765)
        XCTAssertNotEqual(
            refusedProdProfile.yourosHomeDirectory.path,
            fakeHome.appendingPathComponent(".youros").standardizedFileURL.path
        )
    }

    func testDevelopmentValidateTargetLabelRejectsProductionLabelsAndPort8000() {
        let fakeHome = tempRoot.appendingPathComponent("fake-user-home", isDirectory: true)
        let devProfile = RuntimeProfile.resolve(
            bundleIdentifier: nil,
            environment: [:],
            homeDirectory: fakeHome
        )

        XCTAssertEqual(devProfile.mode, .development)
        XCTAssertNoThrow(try devProfile.validateTargetLabel("com.youros.dev.backend"))
        XCTAssertNoThrow(try devProfile.validateTargetLabel("com.youros.dev.watchdog"))

        XCTAssertThrowsError(try devProfile.validateTargetLabel("com.youros.backend")) { error in
            XCTAssertEqual(
                error as? RuntimeIsolationError,
                .forbiddenProductionTarget("com.youros.backend")
            )
        }
        XCTAssertThrowsError(try devProfile.validateTargetLabel("com.youros.watchdog")) { error in
            XCTAssertEqual(
                error as? RuntimeIsolationError,
                .forbiddenProductionTarget("com.youros.watchdog")
            )
        }

        let misconfiguredPortProfile = RuntimeProfile(
            mode: .development,
            bundleIdentifier: "com.getyouros.desktop.dev",
            port: 8000,
            yourosHomeDirectory: tempRoot.appendingPathComponent("dev-home"),
            defaultWorkspaceDirectory: tempRoot.appendingPathComponent("dev-ws"),
            appSupportDirectory: tempRoot.appendingPathComponent("dev-support"),
            launchAgentsDirectory: tempRoot.appendingPathComponent("dev-agents"),
            backendLabel: "com.youros.dev.backend",
            watchdogLabel: "com.youros.dev.watchdog",
            disableExternalDispatch: true,
            webDataStoreIdentifier: RuntimeProfile.developmentWebDataStoreUUID
        )
        XCTAssertThrowsError(try misconfiguredPortProfile.validateTargetLabel("com.youros.dev.backend")) { error in
            XCTAssertEqual(
                error as? RuntimeIsolationError,
                .forbiddenProductionTarget("com.youros.dev.backend")
            )
        }
    }

    func testEngineModelsDecodeSnakeCaseBackendPayloadsCleanly() throws {
        let identityJSON = """
        {
            "service": "youros-engine",
            "install_method": "mac_app",
            "version": "0.4.2",
            "api_schema_version": 1,
            "executable_path": "/Applications/yourOS.app/Contents/Resources/runtime/python/bin/python3.13",
            "bundle_path": "/Applications/yourOS.app",
            "protocol": "https",
            "port": 18765,
            "pid": 4242,
            "instance_id": "2c8d3072-77f1-4a76-9f63-112233445566",
            "started_at": "2026-12-25T18:00:00Z",
            "uptime_seconds": 19.75,
            "owner_record_present": true
        }
        """
        let identity = try JSONDecoder().decode(EngineIdentity.self, from: Data(identityJSON.utf8))
        XCTAssertEqual(identity.service, "youros-engine")
        XCTAssertEqual(identity.installMethod, "mac_app")
        XCTAssertEqual(identity.version, "0.4.2")
        XCTAssertEqual(identity.apiSchemaVersion, 1)
        XCTAssertEqual(identity.protocolScheme, "https")
        XCTAssertEqual(identity.port, 18765)
        XCTAssertEqual(identity.pid, 4242)
        XCTAssertEqual(identity.instanceId, "2c8d3072-77f1-4a76-9f63-112233445566")
        XCTAssertEqual(identity.uptimeSeconds, 19.75)
        XCTAssertTrue(identity.ownerRecordPresent)

        let challengeJSON = """
        {
            "service": "youros-engine",
            "instance_id": "2c8d3072-77f1-4a76-9f63-112233445566",
            "pid": 4242,
            "port": 18765,
            "protocol": "http",
            "api_schema_version": 1,
            "hmac_sha256": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
        }
        """
        let challenge = try JSONDecoder().decode(
            ChallengeVerificationResponse.self,
            from: Data(challengeJSON.utf8)
        )
        XCTAssertEqual(challenge.protocolScheme, "http")
        XCTAssertEqual(challenge.hmacSha256.count, 64)

        let adoptJSON = """
        {
            "status": "migration_recommended",
            "can_adopt": false,
            "reversible_migration_available": true,
            "protocol_mismatch": true,
            "recommended_action": "switch_to_mac_app",
            "recommended_protocol": "https",
            "reason": "Terminal HTTPS engine detected.",
            "summary": "Terminal HTTPS engine detected."
        }
        """
        let decision = try JSONDecoder().decode(AdoptCheckDecision.self, from: Data(adoptJSON.utf8))
        XCTAssertEqual(decision.status, "migration_recommended")
        XCTAssertFalse(decision.canAdopt)
        XCTAssertTrue(decision.reversibleMigrationAvailable)
        XCTAssertTrue(decision.protocolMismatch)
        XCTAssertEqual(decision.recommendedProtocol, "https")

        let menubarJSON = """
        {
            "engine_status": "running",
            "running_agents": 2,
            "pending_approvals": 1,
            "tasks_completed_today": 7,
            "badge_count": 1,
            "badge_kind": "approval",
            "summary_line": "2 agents running, 1 approval waiting",
            "checked_at": "2026-12-25T18:05:00Z"
        }
        """
        let summary = try JSONDecoder().decode(MenubarSummary.self, from: Data(menubarJSON.utf8))
        XCTAssertEqual(summary.runningAgents, 2)
        XCTAssertEqual(summary.pendingApprovals, 1)
        XCTAssertEqual(summary.tasksCompletedToday, 7)
        XCTAssertEqual(summary.badgeKind, "approval")

        let lifecycleJSON = """
        {
            "safe": false,
            "requires_confirmation": true,
            "running_agents": 1,
            "pending_approvals": 0,
            "warning": "1 agent is still running."
        }
        """
        let lifecycle = try JSONDecoder().decode(LifecycleCheck.self, from: Data(lifecycleJSON.utf8))
        XCTAssertFalse(lifecycle.safe)
        XCTAssertTrue(lifecycle.requiresConfirmation)
        XCTAssertEqual(lifecycle.runningAgents, 1)

        let workspaceJSON = """
        {
            "configured": true,
            "needs_folder_choice": false,
            "workspace_root": "/Users/example/Projects",
            "created": true,
            "source": "settings"
        }
        """
        let workspace = try JSONDecoder().decode(WorkspaceSaveResult.self, from: Data(workspaceJSON.utf8))
        XCTAssertTrue(workspace.configured)
        XCTAssertFalse(workspace.needsFolderChoice)
        XCTAssertEqual(workspace.workspaceRoot, "/Users/example/Projects")
        XCTAssertTrue(workspace.created)

        XCTAssertEqual(SemanticVersion.compare("0.2.0", "0.1.9"), .orderedDescending)
        XCTAssertEqual(SemanticVersion.compare("v1.0.0", "1.0.0"), .orderedSame)
        XCTAssertEqual(SemanticVersion.compare("0.1.0", "0.2.0"), .orderedAscending)
    }
}
