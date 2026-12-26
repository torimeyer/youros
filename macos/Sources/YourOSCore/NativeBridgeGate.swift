import CryptoKit
import Foundation
import Security

public enum NativeBridgeCommand: Sendable, Equatable {
    case pickWorkspaceFolder(createIfMissing: Bool)
    case openExternalURL(URL)
    case getShellCapabilities
    case focusMainWindow

    public static let allowedCommandNames: Set<String> = [
        "pickWorkspaceFolder",
        "openExternalURL",
        "getShellCapabilities",
        "focusMainWindow",
    ]
}

public struct BridgeFrameContext: Sendable, Equatable {
    public let isMainFrame: Bool
    public let securityOriginScheme: String
    public let securityOriginHost: String
    public let securityOriginPort: Int

    public init(isMainFrame: Bool, scheme: String, host: String, port: Int) {
        self.isMainFrame = isMainFrame
        self.securityOriginScheme = scheme
        self.securityOriginHost = host
        self.securityOriginPort = port
    }

    public init(isMainFrame: Bool, originURL: URL) {
        let scheme = (originURL.scheme ?? "").lowercased()
        let host = originURL.host ?? ""
        let port = originURL.port ?? Self.defaultPort(forScheme: scheme)
        self.init(isMainFrame: isMainFrame, scheme: scheme, host: host, port: port)
    }

    public static func defaultPort(forScheme scheme: String) -> Int {
        switch scheme.lowercased() {
        case "https":
            return 443
        case "http":
            return 80
        default:
            return 0
        }
    }
}

public struct BridgeMessageEnvelope: @unchecked Sendable {
    public let isMainFrame: Bool
    public let originProtocol: String
    public let originHost: String
    public let originPort: Int
    public let body: [String: Any]

    public init(
        isMainFrame: Bool,
        originProtocol: String,
        originHost: String,
        originPort: Int,
        body: [String: Any]
    ) {
        self.isMainFrame = isMainFrame
        self.originProtocol = originProtocol
        self.originHost = originHost
        self.originPort = originPort
        self.body = body
    }

    public var frameContext: BridgeFrameContext {
        let cleanedScheme = originProtocol
            .trimmingCharacters(in: CharacterSet(charactersIn: ": "))
            .lowercased()
        return BridgeFrameContext(
            isMainFrame: isMainFrame,
            scheme: cleanedScheme,
            host: originHost,
            port: originPort
        )
    }
}

public enum NativeBridgeRejection: Error, LocalizedError, Sendable, Equatable {
    case engineNotAuthenticated
    case subframeRejected
    case originMismatch(expected: String, actual: String)
    case invalidPayloadFormat
    case invalidToken
    case disallowedCommand(String)
    case invalidArguments(command: String, reason: String)

    public var errorDescription: String? {
        switch self {
        case .engineNotAuthenticated:
            return "Native bridge is locked until engine ownership is cryptographically verified."
        case .subframeRejected:
            return "Native bridge rejected a message from a non-main frame."
        case .originMismatch(let expected, let actual):
            return "Native bridge rejected origin '\(actual)' (expected '\(expected)')."
        case .invalidPayloadFormat:
            return "Native bridge message body must be an object containing string 'token' and 'command' fields."
        case .invalidToken:
            return "Native bridge rejected an invalid or missing per-launch token."
        case .disallowedCommand(let command):
            return "Native bridge command '\(command)' is not in the 4-command allowlist."
        case .invalidArguments(let command, let reason):
            return "Invalid arguments for native bridge command '\(command)': \(reason)."
        }
    }
}

public final class NativeBridgeGate: @unchecked Sendable {
    public static let messageHandlerName = "yourOSNative"

    private let stateLock = NSLock()
    private var authenticated = false
    private var verifiedOriginURL: URL?
    private var activeToken: String?

    public init() {}

    public convenience init(profile: RuntimeProfile) {
        _ = profile
        self.init()
    }

    public var isEngineAuthenticated: Bool {
        stateLock.lock()
        defer { stateLock.unlock() }
        return authenticated && verifiedOriginURL != nil && activeToken != nil
    }

    public var verifiedOrigin: URL? {
        stateLock.lock()
        defer { stateLock.unlock() }
        return verifiedOriginURL
    }

    @discardableResult
    public func unlock(verifiedOrigin: URL) -> String {
        let token: String
        if let generated = try? EngineAuthenticator.generateNonce(byteCount: 32) {
            token = generated
        } else {
            let fallbackEntropy = "\(UUID().uuidString):\(UUID().uuidString):\(Date().timeIntervalSince1970)"
            let digest = SHA256.hash(data: Data(fallbackEntropy.utf8))
            token = digest.map { String(format: "%02x", $0) }.joined()
        }
        stateLock.lock()
        self.verifiedOriginURL = verifiedOrigin
        self.activeToken = token
        self.authenticated = true
        stateLock.unlock()
        return token
    }

    public func lock() {
        stateLock.lock()
        self.authenticated = false
        self.verifiedOriginURL = nil
        self.activeToken = nil
        stateLock.unlock()
    }

    public func mainFrameBootstrapScript() throws -> String {
        try makeBootstrapUserScriptSource()
    }

    public func makeBootstrapUserScriptSource() throws -> String {
        stateLock.lock()
        let isUnlocked = authenticated
        let currentOrigin = verifiedOriginURL
        let token = activeToken
        stateLock.unlock()

        guard isUnlocked, let currentOrigin, let token, !token.isEmpty else {
            throw NativeBridgeRejection.engineNotAuthenticated
        }

        let scheme = (currentOrigin.scheme ?? "http").lowercased()
        let host = (currentOrigin.host ?? "127.0.0.1").lowercased()
        let port = currentOrigin.port ?? BridgeFrameContext.defaultPort(forScheme: scheme)
        let isDefaultPort = (scheme == "http" && port == 80) || (scheme == "https" && port == 443)
        let expectedJSOrigin = isDefaultPort ? "\(scheme)://\(host)" : "\(scheme)://\(host):\(port)"

        return """
        (function() {
            "use strict";
            if (window.location.origin !== "\(expectedJSOrigin)") {
                return;
            }
            const bridgeToken = "\(token)";
            const pendingCallbacks = Object.create(null);
            let nextSeq = 1;
            const allowedCommands = Object.freeze({
                pickWorkspaceFolder: true,
                openExternalURL: true,
                getShellCapabilities: true,
                focusMainWindow: true
            });
            Object.defineProperty(window, "__yourOSMacBridgeResolve", {
                value: function(requestId, payload) {
                    const resolver = pendingCallbacks[requestId];
                    if (resolver) {
                        delete pendingCallbacks[requestId];
                        resolver(payload);
                    }
                },
                configurable: false,
                enumerable: false,
                writable: false
            });
            const bridgeAPI = Object.freeze({
                isNativeMacApp: true,
                invoke: function(command, args) {
                    const name = String(command || "");
                    if (!Object.prototype.hasOwnProperty.call(allowedCommands, name)) {
                        return Promise.reject(new Error("Unsupported native bridge command: " + name));
                    }
                    const payloadArgs = (args && typeof args === "object" && !Array.isArray(args)) ? args : {};
                    const handlers = window.webkit && window.webkit.messageHandlers;
                    const handler = handlers && (handlers.yourOSNative || handlers.yourOSBridge);
                    if (!handler) {
                        return Promise.resolve({ ok: false });
                    }
                    const requestId = "req_" + String(nextSeq++);
                    return new Promise(function(resolve) {
                        pendingCallbacks[requestId] = resolve;
                        handler.postMessage({
                            token: bridgeToken,
                            command: name,
                            requestId: requestId,
                            args: payloadArgs
                        });
                    });
                }
            });
            Object.defineProperty(window, "yourOSNative", {
                value: bridgeAPI,
                configurable: false,
                enumerable: false,
                writable: false
            });
        })();
        """
    }

    public func validate(_ envelope: BridgeMessageEnvelope) throws -> NativeBridgeCommand {
        try validateOrThrow(body: envelope.body, frame: envelope.frameContext)
    }

    public func validate(
        body: Any,
        frame: BridgeFrameContext
    ) -> Result<NativeBridgeCommand, NativeBridgeRejection> {
        stateLock.lock()
        let isUnlocked = authenticated
        let currentOrigin = verifiedOriginURL
        let expectedToken = activeToken
        stateLock.unlock()

        // Gate 1: Engine must have passed cryptographic ownership verification.
        guard isUnlocked, let currentOrigin, let expectedToken, !expectedToken.isEmpty else {
            return .failure(.engineNotAuthenticated)
        }

        // Gate 2: Main frame only (never iframes or subframes).
        guard frame.isMainFrame else {
            return .failure(.subframeRejected)
        }

        // Gate 3: Exact dynamic verified (scheme, host, port) match.
        let expectedScheme = (currentOrigin.scheme ?? "").lowercased()
        let expectedHost = (currentOrigin.host ?? "").lowercased()
        let expectedPort = currentOrigin.port ?? BridgeFrameContext.defaultPort(forScheme: expectedScheme)

        let actualScheme = frame.securityOriginScheme
            .trimmingCharacters(in: CharacterSet(charactersIn: ": \t\n\r"))
            .lowercased()
        let actualHost = frame.securityOriginHost.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let actualPort = frame.securityOriginPort

        guard actualScheme == expectedScheme,
              actualHost == expectedHost,
              actualPort == expectedPort else {
            return .failure(
                .originMismatch(
                    expected: "\(expectedScheme)://\(expectedHost):\(expectedPort)",
                    actual: "\(actualScheme)://\(actualHost):\(actualPort)"
                )
            )
        }

        // Parse message envelope.
        guard let payload = body as? [String: Any],
              let providedToken = payload["token"] as? String,
              let commandName = payload["command"] as? String else {
            return .failure(.invalidPayloadFormat)
        }

        // Gate 4: Constant-time comparison of 32-byte per-launch random hex token.
        guard EngineAuthenticator.constantTimeEquals(
            Data(expectedToken.utf8),
            Data(providedToken.utf8)
        ) else {
            return .failure(.invalidToken)
        }

        // Gate 5: Strict 4-command allowlist and argument validation.
        guard NativeBridgeCommand.allowedCommandNames.contains(commandName) else {
            return .failure(.disallowedCommand(commandName))
        }

        let rawArgs = payload["args"]
        let argsDict: [String: Any]
        if rawArgs == nil || rawArgs is NSNull {
            argsDict = [:]
        } else if let castArgs = rawArgs as? [String: Any] {
            argsDict = castArgs
        } else {
            return .failure(
                .invalidArguments(command: commandName, reason: "args must be a dictionary when present")
            )
        }

        switch commandName {
        case "pickWorkspaceFolder":
            if let rawSuggested = argsDict["suggestedPath"] {
                guard let suggested = rawSuggested as? String else {
                    return .failure(
                        .invalidArguments(command: commandName, reason: "suggestedPath must be a string")
                    )
                }
                if suggested.count > 1024 || suggested.contains("\0") {
                    return .failure(
                        .invalidArguments(command: commandName, reason: "suggestedPath exceeds length or contains null bytes")
                    )
                }
            }
            var createIfMissing = false
            if let rawCreate = argsDict["createIfMissing"] {
                guard let boolCreate = rawCreate as? Bool else {
                    return .failure(
                        .invalidArguments(command: commandName, reason: "createIfMissing must be a boolean")
                    )
                }
                createIfMissing = boolCreate
            }
            return .success(.pickWorkspaceFolder(createIfMissing: createIfMissing))

        case "openExternalURL":
            let rawCandidate = argsDict["url"] ?? payload["url"]
            guard let rawURLString = rawCandidate as? String else {
                return .failure(
                    .invalidArguments(command: commandName, reason: "missing required string 'url'")
                )
            }
            let trimmedURL = rawURLString.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmedURL.isEmpty, trimmedURL.count <= 2048, !trimmedURL.contains("\0") else {
                return .failure(
                    .invalidArguments(command: commandName, reason: "url is empty, too long, or contains null bytes")
                )
            }
            guard let parsedURL = URL(string: trimmedURL),
                  let scheme = parsedURL.scheme?.lowercased(),
                  (scheme == "http" || scheme == "https"),
                  let host = parsedURL.host,
                  !host.isEmpty else {
                return .failure(
                    .invalidArguments(command: commandName, reason: "only valid http and https URLs with a host are allowed")
                )
            }
            return .success(.openExternalURL(parsedURL))

        case "getShellCapabilities":
            guard argsDict.isEmpty else {
                return .failure(
                    .invalidArguments(command: commandName, reason: "getShellCapabilities does not accept arguments")
                )
            }
            return .success(.getShellCapabilities)

        case "focusMainWindow":
            guard argsDict.isEmpty else {
                return .failure(
                    .invalidArguments(command: commandName, reason: "focusMainWindow does not accept arguments")
                )
            }
            return .success(.focusMainWindow)

        default:
            return .failure(.disallowedCommand(commandName))
        }
    }

    public func validateOrThrow(
        body: Any,
        frame: BridgeFrameContext
    ) throws -> NativeBridgeCommand {
        switch validate(body: body, frame: frame) {
        case .success(let command):
            return command
        case .failure(let rejection):
            throw rejection
        }
    }
}
