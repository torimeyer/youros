import AppKit
import Carbon

public enum HotkeyRegistrationStatus: Sendable, Equatable {
    case disabled
    case active
    case conflictWithAnotherApp
    case failed(Int32)
}

/// Registers a system-wide shortcut via Carbon's RegisterEventHotKey so macOS
/// never prompts for Accessibility or keystroke-monitoring permissions, and
/// detects shortcut conflicts (such as Option+Space claimed by another app).
@MainActor
public final class GlobalHotkeyManager: ObservableObject {
    public static let shared = GlobalHotkeyManager()

    @Published public private(set) var status: HotkeyRegistrationStatus = .disabled

    private var hotKeyRef: EventHotKeyRef?
    private var eventHandlerRef: EventHandlerRef?
    private var onTrigger: (() -> Void)?

    private static let signature: OSType = 0x5952_4F53 // 'YROS'
    private static let hotKeyIDNumber: UInt32 = 1

    private init() {}

    @discardableResult
    public func configure(
        enabled: Bool,
        keyCode: UInt32,
        carbonModifiers: UInt32,
        onTrigger: @escaping () -> Void
    ) -> HotkeyRegistrationStatus {
        unregister()
        self.onTrigger = onTrigger
        guard enabled else {
            self.status = .disabled
            return .disabled
        }

        installHandlerIfNeeded()

        let hotKeyID = EventHotKeyID(signature: Self.signature, id: Self.hotKeyIDNumber)
        var ref: EventHotKeyRef?
        let osStatus = RegisterEventHotKey(
            keyCode,
            carbonModifiers,
            hotKeyID,
            GetApplicationEventTarget(),
            0,
            &ref
        )
        if osStatus == noErr, let ref = ref {
            self.hotKeyRef = ref
            self.status = .active
            return .active
        } else if osStatus == OSStatus(eventHotKeyExistsErr) {
            self.status = .conflictWithAnotherApp
            return .conflictWithAnotherApp
        } else {
            self.status = .failed(Int32(osStatus))
            return .failed(Int32(osStatus))
        }
    }

    public func unregister() {
        if let ref = hotKeyRef {
            UnregisterEventHotKey(ref)
            hotKeyRef = nil
        }
        status = .disabled
    }

    private func installHandlerIfNeeded() {
        guard eventHandlerRef == nil else { return }

        var eventType = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )

        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        var handlerRef: EventHandlerRef?

        let callback: EventHandlerUPP = { _, event, userData -> OSStatus in
            guard let event = event, let userData = userData else {
                return OSStatus(eventNotHandledErr)
            }
            var incomingID = EventHotKeyID()
            let err = GetEventParameter(
                event,
                EventParamName(kEventParamDirectObject),
                EventParamType(typeEventHotKeyID),
                nil,
                MemoryLayout<EventHotKeyID>.size,
                nil,
                &incomingID
            )
            guard err == noErr,
                  incomingID.signature == GlobalHotkeyManager.signature,
                  incomingID.id == GlobalHotkeyManager.hotKeyIDNumber
            else {
                return OSStatus(eventNotHandledErr)
            }

            let manager = Unmanaged<GlobalHotkeyManager>.fromOpaque(userData).takeUnretainedValue()
            Task { @MainActor in
                manager.onTrigger?()
            }
            return noErr
        }

        let installStatus = InstallEventHandler(
            GetApplicationEventTarget(),
            callback,
            1,
            &eventType,
            selfPtr,
            &handlerRef
        )
        if installStatus == noErr {
            self.eventHandlerRef = handlerRef
        }
    }
}
