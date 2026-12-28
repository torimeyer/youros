import Darwin
import Foundation

public enum LaunchdError: Error, LocalizedError, Sendable, Equatable {
    case lockAcquisitionFailed(path: String, errnoValue: Int32)
    case lockTimedOut(path: String)
    case commandFailed(command: [String], exitCode: Int32, stderr: String)
    case postStartVerificationFailed(label: String)
    case postStopVerificationFailed(label: String)
    case postRestartVerificationFailed(label: String)
    case safetyBlockInTestEnvironment([String])

    public var errorDescription: String? {
        switch self {
        case .lockAcquisitionFailed(let path, let err):
            return "Could not open or lock lifecycle lock at '\(path)' (errno \(err))."
        case .lockTimedOut(let path):
            return "Timed out waiting for lifecycle lock at '\(path)'."
        case .commandFailed(let cmd, let code, let stderr):
            let trimmed = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
            let joined = cmd.joined(separator: " ")
            if trimmed.isEmpty {
                return "Command '\(joined)' exited with code \(code)."
            }
            return "Command '\(joined)' exited with code \(code): \(trimmed)"
        case .postStartVerificationFailed(let label):
            return "Service '\(label)' did not report as loaded after start."
        case .postStopVerificationFailed(let label):
            return "Service '\(label)' remained loaded after stop."
        case .postRestartVerificationFailed(let label):
            return "Service '\(label)' did not report as loaded after restart."
        case .safetyBlockInTestEnvironment(let cmd):
            return "Blocked execution of production launchctl command during test run: \(cmd.joined(separator: " "))."
        }
    }
}

@_silgen_name("flock")
private func posixFlock(_ fd: Int32, _ operation: Int32) -> Int32

public final class FileLock {
    public let lockURL: URL
    private var fileDescriptor: Int32 = -1

    public init(lockURL: URL) {
        self.lockURL = lockURL
    }

    deinit {
        unlock()
    }

    public var isLocked: Bool {
        fileDescriptor >= 0
    }

    public func lock(timeoutSeconds: TimeInterval = 10.0) throws {
        guard fileDescriptor < 0 else {
            return
        }

        let parentDir = lockURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(
            at: parentDir,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )

        let fd = Darwin.open(lockURL.path, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR)
        guard fd >= 0 else {
            throw LaunchdError.lockAcquisitionFailed(path: lockURL.path, errnoValue: errno)
        }
        _ = Darwin.fchmod(fd, S_IRUSR | S_IWUSR)

        if timeoutSeconds <= 0 {
            if posixFlock(fd, LOCK_EX) != 0 {
                let err = errno
                Darwin.close(fd)
                throw LaunchdError.lockAcquisitionFailed(path: lockURL.path, errnoValue: err)
            }
            fileDescriptor = fd
            return
        }

        let deadline = Date().addingTimeInterval(timeoutSeconds)
        while true {
            if posixFlock(fd, LOCK_EX | LOCK_NB) == 0 {
                fileDescriptor = fd
                return
            }
            let err = errno
            if err != EWOULDBLOCK && err != EINTR {
                Darwin.close(fd)
                throw LaunchdError.lockAcquisitionFailed(path: lockURL.path, errnoValue: err)
            }
            if Date() >= deadline {
                Darwin.close(fd)
                throw LaunchdError.lockTimedOut(path: lockURL.path)
            }
            usleep(10_000)
        }
    }

    public func unlock() {
        guard fileDescriptor >= 0 else {
            return
        }
        _ = posixFlock(fileDescriptor, LOCK_UN)
        _ = Darwin.close(fileDescriptor)
        fileDescriptor = -1
    }

    public static func withExclusiveLock<T>(
        at lockURL: URL,
        timeoutSeconds: TimeInterval = 10.0,
        body: () throws -> T
    ) throws -> T {
        let lock = FileLock(lockURL: lockURL)
        try lock.lock(timeoutSeconds: timeoutSeconds)
        defer { lock.unlock() }
        return try body()
    }

    public static func withExclusiveLock<T>(
        at lockURL: URL,
        timeoutSeconds: TimeInterval = 10.0,
        body: () async throws -> T
    ) async throws -> T {
        let lock = FileLock(lockURL: lockURL)
        try lock.lock(timeoutSeconds: timeoutSeconds)
        defer { lock.unlock() }
        return try await body()
    }
}

public struct CommandExecutionResult: Sendable, Equatable {
    public let command: [String]
    public let exitCode: Int32
    public let stdout: String
    public let stderr: String

    public init(command: [String], exitCode: Int32, stdout: String = "", stderr: String = "") {
        self.command = command
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
    }
}

public protocol CommandRunning: Sendable {
    func run(_ arguments: [String]) async throws -> CommandExecutionResult
}

public extension CommandRunning {
    func run(_ executable: String, arguments: [String]) async throws -> CommandExecutionResult {
        try await run([executable] + arguments)
    }
}

public struct ProcessCommandRunner: CommandRunning, Sendable {
    public init() {}

    public func run(_ arguments: [String]) async throws -> CommandExecutionResult {
        guard let executable = arguments.first, !executable.isEmpty else {
            return CommandExecutionResult(command: arguments, exitCode: 1, stderr: "Missing executable")
        }

        if ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil,
           executable.hasSuffix("launchctl") {
            let joined = arguments.joined(separator: " ")
            if joined.contains(RuntimeProfile.releaseBackendLabel) ||
                joined.contains(RuntimeProfile.releaseWatchdogLabel) {
                throw LaunchdError.safetyBlockInTestEnvironment(arguments)
            }
        }

        return try await withCheckedThrowingContinuation { continuation in
            let process = Process()
            process.executableURL = URL(fileURLWithPath: executable)
            process.arguments = Array(arguments.dropFirst())

            let stdoutPipe = Pipe()
            let stderrPipe = Pipe()
            process.standardOutput = stdoutPipe
            process.standardError = stderrPipe

            let stdoutBox = LockedDataBox()
            let stderrBox = LockedDataBox()

            stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
                let chunk = handle.availableData
                if !chunk.isEmpty {
                    stdoutBox.append(chunk)
                }
            }
            stderrPipe.fileHandleForReading.readabilityHandler = { handle in
                let chunk = handle.availableData
                if !chunk.isEmpty {
                    stderrBox.append(chunk)
                }
            }

            process.terminationHandler = { finished in
                stdoutPipe.fileHandleForReading.readabilityHandler = nil
                stderrPipe.fileHandleForReading.readabilityHandler = nil

                let remainingOut = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
                if !remainingOut.isEmpty {
                    stdoutBox.append(remainingOut)
                }
                let remainingErr = stderrPipe.fileHandleForReading.readDataToEndOfFile()
                if !remainingErr.isEmpty {
                    stderrBox.append(remainingErr)
                }

                let stdout = String(data: stdoutBox.snapshot(), encoding: .utf8) ?? ""
                let stderr = String(data: stderrBox.snapshot(), encoding: .utf8) ?? ""
                continuation.resume(
                    returning: CommandExecutionResult(
                        command: arguments,
                        exitCode: finished.terminationStatus,
                        stdout: stdout,
                        stderr: stderr
                    )
                )
            }

            do {
                try process.run()
            } catch {
                stdoutPipe.fileHandleForReading.readabilityHandler = nil
                stderrPipe.fileHandleForReading.readabilityHandler = nil
                continuation.resume(throwing: error)
            }
        }
    }
}

private final class LockedDataBox: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()

    func append(_ chunk: Data) {
        lock.lock()
        data.append(chunk)
        lock.unlock()
    }

    func snapshot() -> Data {
        lock.lock()
        defer { lock.unlock() }
        return data
    }
}

public struct LaunchdController: Sendable {
    public static let launchctlBinary = "/bin/launchctl"
    private static let notLoadedExitCodes: Set<Int32> = [3, 113]
    private static let notLoadedMarkers: [String] = [
        "could not find service",
        "no such process",
        "service cannot be found",
    ]
    private static let alreadyLoadedExitCodes: Set<Int32> = [37, 134]
    private static let alreadyLoadedMarkers: [String] = [
        "service already loaded",
        "operation already in progress",
        "already bootstrapped",
    ]

    public let profile: RuntimeProfile
    public let runner: any CommandRunning
    public let lockTimeoutSeconds: TimeInterval
    public let stopUnloadTimeoutSeconds: TimeInterval
    public let stopUnloadPollIntervalSeconds: TimeInterval

    public init(
        profile: RuntimeProfile,
        runner: any CommandRunning = ProcessCommandRunner(),
        lockTimeoutSeconds: TimeInterval = 10.0,
        stopUnloadTimeoutSeconds: TimeInterval = 8.0,
        stopUnloadPollIntervalSeconds: TimeInterval = 0.2
    ) {
        self.profile = profile
        self.runner = runner
        self.lockTimeoutSeconds = lockTimeoutSeconds
        self.stopUnloadTimeoutSeconds = stopUnloadTimeoutSeconds
        self.stopUnloadPollIntervalSeconds = stopUnloadPollIntervalSeconds
    }

    public func validateProfileLabels() throws {
        try profile.validateTargetLabel(profile.backendLabel)
        try profile.validateTargetLabel(profile.watchdogLabel)
    }

    public func buildStopCommands(uid: uid_t = Darwin.getuid()) throws -> [[String]] {
        try validateProfileLabels()
        let watchdogTarget = "gui/\(uid)/\(profile.watchdogLabel)"
        let backendTarget = "gui/\(uid)/\(profile.backendLabel)"
        return [
            [Self.launchctlBinary, "disable", watchdogTarget],
            [Self.launchctlBinary, "bootout", watchdogTarget],
            [Self.launchctlBinary, "disable", backendTarget],
            [Self.launchctlBinary, "bootout", backendTarget],
        ]
    }

    public func buildStartCommands(
        uid: uid_t = Darwin.getuid(),
        backendPlistPath: String,
        watchdogPlistPath: String,
        includeWatchdog: Bool = false
    ) throws -> [[String]] {
        try validateProfileLabels()
        let domainTarget = "gui/\(uid)"
        let backendTarget = "gui/\(uid)/\(profile.backendLabel)"
        var commands: [[String]] = [
            [Self.launchctlBinary, "enable", backendTarget],
            [Self.launchctlBinary, "bootstrap", domainTarget, backendPlistPath],
        ]
        if includeWatchdog {
            let watchdogTarget = "gui/\(uid)/\(profile.watchdogLabel)"
            commands.append([Self.launchctlBinary, "enable", watchdogTarget])
            commands.append([Self.launchctlBinary, "bootstrap", domainTarget, watchdogPlistPath])
        }
        return commands
    }

    public func buildRestartCommands(
        uid: uid_t = Darwin.getuid(),
        includeWatchdog: Bool = false
    ) throws -> [[String]] {
        try validateProfileLabels()
        let backendTarget = "gui/\(uid)/\(profile.backendLabel)"
        var commands: [[String]] = [
            [Self.launchctlBinary, "kickstart", "-k", backendTarget],
        ]
        if includeWatchdog {
            let watchdogTarget = "gui/\(uid)/\(profile.watchdogLabel)"
            commands.append([Self.launchctlBinary, "kickstart", "-k", watchdogTarget])
        }
        return commands
    }

    public func isServiceLoaded(label: String, uid: uid_t = Darwin.getuid()) async throws -> Bool {
        try profile.validateTargetLabel(label)
        let target = "gui/\(uid)/\(label)"
        let result = try await runner.run([Self.launchctlBinary, "print", target])
        return result.exitCode == 0
    }

    public func waitForServiceUnload(
        label: String,
        uid: uid_t = Darwin.getuid(),
        timeoutSeconds: TimeInterval? = nil,
        pollIntervalSeconds: TimeInterval? = nil
    ) async throws {
        let effectiveTimeout = max(0, timeoutSeconds ?? stopUnloadTimeoutSeconds)
        let effectivePoll = max(0.001, pollIntervalSeconds ?? stopUnloadPollIntervalSeconds)
        let deadline = Date().addingTimeInterval(effectiveTimeout)

        while true {
            let loaded = try await isServiceLoaded(label: label, uid: uid)
            if !loaded {
                return
            }
            let remaining = deadline.timeIntervalSinceNow
            if remaining <= 0 {
                throw LaunchdError.postStopVerificationFailed(label: label)
            }
            let sleepSeconds = min(effectivePoll, remaining)
            let sleepNanoseconds = UInt64(max(1_000_000, sleepSeconds * 1_000_000_000))
            try await Task.sleep(nanoseconds: sleepNanoseconds)
        }
    }

    public func startEngine(
        uid: uid_t = Darwin.getuid(),
        backendPlistPath: String? = nil,
        watchdogPlistPath: String? = nil,
        includeWatchdog: Bool = false
    ) async throws {
        try validateProfileLabels()
        let resolvedBackendPlist = backendPlistPath ?? profile.backendPlistURL.path
        let resolvedWatchdogPlist = watchdogPlistPath ?? profile.watchdogPlistURL.path
        let commands = try buildStartCommands(
            uid: uid,
            backendPlistPath: resolvedBackendPlist,
            watchdogPlistPath: resolvedWatchdogPlist,
            includeWatchdog: includeWatchdog
        )

        try await FileLock.withExclusiveLock(
            at: profile.lifecycleLockURL,
            timeoutSeconds: lockTimeoutSeconds
        ) {
            for command in commands {
                let result = try await runner.run(command)
                if result.exitCode == 0 {
                    continue
                }
                let action = command.count > 1 ? command[1] : ""
                if action == "bootstrap" && Self.isAlreadyLoaded(result) {
                    // Start a previously loaded but non-running job without -k so healthy peers are never killed.
                    let label = (command.last == resolvedWatchdogPlist)
                        ? profile.watchdogLabel
                        : profile.backendLabel
                    let nonDestructiveKick = [Self.launchctlBinary, "kickstart", "gui/\(uid)/\(label)"]
                    let kickResult = try await runner.run(nonDestructiveKick)
                    if kickResult.exitCode != 0 {
                        throw LaunchdError.commandFailed(
                            command: nonDestructiveKick,
                            exitCode: kickResult.exitCode,
                            stderr: kickResult.stderr
                        )
                    }
                    continue
                }
                throw LaunchdError.commandFailed(
                    command: command,
                    exitCode: result.exitCode,
                    stderr: result.stderr
                )
            }

            let backendLoaded = try await isServiceLoaded(label: profile.backendLabel, uid: uid)
            guard backendLoaded else {
                throw LaunchdError.postStartVerificationFailed(label: profile.backendLabel)
            }
            if includeWatchdog {
                let watchdogLoaded = try await isServiceLoaded(label: profile.watchdogLabel, uid: uid)
                guard watchdogLoaded else {
                    throw LaunchdError.postStartVerificationFailed(label: profile.watchdogLabel)
                }
            }
        }
    }

    public func stopEngine(uid: uid_t = Darwin.getuid()) async throws {
        try validateProfileLabels()
        let commands = try buildStopCommands(uid: uid)

        try await FileLock.withExclusiveLock(
            at: profile.lifecycleLockURL,
            timeoutSeconds: lockTimeoutSeconds
        ) {
            for command in commands {
                let result = try await runner.run(command)
                if result.exitCode == 0 {
                    continue
                }
                let action = command.count > 1 ? command[1] : ""
                if action == "bootout" && Self.isNotLoaded(result) {
                    continue
                }
                throw LaunchdError.commandFailed(
                    command: command,
                    exitCode: result.exitCode,
                    stderr: result.stderr
                )
            }

            try await waitForServiceUnload(label: profile.watchdogLabel, uid: uid)
            try await waitForServiceUnload(label: profile.backendLabel, uid: uid)
        }
    }

    public func restartEngine(
        uid: uid_t = Darwin.getuid(),
        includeWatchdog: Bool = false
    ) async throws {
        try validateProfileLabels()
        let commands = try buildRestartCommands(uid: uid, includeWatchdog: includeWatchdog)

        try await FileLock.withExclusiveLock(
            at: profile.lifecycleLockURL,
            timeoutSeconds: lockTimeoutSeconds
        ) {
            for command in commands {
                let result = try await runner.run(command)
                if result.exitCode == 0 {
                    continue
                }
                let target = command.last ?? ""
                if target.hasSuffix("/\(profile.watchdogLabel)") && Self.isNotLoaded(result) {
                    continue
                }
                throw LaunchdError.commandFailed(
                    command: command,
                    exitCode: result.exitCode,
                    stderr: result.stderr
                )
            }

            let backendLoaded = try await isServiceLoaded(label: profile.backendLabel, uid: uid)
            guard backendLoaded else {
                throw LaunchdError.postRestartVerificationFailed(label: profile.backendLabel)
            }
        }
    }

    private static func isNotLoaded(_ result: CommandExecutionResult) -> Bool {
        if notLoadedExitCodes.contains(result.exitCode) {
            return true
        }
        let combined = "\(result.stdout)\n\(result.stderr)".lowercased()
        return notLoadedMarkers.contains { combined.contains($0) }
    }

    private static func isAlreadyLoaded(_ result: CommandExecutionResult) -> Bool {
        if alreadyLoadedExitCodes.contains(result.exitCode) {
            return true
        }
        let combined = "\(result.stdout)\n\(result.stderr)".lowercased()
        return alreadyLoadedMarkers.contains { combined.contains($0) }
    }
}
