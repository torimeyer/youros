import UIKit
import AVFoundation
import Capacitor

@objc(QrScannerPlugin)
public class QrScannerPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "QrScannerPlugin"
    public let jsName = "QrScanner"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "scan", returnType: CAPPluginReturnPromise)
    ]

    @objc func scan(_ call: CAPPluginCall) {
        guard AVCaptureDevice.default(for: .video) != nil else {
            call.reject("Camera is unavailable on this device.", "UNAVAILABLE")
            return
        }

        let status = AVCaptureDevice.authorizationStatus(for: .video)
        switch status {
        case .authorized:
            presentScanner(call)
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                if granted {
                    self?.presentScanner(call)
                } else {
                    call.reject("Camera permission was denied.", "PERMISSION_DENIED")
                }
            }
        case .denied, .restricted:
            call.reject("Camera permission is denied. Enable Camera access in Settings.", "PERMISSION_DENIED")
        @unknown default:
            call.reject("Camera permission status is unsupported.", "PERMISSION_DENIED")
        }
    }

    private func presentScanner(_ call: CAPPluginCall) {
        DispatchQueue.main.async { [weak self] in
            guard let self, let hostViewController = self.bridge?.viewController else {
                call.reject("Unable to present camera scanner.", "PRESENTATION_FAILED")
                return
            }

            let scanner = QrScannerViewController()
            scanner.modalPresentationStyle = .fullScreen
            scanner.onResult = { result in
                switch result {
                case .scanned(let value):
                    call.resolve(["value": value])
                case .cancelled:
                    call.reject("QR scan cancelled.", "CANCELLED")
                case .failed(let message):
                    call.reject(message, "SCAN_FAILED")
                }
            }

            hostViewController.present(scanner, animated: true)
        }
    }
}

enum QrScanResult {
    case scanned(String)
    case cancelled
    case failed(String)
}

final class QrScannerViewController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    var onResult: ((QrScanResult) -> Void)?

    private let captureSession = AVCaptureSession()
    private let sessionQueue = DispatchQueue(label: "com.getyouros.companion.qrscanner")
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var hasFinished = false
    let reticleView = UIView()
    let instructionLabel = UILabel()
    let cancelButton = UIButton(type: .system)

    override var preferredStatusBarStyle: UIStatusBarStyle {
        return .lightContent
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 15.0 / 255.0, green: 17.0 / 255.0, blue: 23.0 / 255.0, alpha: 1.0)
        configureCamera()
        configureOverlay()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
        updatePreviewOrientation()
    }

    override func viewWillAppear(_ animated: Bool) {
        super.viewWillAppear(animated)
        sessionQueue.async { [weak self] in
            guard let self, !self.hasFinished, !self.captureSession.isRunning else { return }
            self.captureSession.startRunning()
        }
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        stopCaptureSession()
    }

    deinit {
        stopCaptureSession()
    }

    private func configureCamera() {
        guard let videoDevice = AVCaptureDevice.default(for: .video) else {
            finish(.failed("Camera is unavailable on this device."))
            return
        }

        do {
            let videoInput = try AVCaptureDeviceInput(device: videoDevice)
            guard captureSession.canAddInput(videoInput) else {
                finish(.failed("Unable to configure camera input."))
                return
            }
            captureSession.addInput(videoInput)

            let metadataOutput = AVCaptureMetadataOutput()
            guard captureSession.canAddOutput(metadataOutput) else {
                finish(.failed("Unable to configure QR code detection."))
                return
            }
            captureSession.addOutput(metadataOutput)
            metadataOutput.setMetadataObjectsDelegate(self, queue: DispatchQueue.main)
            metadataOutput.metadataObjectTypes = [.qr]

            let preview = AVCaptureVideoPreviewLayer(session: captureSession)
            preview.videoGravity = .resizeAspectFill
            preview.frame = view.bounds
            view.layer.insertSublayer(preview, at: 0)
            previewLayer = preview
        } catch {
            finish(.failed("Camera initialization failed: \(error.localizedDescription)"))
        }
    }

    private func configureOverlay() {
        reticleView.translatesAutoresizingMaskIntoConstraints = false
        reticleView.backgroundColor = .clear
        reticleView.layer.borderColor = UIColor.white.withAlphaComponent(0.9).cgColor
        reticleView.layer.borderWidth = 2.5
        reticleView.layer.cornerRadius = 18
        reticleView.isUserInteractionEnabled = false
        view.addSubview(reticleView)

        instructionLabel.translatesAutoresizingMaskIntoConstraints = false
        instructionLabel.text = "  Point at your Mac's pairing QR code  "
        instructionLabel.textColor = .white
        instructionLabel.font = UIFont.systemFont(ofSize: 15, weight: .medium)
        instructionLabel.textAlignment = .center
        instructionLabel.numberOfLines = 0
        instructionLabel.backgroundColor = UIColor.black.withAlphaComponent(0.6)
        instructionLabel.layer.cornerRadius = 10
        instructionLabel.layer.masksToBounds = true
        view.addSubview(instructionLabel)

        var cancelConfig = UIButton.Configuration.filled()
        cancelConfig.title = "Cancel"
        cancelConfig.baseForegroundColor = .white
        cancelConfig.baseBackgroundColor = UIColor.black.withAlphaComponent(0.65)
        cancelConfig.cornerStyle = .capsule
        cancelConfig.contentInsets = NSDirectionalEdgeInsets(top: 8, leading: 16, bottom: 8, trailing: 16)
        cancelButton.configuration = cancelConfig
        cancelButton.translatesAutoresizingMaskIntoConstraints = false
        cancelButton.addTarget(self, action: #selector(handleCancel), for: .touchUpInside)
        view.addSubview(cancelButton)

        instructionLabel.setContentCompressionResistancePriority(.required, for: .vertical)

        let guide = view.safeAreaLayoutGuide
        let reticleCenterY = reticleView.centerYAnchor.constraint(equalTo: guide.centerYAnchor)
        reticleCenterY.priority = .defaultHigh

        let reticlePreferredWidth = reticleView.widthAnchor.constraint(equalToConstant: 240)
        reticlePreferredWidth.priority = .defaultHigh

        let instructionPreferredTop = instructionLabel.topAnchor.constraint(equalTo: reticleView.bottomAnchor, constant: 24)
        instructionPreferredTop.priority = UILayoutPriority(749)

        NSLayoutConstraint.activate([
            cancelButton.topAnchor.constraint(equalTo: guide.topAnchor, constant: 12),
            cancelButton.trailingAnchor.constraint(equalTo: guide.trailingAnchor, constant: -16),

            reticleView.centerXAnchor.constraint(equalTo: guide.centerXAnchor),
            reticleCenterY,
            reticleView.topAnchor.constraint(greaterThanOrEqualTo: guide.topAnchor, constant: 12),
            reticleView.widthAnchor.constraint(equalTo: reticleView.heightAnchor),
            reticleView.widthAnchor.constraint(lessThanOrEqualToConstant: 240),
            reticleView.widthAnchor.constraint(lessThanOrEqualTo: guide.widthAnchor, multiplier: 0.72),
            reticleView.heightAnchor.constraint(lessThanOrEqualTo: guide.heightAnchor, multiplier: 0.48),
            reticlePreferredWidth,

            instructionLabel.topAnchor.constraint(greaterThanOrEqualTo: reticleView.bottomAnchor, constant: 12),
            instructionPreferredTop,
            instructionLabel.bottomAnchor.constraint(lessThanOrEqualTo: guide.bottomAnchor, constant: -12),
            instructionLabel.leadingAnchor.constraint(greaterThanOrEqualTo: guide.leadingAnchor, constant: 24),
            instructionLabel.trailingAnchor.constraint(lessThanOrEqualTo: guide.trailingAnchor, constant: -24),
            instructionLabel.centerXAnchor.constraint(equalTo: guide.centerXAnchor),
            instructionLabel.heightAnchor.constraint(greaterThanOrEqualToConstant: 36)
        ])
    }

    private func updatePreviewOrientation() {
        guard let connection = previewLayer?.connection else { return }
        let interfaceOrientation = view.window?.windowScene?.interfaceOrientation ?? .portrait
        if #available(iOS 17.0, *) {
            let angle: CGFloat
            switch interfaceOrientation {
            case .portrait:
                angle = 90
            case .landscapeLeft:
                angle = 180
            case .landscapeRight:
                angle = 0
            case .portraitUpsideDown:
                angle = 270
            default:
                angle = 90
            }
            if connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
            }
        } else if connection.isVideoOrientationSupported {
            switch interfaceOrientation {
            case .portrait:
                connection.videoOrientation = .portrait
            case .landscapeLeft:
                connection.videoOrientation = .landscapeLeft
            case .landscapeRight:
                connection.videoOrientation = .landscapeRight
            case .portraitUpsideDown:
                connection.videoOrientation = .portraitUpsideDown
            default:
                connection.videoOrientation = .portrait
            }
        }
    }

    @objc private func handleCancel() {
        finish(.cancelled)
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput,
                        didOutput metadataObjects: [AVMetadataObject],
                        from connection: AVCaptureConnection) {
        guard !hasFinished else { return }
        guard let readable = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
              readable.type == .qr,
              let stringValue = readable.stringValue,
              !stringValue.isEmpty else {
            return
        }

        let feedback = UINotificationFeedbackGenerator()
        feedback.notificationOccurred(.success)
        finish(.scanned(stringValue))
    }

    private func stopCaptureSession() {
        sessionQueue.async { [captureSession] in
            if captureSession.isRunning {
                captureSession.stopRunning()
            }
        }
    }

    private func finish(_ result: QrScanResult) {
        guard !hasFinished else { return }
        hasFinished = true
        stopCaptureSession()

        let callback = onResult
        onResult = nil

        if presentingViewController != nil {
            dismiss(animated: true) {
                callback?(result)
            }
        } else {
            callback?(result)
        }
    }
}
