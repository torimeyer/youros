import Foundation
import XCTest
@testable import YourOSCore

final class ApplicationsInstallerTests: XCTestCase {
    private var tempDir: URL!
    private var applications: URL!

    override func setUpWithError() throws {
        tempDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("youros-installer-\(UUID().uuidString)", isDirectory: true)
        applications = tempDir.appendingPathComponent("Applications", isDirectory: true)
        try FileManager.default.createDirectory(at: applications, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: tempDir)
    }

    private func makeApp(in folder: String, bundleID: String = "com.getyouros.desktop", version: String) throws -> URL {
        let app = tempDir.appendingPathComponent("\(folder)/yourOS.app", isDirectory: true)
        try writeApp(at: app, bundleID: bundleID, version: version)
        return app
    }

    private func writeApp(at app: URL, bundleID: String, version: String) throws {
        let contents = app.appendingPathComponent("Contents", isDirectory: true)
        try FileManager.default.createDirectory(at: contents, withIntermediateDirectories: true)
        let plist: [String: Any] = ["CFBundleIdentifier": bundleID, "CFBundleShortVersionString": version]
        try PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0)
            .write(to: contents.appendingPathComponent("Info.plist"))
    }

    private func version(of app: URL) throws -> String? {
        let data = try Data(contentsOf: app.appendingPathComponent("Contents/Info.plist"))
        let plist = try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        return plist?["CFBundleShortVersionString"] as? String
    }

    private func makeInstaller(discarded: @escaping (URL) -> Void = { _ in }) -> ApplicationsInstaller {
        ApplicationsInstaller(applicationsDirectories: [applications]) { url in
            discarded(url)
            try FileManager.default.removeItem(at: url)
        }
    }

    func testCopiesAppAndClearsDownloadFlagSoItOpensWithoutASecondPrompt() throws {
        let source = try makeApp(in: "disk", version: "5.19.1")
        let flag = Array("0181;694f1234;Safari;".utf8)
        XCTAssertEqual(setxattr(source.path, "com.apple.quarantine", flag, flag.count, 0, 0), 0)

        let installed = try makeInstaller().install(from: source)

        XCTAssertEqual(installed.path, applications.appendingPathComponent("yourOS.app").path)
        XCTAssertEqual(try version(of: installed), "5.19.1")
        XCTAssertEqual(getxattr(installed.path, "com.apple.quarantine", nil, 0, 0, 0), -1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: source.path))
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: applications.path), ["yourOS.app"])
    }

    func testReplacesOlderCopyAndSendsItToTrash() throws {
        let existing = applications.appendingPathComponent("yourOS.app", isDirectory: true)
        try writeApp(at: existing, bundleID: "com.getyouros.desktop", version: "5.18.0")
        let source = try makeApp(in: "disk", version: "5.19.1")
        var discarded: [URL] = []

        let installed = try makeInstaller { discarded.append($0) }.install(from: source)

        XCTAssertEqual(try version(of: installed), "5.19.1")
        XCTAssertEqual(discarded.map(\.path), [existing.path])
    }

    func testKeepsNewerInstalledCopy() throws {
        let existing = applications.appendingPathComponent("yourOS.app", isDirectory: true)
        try writeApp(at: existing, bundleID: "com.getyouros.desktop", version: "5.20.0")
        let source = try makeApp(in: "disk", version: "5.19.1")

        let installed = try makeInstaller().install(from: source)

        XCTAssertEqual(try version(of: installed), "5.20.0")
    }

    func testNeverReplacesADifferentAppWithTheSameName() throws {
        let existing = applications.appendingPathComponent("yourOS.app", isDirectory: true)
        try writeApp(at: existing, bundleID: "com.example.other", version: "1.0.0")
        let source = try makeApp(in: "disk", version: "5.19.1")

        XCTAssertThrowsError(try makeInstaller().install(from: source)) { error in
            XCTAssertEqual(error as? ApplicationsInstallerError, .differentAppInTheWay(existing.path))
        }
        XCTAssertEqual(try version(of: existing), "1.0.0")
    }
}
