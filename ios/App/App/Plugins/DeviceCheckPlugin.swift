import Foundation
import DeviceCheck
import Capacitor

struct DeviceCheckResult: Equatable {
    let token: String?
    let supported: Bool
}

protocol DeviceCheckTokenProviding {
    var isSupported: Bool { get }
    func generateToken(completion: @escaping (Result<DeviceCheckResult, Error>) -> Void)
}

struct LiveDeviceCheckProvider: DeviceCheckTokenProviding {
    var isSupported: Bool {
        return DCDevice.current.isSupported
    }

    func generateToken(completion: @escaping (Result<DeviceCheckResult, Error>) -> Void) {
        guard DCDevice.current.isSupported else {
            completion(.success(DeviceCheckResult(token: nil, supported: false)))
            return
        }

        DCDevice.current.generateToken { data, error in
            if let error {
                completion(.failure(error))
                return
            }
            guard let data else {
                let err = NSError(
                    domain: "com.getyouros.companion.devicecheck",
                    code: -1,
                    userInfo: [NSLocalizedDescriptionKey: "DeviceCheck returned empty token data."]
                )
                completion(.failure(err))
                return
            }
            completion(.success(DeviceCheckResult(token: data.base64EncodedString(), supported: true)))
        }
    }
}

@objc(DeviceCheckPlugin)
public class DeviceCheckPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "DeviceCheckPlugin"
    public let jsName = "DeviceCheck"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "generateToken", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getEnvironment", returnType: CAPPluginReturnPromise)
    ]

    private let provider: DeviceCheckTokenProviding

    public static func currentApnsEnvironment() -> String {
        #if DEBUG
        return "sandbox"
        #else
        return "production"
        #endif
    }

    override public init() {
        self.provider = LiveDeviceCheckProvider()
        super.init()
    }

    init(provider: DeviceCheckTokenProviding) {
        self.provider = provider
        super.init()
    }

    @objc func getEnvironment(_ call: CAPPluginCall) {
        call.resolve([
            "environment": Self.currentApnsEnvironment()
        ])
    }

    @objc func generateToken(_ call: CAPPluginCall) {
        let environment = Self.currentApnsEnvironment()
        provider.generateToken { result in
            switch result {
            case .success(let value):
                if let token = value.token {
                    call.resolve([
                        "token": token,
                        "supported": value.supported,
                        "environment": environment
                    ])
                } else {
                    call.resolve([
                        "token": NSNull(),
                        "supported": value.supported,
                        "environment": environment
                    ])
                }
            case .failure(let error):
                call.reject("DeviceCheck token generation failed: \(error.localizedDescription)", "DEVICECHECK_ERROR", error)
            }
        }
    }
}
