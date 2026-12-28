import UIKit
import Capacitor

/// Main bridge view controller that explicitly registers the companion's native plugins
/// while keeping Capacitor's built-in WebViewDelegationHandler intact.
class AppViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        super.capacitorDidLoad()
        bridge?.registerPluginInstance(KeychainPlugin())
        bridge?.registerPluginInstance(QrScannerPlugin())
        bridge?.registerPluginInstance(DeviceCheckPlugin())
    }
}
