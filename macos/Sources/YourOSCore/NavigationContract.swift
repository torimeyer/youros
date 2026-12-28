import Foundation

public enum NavigationRoute: Sendable, Equatable {
    case openWorkspace
    case quickCapture
    case openTask(String)
    case reviewApprovals
    case openAgent(String)
    case mobileAccess

    public var frontendPath: String {
        switch self {
        case .openWorkspace:
            return "/"
        case .quickCapture:
            return "/capture"
        case .openTask(let id):
            let encoded = NavigationContract.percentEncodeQueryValue(id)
            return "/tasks?focus=\(encoded)"
        case .reviewApprovals:
            return "/agents"
        case .openAgent:
            return "/agents"
        case .mobileAccess:
            return "/settings"
        }
    }
}

public struct ValidatedDeepLink: Sendable, Equatable {
    public let route: NavigationRoute
    public let frontendPath: String
    public let clampedText: String?
    public let attachedURL: URL?
    public let sourceApp: String?
    public let autoSubmit: Bool

    public init(
        route: NavigationRoute,
        clampedText: String? = nil,
        attachedURL: URL? = nil,
        sourceApp: String? = nil
    ) {
        self.route = route
        self.clampedText = clampedText
        self.attachedURL = attachedURL
        self.sourceApp = sourceApp
        self.autoSubmit = false

        if route == .quickCapture {
            var pairs: [String] = []
            if let text = clampedText, !text.isEmpty {
                pairs.append("text=\(NavigationContract.percentEncodeQueryValue(text))")
            }
            if let url = attachedURL {
                pairs.append("url=\(NavigationContract.percentEncodeQueryValue(url.absoluteString))")
            }
            if let app = sourceApp, !app.isEmpty {
                pairs.append("app=\(NavigationContract.percentEncodeQueryValue(app))")
            }
            if pairs.isEmpty {
                self.frontendPath = route.frontendPath
            } else {
                self.frontendPath = "\(route.frontendPath)?\(pairs.joined(separator: "&"))"
            }
        } else {
            self.frontendPath = route.frontendPath
        }
    }
}

public enum NavigationValidationError: Error, LocalizedError, Sendable, Equatable {
    case invalidScheme(String?)
    case missingAction
    case unsupportedAction(String)
    case missingIdentifier(action: String)
    case invalidIdentifier(String)
    case embeddedURLTooLong(Int)
    case invalidEmbeddedURL(String)
    case disallowedEmbeddedURLScheme(String)

    public var errorDescription: String? {
        switch self {
        case .invalidScheme(let scheme):
            return "Expected 'youros' URL scheme, got '\(scheme ?? "nil")'."
        case .missingAction:
            return "Deep link is missing a target action."
        case .unsupportedAction(let action):
            return "Deep link action '\(action)' is not supported."
        case .missingIdentifier(let action):
            return "Deep link action '\(action)' requires an identifier."
        case .invalidIdentifier(let value):
            return "Identifier '\(value)' exceeds 128 characters or contains unsafe characters."
        case .embeddedURLTooLong(let length):
            return "Embedded URL length (\(length)) exceeds the 1024-character limit."
        case .invalidEmbeddedURL(let raw):
            return "Embedded URL '\(raw)' is not a valid web URL."
        case .disallowedEmbeddedURLScheme(let scheme):
            return "Embedded URL scheme '\(scheme)' is not permitted; only http and https are allowed."
        }
    }
}

public enum NavigationContract {
    public static let scheme = "youros"
    public static let maxCaptureTextLength = 2000
    public static let maxEmbeddedURLLength = 1024
    public static let maxIdentifierLength = 128

    public static let allowedActions: Set<String> = [
        "open",
        "capture",
        "approvals",
        "agent",
        "task",
        "mobile",
    ]

    private static let safeIdentifierCharacters = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-"
    )

    public static func frontendPath(for route: NavigationRoute) -> String {
        route.frontendPath
    }

    public static func path(for route: NavigationRoute) -> String {
        route.frontendPath
    }

    public static func parseDeepLink(_ url: URL) -> NavigationRoute? {
        (try? validate(url: url))?.route
    }

    public static func frontendURL(for route: NavigationRoute, verifiedOrigin: URL) -> URL {
        let base = verifiedOrigin.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        return URL(string: base + route.frontendPath) ?? verifiedOrigin
    }

    public static func validate(url: URL) throws -> ValidatedDeepLink {
        guard let rawScheme = url.scheme?.lowercased(), rawScheme == scheme else {
            throw NavigationValidationError.invalidScheme(url.scheme)
        }

        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw NavigationValidationError.missingAction
        }

        let pathSegments = components.path
            .split(separator: "/", omittingEmptySubsequences: true)
            .map(String.init)

        let rawAction: String
        let remainingPathSegments: [String]
        if let host = components.host, !host.isEmpty {
            rawAction = host.lowercased()
            remainingPathSegments = pathSegments
        } else if let firstSegment = pathSegments.first {
            rawAction = firstSegment.lowercased()
            remainingPathSegments = Array(pathSegments.dropFirst())
        } else {
            throw NavigationValidationError.missingAction
        }

        guard allowedActions.contains(rawAction) else {
            throw NavigationValidationError.unsupportedAction(rawAction)
        }

        let queryItems = components.queryItems ?? []

        switch rawAction {
        case "open":
            return ValidatedDeepLink(route: .openWorkspace)

        case "capture":
            let rawText = firstQueryValue(named: "text", in: queryItems)
            let clampedText = rawText.map(sanitizeAndClampText)

            var validatedURL: URL?
            if let rawEmbeddedURL = firstQueryValue(named: "url", in: queryItems),
               !rawEmbeddedURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                validatedURL = try validateEmbeddedHTTPURL(rawEmbeddedURL)
            }

            let rawApp = firstQueryValue(named: "app", in: queryItems)
            let clampedApp: String? = rawApp.flatMap { raw -> String? in
                let sanitized = sanitizeAndClampText(raw).trimmingCharacters(in: .whitespacesAndNewlines)
                let trimmed = String(sanitized.prefix(120))
                return trimmed.isEmpty ? nil : trimmed
            }

            // Never honor any auto-submit parameter from untrusted deep links.
            return ValidatedDeepLink(
                route: .quickCapture,
                clampedText: clampedText,
                attachedURL: validatedURL,
                sourceApp: clampedApp
            )

        case "approvals":
            return ValidatedDeepLink(route: .reviewApprovals)

        case "agent":
            let candidateID = remainingPathSegments.first
                ?? firstQueryValue(named: "id", in: queryItems)
                ?? firstQueryValue(named: "name", in: queryItems)
            guard let rawID = candidateID, !rawID.isEmpty else {
                throw NavigationValidationError.missingIdentifier(action: "agent")
            }
            let validID = try validateSafeIdentifier(rawID)
            return ValidatedDeepLink(route: .openAgent(validID))

        case "task":
            let candidateID = remainingPathSegments.first
                ?? firstQueryValue(named: "id", in: queryItems)
                ?? firstQueryValue(named: "focus", in: queryItems)
            guard let rawID = candidateID, !rawID.isEmpty else {
                throw NavigationValidationError.missingIdentifier(action: "task")
            }
            let validID = try validateSafeIdentifier(rawID)
            return ValidatedDeepLink(route: .openTask(validID))

        case "mobile":
            return ValidatedDeepLink(route: .mobileAccess)

        default:
            throw NavigationValidationError.unsupportedAction(rawAction)
        }
    }

    public static func validateSafeIdentifier(_ raw: String) throws -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              trimmed.count <= maxIdentifierLength,
              !trimmed.contains(".."),
              trimmed != "." else {
            throw NavigationValidationError.invalidIdentifier(raw)
        }
        guard trimmed.unicodeScalars.allSatisfy({ safeIdentifierCharacters.contains($0) }) else {
            throw NavigationValidationError.invalidIdentifier(raw)
        }
        return trimmed
    }

    public static func validateEmbeddedHTTPURL(_ raw: String) throws -> URL {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count <= maxEmbeddedURLLength else {
            throw NavigationValidationError.embeddedURLTooLong(trimmed.count)
        }
        guard !trimmed.contains("\0"),
              let parsed = URL(string: trimmed),
              let parsedScheme = parsed.scheme?.lowercased() else {
            throw NavigationValidationError.invalidEmbeddedURL(raw)
        }
        guard parsedScheme == "http" || parsedScheme == "https" else {
            throw NavigationValidationError.disallowedEmbeddedURLScheme(parsedScheme)
        }
        guard let host = parsed.host, !host.isEmpty else {
            throw NavigationValidationError.invalidEmbeddedURL(raw)
        }
        return parsed
    }

    public static func sanitizeAndClampText(_ raw: String) -> String {
        var cleanedScalars: [UnicodeScalar] = []
        cleanedScalars.reserveCapacity(min(raw.count, maxCaptureTextLength))
        for scalar in raw.unicodeScalars {
            if scalar == "\n" || scalar == "\t" {
                cleanedScalars.append(scalar)
            } else if scalar.value < 0x20 || scalar.value == 0x7F {
                continue
            } else {
                cleanedScalars.append(scalar)
            }
        }
        let cleaned = String(String.UnicodeScalarView(cleanedScalars))
        if cleaned.count <= maxCaptureTextLength {
            return cleaned
        }
        return String(cleaned.prefix(maxCaptureTextLength))
    }

    public static func resolveNotificationActionRoute(
        notificationType: String,
        actionURL: String?
    ) -> NavigationRoute {
        if let rawAction = actionURL?.trimmingCharacters(in: .whitespacesAndNewlines),
           !rawAction.isEmpty {
            if let deepURL = URL(string: rawAction),
               deepURL.scheme?.lowercased() == scheme,
               let parsed = try? validate(url: deepURL) {
                return parsed.route
            }
            if rawAction.hasPrefix("/"),
               let components = URLComponents(string: "http://127.0.0.1" + rawAction) {
                switch components.path {
                case "/capture":
                    return .quickCapture
                case "/agents":
                    return .reviewApprovals
                case "/settings":
                    return .mobileAccess
                case "/tasks":
                    if let focusID = components.queryItems?.first(where: { $0.name == "focus" })?.value,
                       let safeID = try? validateSafeIdentifier(focusID) {
                        return .openTask(safeID)
                    }
                    if components.queryItems?.first(where: { $0.name == "new" })?.value == "1" {
                        return .quickCapture
                    }
                    return .openWorkspace
                default:
                    break
                }
            }
        }

        let loweredType = notificationType.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        switch loweredType {
        case "approval_needed", "approval_required", "agent_failed", "agent_completed":
            return .reviewApprovals
        default:
            return .openWorkspace
        }
    }

    public static func percentEncodeQueryValue(_ value: String) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&=?+#/:")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }

    private static func firstQueryValue(named name: String, in items: [URLQueryItem]) -> String? {
        items.first(where: { $0.name.lowercased() == name.lowercased() })?.value
    }
}
