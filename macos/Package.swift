// swift-tools-version: 5.10
import PackageDescription

let package = Package(
    name: "yourOS",
    platforms: [
        .macOS(.v14),
    ],
    products: [
        .library(
            name: "YourOSCore",
            targets: ["YourOSCore"]
        ),
        .executable(
            name: "yourOS",
            targets: ["yourOS"]
        ),
    ],
    targets: [
        .target(
            name: "YourOSCore",
            path: "Sources/YourOSCore"
        ),
        .executableTarget(
            name: "yourOS",
            dependencies: ["YourOSCore"],
            path: "App",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("SwiftUI"),
                .linkedFramework("WebKit"),
                .linkedFramework("Carbon"),
                .linkedFramework("UserNotifications"),
                .linkedFramework("ServiceManagement"),
                .linkedFramework("Security"),
            ]
        ),
        .testTarget(
            name: "YourOSTests",
            dependencies: ["YourOSCore"],
            path: "Tests/YourOSTests"
        ),
    ]
)
