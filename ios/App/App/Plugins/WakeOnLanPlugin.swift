import Foundation
import Darwin
import Capacitor

@objc(WakeOnLanPlugin)
public class WakeOnLanPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "WakeOnLanPlugin"
    public let jsName = "WakeOnLan"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "sendMagicPacket", returnType: CAPPluginReturnPromise)
    ]

    private static let defaultPorts: [UInt16] = [9, 7]
    private static let globalBroadcastAddress = "255.255.255.255"

    /// Parses a MAC address in `aa:bb:cc:dd:ee:ff` or `aa-bb-cc-dd-ee-ff` format into 6 bytes.
    static func parseMacAddress(_ raw: String) -> [UInt8]? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let separator: Character
        if trimmed.contains(":") && !trimmed.contains("-") {
            separator = ":"
        } else if trimmed.contains("-") && !trimmed.contains(":") {
            separator = "-"
        } else {
            return nil
        }

        let parts = trimmed.split(separator: separator, omittingEmptySubsequences: false)
        guard parts.count == 6 else {
            return nil
        }

        var bytes: [UInt8] = []
        bytes.reserveCapacity(6)
        for part in parts {
            guard part.count == 2, let byte = UInt8(part, radix: 16) else {
                return nil
            }
            bytes.append(byte)
        }
        return bytes
    }

    /// Builds a standard 102-byte Wake-on-LAN magic packet: 6 bytes of 0xFF followed by 16 repetitions of the 6-byte MAC.
    static func buildMagicPacket(macBytes: [UInt8]) -> [UInt8] {
        var packet = [UInt8](repeating: 0xFF, count: 6)
        packet.reserveCapacity(102)
        for _ in 0..<16 {
            packet.append(contentsOf: macBytes)
        }
        return packet
    }

    /// Validates an IPv4 dotted-quad address using `inet_pton`.
    static func isValidIPv4(_ address: String) -> Bool {
        var addr = in_addr()
        return address.withCString { cStr in
            inet_pton(AF_INET, cStr, &addr) == 1
        }
    }

    @objc func sendMagicPacket(_ call: CAPPluginCall) {
        guard let rawMac = call.getString("macAddress"),
              let macBytes = Self.parseMacAddress(rawMac) else {
            call.reject("Invalid MAC address. Expected 6 hex bytes separated by ':' or '-'.", "INVALID_MAC")
            return
        }

        let packet = Self.buildMagicPacket(macBytes: macBytes)

        var targets: [String] = []
        if let rawIp = call.getString("ipAddress") {
            let trimmedIp = rawIp.trimmingCharacters(in: .whitespacesAndNewlines)
            if Self.isValidIPv4(trimmedIp)
                && trimmedIp != Self.globalBroadcastAddress
                && trimmedIp != "0.0.0.0" {
                targets.append(trimmedIp)
            }
        }
        if let rawBroadcast = call.getString("broadcastAddress") {
            let trimmedBroadcast = rawBroadcast.trimmingCharacters(in: .whitespacesAndNewlines)
            if Self.isValidIPv4(trimmedBroadcast)
                && trimmedBroadcast != Self.globalBroadcastAddress
                && !targets.contains(trimmedBroadcast) {
                targets.append(trimmedBroadcast)
            }
        }
        targets.append(Self.globalBroadcastAddress)

        var ports: [UInt16] = Self.defaultPorts
        if let requestedPort = call.getInt("port"), requestedPort > 0 && requestedPort <= 65535 {
            let customPort = UInt16(requestedPort)
            if !ports.contains(customPort) {
                ports.insert(customPort, at: 0)
            }
        }

        DispatchQueue.global(qos: .userInitiated).async {
            let fd = Darwin.socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP)
            guard fd >= 0 else {
                let errCode = errno
                let errMessage = String(cString: strerror(errCode))
                call.reject("Failed to create UDP socket: \(errMessage)", "SOCKET_CREATE_ERROR")
                return
            }
            defer {
                Darwin.close(fd)
            }

            // Best-effort broadcast enable: even if broadcast fails without Apple's
            // multicast entitlement, unicast ipAddress targets can still succeed.
            var broadcastEnable: Int32 = 1
            _ = Darwin.setsockopt(
                fd,
                SOL_SOCKET,
                SO_BROADCAST,
                &broadcastEnable,
                socklen_t(MemoryLayout<Int32>.size)
            )

            var sentCount = 0
            var lastErrorCode: Int32 = 0

            for target in targets {
                for port in ports {
                    var addr = sockaddr_in()
                    addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
                    addr.sin_family = sa_family_t(AF_INET)
                    addr.sin_port = port.bigEndian

                    let parsed = target.withCString { cStr in
                        inet_pton(AF_INET, cStr, &addr.sin_addr)
                    }
                    guard parsed == 1 else {
                        continue
                    }

                    let bytesSent: ssize_t = packet.withUnsafeBytes { rawBuffer in
                        guard let baseAddress = rawBuffer.baseAddress else {
                            return -1
                        }
                        return withUnsafePointer(to: &addr) { addrPtr in
                            addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockaddrPtr in
                                Darwin.sendto(
                                    fd,
                                    baseAddress,
                                    packet.count,
                                    0,
                                    sockaddrPtr,
                                    socklen_t(MemoryLayout<sockaddr_in>.size)
                                )
                            }
                        }
                    }

                    if bytesSent == packet.count {
                        sentCount += 1
                    } else {
                        lastErrorCode = errno
                    }
                }
            }

            if sentCount > 0 {
                call.resolve([
                    "sent": true
                ])
            } else {
                let errMessage = lastErrorCode != 0
                    ? String(cString: strerror(lastErrorCode))
                    : "Unable to send Wake-on-LAN packet."
                call.reject("Failed to send Wake-on-LAN magic packet: \(errMessage)", "SEND_FAILED")
            }
        }
    }
}
