// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "Qimingxing",
    platforms: [
        .macOS(.v13)
    ],
    products: [
        .executable(name: "Qimingxing", targets: ["QimingxingApp"]),
        .library(name: "QimingxingUI", targets: ["QimingxingUI"])
    ],
    targets: [
        .target(
            name: "QimingxingUI",
            path: "Sources/QimingxingUI",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("SwiftUI"),
                .linkedFramework("Carbon"),
                .linkedFramework("QuickLookUI"),
                .linkedFramework("QuickLookThumbnailing"),
                .linkedFramework("Speech"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("UserNotifications"),
                .linkedFramework("ServiceManagement"),
                .linkedFramework("Charts")
            ]
        ),
        .executableTarget(
            name: "QimingxingApp",
            dependencies: ["QimingxingUI"],
            path: "Sources/QimingxingApp"
        ),
        .testTarget(
            name: "QimingxingTests",
            dependencies: ["QimingxingUI"],
            path: "Tests/QimingxingTests"
        )
    ]
)
