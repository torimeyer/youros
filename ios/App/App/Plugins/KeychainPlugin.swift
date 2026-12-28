import Foundation
import Security
import Capacitor

enum KeychainStoreError: LocalizedError, Equatable {
    case invalidEncoding
    case unexpectedStatus(operation: String, status: OSStatus)

    var statusCode: OSStatus? {
        switch self {
        case .invalidEncoding:
            return nil
        case .unexpectedStatus(_, let status):
            return status
        }
    }

    var errorDescription: String? {
        switch self {
        case .invalidEncoding:
            return "Failed to encode or decode Keychain value as UTF-8."
        case .unexpectedStatus(let operation, let status):
            return "Keychain \(operation) failed (OSStatus \(status))."
        }
    }
}

/// Thin wrapper around iOS Security Keychain APIs using WhenUnlockedThisDeviceOnly
/// so paired Mac session credentials are never readable while the device is locked
/// and never leave the device in backups.
struct KeychainStore {
    let service: String

    init(service: String = "com.getyouros.companion.auth") {
        self.service = service
    }

    func get(key: String) throws -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
            kSecReturnData as String: kCFBooleanTrue as Any,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]

        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)

        if status == errSecItemNotFound {
            return nil
        }
        guard status == errSecSuccess else {
            throw KeychainStoreError.unexpectedStatus(operation: "read", status: status)
        }
        guard let data = item as? Data, let value = String(data: data, encoding: .utf8) else {
            throw KeychainStoreError.invalidEncoding
        }
        return value
    }

    func set(key: String, value: String) throws {
        guard let data = value.data(using: .utf8) else {
            throw KeychainStoreError.invalidEncoding
        }

        let addQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key,
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        ]

        let addStatus = SecItemAdd(addQuery as CFDictionary, nil)
        if addStatus == errSecSuccess {
            return
        }

        if addStatus == errSecDuplicateItem {
            let matchQuery: [String: Any] = [
                kSecClass as String: kSecClassGenericPassword,
                kSecAttrService as String: service,
                kSecAttrAccount as String: key
            ]
            let updateAttributes: [String: Any] = [
                kSecValueData as String: data,
                kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly
            ]
            let updateStatus = SecItemUpdate(matchQuery as CFDictionary, updateAttributes as CFDictionary)
            guard updateStatus == errSecSuccess else {
                throw KeychainStoreError.unexpectedStatus(operation: "update", status: updateStatus)
            }
            return
        }

        throw KeychainStoreError.unexpectedStatus(operation: "write", status: addStatus)
    }

    static func validateDeleteStatus(_ status: OSStatus) throws {
        if status == errSecSuccess || status == errSecItemNotFound {
            return
        }
        throw KeychainStoreError.unexpectedStatus(operation: "delete", status: status)
    }

    func delete(key: String) throws {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: key
        ]

        let status = SecItemDelete(query as CFDictionary)
        try Self.validateDeleteStatus(status)
    }
}

@objc(KeychainPlugin)
public class KeychainPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "KeychainPlugin"
    public let jsName = "Keychain"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "get", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "set", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "delete", returnType: CAPPluginReturnPromise)
    ]

    private let store = KeychainStore(service: "com.getyouros.companion.auth")

    @objc func get(_ call: CAPPluginCall) {
        guard let key = call.getString("key"), !key.isEmpty else {
            call.reject("Missing required 'key' parameter.", "INVALID_ARGUMENT")
            return
        }

        do {
            if let value = try store.get(key: key) {
                call.resolve(["value": value])
            } else {
                call.resolve(["value": NSNull()])
            }
        } catch let error as KeychainStoreError {
            let code = error.statusCode.map(String.init) ?? "KEYCHAIN_ERROR"
            call.reject(error.localizedDescription, code, error)
        } catch {
            call.reject(error.localizedDescription, "KEYCHAIN_ERROR", error)
        }
    }

    @objc func set(_ call: CAPPluginCall) {
        guard let key = call.getString("key"), !key.isEmpty else {
            call.reject("Missing required 'key' parameter.", "INVALID_ARGUMENT")
            return
        }
        guard let value = call.getString("value") else {
            call.reject("Missing required 'value' parameter.", "INVALID_ARGUMENT")
            return
        }

        do {
            try store.set(key: key, value: value)
            call.resolve()
        } catch let error as KeychainStoreError {
            let code = error.statusCode.map(String.init) ?? "KEYCHAIN_ERROR"
            call.reject(error.localizedDescription, code, error)
        } catch {
            call.reject(error.localizedDescription, "KEYCHAIN_ERROR", error)
        }
    }

    @objc func delete(_ call: CAPPluginCall) {
        guard let key = call.getString("key"), !key.isEmpty else {
            call.reject("Missing required 'key' parameter.", "INVALID_ARGUMENT")
            return
        }

        do {
            try store.delete(key: key)
            call.resolve()
        } catch let error as KeychainStoreError {
            let code = error.statusCode.map(String.init) ?? "KEYCHAIN_ERROR"
            call.reject(error.localizedDescription, code, error)
        } catch {
            call.reject(error.localizedDescription, "KEYCHAIN_ERROR", error)
        }
    }
}
