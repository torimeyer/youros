import CryptoKit
import Darwin
import Foundation
import Security

public enum EngineAuthenticationError: Error, LocalizedError, Sendable, Equatable {
    case missingAuthSecret(String)
    case emptyAuthSecret
    case randomGenerationFailed(Int32)
    case unverifiedService(String)
    case instanceMismatch(expected: String, actual: String)
    case portMismatch(expected: Int, actual: Int)
    case pidMismatch(expected: Int, actual: Int)
    case schemaMismatch(expected: Int, actual: Int)
    case ownerRecordMismatch(String)
    case invalidLocalPID(Int)
    case invalidHMACSignature

    public var errorDescription: String? {
        switch self {
        case .missingAuthSecret(let path):
            return "Engine authentication secret was not found at '\(path)'."
        case .emptyAuthSecret:
            return "Engine authentication secret file is empty."
        case .randomGenerationFailed(let status):
            return "Could not generate secure random bytes (OSStatus \(status))."
        case .unverifiedService(let service):
            return "Service marker '\(service)' is not a verified yourOS engine."
        case .instanceMismatch(let expected, let actual):
            return "Challenge instance ID '\(actual)' did not match identity '\(expected)'."
        case .portMismatch(let expected, let actual):
            return "Challenge port \(actual) did not match identity port \(expected)."
        case .pidMismatch(let expected, let actual):
            return "Challenge process ID \(actual) did not match identity process ID \(expected)."
        case .schemaMismatch(let expected, let actual):
            return "Challenge schema version \(actual) did not match identity schema version \(expected)."
        case .ownerRecordMismatch(let detail):
            return "Local engine ownership record did not match running process (\(detail))."
        case .invalidLocalPID(let pid):
            return "Engine process ID \(pid) is not running under the current user account."
        case .invalidHMACSignature:
            return "Engine cryptographic HMAC challenge signature verification failed."
        }
    }
}

public struct EngineAuthenticator: Sendable {
    public let profile: RuntimeProfile
    public let checkLocalPID: Bool
    private let pidAliveChecker: @Sendable (Int) -> Bool

    public init(
        yourosHomeDirectory: URL,
        checkLocalPID: Bool = true,
        pidAliveChecker: (@Sendable (Int) -> Bool)? = nil
    ) {
        let syntheticProfile = RuntimeProfile(
            mode: .development,
            bundleIdentifier: RuntimeProfile.developmentBundleIdentifier,
            port: RuntimeProfile.defaultDevelopmentPort,
            yourosHomeDirectory: yourosHomeDirectory,
            defaultWorkspaceDirectory: nil,
            appSupportDirectory: yourosHomeDirectory.appendingPathComponent("app-support", isDirectory: true),
            launchAgentsDirectory: yourosHomeDirectory.appendingPathComponent("launch-agents", isDirectory: true),
            backendLabel: RuntimeProfile.developmentBackendLabel,
            watchdogLabel: RuntimeProfile.developmentWatchdogLabel,
            disableExternalDispatch: true,
            webDataStoreIdentifier: RuntimeProfile.developmentWebDataStoreUUID
        )
        self.init(
            profile: syntheticProfile,
            checkLocalPID: checkLocalPID,
            pidAliveChecker: pidAliveChecker
        )
    }

    public init(
        profile: RuntimeProfile,
        checkLocalPID: Bool = true,
        pidAliveChecker: (@Sendable (Int) -> Bool)? = nil
    ) {
        self.profile = profile
        self.checkLocalPID = checkLocalPID
        if let customChecker = pidAliveChecker {
            self.pidAliveChecker = customChecker
        } else {
            self.pidAliveChecker = { pid in
                guard pid > 0, pid <= Int(Int32.max) else {
                    return false
                }
                return Darwin.kill(pid_t(pid), 0) == 0
            }
        }
    }

    public func readAuthSecret() throws -> String {
        let secretURL = profile.engineAuthSecretURL
        guard FileManager.default.fileExists(atPath: secretURL.path) else {
            throw EngineAuthenticationError.missingAuthSecret(secretURL.path)
        }
        let rawData: Data
        do {
            rawData = try Data(contentsOf: secretURL)
        } catch {
            throw EngineAuthenticationError.missingAuthSecret(secretURL.path)
        }
        guard let rawString = String(data: rawData, encoding: .utf8) else {
            throw EngineAuthenticationError.emptyAuthSecret
        }
        let trimmed = rawString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw EngineAuthenticationError.emptyAuthSecret
        }
        return trimmed
    }

    public func readOwnerRecord() -> EngineIdentity? {
        let ownerURL = profile.engineOwnerRecordURL
        guard FileManager.default.fileExists(atPath: ownerURL.path),
              let data = try? Data(contentsOf: ownerURL) else {
            return nil
        }
        return try? JSONDecoder().decode(EngineIdentity.self, from: data)
    }

    public static func generateNonce(byteCount: Int = 32) throws -> String {
        let count = max(32, byteCount)
        var bytes = [UInt8](repeating: 0, count: count)
        let status = SecRandomCopyBytes(kSecRandomDefault, count, &bytes)
        guard status == errSecSuccess else {
            throw EngineAuthenticationError.randomGenerationFailed(status)
        }
        return hexEncode(bytes)
    }

    public static func computeExpectedHMAC(
        secret: String,
        nonce: String,
        instanceId: String,
        port: Int
    ) -> String {
        let trimmedSecret = secret.trimmingCharacters(in: .whitespacesAndNewlines)
        let key = SymmetricKey(data: Data(trimmedSecret.utf8))
        let message = Data("\(nonce):\(instanceId):\(port)".utf8)
        let digest = HMAC<SHA256>.authenticationCode(for: message, using: key)
        return hexEncode(digest)
    }

    public static func constantTimeEquals(_ lhs: Data, _ rhs: Data) -> Bool {
        let lhsBytes = Array(lhs)
        let rhsBytes = Array(rhs)
        let maxCount = max(lhsBytes.count, rhsBytes.count)
        var diff: UInt8 = (lhsBytes.count == rhsBytes.count) ? 0 : 1
        for idx in 0..<maxCount {
            let a: UInt8 = idx < lhsBytes.count ? lhsBytes[idx] : 0
            let b: UInt8 = idx < rhsBytes.count ? rhsBytes[idx] : 0
            diff |= (a ^ b)
        }
        return diff == 0
    }

    public static func constantTimeEquals(_ lhs: String, _ rhs: String) -> Bool {
        return constantTimeEquals(Data(lhs.utf8), Data(rhs.utf8))
    }

    public func verifyOwnerRecord(_ ownerRecord: EngineIdentity, matches identity: EngineIdentity) throws {
        if !ownerRecord.instanceId.isEmpty && ownerRecord.instanceId != identity.instanceId {
            throw EngineAuthenticationError.ownerRecordMismatch(
                "expected instance '\(ownerRecord.instanceId)', got '\(identity.instanceId)'"
            )
        }
        if ownerRecord.pid > 0 && ownerRecord.pid != identity.pid {
            throw EngineAuthenticationError.ownerRecordMismatch(
                "expected pid \(ownerRecord.pid), got \(identity.pid)"
            )
        }
    }

    public func verify(
        identity: EngineIdentity,
        nonce: String,
        challenge: ChallengeVerificationResponse
    ) throws {
        guard identity.service == EngineIdentity.verifiedServiceName else {
            throw EngineAuthenticationError.unverifiedService(identity.service)
        }
        guard challenge.service == EngineIdentity.verifiedServiceName else {
            throw EngineAuthenticationError.unverifiedService(challenge.service)
        }
        guard !identity.instanceId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw EngineAuthenticationError.instanceMismatch(expected: "non-empty", actual: "")
        }
        guard challenge.instanceId == identity.instanceId else {
            throw EngineAuthenticationError.instanceMismatch(
                expected: identity.instanceId,
                actual: challenge.instanceId
            )
        }
        guard challenge.port == identity.port else {
            throw EngineAuthenticationError.portMismatch(expected: identity.port, actual: challenge.port)
        }
        guard challenge.pid == identity.pid else {
            throw EngineAuthenticationError.pidMismatch(expected: identity.pid, actual: challenge.pid)
        }
        guard challenge.apiSchemaVersion == identity.apiSchemaVersion else {
            throw EngineAuthenticationError.schemaMismatch(
                expected: identity.apiSchemaVersion,
                actual: challenge.apiSchemaVersion
            )
        }

        let secret = try readAuthSecret()
        let expectedHMAC = Self.computeExpectedHMAC(
            secret: secret,
            nonce: nonce,
            instanceId: identity.instanceId,
            port: identity.port
        )
        let actualHMAC = challenge.hmacSha256
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()

        guard Self.constantTimeEquals(Data(expectedHMAC.utf8), Data(actualHMAC.utf8)) else {
            throw EngineAuthenticationError.invalidHMACSignature
        }

        if identity.ownerRecordPresent, let diskOwner = readOwnerRecord() {
            try verifyOwnerRecord(diskOwner, matches: identity)
        }

        if checkLocalPID {
            guard pidAliveChecker(identity.pid) else {
                throw EngineAuthenticationError.invalidLocalPID(identity.pid)
            }
        }
    }

    private static func hexEncode<S: Sequence>(_ bytes: S) -> String where S.Element == UInt8 {
        var result = ""
        result.reserveCapacity(64)
        let digits: [Character] = Array("0123456789abcdef")
        for byte in bytes {
            result.append(digits[Int(byte >> 4)])
            result.append(digits[Int(byte & 0x0F)])
        }
        return result
    }
}

public final class PinnedLocalhostTLSDelegate: NSObject, URLSessionDelegate, @unchecked Sendable {
    public let certificateURL: URL
    public let allowedHost: String

    public convenience init(profile: RuntimeProfile) {
        self.init(certificateURL: profile.localhostCertificateURL, allowedHost: profile.host)
    }

    public convenience init(yourosHomeDirectory: URL, allowedHost: String = "127.0.0.1") {
        let certURL = yourosHomeDirectory.appendingPathComponent("localhost.crt", isDirectory: false)
        self.init(certificateURL: certURL, allowedHost: allowedHost)
    }

    public init(certificateURL: URL, allowedHost: String = "127.0.0.1") {
        self.certificateURL = certificateURL
        self.allowedHost = allowedHost
        super.init()
    }

    public static func loadPinnedDERData(from certificateURL: URL) -> Data? {
        guard FileManager.default.fileExists(atPath: certificateURL.path),
              let rawData = try? Data(contentsOf: certificateURL),
              !rawData.isEmpty else {
            return nil
        }

        if let text = String(data: rawData, encoding: .utf8),
           let beginRange = text.range(of: "-----BEGIN CERTIFICATE-----"),
           let endRange = text.range(of: "-----END CERTIFICATE-----", range: beginRange.upperBound..<text.endIndex) {
            let base64Body = text[beginRange.upperBound..<endRange.lowerBound]
                .components(separatedBy: .whitespacesAndNewlines)
                .joined()
            guard let decodedDER = Data(base64Encoded: base64Body),
                  let cert = SecCertificateCreateWithData(nil, decodedDER as CFData) else {
                return nil
            }
            return SecCertificateCopyData(cert) as Data
        }

        guard let cert = SecCertificateCreateWithData(nil, rawData as CFData) else {
            return nil
        }
        return SecCertificateCopyData(cert) as Data
    }

    public func evaluateServerCertificateDER(_ serverChainDER: [Data], host: String) -> Bool {
        guard host == allowedHost else {
            return false
        }
        guard !serverChainDER.isEmpty,
              let pinnedDER = Self.loadPinnedDERData(from: certificateURL) else {
            return false
        }
        return EngineAuthenticator.constantTimeEquals(serverChainDER[0], pinnedDER)
    }

    public func handleChallenge(
        _ challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust else {
            completionHandler(.performDefaultHandling, nil)
            return
        }

        let host = challenge.protectionSpace.host
        guard host == allowedHost else {
            // Never weaken TLS verification for any non-loopback host.
            completionHandler(.performDefaultHandling, nil)
            return
        }

        guard let serverTrust = challenge.protectionSpace.serverTrust,
              let pinnedDER = Self.loadPinnedDERData(from: certificateURL),
              let pinnedCertificate = SecCertificateCreateWithData(nil, pinnedDER as CFData) else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }

        let chainCertificates = (SecTrustCopyCertificateChain(serverTrust) as? [SecCertificate]) ?? []
        let chainDER = chainCertificates.map { SecCertificateCopyData($0) as Data }

        guard !chainDER.isEmpty,
              EngineAuthenticator.constantTimeEquals(chainDER[0], pinnedDER) else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }

        SecTrustSetAnchorCertificates(serverTrust, [pinnedCertificate] as CFArray)
        SecTrustSetAnchorCertificatesOnly(serverTrust, true)
        completionHandler(.useCredential, URLCredential(trust: serverTrust))
    }

    public func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        handleChallenge(challenge, completionHandler: completionHandler)
    }
}
