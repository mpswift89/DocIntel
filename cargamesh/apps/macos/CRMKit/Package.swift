// swift-tools-version: 6.0
// CRMKit: models, API client and credential storage shared by the CargaMesh CRM macOS app (and its tests).
import PackageDescription

let package = Package(
    name: "CRMKit",
    platforms: [.macOS(.v15)],
    products: [.library(name: "CRMKit", targets: ["CRMKit"])],
    targets: [
        .target(name: "CRMKit"),
        .testTarget(name: "CRMKitTests", dependencies: ["CRMKit"], resources: [.copy("Fixtures")]),
    ]
)
