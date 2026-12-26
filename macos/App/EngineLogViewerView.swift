import AppKit
import SwiftUI

public struct EngineLogViewerView: View {
    public enum LogSource: String, CaseIterable, Identifiable {
        case backendError = "Engine Errors (backend.err)"
        case backendOutput = "Engine Output (backend.out)"
        case watchdogError = "Watchdog (watchdog.err)"

        public var id: String { rawValue }

        public var filename: String {
            switch self {
            case .backendError: return "backend.err"
            case .backendOutput: return "backend.out"
            case .watchdogError: return "watchdog.err"
            }
        }
    }

    let logsDirectory: URL

    @State private var selectedSource: LogSource = .backendError
    @State private var searchQuery: String = ""
    @State private var logText: String = ""
    @State private var lastUpdated: Date = Date()

    public init(logsDirectory: URL) {
        self.logsDirectory = logsDirectory
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Picker("Log File", selection: $selectedSource) {
                    ForEach(LogSource.allCases) { source in
                        Text(source.rawValue).tag(source)
                    }
                }
                .pickerStyle(.segmented)
                .onChange(of: selectedSource) { _, _ in
                    reloadLogs()
                }

                Spacer()

                Button("Refresh") {
                    reloadLogs()
                }

                Button("Copy Logs") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(filteredText, forType: .string)
                }

                Button("Show in Finder") {
                    let target = currentFileURL
                    if FileManager.default.fileExists(atPath: target.path) {
                        NSWorkspace.shared.activateFileViewerSelecting([target])
                    } else {
                        NSWorkspace.shared.open(logsDirectory)
                    }
                }
            }

            HStack {
                TextField("Filter log lines...", text: $searchQuery)
                    .textFieldStyle(.roundedBorder)

                Text("Updated \(lastUpdated.formatted(date: .omitted, time: .standard))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            ScrollView {
                Text(filteredText.isEmpty ? "No log output recorded yet at \(currentFileURL.path)." : filteredText)
                    .font(.system(size: 12, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                    .padding(10)
            }
            .background(Color(nsColor: .textBackgroundColor))
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(Color.secondary.opacity(0.2), lineWidth: 1)
            )
        }
        .padding(16)
        .frame(minWidth: 700, minHeight: 460)
        .onAppear {
            reloadLogs()
        }
    }

    private var currentFileURL: URL {
        logsDirectory.appendingPathComponent(selectedSource.filename)
    }

    private var filteredText: String {
        let trimmed = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return logText }
        return logText
            .split(separator: "\n", omittingEmptySubsequences: false)
            .filter { $0.localizedCaseInsensitiveContains(trimmed) }
            .joined(separator: "\n")
    }

    private func reloadLogs() {
        lastUpdated = Date()
        let url = currentFileURL
        guard FileManager.default.fileExists(atPath: url.path) else {
            logText = ""
            return
        }
        do {
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            let maxBytes: UInt64 = 128 * 1024
            let fileSize = try handle.seekToEnd()
            if fileSize > maxBytes {
                try handle.seek(toOffset: fileSize - maxBytes)
            } else {
                try handle.seek(toOffset: 0)
            }
            let data = try handle.readToEnd() ?? Data()
            logText = String(decoding: data, as: UTF8.self)
        } catch {
            logText = "Could not read \(url.path): \(error.localizedDescription)"
        }
    }
}
