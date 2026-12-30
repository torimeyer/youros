import UIKit
import Capacitor

/// Main bridge view controller that explicitly registers the companion's native plugins
/// while keeping Capacitor's built-in WebViewDelegationHandler intact.
class AppViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        super.capacitorDidLoad()
        if #available(iOS 26.0, *) {
            // The app draws its own header and bottom nav. The system's scroll
            // edge effect blurred the chat title sitting under it.
            webView?.scrollView.topEdgeEffect.isHidden = true
            webView?.scrollView.bottomEdgeEffect.isHidden = true
        }
        bridge?.registerPluginInstance(KeychainPlugin())
        bridge?.registerPluginInstance(QrScannerPlugin())
        bridge?.registerPluginInstance(DeviceCheckPlugin())
        bridge?.registerPluginInstance(WakeOnLanPlugin())
    }
}
