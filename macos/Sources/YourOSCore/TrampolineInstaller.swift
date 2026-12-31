import Foundation

public enum TrampolineError: Error, LocalizedError, Sendable, Equatable {
    case mountedDiskImageLocation(String)
    case invalidBundleLocation(String)
    case backupNotFound(String)
    case plistEncodingFailed(String)

    public var errorDescription: String? {
        switch self {
        case .mountedDiskImageLocation(let path):
            return "yourOS cannot install background services while running from a mounted disk image ('\(path)'). Move yourOS to Applications first."
        case .invalidBundleLocation(let path):
            return "Application bundle location '\(path)' is invalid or inside Trash."
        case .backupNotFound(let path):
            return "No saved Terminal LaunchAgent backup was found at '\(path)'."
        case .plistEncodingFailed(let label):
            return "Could not encode LaunchAgent property list for '\(label)'."
        }
    }
}

public struct BundleLocationRecord: Sendable, Codable, Equatable {
    public let bundlePath: String
    public let bundleIdentifier: String
    public let version: String
    public let updatedAt: String

    public enum CodingKeys: String, CodingKey {
        case bundlePath = "bundle_path"
        case bundleIdentifier = "bundle_identifier"
        case version
        case updatedAt = "updated_at"
    }

    public init(bundlePath: String, bundleIdentifier: String, version: String, updatedAt: String) {
        self.bundlePath = bundlePath
        self.bundleIdentifier = bundleIdentifier
        self.version = version
        self.updatedAt = updatedAt
    }
}

public struct TrampolineInstallReceipts: Sendable, Equatable {
    public let bundleLocationJSONURL: URL
    public let runEngineScriptURL: URL
    public let runWatchdogScriptURL: URL
    public let backendPlistURL: URL

    public init(
        bundleLocationJSONURL: URL,
        runEngineScriptURL: URL,
        runWatchdogScriptURL: URL,
        backendPlistURL: URL
    ) {
        self.bundleLocationJSONURL = bundleLocationJSONURL
        self.runEngineScriptURL = runEngineScriptURL
        self.runWatchdogScriptURL = runWatchdogScriptURL
        self.backendPlistURL = backendPlistURL
    }
}

public struct TerminalPlistBackup: Sendable, Codable, Equatable {
    public let createdAt: String
    public let backedUpBackendPlistPath: String?
    public let backedUpWatchdogPlistPath: String?
    public let originalBackendPlistPath: String
    public let originalWatchdogPlistPath: String

    public var hasAnyPlist: Bool {
        backedUpBackendPlistPath != nil || backedUpWatchdogPlistPath != nil
    }

    public init(
        createdAt: String,
        backedUpBackendPlistPath: String?,
        backedUpWatchdogPlistPath: String?,
        originalBackendPlistPath: String,
        originalWatchdogPlistPath: String
    ) {
        self.createdAt = createdAt
        self.backedUpBackendPlistPath = backedUpBackendPlistPath
        self.backedUpWatchdogPlistPath = backedUpWatchdogPlistPath
        self.originalBackendPlistPath = originalBackendPlistPath
        self.originalWatchdogPlistPath = originalWatchdogPlistPath
    }
}

public struct CodeSignatureInfo: Sendable, Equatable {
    public let isValidStrictSignature: Bool
    public let bundleIdentifier: String?
    public let teamIdentifier: String?
    public let shortVersionString: String?

    public init(
        isValidStrictSignature: Bool,
        bundleIdentifier: String?,
        teamIdentifier: String?,
        shortVersionString: String?
    ) {
        self.isValidStrictSignature = isValidStrictSignature
        self.bundleIdentifier = bundleIdentifier
        self.teamIdentifier = teamIdentifier
        self.shortVersionString = shortVersionString
    }
}

public enum RelocationResolution: Sendable, Equatable {
    case uniqueVerified(URL)
    case ambiguous([URL])
    case noneFound
}

public struct TrampolineInstaller: Sendable {
    public static let defaultMaxLogBytes = 10 * 1024 * 1024 // 10 MB

    public let profile: RuntimeProfile

    public init(profile: RuntimeProfile) {
        self.profile = profile
    }

    public var bundleLocationJSONURL: URL {
        profile.appSupportDirectory.appendingPathComponent("bundle-location.json", isDirectory: false)
    }

    public var runEngineScriptURL: URL {
        profile.appSupportDirectory.appendingPathComponent("run-engine.sh", isDirectory: false)
    }

    public var runWatchdogScriptURL: URL {
        profile.appSupportDirectory.appendingPathComponent("run-watchdog.sh", isDirectory: false)
    }

    public var migrationBackupDirectoryURL: URL {
        profile.appSupportDirectory.appendingPathComponent("migration-backup", isDirectory: true)
    }

    public var migrationBackupManifestURL: URL {
        migrationBackupDirectoryURL.appendingPathComponent("manifest.json", isDirectory: false)
    }

    public static func validateBundleLocation(_ bundleURL: URL) throws -> URL {
        let rawPath = bundleURL.path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !rawPath.isEmpty, rawPath.hasPrefix("/") else {
            throw TrampolineError.invalidBundleLocation(rawPath)
        }

        let standardized = bundleURL.standardizedFileURL
        let resolved = standardized.resolvingSymlinksInPath()

        for candidatePath in [standardized.path, resolved.path] {
            if candidatePath == "/Volumes" || candidatePath.hasPrefix("/Volumes/") {
                throw TrampolineError.mountedDiskImageLocation(candidatePath)
            }
            if candidatePath.contains("/.Trash/") ||
                candidatePath.hasSuffix("/.Trash") ||
                candidatePath.contains("/AppTranslocation/") {
                throw TrampolineError.invalidBundleLocation(candidatePath)
            }
        }

        guard standardized.pathExtension.lowercased() == "app" else {
            throw TrampolineError.invalidBundleLocation(standardized.path)
        }

        return standardized
    }

    @discardableResult
    public func refreshBundleLocation(
        bundleURL: URL,
        version: String = "0.1.0"
    ) throws -> BundleLocationRecord {
        let validatedURL = try Self.validateBundleLocation(bundleURL)
        try FileManager.default.createDirectory(
            at: profile.appSupportDirectory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )

        let record = BundleLocationRecord(
            bundlePath: validatedURL.path,
            bundleIdentifier: profile.bundleIdentifier,
            version: version,
            updatedAt: ISO8601DateFormatter().string(from: Date())
        )
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(record)
        try writeAtomically(data: data, to: bundleLocationJSONURL, permissions: 0o600)
        return record
    }

    @discardableResult
    public func installTrampoline(
        bundleURL: URL,
        version: String = "0.1.0"
    ) throws -> TrampolineInstallReceipts {
        try profile.validateTargetLabel(profile.backendLabel)
        try profile.validateTargetLabel(profile.watchdogLabel)
        let validatedURL = try Self.validateBundleLocation(bundleURL)

        let fm = FileManager.default
        try fm.createDirectory(
            at: profile.appSupportDirectory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        try fm.createDirectory(
            at: profile.logsDirectory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        try fm.createDirectory(
            at: profile.yourosHomeDirectory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        try fm.createDirectory(
            at: profile.launchAgentsDirectory,
            withIntermediateDirectories: true
        )

        try refreshBundleLocation(bundleURL: validatedURL, version: version)

        let engineScript = buildRunEngineScript()
        try writeAtomically(
            data: Data(engineScript.utf8),
            to: runEngineScriptURL,
            permissions: 0o755
        )

        let watchdogScript = buildRunWatchdogScript()
        try writeAtomically(
            data: Data(watchdogScript.utf8),
            to: runWatchdogScriptURL,
            permissions: 0o755
        )

        let backendStdoutURL = profile.logsDirectory.appendingPathComponent("backend.out")
        let backendStderrURL = profile.logsDirectory.appendingPathComponent("backend.err")
        Self.trimOversizedLogIfNeeded(at: backendStdoutURL, maxBytes: Self.defaultMaxLogBytes)
        Self.trimOversizedLogIfNeeded(at: backendStderrURL, maxBytes: Self.defaultMaxLogBytes)

        let backendPlistData = try buildLaunchAgentPlist(
            label: profile.backendLabel,
            programArguments: backgroundProgramArguments(bundleURL: validatedURL),
            stdoutPath: backendStdoutURL.path,
            stderrPath: backendStderrURL.path,
            processType: "Interactive"
        )
        try writeAtomically(data: backendPlistData, to: profile.backendPlistURL, permissions: 0o644)

        // The engine starts its own health checker, so macOS shows one background
        // item instead of two. Remove the separate one older versions installed.
        if fm.fileExists(atPath: profile.watchdogPlistURL.path) {
            try fm.removeItem(at: profile.watchdogPlistURL)
        }

        return TrampolineInstallReceipts(
            bundleLocationJSONURL: bundleLocationJSONURL,
            runEngineScriptURL: runEngineScriptURL,
            runWatchdogScriptURL: runWatchdogScriptURL,
            backendPlistURL: profile.backendPlistURL
        )
    }

    @discardableResult
    public func backupExistingTerminalPlists() throws -> TerminalPlistBackup {
        try profile.validateTargetLabel(profile.backendLabel)
        try profile.validateTargetLabel(profile.watchdogLabel)

        let fm = FileManager.default
        try fm.createDirectory(
            at: migrationBackupDirectoryURL,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )

        var backedUpBackend: String?
        if fm.fileExists(atPath: profile.backendPlistURL.path) {
            let dest = migrationBackupDirectoryURL.appendingPathComponent("backend.plist.bak", isDirectory: false)
            let data = try Data(contentsOf: profile.backendPlistURL)
            try writeAtomically(data: data, to: dest, permissions: 0o600)
            backedUpBackend = dest.path
        }

        var backedUpWatchdog: String?
        if fm.fileExists(atPath: profile.watchdogPlistURL.path) {
            let dest = migrationBackupDirectoryURL.appendingPathComponent("watchdog.plist.bak", isDirectory: false)
            let data = try Data(contentsOf: profile.watchdogPlistURL)
            try writeAtomically(data: data, to: dest, permissions: 0o600)
            backedUpWatchdog = dest.path
        }

        let backup = TerminalPlistBackup(
            createdAt: ISO8601DateFormatter().string(from: Date()),
            backedUpBackendPlistPath: backedUpBackend,
            backedUpWatchdogPlistPath: backedUpWatchdog,
            originalBackendPlistPath: profile.backendPlistURL.path,
            originalWatchdogPlistPath: profile.watchdogPlistURL.path
        )
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let manifestData = try encoder.encode(backup)
        try writeAtomically(data: manifestData, to: migrationBackupManifestURL, permissions: 0o600)
        return backup
    }

    @discardableResult
    public func restoreTerminalPlists() throws -> TerminalPlistBackup {
        try profile.validateTargetLabel(profile.backendLabel)
        try profile.validateTargetLabel(profile.watchdogLabel)

        let fm = FileManager.default
        guard fm.fileExists(atPath: migrationBackupManifestURL.path) else {
            throw TrampolineError.backupNotFound(migrationBackupManifestURL.path)
        }

        let manifestData = try Data(contentsOf: migrationBackupManifestURL)
        let backup = try JSONDecoder().decode(TerminalPlistBackup.self, from: manifestData)

        try fm.createDirectory(at: profile.launchAgentsDirectory, withIntermediateDirectories: true)

        if let backendBackupPath = backup.backedUpBackendPlistPath,
           fm.fileExists(atPath: backendBackupPath) {
            let data = try Data(contentsOf: URL(fileURLWithPath: backendBackupPath))
            try writeAtomically(data: data, to: profile.backendPlistURL, permissions: 0o644)
        } else if fm.fileExists(atPath: profile.backendPlistURL.path) {
            try fm.removeItem(at: profile.backendPlistURL)
        }

        if let watchdogBackupPath = backup.backedUpWatchdogPlistPath,
           fm.fileExists(atPath: watchdogBackupPath) {
            let data = try Data(contentsOf: URL(fileURLWithPath: watchdogBackupPath))
            try writeAtomically(data: data, to: profile.watchdogPlistURL, permissions: 0o644)
        } else if fm.fileExists(atPath: profile.watchdogPlistURL.path) {
            try fm.removeItem(at: profile.watchdogPlistURL)
        }

        return backup
    }

    public func evaluateRelocationCandidates(
        _ candidates: [URL],
        expectedBundleID: String,
        expectedTeamID: String?,
        minimumVersion: String,
        signatureChecker: (URL) -> CodeSignatureInfo?
    ) -> RelocationResolution {
        Self.evaluateRelocationCandidates(
            candidates,
            expectedBundleID: expectedBundleID,
            expectedTeamID: expectedTeamID,
            minimumVersion: minimumVersion,
            signatureChecker: signatureChecker
        )
    }

    public static func evaluateRelocationCandidates(
        _ candidates: [URL],
        expectedBundleID: String,
        expectedTeamID: String?,
        minimumVersion: String,
        signatureChecker: (URL) -> CodeSignatureInfo?
    ) -> RelocationResolution {
        var seenPaths = Set<String>()
        var verified: [URL] = []

        for rawCandidate in candidates {
            guard let validatedURL = try? validateBundleLocation(rawCandidate) else {
                continue
            }
            let canonicalPath = validatedURL.resolvingSymlinksInPath().standardizedFileURL.path
            guard !seenPaths.contains(canonicalPath) else {
                continue
            }
            seenPaths.insert(canonicalPath)

            guard let sigInfo = signatureChecker(validatedURL),
                  sigInfo.isValidStrictSignature else {
                continue
            }
            guard sigInfo.bundleIdentifier == expectedBundleID else {
                continue
            }
            if let requiredTeam = expectedTeamID?.trimmingCharacters(in: .whitespacesAndNewlines),
               !requiredTeam.isEmpty {
                guard sigInfo.teamIdentifier == requiredTeam else {
                    continue
                }
            }
            guard let candidateVersion = sigInfo.shortVersionString?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !candidateVersion.isEmpty,
                  SemanticVersion.compare(candidateVersion, minimumVersion) != .orderedAscending else {
                continue
            }

            verified.append(validatedURL)
        }

        if verified.isEmpty {
            return .noneFound
        }
        if verified.count == 1 {
            return .uniqueVerified(verified[0])
        }
        let sorted = verified.sorted { $0.path < $1.path }
        return .ambiguous(sorted)
    }

    public static func inspectLiveBundleSignature(at bundleURL: URL) -> CodeSignatureInfo? {
        let verifyProc = Process()
        verifyProc.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
        verifyProc.arguments = ["--verify", "--deep", "--strict", bundleURL.path]
        verifyProc.standardOutput = Pipe()
        verifyProc.standardError = Pipe()
        do {
            try verifyProc.run()
            verifyProc.waitUntilExit()
        } catch {
            return nil
        }
        guard verifyProc.terminationStatus == 0 else {
            return CodeSignatureInfo(
                isValidStrictSignature: false,
                bundleIdentifier: nil,
                teamIdentifier: nil,
                shortVersionString: nil
            )
        }

        let detailProc = Process()
        detailProc.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
        detailProc.arguments = ["-dv", "--verbose=2", bundleURL.path]
        let errPipe = Pipe()
        detailProc.standardOutput = Pipe()
        detailProc.standardError = errPipe
        var teamID: String?
        var signedIdentifier: String?
        if (try? detailProc.run()) != nil {
            let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
            detailProc.waitUntilExit()
            let output = String(data: errData, encoding: .utf8) ?? ""
            for line in output.splitlines() {
                if line.hasPrefix("TeamIdentifier=") {
                    let value = String(line.dropFirst("TeamIdentifier=".count)).trimmingCharacters(in: .whitespaces)
                    if !value.isEmpty && value != "not set" {
                        teamID = value
                    }
                } else if line.hasPrefix("Identifier=") {
                    let value = String(line.dropFirst("Identifier=".count)).trimmingCharacters(in: .whitespaces)
                    if !value.isEmpty {
                        signedIdentifier = value
                    }
                }
            }
        }

        let infoPlistURL = bundleURL
            .appendingPathComponent("Contents", isDirectory: true)
            .appendingPathComponent("Info.plist", isDirectory: false)
        var plistDict: [String: Any] = [:]
        if let plistData = try? Data(contentsOf: infoPlistURL),
           let parsed = try? PropertyListSerialization.propertyList(from: plistData, format: nil) as? [String: Any] {
            plistDict = parsed
        }
        let bundleID = (plistDict["CFBundleIdentifier"] as? String) ?? signedIdentifier
        let shortVersion = (plistDict["CFBundleShortVersionString"] as? String) ?? (plistDict["CFBundleVersion"] as? String)

        return CodeSignatureInfo(
            isValidStrictSignature: true,
            bundleIdentifier: bundleID,
            teamIdentifier: teamID,
            shortVersionString: shortVersion
        )
    }

    public func buildRunEngineScript() -> String {
        let bundleJSONPath = shellSingleQuote(bundleLocationJSONURL.path)
        let yourosHomePath = shellSingleQuote(profile.yourosHomeDirectory.path)
        let watchdogScriptPath = shellSingleQuote(runWatchdogScriptURL.path)
        let watchdogStateDir = shellSingleQuote(
            profile.appSupportDirectory.appendingPathComponent("watchdog-state", isDirectory: true).path
        )
        let portString = String(profile.port)
        let defaultMaxLogBytesString = String(Self.defaultMaxLogBytes)

        var extraExports: [String] = []
        if profile.port != RuntimeProfile.releasePort {
            let corsOrigins = "http://127.0.0.1:\(profile.port),http://localhost:\(profile.port)"
            extraExports.append("export CORS_ALLOWED_ORIGINS=\(shellSingleQuote(corsOrigins))")
        }
        if profile.disableExternalDispatch {
            extraExports.append("export YOUROS_DISABLE_EXTERNAL_DISPATCH=1")
        }
        if let defaultWorkspace = profile.defaultWorkspaceDirectory {
            let quotedWorkspace = shellSingleQuote(defaultWorkspace.path)
            extraExports.append("if [ -z \"${OSTK_PROJECT_ROOT:-}\" ]; then")
            extraExports.append("    export OSTK_PROJECT_ROOT=\(quotedWorkspace)")
            extraExports.append("fi")
            extraExports.append("/bin/mkdir -p \"$OSTK_PROJECT_ROOT\"")
        }

        let extraExportsBlock = extraExports.isEmpty ? "" : (extraExports.joined(separator: "\n") + "\n")

        return """
        #!/bin/bash
        set -euo pipefail

        BUNDLE_JSON=\(bundleJSONPath)
        if [ ! -f "$BUNDLE_JSON" ]; then
            echo "yourOS bundle location file is missing at $BUNDLE_JSON" >&2
            exit 78
        fi

        BUNDLE_PATH="$(/usr/bin/plutil -extract bundle_path raw -o - "$BUNDLE_JSON" 2>/dev/null || true)"
        if [ -z "$BUNDLE_PATH" ]; then
            echo "yourOS bundle_path entry is empty in $BUNDLE_JSON" >&2
            exit 78
        fi

        case "$BUNDLE_PATH" in
            /Volumes/*|/Volumes|*/.Trash/*|*/.Trash|*/AppTranslocation/*)
                echo "Refusing to launch engine from invalid bundle path: $BUNDLE_PATH" >&2
                exit 78
                ;;
        esac

        if [ ! -d "$BUNDLE_PATH" ] || [ ! -x "$BUNDLE_PATH/Contents/MacOS/yourOS" ]; then
            echo "Verified yourOS application bundle was not found at $BUNDLE_PATH" >&2
            exit 78
        fi

        PYTHON_BIN="$BUNDLE_PATH/Contents/Resources/runtime/python/bin/python3.13"
        if [ ! -x "$PYTHON_BIN" ]; then
            PYTHON_BIN="$BUNDLE_PATH/Contents/Resources/runtime/python/bin/python3"
        fi
        if [ ! -x "$PYTHON_BIN" ]; then
            echo "Bundled Python 3.13 runtime was not found inside $BUNDLE_PATH" >&2
            exit 78
        fi

        export YOUROS_BUNDLE_MODE=1
        export YOUROS_INSTALL_METHOD=mac_app
        export MYOS_ENV=production
        export YOUROS_BUNDLE_PATH="$BUNDLE_PATH"
        export YOUROS_HOME=\(yourosHomePath)
        export YOUROS_DIST_DIR="$BUNDLE_PATH/Contents/Resources/dist"
        export YOUROS_APP_ASSETS_DIR="$BUNDLE_PATH/Contents/Resources/assets"
        export YOUROS_MIGRATIONS_DIR="$BUNDLE_PATH/Contents/Resources/assets/migrations"
        export YOUROS_BIN_DIR="$BUNDLE_PATH/Contents/Resources/runtime/bin"
        export PORT=\(portString)
        export YOUROS_PORT=\(portString)
        \(extraExportsBlock)export PATH="$BUNDLE_PATH/Contents/Resources/runtime/bin:$BUNDLE_PATH/Contents/Resources/runtime/python/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        # On a Mac without Apple's developer tools, /usr/bin/git is a placeholder
        # that opens an "install developer tools" window every time it runs. Use
        # one that quietly says git is missing until the tools are there.
        if ! /usr/bin/xcode-select -p >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/git ]; then
            export PATH="$BUNDLE_PATH/Contents/Resources/runtime/no-git:$PATH"
        fi
        export PYTHONPATH="$BUNDLE_PATH/Contents/Resources/api:$BUNDLE_PATH/Contents/Resources/runtime/site-packages"
        export PYTHONDONTWRITEBYTECODE=1

        WATCHDOG_STATE_DIR=\(watchdogStateDir)
        /bin/mkdir -p "$YOUROS_HOME/logs" "$WATCHDOG_STATE_DIR"
        cd "$YOUROS_HOME"

        trim_log_if_needed() {
            local log_file="$1"
            local max_bytes="${YOUROS_MAX_LOG_BYTES:-\(defaultMaxLogBytesString)}"
            [ -f "$log_file" ] || return 0
            local size
            size=$(/usr/bin/stat -f%z "$log_file" 2>/dev/null || echo 0)
            if [ "$size" -gt "$max_bytes" ]; then
                local keep_bytes=$((max_bytes / 2))
                local tmp_file="${log_file}.trim.$$"
                if /usr/bin/tail -c "$keep_bytes" "$log_file" > "$tmp_file" 2>/dev/null; then
                    /bin/cat "$tmp_file" > "$log_file" 2>/dev/null || : > "$log_file"
                    /bin/rm -f "$tmp_file" 2>/dev/null || true
                else
                    : > "$log_file" 2>/dev/null || true
                fi
            fi
        }

        trim_log_if_needed "$YOUROS_HOME/logs/backend.err"
        trim_log_if_needed "$YOUROS_HOME/logs/backend.out"
        trim_log_if_needed "$YOUROS_HOME/logs/watchdog.err"
        trim_log_if_needed "$YOUROS_HOME/logs/watchdog.out"

        # Record the engine PID where backend_watchdog.sh looks for it (exec keeps $$).
        ENGINE_PID=$$
        printf '%s\\n' "$ENGINE_PID" > "$WATCHDOG_STATE_DIR/youros-backend-\(portString).pid"

        # Health checker, in the same background item. It ends with the engine.
        (
            while kill -0 "$ENGINE_PID" 2>/dev/null; do
                trim_log_if_needed "$YOUROS_HOME/logs/backend.err"
                trim_log_if_needed "$YOUROS_HOME/logs/backend.out"
                trim_log_if_needed "$YOUROS_HOME/logs/watchdog.err"
                trim_log_if_needed "$YOUROS_HOME/logs/watchdog.out"
                /bin/bash \(watchdogScriptPath) || true
                sleep 30
            done
        ) >> "$YOUROS_HOME/logs/watchdog.out" 2>> "$YOUROS_HOME/logs/watchdog.err" < /dev/null &

        exec "$PYTHON_BIN" -m uvicorn main:app --host 127.0.0.1 --port \(portString) --timeout-keep-alive 75 --timeout-graceful-shutdown 5 --no-access-log
        """ + "\n"
    }

    public func buildRunWatchdogScript() -> String {
        let bundleJSONPath = shellSingleQuote(bundleLocationJSONURL.path)
        let yourosHomePath = shellSingleQuote(profile.yourosHomeDirectory.path)
        let watchdogStateDir = shellSingleQuote(
            profile.appSupportDirectory.appendingPathComponent("watchdog-state", isDirectory: true).path
        )
        let portString = String(profile.port)
        let healthURL = shellSingleQuote("http://127.0.0.1:\(profile.port)/api/health")

        return """
        #!/bin/bash
        set -euo pipefail

        BUNDLE_JSON=\(bundleJSONPath)
        if [ ! -f "$BUNDLE_JSON" ]; then
            echo "yourOS bundle location file is missing at $BUNDLE_JSON" >&2
            exit 78
        fi

        BUNDLE_PATH="$(/usr/bin/plutil -extract bundle_path raw -o - "$BUNDLE_JSON" 2>/dev/null || true)"
        if [ -z "$BUNDLE_PATH" ]; then
            echo "yourOS bundle_path entry is empty in $BUNDLE_JSON" >&2
            exit 78
        fi

        case "$BUNDLE_PATH" in
            /Volumes/*|/Volumes|*/.Trash/*|*/.Trash|*/AppTranslocation/*)
                echo "Refusing to launch watchdog from invalid bundle path: $BUNDLE_PATH" >&2
                exit 78
                ;;
        esac

        WATCHDOG_SCRIPT="$BUNDLE_PATH/Contents/Resources/assets/scripts/backend_watchdog.sh"
        if [ ! -f "$WATCHDOG_SCRIPT" ]; then
            echo "Bundled watchdog script was not found at $WATCHDOG_SCRIPT" >&2
            exit 78
        fi

        export YOUROS_HOME=\(yourosHomePath)
        export YOUROS_WATCHDOG_KILL_ONLY=1
        export YOUROS_WATCHDOG_BACKEND_PORT=\(portString)
        export YOUROS_WATCHDOG_HEALTH_URL=\(healthURL)
        export YOUROS_WATCHDOG_STATE_DIR=\(watchdogStateDir)

        /bin/mkdir -p "$YOUROS_HOME" "$YOUROS_WATCHDOG_STATE_DIR"
        exec /bin/bash "$WATCHDOG_SCRIPT"
        """ + "\n"
    }

    /// Starts the script through the signed helper inside yourOS.app, so macOS
    /// calls the background item "yourOS" rather than "run-engine.sh".
    private func backgroundProgramArguments(bundleURL: URL) -> [String] {
        let helper = bundleURL.appendingPathComponent("Contents/MacOS/yourOS-background", isDirectory: false)
        guard FileManager.default.isExecutableFile(atPath: helper.path) else {
            return [runEngineScriptURL.path]
        }
        return [helper.path, runEngineScriptURL.path]
    }

    private func buildLaunchAgentPlist(
        label: String,
        programArguments: [String],
        stdoutPath: String,
        stderrPath: String,
        processType: String
    ) throws -> Data {
        let plist: [String: Any] = [
            "Label": label,
            "ProgramArguments": programArguments,
            "AssociatedBundleIdentifiers": [profile.bundleIdentifier],
            "RunAtLoad": true,
            "KeepAlive": true,
            "WorkingDirectory": profile.yourosHomeDirectory.path,
            "StandardOutPath": stdoutPath,
            "StandardErrorPath": stderrPath,
            "ProcessType": processType,
        ]
        do {
            return try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
        } catch {
            throw TrampolineError.plistEncodingFailed(label)
        }
    }

    private func writeAtomically(data: Data, to destinationURL: URL, permissions: Int) throws {
        let fm = FileManager.default
        // macOS announces a background item again whenever its file changes, so
        // leave an identical file alone.
        if let current = try? Data(contentsOf: destinationURL), current == data {
            try fm.setAttributes([.posixPermissions: permissions], ofItemAtPath: destinationURL.path)
            return
        }
        let parent = destinationURL.deletingLastPathComponent()
        try fm.createDirectory(at: parent, withIntermediateDirectories: true)

        let tempURL = parent.appendingPathComponent(".\(destinationURL.lastPathComponent).\(UUID().uuidString).tmp")
        try data.write(to: tempURL, options: .atomic)
        try fm.setAttributes([.posixPermissions: permissions], ofItemAtPath: tempURL.path)
        if fm.fileExists(atPath: destinationURL.path) {
            _ = try fm.replaceItemAt(destinationURL, withItemAt: tempURL)
        } else {
            try fm.moveItem(at: tempURL, to: destinationURL)
        }
        try fm.setAttributes([.posixPermissions: permissions], ofItemAtPath: destinationURL.path)
    }

    private func shellSingleQuote(_ value: String) -> String {
        let escaped = value.replacingOccurrences(of: "'", with: "'\"'\"'")
        return "'\(escaped)'"
    }

    public static func trimOversizedLogIfNeeded(at logURL: URL, maxBytes: Int) {
        let fm = FileManager.default
        guard maxBytes > 0,
              let attrs = try? fm.attributesOfItem(atPath: logURL.path),
              let fileSize = (attrs[.size] as? NSNumber)?.intValue,
              fileSize > maxBytes else {
            return
        }
        let keepBytes = max(1, maxBytes / 2)
        guard let handle = try? FileHandle(forUpdating: logURL) else {
            return
        }
        defer { try? handle.close() }
        let offset = UInt64(max(0, fileSize - keepBytes))
        do {
            try handle.seek(toOffset: offset)
            let tail = try handle.readToEnd() ?? Data()
            try handle.seek(toOffset: 0)
            try handle.write(contentsOf: tail)
            try handle.truncate(atOffset: UInt64(tail.count))
        } catch {
            // Best-effort log trim; never block startup.
        }
    }
}

private extension String {
    func splitlines() -> [String] {
        components(separatedBy: .newlines)
    }
}
