import AppKit
import Carbon
import ServiceManagement
import SwiftUI
import YourOSCore

public struct HotkeyPreset: Identifiable, Equatable {
    public let id: String
    public let label: String
    public let keyCode: UInt32
    public let modifiers: UInt32

    public static let allPresets: [HotkeyPreset] = [
        HotkeyPreset(id: "opt-space", label: "Option + Space (Default)", keyCode: 49, modifiers: UInt32(optionKey)),
        HotkeyPreset(id: "ctrl-opt-space", label: "Control + Option + Space", keyCode: 49, modifiers: UInt32(controlKey | optionKey)),
        HotkeyPreset(id: "cmd-shift-space", label: "Command + Shift + Space", keyCode: 49, modifiers: UInt32(cmdKey | shiftKey)),
        HotkeyPreset(id: "ctrl-shift-y", label: "Control + Shift + Y", keyCode: 16, modifiers: UInt32(controlKey | shiftKey)),
    ]
}

public struct PreferencesView: View {
    let profile: RuntimeProfile
    let preferencesStore: MacPreferencesStore
    @ObservedObject var hotkeyManager: GlobalHotkeyManager
    let hasTerminalMigrationBackup: Bool
    let onPreferencesChanged: (MacPreferences) -> Void
    let onRevertToTerminalEngine: () -> Void

    @State private var preferences: MacPreferences
    @State private var launchAtLogin: Bool = (SMAppService.mainApp.status == .enabled)
    @State private var statusBanner: String?

    public init(
        profile: RuntimeProfile,
        preferencesStore: MacPreferencesStore,
        hotkeyManager: GlobalHotkeyManager,
        hasTerminalMigrationBackup: Bool,
        onPreferencesChanged: @escaping (MacPreferences) -> Void,
        onRevertToTerminalEngine: @escaping () -> Void
    ) {
        self.profile = profile
        self.preferencesStore = preferencesStore
        self.hotkeyManager = hotkeyManager
        self.hasTerminalMigrationBackup = hasTerminalMigrationBackup
        self.onPreferencesChanged = onPreferencesChanged
        self.onRevertToTerminalEngine = onRevertToTerminalEngine
        self._preferences = State(initialValue: preferencesStore.load())
    }

    public var body: some View {
        Form {
            Section("Global Shortcut") {
                Toggle("Enable global shortcut", isOn: $preferences.hotkeyEnabled)
                    .onChange(of: preferences.hotkeyEnabled) { _, _ in
                        persistAndApply()
                    }

                Picker("Shortcut keys", selection: selectedPresetID) {
                    ForEach(HotkeyPreset.allPresets) { preset in
                        Text(preset.label).tag(preset.id)
                    }
                }
                .disabled(!preferences.hotkeyEnabled)

                Picker("When pressed", selection: $preferences.hotkeyAction) {
                    Text("Open Quick Capture").tag("quick_capture")
                    Text("Bring yourOS Window to Front").tag("open_window")
                }
                .disabled(!preferences.hotkeyEnabled)
                .onChange(of: preferences.hotkeyAction) { _, _ in
                    persistAndApply()
                }

                if hotkeyManager.status == .conflictWithAnotherApp {
                    Label(
                        "That shortcut is currently claimed by another app on this Mac. Pick another shortcut above so yourOS responds reliably.",
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .font(.caption)
                    .foregroundStyle(.orange)
                }
            }

            Section("Mac Power & Sleep") {
                Picker("While agents are running", selection: $preferences.sleepPolicy) {
                    Text("Allow normal Mac sleep (Default)").tag("allow_normal_sleep")
                    Text("Keep Mac awake when plugged into power").tag("keep_awake_on_power")
                    Text("Keep Mac awake while agents run").tag("keep_awake_while_agents_run")
                }
                .onChange(of: preferences.sleepPolicy) { _, _ in
                    persistAndApply()
                }

                Text("Sleep protection is managed by the background yourOS engine so it stays active even if you close or quit the desktop window, and releases automatically as soon as agents finish. Closing a MacBook lid still puts the Mac to sleep unless connected to power and an external display.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Section("Startup & Engine Ownership") {
                Toggle("Start yourOS interface at login", isOn: $launchAtLogin)
                    .onChange(of: launchAtLogin) { _, enabled in
                        do {
                            if enabled {
                                try SMAppService.mainApp.register()
                            } else {
                                try SMAppService.mainApp.unregister()
                            }
                        } catch {
                            statusBanner = "Could not update login item: \(error.localizedDescription)"
                        }
                        launchAtLogin = (SMAppService.mainApp.status == .enabled)
                    }

                LabeledContent("Environment Profile") {
                    Text(profile.mode == .development
                         ? "Development (isolated on 127.0.0.1:\(profile.port))"
                         : "Release (127.0.0.1:\(profile.port))")
                        .foregroundStyle(.secondary)
                }

                if hasTerminalMigrationBackup {
                    HStack {
                        Text("A reversible backup of your previous Terminal engine service is saved.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("Revert to Terminal Engine") {
                            onRevertToTerminalEngine()
                        }
                    }
                }

                if let banner = statusBanner {
                    Text(banner)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 520, height: 460)
    }

    private var selectedPresetID: Binding<String> {
        Binding(
            get: {
                HotkeyPreset.allPresets.first(where: {
                    $0.keyCode == preferences.hotkeyKeyCode && $0.modifiers == preferences.hotkeyModifiers
                })?.id ?? HotkeyPreset.allPresets[0].id
            },
            set: { newID in
                guard let preset = HotkeyPreset.allPresets.first(where: { $0.id == newID }) else { return }
                preferences.hotkeyKeyCode = preset.keyCode
                preferences.hotkeyModifiers = preset.modifiers
                persistAndApply()
            }
        )
    }

    private func persistAndApply() {
        _ = try? preferencesStore.save(preferences)
        onPreferencesChanged(preferences)
    }
}
