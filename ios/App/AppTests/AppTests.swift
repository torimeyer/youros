import XCTest
import Security
@testable import App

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
        XCTAssertEqual(deviceCheck.pluginMethods.map(\.name), ["generateToken"])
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
        XCTAssertEqual(info["CFBundleVersion"] as? String, "1")
        XCTAssertEqual(info["ITSAppUsesNonExemptEncryption"] as? Bool, false)
        XCTAssertNotNil(info["NSCameraUsageDescription"] as? String)
        XCTAssertNotNil(info["NSPhotoLibraryUsageDescription"] as? String)

        // v1 deliberately omits custom URL schemes (hijack risk) and local Wi-Fi networking.
        XCTAssertNil(info["CFBundleURLTypes"])
        XCTAssertNil(info["NSAllowsLocalNetworking"])
        XCTAssertNil(info["NSLocalNetworkUsageDescription"])

        // Privacy manifest must be bundled inside App.app.
        XCTAssertNotNil(Bundle.main.url(forResource: "PrivacyInfo", withExtension: "xcprivacy"))
    }
}
