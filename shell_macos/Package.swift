// swift-tools-version: 6.0
import PackageDescription

// Swift 6.4 运行时缺陷：ObjC -> Swift(@MainActor) 回调边界的动态隔离检查
// （_checkExpectedExecutor）在一次被吞掉的 Objective-C 异常之后会读取损坏的
// 执行器 TLS，导致 EXC_BAD_ACCESS（swiftlang/swift#94156、#89197）。AppKit/Carbon
// 回调本身保证主线程，编译期 Swift 6 隔离检查仍然生效，这里只关闭运行时检查。
let qmxSwiftSettings: [SwiftSetting] = [
    .unsafeFlags(["-disable-dynamic-actor-isolation"])
]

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
        // Objective-C exception shim for AVFoundation calls that raise
        // NSException instead of returning NSError.
        .target(
            name: "QMXObjCShims",
            path: "Sources/QMXObjCShims"
        ),
        .target(
            name: "QimingxingUI",
            dependencies: ["QMXObjCShims"],
            path: "Sources/QimingxingUI",
            resources: [
                .copy("Resources/LiveDocEditor"),
                .copy("Resources/LiveSheetTable"),
                .copy("Resources/CuaDriver")
            ],
            swiftSettings: qmxSwiftSettings,
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("SwiftUI"),
                .linkedFramework("WebKit"),
                .linkedFramework("Carbon"),
                .linkedFramework("QuickLookUI"),
                .linkedFramework("QuickLookThumbnailing"),
                .linkedFramework("Speech"),
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("UserNotifications"),
                .linkedFramework("ServiceManagement"),
                .linkedFramework("Charts"),
                .linkedFramework("EventKit")
            ]
        ),
        .executableTarget(
            name: "QimingxingApp",
            dependencies: ["QimingxingUI"],
            path: "Sources/QimingxingApp",
            swiftSettings: qmxSwiftSettings
        ),
        .testTarget(
            name: "QimingxingTests",
            dependencies: ["QimingxingUI", "QMXObjCShims"],
            path: "Tests/QimingxingTests",
            swiftSettings: qmxSwiftSettings
        )
    ]
)
