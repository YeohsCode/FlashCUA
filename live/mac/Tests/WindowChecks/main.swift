// Offline checks for Command Line Tools without XCTest. No window, network,
// UI event, permission prompt, real credential or screenshot is used.
// swift build
// swiftc -target "$(uname -m)-apple-macosx15.2" -I .build/debug/Modules -I .build/debug/CLiveNet.build \
//     -Xlinker -filelist -Xlinker .build/debug/Live.product/Objects.LinkFileList \
//     Tests/WindowChecks/main.swift ../net/target/release/liblivenet.a -lz -o .build/window-checks
// .build/window-checks
@testable import Live
import CLiveNet
import Foundation
import CoreGraphics
import CoreVideo

let endpoint = ["--endpoint", "/private/example/endpoint.json"]
func launches(_ flags: [String], mode: String = "app") -> Bool {
    LocalEndpoint.validLaunch(mode: mode, arguments: endpoint + flags)
}
precondition(launches(["--desktop", "--size", "1280x736", "--tick", "100", "--engine", "Local MLX"]))
precondition(launches(["--window", "com.example.Test", "--require-access"]))
precondition(launches(["--window", "100", "--typed-only"]))
precondition(!launches([]) && !launches(["--desktop", "--window", "100"]))
precondition(!launches(["--desktop"], mode: "run") && !launches(["--window"]))
precondition(!LocalEndpoint.validLaunch(mode: "app", arguments: ["--desktop"]))
for invalid in [["--desktop"], ["--relay", "remote"], ["--tick", "nan"], ["--fuzz"],
                ["--shots", "x"], ["--hear", "x"], ["--say", "x"], ["--hid"], endpoint] {
    precondition(!launches(["--desktop"] + invalid))
}
precondition(launches(["--desktop", "--allow-apps", "com.example.Editor,com.apple.dock"]))
precondition(!launches(["--desktop", "--allow-apps", ","]))
precondition(!launches(["--window", "10", "--allow-apps", "com.example.Editor"]))
precondition(!launches(["--desktop", "--protect-open"]))
precondition(launches(["--desktop", "--allow-apps", "com.example.Editor", "--protect-open"]))
let whitelist: Set<String> = ["com.example.editor", "com.apple.dock"]
precondition(DesktopGuard.permits("com.example.Editor", owner: "Editor", keyboard: true, allow: whitelist))
precondition(!DesktopGuard.permits("other.app", owner: "Other", keyboard: false, allow: whitelist))
precondition(!DesktopGuard.permits(nil, owner: "UserNotificationCenter", keyboard: false, allow: nil))
precondition(!DesktopGuard.permits("com.apple.SecurityAgent", owner: "", keyboard: false, allow: nil))
precondition(!DesktopGuard.permits("com.apple.dock", owner: "Dock", keyboard: true, allow: whitelist))
precondition(DesktopGuard.permits("com.apple.dock", owner: "Dock", keyboard: false, allow: whitelist))
print("Passed explicit desktop/window scope, permission veto and local CLI checks")

precondition(DesktopGuard.appMenuRole("AXMenuBarItem", pid: 10, front: 10, index: 2))
precondition(!DesktopGuard.appMenuRole("AXMenuBarItem", pid: 10, front: 10, index: 0))
precondition(!DesktopGuard.appMenuRole("AXMenuBarItem", pid: 10, front: 11, index: 2))
precondition(!DesktopGuard.appMenuRole("AXButton", pid: 10, front: 10, index: 2))
precondition(!DesktopGuard.appMenuRole("AXMenuItem", pid: 10, front: 10, index: 2))

let overlayScreen = CGRect(x: 0, y: 0, width: 1920, height: 1080)
let dockLevel = Int(CGWindowLevelForKey(.dockWindow))
precondition(DesktopGuard.dockOverlay(overlayScreen, screen: overlayScreen, layer: dockLevel, hit: 10, front: 10))
precondition(!DesktopGuard.dockOverlay(overlayScreen, screen: overlayScreen, layer: dockLevel, hit: 11, front: 10))
precondition(!DesktopGuard.dockOverlay(overlayScreen, screen: overlayScreen, layer: 0, hit: 10, front: 10))
precondition(!DesktopGuard.dockOverlay(overlayScreen.insetBy(dx: 2, dy: 1), screen: overlayScreen, layer: dockLevel, hit: 10, front: 10))
let initialPID: pid_t = getpid() + 1
var focus = DesktopFocus()
precondition(focus.accepts(initialPID, bundle: "another", allowed: whitelist))
precondition(focus.accepts(getpid(), bundle: nil, allowed: whitelist))
precondition(focus.accepts(initialPID, bundle: "another", allowed: whitelist))
precondition(focus.accepts(initialPID + 1, bundle: "com.apple.dock", allowed: whitelist))
precondition(focus.accepts(initialPID + 2, bundle: "com.example.Editor", allowed: whitelist))
precondition(!focus.accepts(initialPID, bundle: "another", allowed: whitelist))
precondition(focus.paused && !focus.accepts(initialPID + 2, bundle: "com.example.Editor", allowed: whitelist))
var unexpectedLaunch = DesktopFocus()
precondition(unexpectedLaunch.accepts(initialPID, bundle: "original", allowed: whitelist))
precondition(!unexpectedLaunch.accepts(initialPID + 1, bundle: "unexpected", allowed: whitelist))
precondition(!DesktopFocus.launcherNeeded(whitelist, front: "com.example.Editor"))
precondition(DesktopFocus.launcherNeeded(whitelist, front: "original"))
precondition(DesktopFocus.launcherNeeded(whitelist.union(["another"]), front: "com.example.editor"))
print("Passed foreground changes, cancellation latch and scoped launcher checks")

let parent = CGRect(x: 100, y: 341, width: 1600, height: 900)
let sheet = CGRect(x: 470, y: 567, width: 860, height: 448)
let video = CGSize(width: 1280, height: 736)
let content = CGRect(x: 0, y: 0, width: 1280.000019, height: 720.000010)
let candidates: [(id: CGWindowID, owner: pid_t?, visible: Bool, frame: CGRect)] = [
    (1, 9, true, parent), (2, 10, false, parent), (3, 10, true, sheet), (4, 10, true, parent)
]
precondition(Eyes.windowID(for: 10, ordered: [1, 2, 3, 4], candidates: candidates) == 3)
precondition(Eyes.windowID(for: 10, ordered: [2, 4, 3], candidates: candidates) == 4)
precondition(Eyes.windowID(for: 10, ordered: [1, 2], candidates: candidates) == nil)
func region(_ active: CGRect, _ windows: [CGRect], scale: CGFloat = 0.8000000119) -> CGRect? {
    WindowProjection.crop(active: active, visible: windows, content: content, contentScale: scale, displayScale: 1, pixels: video)
}
precondition(region(parent, [parent]) == CGRect(x: 0, y: 0, width: 1280, height: 720))
precondition(region(sheet, [sheet,parent]) == CGRect(x: 296, y: 181, width: 688, height: 358))
precondition(region(sheet, [sheet]) == nil)
precondition(region(sheet, [sheet, parent, parent.offsetBy(dx: 25, dy: 0)]) == nil)
let other = parent.offsetBy(dx: 25, dy: 0)
func adjacent(_ recent: CGRect?) -> CGRect? {
    WindowProjection.crop(active: sheet, visible: [sheet,parent,other], content: content,
        contentScale: 0.8, displayScale: 1, pixels: video, preceding: recent)
}
precondition(adjacent(parent) == region(sheet, [sheet,parent]))
precondition(adjacent(other) == nil && adjacent(nil) == nil)
precondition(region(sheet, [parent], scale: .nan) == nil)
precondition(region(sheet, [parent], scale: 0) == nil)
let secondary = CGRect(x: -2048, y: -240, width: 1920, height: 1080)
let child = CGRect(x: -1792, y: -40, width: 640, height: 320)
let retina = WindowProjection.crop(active: child, visible: [child, secondary],
    content: CGRect(x: 5, y: 12, width: 480, height: 270), contentScale: 0.25, displayScale: 2,
    pixels: CGSize(width: 1024, height: 600))
precondition(retina == CGRect(x: 138, y: 124, width: 320, height: 160))

var allocation: CVPixelBuffer?
precondition(CVPixelBufferCreate(nil, 128, 64, kCVPixelFormatType_32BGRA, nil, &allocation) == kCVReturnSuccess)
let pixels = allocation!
CVPixelBufferLockBaseAddress(pixels, [])
let address = CVPixelBufferGetBaseAddress(pixels)!
let stride = CVPixelBufferGetBytesPerRow(pixels)
memset(address, 0, stride * 64)
for y in 8..<40 { memset(address.advanced(by: stride * y + 40 * 4), 159, 24 * 4) }
CVPixelBufferUnlockBaseAddress(pixels, [])
let cropped = WindowProjection.project(pixels, crop: CGRect(x: 40,y: 8,width: 24,height: 32))!
CVPixelBufferLockBaseAddress(cropped,.readOnly)
for y in 0..<64 {
    let row = CVPixelBufferGetBaseAddress(cropped)!.advanced(by: CVPixelBufferGetBytesPerRow(cropped) * y)
    for x in 0..<(128 * 4) { precondition(abs(Int(row.load(fromByteOffset: x, as: UInt8.self)) - 159) <= 1) }
}
CVPixelBufferUnlockBaseAddress(cropped,.readOnly)
precondition(WindowProjection.project(pixels,crop: CGRect(x: -1, y: 0, width: 128, height: 64)) == nil)
print("Passed window, sheet, padding, ambiguity, Retina, off-screen and pixel projection checks")

func allowed(_ n: String, _ a: [String], _ held: [String] = []) -> Bool {
    WindowInput.problem(.event(n, a, held), units: (1279, 735)) == nil
}
precondition(!allowed("key", ["super", "W"]))
precondition(!allowed("key", ["tab"], ["cmd"]))
precondition(!allowed("key", ["cmd", "shift", "3"]))
precondition(!allowed("key", ["ctrl", "cmd", "l"]))
precondition(!allowed("key", ["cmd", "n", "w"]))
precondition(!allowed("keydown", ["cmd"]))
precondition(!allowed("key", ["cmd", "n"]) && !allowed("key", ["shift", "tab"]))
precondition(!allowed("key", ["return"]) && !allowed("click", ["0", "1"], ["cmd"]))
precondition(!allowed("drag", ["0", "0", "1", "2"], ["option"]))
var input = RilReader()
let literal = input.feed("«type!\"a\\n字\"»"[...])
precondition(!literal.isEmpty && literal.allSatisfy { WindowInput.problem($0, units: (1279, 735)) == nil })
precondition(WindowInput.problem(.text("\u{1b}"), units: (1279, 735)) != nil)
precondition(allowed("click", ["1279", "735"]) && !allowed("click", ["1280", "735"]))
precondition(!allowed("drag", ["0", "0", "1", "-1"]) && !allowed("click", []))
precondition(allowed("scroll", ["-4", "1279", "735"]) && !allowed("scroll", ["-4", "0", "736"]))
print("Window input checks passed")

let binding = WindowBinding(pid: 10, id: 20, frame: parent)
let menu = WindowBinding(pid: 10, id: 21, frame: CGRect(x: 119, y: 412, width: 164, height: 76))
let tap = CGPoint(x: 156, y: 455)
let unrelated = WindowBinding(pid: 11, id: 22, frame: menu.frame)
let panel = WindowBinding(pid: 10, id: 23, frame: sheet)
let straddles = WindowBinding(pid: 10, id: 24, frame: menu.frame.offsetBy(dx: -40, dy: 0))
precondition(binding.destination(at: tap, in: [menu, binding]) == menu)
precondition(menu.local(tap) == CGPoint(x: 37, y: 43))
precondition(binding.destination(at: tap, in: [binding, menu]) == binding)
precondition(binding.destination(at: tap, in: [unrelated, binding]) == binding)
precondition(binding.destination(at: tap, in: [straddles, binding]) == binding)
precondition(binding.destination(at: tap, in: [panel, binding]) == nil)
precondition(binding.destination(at: tap, in: [menu]) == nil)
precondition(binding.destination(at: .zero, in: [menu, binding]) == nil)
print("Passed child surface routing and stale window checks")

// A scratch file under SwiftPM's build directory, with synthetic secrets.
func checkLocalEndpoint() throws {
    let directory = URL(fileURLWithPath: ".build", isDirectory: true).appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let path = directory.appendingPathComponent("endpoint.json")
    func write(relay: String = "127.0.0.1:4567", key: String = "test", asr: String = "0") throws {
        let data = try JSONEncoder().encode(["relay": relay, "key": key, "asr": asr])
        try data.write(to: path)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: path.path)
    }
    try write()
    precondition(LocalEndpoint.read(path.path)?.key == "test")
    let link = directory.appendingPathComponent("symlink")
    try FileManager.default.createSymbolicLink(at: link, withDestinationURL: path)
    precondition(LocalEndpoint.read(link.path) == nil)
    try FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: path.path)
    precondition(LocalEndpoint.read(path.path) == nil)
    for relay in ["localhost:100", "127.0.0.1:0", "0.0.0.0:123", "127.0.0.1:70000", "127.0.0.1:1\u{0}"] {
        try write(relay: relay)
        precondition(LocalEndpoint.read(path.path) == nil)
    }
    try write(key: "")
    precondition(LocalEndpoint.read(path.path) == nil)
    try write(asr: "omni-v1")
    precondition(LocalEndpoint.read(path.path) == nil)
    let caps: [String: Any] = ["relay": "127.0.0.1:4567", "key": "test", "asr": "omni-v1",
                               "voice": true, "execute": false]
    try JSONSerialization.data(withJSONObject: caps).write(to: path)
    let endpoint = LocalEndpoint.read(path.path)
    precondition(endpoint?.omni == true && endpoint?.hasMicrophone == true && endpoint?.execute == false)
    let v1 = endpoint!.omniHandshake(width: 1280, height: 736)
    precondition(v1.units == (999, 999) && v1.control["omni"] as? Int == 1 && v1.control["frame_size"] == nil)
    precondition(v1.control["voice"] as? Bool == true && v1.control["execute"] as? Bool == false)
    var pixels = caps
    pixels["pixel_coordinates"] = true
    pixels["voice"] = false
    pixels["execute"] = true
    try JSONSerialization.data(withJSONObject: pixels).write(to: path)
    let pixelEndpoint = LocalEndpoint.read(path.path)!
    precondition(pixelEndpoint.pixelCoordinates == true)
    for (width, height) in [(1280, 736), (2560, 1472), (736, 1280)] {
        let v2 = pixelEndpoint.omniHandshake(width: width, height: height)
        precondition(v2.units == (Double(width - 1), Double(height - 1)))
        precondition(v2.control["omni"] as? Int == 2 && v2.control["frame_size"] as? [Int] == [width, height])
        precondition(v2.control["voice"] as? Bool == false && v2.control["execute"] as? Bool == true)
    }
    pixels["pixel_coordinates"] = false
    try JSONSerialization.data(withJSONObject: pixels).write(to: path)
    precondition(LocalEndpoint.read(path.path)!.omniHandshake(width: 1280, height: 736).units == (999, 999))
    pixels["pixel_coordinates"] = "true"
    try JSONSerialization.data(withJSONObject: pixels).write(to: path)
    precondition(LocalEndpoint.read(path.path) == nil)
    var labelled = caps
    labelled["marks"] = true
    try JSONSerialization.data(withJSONObject: labelled).write(to: path)
    precondition(LocalEndpoint.read(path.path)?.marks == true)
    try write(asr: "1")
    precondition(LocalEndpoint.read(path.path)?.asr == "1")
    try write(asr: "yes")
    precondition(LocalEndpoint.read(path.path) == nil)
}
try checkLocalEndpoint()
precondition(setenv("LIVE_LOOPBACK", "1", 1) == 0 && ln_loopback() == 1)
print("Passed private endpoint and loopback checks")

var mic = MicrophoneGate()
precondition(!mic.accepts(1))
let enabled = mic.change(true, at: 100)
precondition(enabled["mic"] as? Bool == true && enabled["mic_at"] as? Double == 100)
precondition(!mic.accepts(nil) && !mic.accepts(99) && !mic.accepts(.nan))
precondition(mic.accepts(100) && mic.accepts(145))
let muted = mic.change(false, at: 150)
precondition(muted["mic"] as? Bool == false && !mic.accepts(145) && !mic.accepts(155))
_ = mic.change(true, at: 300)
precondition(!mic.accepts(145) && !mic.accepts(299) && mic.accepts(300))
mic.discardBefore(320)
precondition(!mic.accepts(319) && mic.accepts(321))
print("Passed microphone control and stale audio/transcript checks")

var versions = WindowFrames()
versions.sent(17, version: 3)
precondition(versions.observe(1, frame: 17) == 3)
versions.interrupt()
precondition(versions.version(1, frame: 17) == nil)
precondition(versions.observe(2, frame: 17) == 3)
versions.interrupt(stop: true)
precondition(versions.observe(3, frame: 17) == nil)
versions.sent(18, version: 4)
precondition(versions.observe(4, frame: 18) == nil)
versions.interrupt()
precondition(versions.observe(4, frame: 18) == nil && versions.observe(5, frame: 18) == 4)
print("Passed interrupted, reused and retired frame checks")

// Exercise the real input queue in dry mode. Do not construct an event source.
let hands = Hands(area: { CGRect(origin: .zero, size: video) }, dry: true, pointerOnly: true)
precondition(hands.problem(.event("key", ["return"], [])) != nil)
precondition(hands.problem(.event("click", ["10","10"], ["cmd"])) != nil)
precondition(hands.problem(.event("script", [], [])) != nil)
precondition(hands.problem(.text("文字 and plain text")) == nil)
let parked = DispatchSemaphore(value: 0), resumeQueue = DispatchSemaphore(value: 0)
let retired = DispatchSemaphore(value: 0)
var refused = 0, delivered = 0
hands.afterInputs { _ in
    parked.signal()
    precondition(resumeQueue.wait(timeout: .now() + 3) == .success)
}
precondition(parked.wait(timeout: .now() + 3) == .success)
func enqueue(_ step: Step, current: Bool = true) {
    hands.run(step, valid: { current }, refused: { refused += 1 }) { _ in delivered += 1 }
}
enqueue(.text("cancel me"))
hands.drop()
enqueue(.event("key", ["return"], []))
enqueue(.event("click", ["100", "20"], []), current: false)
enqueue(.text("correction"))
hands.afterInputs { _ in retired.signal() }
resumeQueue.signal()
precondition(retired.wait(timeout: .now() + 3) == .success)
precondition(refused == 3 && delivered == 1)
print("Passed dry desktop cancellation, input policy and ordered receipt checks")

// Test the actual Hands.point path without moving the pointer or sending events.
// Coordinates are ideal pixel centres supplied by the test, not model predictions.
func checkDesktopMapping(area: CGRect, frame: (Int, Int), units: (Int, Int)) {
    let dry = Hands(area: { area }, dry: true, pointerOnly: true)
    let ux = Double(units.0), uy = Double(units.1)
    let sx = Double(frame.0-1), sy = Double(frame.1-1)
    dry.units = (ux, uy)
    var maxX = 0.0, maxY = 0.0, count = 0
    let done = DispatchSemaphore(value: 0)
    func project(_ x: Double, _ y: Double) {
        let ix = Int((x*ux/sx).rounded()), iy = Int((y*uy/sy).rounded())
        dry.run(.event("click", [String(ix),String(iy)], []), valid: { true },
                refused: { preconditionFailure("dry coordinate refused") }) { _ in
            let p = dry.pointer
            let dx = (p.x-area.minX)*sx/(area.width-1) - x
            let dy = (p.y-area.minY)*sy/(area.height-1) - y
            maxX = max(maxX, abs(dx))
            maxY = max(maxY, abs(dy))
            count += 1
        }
    }
    // The two axes are independent. Sweep every pixel of both, and the corners.
    for i in 0..<frame.0 { project(Double(i), floor(sy/2)) }
    for i in 0..<frame.1 { project(floor(sx/2), Double(i)) }
    for x in [0,sx] { for y in [0,sy] { project(x,y) } }
    dry.afterInputs { _ in done.signal() }
    precondition(done.wait(timeout: .now()+10) == .success)
    precondition(count == frame.0 + frame.1 + 4)
    precondition(maxX <= sx/(2*ux)+1e-7 && maxY <= sy/(2*uy)+1e-7)
    if (frame.0-1,frame.1-1) == units { precondition(max(maxX,maxY) < 1e-7) }
    print(String(format: "Mapping %dx%d units %d,%d cases %d max pixel error %.4f,%.4f",
                 frame.0, frame.1, units.0, units.1, count, maxX, maxY))
}
let monitor = CGRect(x: 0, y: 0, width: 2560, height: 1440)
checkDesktopMapping(area: monitor, frame: (1280,736), units: (1279,735))
checkDesktopMapping(area: monitor, frame: (1280,736), units: (999,999))
checkDesktopMapping(area: monitor, frame: (2560,1472), units: (999,999))
checkDesktopMapping(area: monitor, frame: (2560,1472), units: (2559,1471))
checkDesktopMapping(area: CGRect(x: -1512,y: 43,width: 1512,height: 982),
                    frame: (1280,736), units: (999,999))

// Like PanelTests, stay on the main actor for this whole check and cancel
// the queued connection before it can start. Never instantiate a panel.
MainActor.assumeIsolated {
    let panel = Model()
    panel.local = LocalEndpoint(relay: "127.0.0.1:9000", key: "test", asr: "0")
    panel.mic = false
    panel.micButton()
    precondition(!panel.requestingMic && !panel.mic && panel.state == .off)
    panel.local = LocalEndpoint(relay: "127.0.0.1:9000", key: "test", asr: "1")
    panel.typedOnly = true
    panel.mic = false
    panel.micButton()
    precondition(!panel.mic && !panel.requestingMic && panel.state == .off)
    panel.typedOnly = false
    panel.typed = "  Example  "
    panel.send()
    precondition(panel.pending == "Example" && panel.state == .connecting && !panel.listening)
    panel.typed = "Correction"
    panel.send()
    precondition(panel.pending == "Example\nCorrection")
    panel.stop()
    precondition(panel.pending == nil && panel.stopped)
    panel.typed = "Replaced"
    panel.send()
    precondition(panel.pending == "Replaced" && !panel.stopped)
    panel.toggle()
    precondition(panel.pending == nil && panel.state == .off && !panel.listening)
}
print("Passed panel submit, correction, stop, re-submit and pause checks")


func checkOmniCommand(_ program: String, units: (Double, Double) = (999, 999)) -> Bool {
    var reader = RilReader()
    let steps = reader.feed(Substring(program))
    return DuplexCommand.valid(program, steps: steps, units: units)
}
for text in ["«click!1,999»", "«type!\"两行\\n正文\"»", "«drag!0,1,2,3»", "«scroll!-2,0,1»"] {
    precondition(checkOmniCommand(text))
}
for text in ["«click!0,1>double!1,2»", "«click!0,1000»", "«click!1,2(cmd)»", "«key!n»",
             "«type!\"\\n\"»", "«scroll!0,1,2»", "«move!4.5,3»", "«type!\"incomplete"] {
    precondition(!checkOmniCommand(text))
}
let pixelUnits: (Double, Double) = (1279, 735)
for text in ["«click!1279,735»", "«double!1000,0»", "«right!0,735»", "«move!1279,0»",
             "«drag!0,0,1279,735»", "«drag!1279,735,0,0»", "«scroll!-20,1279,735»"] {
    precondition(checkOmniCommand(text, units: pixelUnits))
}
for text in ["«click!1280,0»", "«click!0,736»", "«click!-1,0»", "«drag!0,736,0,0»",
             "«drag!0,0,1280,0»", "«drag!0,0,0,736»", "«scroll!1,1280,0»",
             "«scroll!-1,0,736»", "«scroll!21,1279,735»", "«scroll!0,0,0»"] {
    precondition(!checkOmniCommand(text, units: pixelUnits))
}
precondition(!checkOmniCommand("«click!1000,0»"))
precondition(checkOmniCommand("«click!735,1279»", units: (735, 1279)))
print("Passed O5 legacy and pixel-coordinate handshake and per-axis command checks")
var speech = SpeechSequence()
speech.reset(15)
precondition(speech.accept(15, 0, samples: 480))
precondition(!speech.accept(15, 0, samples: 480))
precondition(!speech.accept(15, 2, samples: 480))
precondition(speech.failed)
speech.reset(25)
precondition(!speech.accept(15, 1, samples: 480))
precondition(speech.accept(25, 0, samples: 480))
speech.played(15, 480)
precondition(speech.pending == 480)
speech.played(25, 480)
precondition(speech.pending == 0)
var vad = SpeechOnset()
let noise = Data(repeating: 0, count: 20_000)
let voice = Data(repeating: 8, count: 1600)
precondition(!vad.push(noise))
precondition(vad.push(voice))
precondition(!vad.push(voice))
precondition(!vad.push(noise))
precondition(vad.push(voice))
print("Passed O5 single actions, ordered playback, stale audio and speech onset checks")
