// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "DeskKit",
    platforms: [.macOS(.v15)],
    products: [.library(name: "DeskKit", targets: ["DeskKit"])],
    targets: [
        .target(name: "DeskKit"),
        .testTarget(name: "DeskKitTests", dependencies: ["DeskKit"]),
    ]
)
