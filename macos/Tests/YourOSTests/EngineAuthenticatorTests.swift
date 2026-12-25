import CryptoKit
import Darwin
import Foundation
import Security
import XCTest
@testable import YourOSCore

final class EngineAuthenticatorTests: XCTestCase {
    private var tempDir: URL!
    private var profile: RuntimeProfile!

    // Real self-signed ECDSA P-256 X.509 v3 certificates (DER base64) generated solely for offline unit tests.
    private static let testCertOneBase64 =
        "MIICGzCCAcACCQDnB3ZuHmknfTAKBggqhkjOPQQDAjAbMRkwFwYDVQQDDBAxMjcuMC4wLjEtdGVz" +
        "dC0xMB4XDTI2MTIyNTIxNTMxMVoXDTM2MTIyMjIxNTMxMVowGzEZMBcGA1UEAwwQMTI3LjAuMC4x" +
        "LXRlc3QtMTCCAUswggEDBgcqhkjOPQIBMIH3AgEBMCwGByqGSM49AQECIQD/////AAAAAQAAAAAA" +
        "AAAAAAAAAP///////////////zBbBCD/////AAAAAQAAAAAAAAAAAAAAAP///////////////AQg" +
        "WsY12Ko6k+ez671VdpiGvGUdBrDMU7D2O848PifSYEsDFQDEnTYIhucEk2pmeOETnSa3gZ9+kARB" +
        "BGsX0fLhLEJH+Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT+NC4v4af5uO5+tKfA+eFivOM1drMV7O" +
        "y7ZAaDe/UfUCIQD/////AAAAAP//////////vOb6racXnoTzucrC/GMlUQIBAQNCAAQ398KnsVui" +
        "xjLUxEeOIqlaQssVcCepJjKrNsdTNNQYf2DEIv0Ba1Bsqu3j4l9PggaNWth/EpG/OxUnWeSlK58d" +
        "MAoGCCqGSM49BAMCA0kAMEYCIQCO/h84eHeqkfGsO32FqP6EG5LRiMQqhKLtb8RvVV7GjAIhAIbP" +
        "18qOO0Ly3tVNRr1F0sMW1jTAXL+pv8n3H0JgEDA8"

    private static let testCertTwoBase64 =
        "MIICGjCCAcACCQD8YAq9RYXiRDAKBggqhkjOPQQDAjAbMRkwFwYDVQQDDBAxMjcuMC4wLjEtdGVz" +
        "dC0yMB4XDTI2MTIyNTIxNTMxMVoXDTM2MTIyMjIxNTMxMVowGzEZMBcGA1UEAwwQMTI3LjAuMC4x" +
        "LXRlc3QtMjCCAUswggEDBgcqhkjOPQIBMIH3AgEBMCwGByqGSM49AQECIQD/////AAAAAQAAAAAA" +
        "AAAAAAAAAP///////////////zBbBCD/////AAAAAQAAAAAAAAAAAAAAAP///////////////AQg" +
        "WsY12Ko6k+ez671VdpiGvGUdBrDMU7D2O848PifSYEsDFQDEnTYIhucEk2pmeOETnSa3gZ9+kARB" +
        "BGsX0fLhLEJH+Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT+NC4v4af5uO5+tKfA+eFivOM1drMV7O" +
        "y7ZAaDe/UfUCIQD/////AAAAAP//////////vOb6racXnoTzucrC/GMlUQIBAQNCAASy1HfJ9wz7" +
        "aPg1V891SuP6ZzTLd7SdEn6XDOUG8ixs9NGBoWhBtNwdO4VeCFyMe0uKdpb56ArJui5Rrcj+9moh" +
        "MAoGCCqGSM49BAMCA0gAMEUCIBf1cv7Sx0ATAPvfLjdLELH5S8y+u/+fsCZ6Ysj8lDBoAiEAwTI8" +
        "BLF8QgDzWeNe2rr3pFLBVNZQG+J31G2kzfYE0ew="

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-auth-tests-\(UUID().uuidString)", isDirectory: true)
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
    }

    override func tearDownWithError() throws {
        if let tempDir, FileManager.default.fileExists(atPath: tempDir.path) {
            try? FileManager.default.removeItem(at: tempDir)
        }
        try super.tearDownWithError()
    }

    func testNonceGenerationIs32BytesHexAndUnique() throws {
        let first = try EngineAuthenticator.generateNonce()
        let second = try EngineAuthenticator.generateNonce()
        XCTAssertEqual(first.count, 64)
        XCTAssertEqual(second.count, 64)
        XCTAssertNotEqual(first, second)
        XCTAssertTrue(first.allSatisfy { $0.isHexDigit })
    }

    func testValidHMACChallengeAndLiveLocalPIDPassVerification() throws {
        let secret = "8f4b2e1c9d0a7f6e5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e9f8a7b6c5d4e3f2a"
        try Data((secret + "\n").utf8).write(to: profile.engineAuthSecretURL)

        let livePID = Int(Darwin.getpid())
        let identity = EngineIdentity(
            service: "youros-engine",
            installMethod: "mac_app",
            version: "0.1.0",
            apiSchemaVersion: 1,
            protocolScheme: "http",
            port: 18765,
            pid: livePID,
            instanceId: "inst-abc-123",
            ownerRecordPresent: true
        )
        let ownerData = try JSONEncoder().encode(identity)
        try ownerData.write(to: profile.engineOwnerRecordURL)

        let nonce = try EngineAuthenticator.generateNonce()
        let hmac = EngineAuthenticator.computeExpectedHMAC(
            secret: secret,
            nonce: nonce,
            instanceId: identity.instanceId,
            port: identity.port
        )
        let challenge = ChallengeVerificationResponse(
            service: "youros-engine",
            instanceId: identity.instanceId,
            pid: livePID,
            port: identity.port,
            protocolScheme: "http",
            apiSchemaVersion: 1,
            hmacSha256: hmac.uppercased()
        )

        let authenticator = EngineAuthenticator(profile: profile, checkLocalPID: true)
        XCTAssertNoThrow(
            try authenticator.verify(identity: identity, nonce: nonce, challenge: challenge)
        )
    }

    func testVerificationRejectsTamperedHMACWrongServiceMismatchedInstanceAndDeadPID() throws {
        let secret = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        let authenticatorMissingSecret = EngineAuthenticator(profile: profile, checkLocalPID: false)

        let livePID = Int(Darwin.getpid())
        let validIdentity = EngineIdentity(
            service: "youros-engine",
            installMethod: "mac_app",
            version: "0.1.0",
            apiSchemaVersion: 1,
            port: 18765,
            pid: livePID,
            instanceId: "inst-valid"
        )
        let nonce = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
        let validHMAC = EngineAuthenticator.computeExpectedHMAC(
            secret: secret,
            nonce: nonce,
            instanceId: validIdentity.instanceId,
            port: validIdentity.port
        )
        let validChallenge = ChallengeVerificationResponse(
            service: "youros-engine",
            instanceId: validIdentity.instanceId,
            pid: livePID,
            port: 18765,
            apiSchemaVersion: 1,
            hmacSha256: validHMAC
        )

        // 1. Missing secret file
        XCTAssertThrowsError(
            try authenticatorMissingSecret.verify(
                identity: validIdentity,
                nonce: nonce,
                challenge: validChallenge
            )
        ) { error in
            guard case EngineAuthenticationError.missingAuthSecret = error else {
                return XCTFail("Expected missingAuthSecret, got \(error)")
            }
        }

        // 2. Empty secret file
        try Data("   \n".utf8).write(to: profile.engineAuthSecretURL)
        XCTAssertThrowsError(
            try authenticatorMissingSecret.verify(
                identity: validIdentity,
                nonce: nonce,
                challenge: validChallenge
            )
        ) { error in
            XCTAssertEqual(error as? EngineAuthenticationError, .emptyAuthSecret)
        }

        // Write valid secret for remaining checks
        try Data(secret.utf8).write(to: profile.engineAuthSecretURL)

        // 3. Wrong service name
        let foreignIdentity = EngineIdentity(
            service: "other-app",
            installMethod: "mac_app",
            version: "0.1.0",
            port: 18765,
            pid: livePID,
            instanceId: "inst-valid"
        )
        XCTAssertThrowsError(
            try authenticatorMissingSecret.verify(
                identity: foreignIdentity,
                nonce: nonce,
                challenge: validChallenge
            )
        ) { error in
            XCTAssertEqual(error as? EngineAuthenticationError, .unverifiedService("other-app"))
        }

        // 4. Instance ID mismatch between identity and challenge
        let wrongInstanceChallenge = ChallengeVerificationResponse(
            service: "youros-engine",
            instanceId: "different-instance",
            pid: livePID,
            port: 18765,
            apiSchemaVersion: 1,
            hmacSha256: validHMAC
        )
        XCTAssertThrowsError(
            try authenticatorMissingSecret.verify(
                identity: validIdentity,
                nonce: nonce,
                challenge: wrongInstanceChallenge
            )
        ) { error in
            XCTAssertEqual(
                error as? EngineAuthenticationError,
                .instanceMismatch(expected: "inst-valid", actual: "different-instance")
            )
        }

        // 5. Tampered HMAC signature
        let badHMAC = String(validHMAC.dropLast()) + (validHMAC.hasSuffix("0") ? "1" : "0")
        let tamperedChallenge = ChallengeVerificationResponse(
            service: "youros-engine",
            instanceId: validIdentity.instanceId,
            pid: livePID,
            port: 18765,
            apiSchemaVersion: 1,
            hmacSha256: badHMAC
        )
        XCTAssertThrowsError(
            try authenticatorMissingSecret.verify(
                identity: validIdentity,
                nonce: nonce,
                challenge: tamperedChallenge
            )
        ) { error in
            XCTAssertEqual(error as? EngineAuthenticationError, .invalidHMACSignature)
        }

        // 6. Dead PID rejected when checkLocalPID == true
        let deadPIDAuthenticator = EngineAuthenticator(
            profile: profile,
            checkLocalPID: true,
            pidAliveChecker: { _ in false }
        )
        XCTAssertThrowsError(
            try deadPIDAuthenticator.verify(
                identity: validIdentity,
                nonce: nonce,
                challenge: validChallenge
            )
        ) { error in
            XCTAssertEqual(error as? EngineAuthenticationError, .invalidLocalPID(livePID))
        }
    }

    func testPinnedLocalhostTLSDelegatePinsStrictlyToLocalhostCrtOn127001() throws {
        guard let certOneDER = Data(base64Encoded: Self.testCertOneBase64),
              let certTwoDER = Data(base64Encoded: Self.testCertTwoBase64),
              let secCertOne = SecCertificateCreateWithData(nil, certOneDER as CFData),
              let secCertTwo = SecCertificateCreateWithData(nil, certTwoDER as CFData) else {
            return XCTFail("Test X.509 certificate fixtures must parse via SecCertificateCreateWithData")
        }
        let canonicalOneDER = SecCertificateCopyData(secCertOne) as Data
        let canonicalTwoDER = SecCertificateCopyData(secCertTwo) as Data

        let delegate = PinnedLocalhostTLSDelegate(profile: profile)

        // Missing localhost.crt on disk -> must reject!
        XCTAssertFalse(delegate.evaluateServerCertificateDER([canonicalOneDER], host: "127.0.0.1"))

        // Write PEM-formatted localhost.crt on disk
        let pem = """
        -----BEGIN CERTIFICATE-----
        \(canonicalOneDER.base64EncodedString(options: [.lineLength64Characters]))
        -----END CERTIFICATE-----
        """
        try Data(pem.utf8).write(to: profile.localhostCertificateURL)

        // Matching DER on 127.0.0.1 -> trusted!
        XCTAssertTrue(delegate.evaluateServerCertificateDER([canonicalOneDER], host: "127.0.0.1"))

        // Different certificate on 127.0.0.1 -> rejected!
        XCTAssertFalse(delegate.evaluateServerCertificateDER([canonicalTwoDER], host: "127.0.0.1"))

        // Matching certificate on a non-127.0.0.1 host -> rejected (never weakens global TLS)!
        XCTAssertFalse(delegate.evaluateServerCertificateDER([canonicalOneDER], host: "example.com"))
        XCTAssertFalse(delegate.evaluateServerCertificateDER([canonicalOneDER], host: "localhost"))
    }
}
