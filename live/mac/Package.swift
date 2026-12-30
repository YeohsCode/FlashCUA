// swift-tools-version:5.9
import PackageDescription
#if compiler(>=6.2)
let deployment = "26.0"
#else
let deployment = "15.2"
#endif
let package = Package(name: "Live", platforms: [.macOS(deployment)], targets: [
    .target(name: "CLiveNet", linkerSettings: [.unsafeFlags(["../net/target/release/liblivenet.a"]), .linkedLibrary("z")]),
    .executableTarget(name: "Live", dependencies: ["CLiveNet"], swiftSettings: [.unsafeFlags(["-Ounchecked"])]),
    .testTarget(name: "LiveTests", dependencies: ["Live"]),
])
