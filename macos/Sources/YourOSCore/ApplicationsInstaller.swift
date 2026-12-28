import Foundation

public enum ApplicationsInstallerError: Error, LocalizedError, Sendable, Equatable {
    case notAnApp(String)
    case differentAppInTheWay(String)
    case noWritableFolder

    public var errorDescription: String? {
        switch self {
        case .notAnApp(let path):
            return "yourOS could not read its own files at \(path)."
        case .differentAppInTheWay(let path):
            return "A different app named yourOS is already at \(path). Rename or remove it, then try again."
        case .noWritableFolder:
            return "This Mac account is not allowed to add apps to the Applications folder."
        }
    }
}

/// Moves yourOS into Applications when someone opens it straight from the
/// downloaded disk image, so they never have to drag it or hunt for it.
public struct ApplicationsInstaller {
    public let applicationsDirectories: [URL]
    private let discardExisting: (URL) throws -> Void

    public init(
        applicationsDirectories: [URL] = ApplicationsInstaller.defaultDirectories,
        discardExisting: @escaping (URL) throws -> Void = { url in
            try FileManager.default.trashItem(at: url, resultingItemURL: nil)
        }
    ) {
        self.applicationsDirectories = applicationsDirectories
        self.discardExisting = discardExisting
    }

    /// The shared Applications folder, then the person's own one for accounts
    /// that cannot change the shared folder.
    public static var defaultDirectories: [URL] {
        [
            URL(fileURLWithPath: "/Applications", isDirectory: true),
            FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Applications", isDirectory: true),
        ]
    }

    /// Returns the installed app to open. A newer installed copy is kept.
    public func install(from source: URL) throws -> URL {
        let fm = FileManager.default
        guard let sourceInfo = Self.info(of: source) else {
            throw ApplicationsInstallerError.notAnApp(source.path)
        }
        guard let folder = applicationsDirectories.first(where: Self.canWrite(to:)) else {
            throw ApplicationsInstallerError.noWritableFolder
        }

        let destination = folder.appendingPathComponent("yourOS.app", isDirectory: true)
        let hasExisting = fm.fileExists(atPath: destination.path)
        if hasExisting {
            guard let existing = Self.info(of: destination), existing.identifier == sourceInfo.identifier else {
                throw ApplicationsInstallerError.differentAppInTheWay(destination.path)
            }
            if SemanticVersion.compare(existing.version, sourceInfo.version) == .orderedDescending {
                return destination
            }
        }

        // Finish the slow copy under a hidden name first, so an interrupted copy
        // never leaves a broken yourOS.app or removes the working one.
        let staging = folder.appendingPathComponent(".yourOS-\(UUID().uuidString).app", isDirectory: true)
        defer { try? fm.removeItem(at: staging) }
        try fm.copyItem(at: source, to: staging)
        // The person already approved this app by opening it. Clearing the
        // download flag stops macOS from running the copy from a hidden folder.
        removexattr(staging.path, "com.apple.quarantine", 0)

        if hasExisting {
            try discardExisting(destination)
        }
        try fm.moveItem(at: staging, to: destination)
        return destination
    }

    private static func canWrite(to folder: URL) -> Bool {
        let fm = FileManager.default
        if !fm.fileExists(atPath: folder.path) {
            try? fm.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        return fm.isWritableFile(atPath: folder.path)
    }

    private static func info(of app: URL) -> (identifier: String, version: String)? {
        let plistURL = app.appendingPathComponent("Contents/Info.plist")
        guard let data = try? Data(contentsOf: plistURL),
              let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              let identifier = plist["CFBundleIdentifier"] as? String,
              let version = plist["CFBundleShortVersionString"] as? String
        else {
            return nil
        }
        return (identifier, version)
    }
}
