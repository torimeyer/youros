import XCTest
import Security
import UIKit
import Capacitor
@testable import App

private struct StubDeviceCheckProvider: DeviceCheckTokenProviding {
    let isSupported: Bool
    let result: Result<DeviceCheckResult, Error>

    func generateToken(completion: @escaping (Result<DeviceCheckResult, Error>) -> Void) {
        completion(result)
    }
}

final class AppTests: XCTestCase {
    private var testService: String!
    private var store: KeychainStore!

    override func setUp() {
        super.setUp()
        testService = "com.getyouros.companion.tests.\(UUID().uuidString)"
        store = KeychainStore(service: testService)
    }

    override func tearDown() {
        let cleanupQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: testService as Any
        ]
        SecItemDelete(cleanupQuery as CFDictionary)
        store = nil
        testService = nil
        super.tearDown()
    }

    func testKeychainGetMissingKeyReturnsNil() throws {
        let value = try store.get(key: "nonexistent-key")
        XCTAssertNil(value)
    }

    func testKeychainSetAndGetRoundTrip() throws {
        let token = "yos_session_token_abc123_unicode_\u{1F512}"
        try store.set(key: "session_token", value: token)

        let retrieved = try store.get(key: "session_token")
        XCTAssertEqual(retrieved, token)
    }

    func testKeychainSetOverwritesExistingItemViaUpdate() throws {
        try store.set(key: "session_token", value: "first-token")
        try store.set(key: "session_token", value: "second-token")

        let retrieved = try store.get(key: "session_token")
        XCTAssertEqual(retrieved, "second-token")
    }

    func testKeychainDeleteRemovesItemAndIsIdempotent() throws {
        try store.set(key: "session_token", value: "ephemeral-token")
        XCTAssertEqual(try store.get(key: "session_token"), "ephemeral-token")

        try store.delete(key: "session_token")
        XCTAssertNil(try store.get(key: "session_token"))

        // Deleting a missing key must succeed without throwing.
        XCTAssertNoThrow(try store.delete(key: "session_token"))
    }

    func testKeychainServiceIsolationBetweenStores() throws {
        let otherStore = KeychainStore(service: "\(testService!).other")
        defer {
            try? otherStore.delete(key: "shared_key")
        }

        try store.set(key: "shared_key", value: "value-a")
        try otherStore.set(key: "shared_key", value: "value-b")

        XCTAssertEqual(try store.get(key: "shared_key"), "value-a")
        XCTAssertEqual(try otherStore.get(key: "shared_key"), "value-b")
    }

    func testKeychainItemUsesWhenUnlockedThisDeviceOnlyAccessibility() throws {
        try store.set(key: "accessibility_check", value: "secret")

        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: testService as Any,
            kSecAttrAccount as String: "accessibility_check",
            kSecReturnAttributes as String: kCFBooleanTrue as Any,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]

        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        XCTAssertEqual(status, errSecSuccess)

        let attributes = item as? [String: Any]
        let accessible = attributes?[kSecAttrAccessible as String] as? String
        XCTAssertEqual(accessible, kSecAttrAccessibleWhenUnlockedThisDeviceOnly as String)
    }

    func testPluginBridgeMetadataContracts() {
        let keychain = KeychainPlugin()
        XCTAssertEqual(keychain.identifier, "KeychainPlugin")
        XCTAssertEqual(keychain.jsName, "Keychain")
        XCTAssertEqual(Set(keychain.pluginMethods.map(\.name)), Set(["get", "set", "delete"]))

        let qrScanner = QrScannerPlugin()
        XCTAssertEqual(qrScanner.identifier, "QrScannerPlugin")
        XCTAssertEqual(qrScanner.jsName, "QrScanner")
        XCTAssertEqual(qrScanner.pluginMethods.map(\.name), ["scan"])

        let deviceCheck = DeviceCheckPlugin()
        XCTAssertEqual(deviceCheck.identifier, "DeviceCheckPlugin")
        XCTAssertEqual(deviceCheck.jsName, "DeviceCheck")
        XCTAssertEqual(Set(deviceCheck.pluginMethods.map(\.name)), Set(["generateToken", "getEnvironment"]))
    }

    func testKeychainDeleteStatusValidationRejectsUnexpectedErrors() {
        XCTAssertNoThrow(try KeychainStore.validateDeleteStatus(errSecSuccess))
        XCTAssertNoThrow(try KeychainStore.validateDeleteStatus(errSecItemNotFound))

        XCTAssertThrowsError(try KeychainStore.validateDeleteStatus(errSecInteractionNotAllowed)) { error in
            XCTAssertEqual(
                error as? KeychainStoreError,
                .unexpectedStatus(operation: "delete", status: errSecInteractionNotAllowed)
            )
        }
    }

    func testDeviceCheckEnvironmentReturnsSandboxInDebug() {
        #if DEBUG
        let expectedEnvironment = "sandbox"
        #else
        let expectedEnvironment = "production"
        #endif

        XCTAssertEqual(DeviceCheckPlugin.currentApnsEnvironment(), expectedEnvironment)

        let plugin = DeviceCheckPlugin()
        let resolved = expectation(description: "getEnvironment resolves")
        var resolvedEnvironment: String?

        let call = CAPPluginCall(
            callbackId: "env-check",
            methodName: "getEnvironment",
            options: [:],
            success: { result, _ in
                resolvedEnvironment = result?.data?["environment"] as? String
                resolved.fulfill()
            },
            error: { error in
                XCTFail("Expected getEnvironment to resolve, got error: \(String(describing: error))")
                resolved.fulfill()
            }
        )

        plugin.getEnvironment(call!)
        wait(for: [resolved], timeout: 5.0)
        XCTAssertEqual(resolvedEnvironment, expectedEnvironment)
    }

    func testDeviceCheckGenerateTokenIncludesApnsEnvironment() {
        let expectedEnvironment = DeviceCheckPlugin.currentApnsEnvironment()
        let stub = StubDeviceCheckProvider(
            isSupported: true,
            result: .success(DeviceCheckResult(token: "base64-token", supported: true))
        )
        let plugin = DeviceCheckPlugin(provider: stub)
        let resolved = expectation(description: "generateToken resolves with environment")
        var payload: [String: Any]?

        let call = CAPPluginCall(
            callbackId: "token-check",
            methodName: "generateToken",
            options: [:],
            success: { result, _ in
                payload = result?.data
                resolved.fulfill()
            },
            error: { error in
                XCTFail("Expected generateToken to resolve, got error: \(String(describing: error))")
                resolved.fulfill()
            }
        )

        plugin.generateToken(call!)
        wait(for: [resolved], timeout: 5.0)
        XCTAssertEqual(payload?["token"] as? String, "base64-token")
        XCTAssertEqual(payload?["supported"] as? Bool, true)
        XCTAssertEqual(payload?["environment"] as? String, expectedEnvironment)

        let unsupportedStub = StubDeviceCheckProvider(
            isSupported: false,
            result: .success(DeviceCheckResult(token: nil, supported: false))
        )
        let unsupportedPlugin = DeviceCheckPlugin(provider: unsupportedStub)
        let unsupportedResolved = expectation(description: "unsupported generateToken resolves with environment")
        var unsupportedPayload: [String: Any]?

        let unsupportedCall = CAPPluginCall(
            callbackId: "token-unsupported-check",
            methodName: "generateToken",
            options: [:],
            success: { result, _ in
                unsupportedPayload = result?.data
                unsupportedResolved.fulfill()
            },
            error: { error in
                XCTFail("Expected unsupported generateToken to resolve, got error: \(String(describing: error))")
                unsupportedResolved.fulfill()
            }
        )

        unsupportedPlugin.generateToken(unsupportedCall!)
        wait(for: [unsupportedResolved], timeout: 5.0)
        XCTAssertTrue(unsupportedPayload?["token"] is NSNull)
        XCTAssertEqual(unsupportedPayload?["supported"] as? Bool, false)
        XCTAssertEqual(unsupportedPayload?["environment"] as? String, expectedEnvironment)
    }

    func testQrScannerOverlayAdaptsToPortraitAndShortLandscape() {
        let portraitVC = QrScannerViewController()
        portraitVC.loadViewIfNeeded()
        portraitVC.view.frame = CGRect(x: 0, y: 0, width: 390, height: 844)
        portraitVC.additionalSafeAreaInsets = UIEdgeInsets(top: 59, left: 0, bottom: 34, right: 0)
        portraitVC.view.setNeedsLayout()
        portraitVC.view.layoutIfNeeded()

        XCTAssertEqual(portraitVC.reticleView.frame.width, 240, accuracy: 0.5)
        XCTAssertEqual(portraitVC.reticleView.frame.height, 240, accuracy: 0.5)
        XCTAssertLessThanOrEqual(
            portraitVC.instructionLabel.frame.maxY,
            portraitVC.view.safeAreaLayoutGuide.layoutFrame.maxY - 12 + 0.5
        )

        let landscapeVC = QrScannerViewController()
        landscapeVC.loadViewIfNeeded()
        landscapeVC.view.frame = CGRect(x: 0, y: 0, width: 844, height: 390)
        landscapeVC.additionalSafeAreaInsets = UIEdgeInsets(top: 0, left: 47, bottom: 21, right: 47)
        landscapeVC.view.setNeedsLayout()
        landscapeVC.view.layoutIfNeeded()

        let landscapeSafeFrame = landscapeVC.view.safeAreaLayoutGuide.layoutFrame
        XCTAssertEqual(landscapeVC.reticleView.frame.width, landscapeVC.reticleView.frame.height, accuracy: 0.5)
        XCTAssertLessThanOrEqual(landscapeVC.reticleView.frame.width, 240 + 0.5)
        XCTAssertLessThanOrEqual(landscapeVC.reticleView.frame.height, landscapeSafeFrame.height * 0.48 + 0.5)
        XCTAssertGreaterThan(landscapeVC.reticleView.frame.height, 100)
        XCTAssertGreaterThanOrEqual(landscapeVC.reticleView.frame.minY, landscapeSafeFrame.minY + 12 - 0.5)
        XCTAssertLessThanOrEqual(landscapeVC.instructionLabel.frame.maxY, landscapeSafeFrame.maxY - 12 + 0.5)
    }

    func testDeviceCheckOnSimulatorReturnsUnsupportedCleanly() {
        let provider = LiveDeviceCheckProvider()
        let expectation = expectation(description: "DeviceCheck completion")

        provider.generateToken { result in
            switch result {
            case .success(let value):
                #if targetEnvironment(simulator)
                XCTAssertFalse(value.supported)
                XCTAssertNil(value.token)
                #else
                XCTAssertTrue(value.supported)
                XCTAssertNotNil(value.token)
                #endif
            case .failure(let error):
                XCTFail("Expected clean unsupported fallback on simulator, got error: \(error)")
            }
            expectation.fulfill()
        }

        wait(for: [expectation], timeout: 5.0)
    }

    func testAppBundleMetadataAndPrivacyHygiene() {
        let info = Bundle.main.infoDictionary ?? [:]
        XCTAssertEqual(info["CFBundleIdentifier"] as? String, "com.getyouros.companion")
        XCTAssertEqual(info["CFBundleDisplayName"] as? String, "yourOS")
        XCTAssertEqual(info["CFBundleShortVersionString"] as? String, "1.0.0")
        XCTAssertEqual(info["CFBundleVersion"] as? String, "5")
        XCTAssertEqual(info["MinimumOSVersion"] as? String, "16.4")
        XCTAssertEqual(info["ITSAppUsesNonExemptEncryption"] as? Bool, false)
        XCTAssertNotNil(info["NSCameraUsageDescription"] as? String)
        XCTAssertNotNil(info["NSPhotoLibraryUsageDescription"] as? String)

        // v1 deliberately omits custom URL schemes (hijack risk) and arbitrary local HTTP.
        // Local network usage description is declared for home Wi-Fi Wake-on-LAN packets.
        XCTAssertNil(info["CFBundleURLTypes"])
        XCTAssertNil(info["NSAllowsLocalNetworking"])
        XCTAssertNotNil(info["NSLocalNetworkUsageDescription"] as? String)

        // Privacy manifest must be bundled inside App.app.
        XCTAssertNotNil(Bundle.main.url(forResource: "PrivacyInfo", withExtension: "xcprivacy"))
    }
}
