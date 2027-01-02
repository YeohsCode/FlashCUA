import AppKit
import CLiveNet
import Foundation

setvbuf(stdout, nil, _IOLBF, 0)
_ = NSApplication.shared                                       // (capture needs the window server connection this makes)
var args = Array(CommandLine.arguments.dropFirst()); let mode = args.isEmpty ? "app" : args.removeFirst()
func opt(_ n: String) -> String? { args.firstIndex(of: "--" + n).flatMap { $0 + 1 < args.count ? args[$0 + 1] : "" } }
func num(_ n: String, _ d: Double) -> Double { opt(n).flatMap(Double.init) ?? d }
func fail(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(1) }
func save(_ log: [[String: Any]], _ path: String) { if let d = try? JSONSerialization.data(withJSONObject: log) { try? d.write(to: URL(fileURLWithPath: path)) } }

// Launch in a single explicit scope, never a fallback desktop or test mode.
if mode == "access" {
    print("screen=\(CGPreflightScreenCaptureAccess()) accessibility=\(AXIsProcessTrusted()) microphone=\(Ears.microphoneStatus)")
    exit(0)
}
if mode == "ax" {
    // 仅输出当前前景非受保护窗口的只读交互控件及模型像素坐标（用于卡住时辅助 Planner）。
    let parts = (opt("units") ?? "1279x735").split(separator: "x").compactMap { Double($0) }
    let units = parts.count == 2 ? (parts[0], parts[1]) : (1279.0, 735.0)
    let blocked = (opt("blocked") ?? "").split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).lowercased() }.filter { !$0.isEmpty }
    let limit = max(1, min(60, Int(num("max", 25))))
    let targetApp = opt("app")
    print(AXHint.dumpJSON(units: units, blockedPrefixes: blocked, maxItems: limit, targetBundle: targetApp))
    exit(0)
}
if Bundle.main.bundleIdentifier == "dev.openlive.mac.preview" || opt("endpoint") != nil || args.contains("--desktop") {
    guard LocalEndpoint.validLaunch(mode: mode, arguments: args) else {
        fail("Expected app (--desktop | --window <PID or bundle ID>) --endpoint <absolute path>")
    }
}
nonisolated(unsafe) var finished: Double?
if !args.contains("--as-before") { MainActor.assumeIsolated { Hands.readLayout() } }
Eyes.use(opt("size") ?? UserDefaults.standard.string(forKey: "size")); Session.every = num("tick", UserDefaults.standard.object(forKey: "tick") as? Double ?? 100)
switch mode {
case "app": MainActor.assumeIsolated { LiveApp.run() }

case "desk": Desk.run(seconds: num("seconds", 20), dock: !args.contains("--nodock"))

case "stage": Stage.run(seconds: num("seconds", 60), front: args.contains("--front"), slides: opt("slides"), every: num("every", 0.5))

case "ril":                                                   // what the online parser hands out, character by character
    var r = RilReader(); let s = args.joined(separator: " "); for (i, c) in s.enumerated() { for x in r.feed(Substring(String(c))) { print(i + 1, x) } }

case "mic":                                                   // does the microphone deliver?  Only how much and how loud; nothing is kept or sent
    let e = Ears(); e.local = false; let l = NSLock(); var n = 0, sum = 0.0, at0 = 0.0; let t0 = Clock.ms()
    e.onPcm = { d, t in l.lock(); if n == 0 { at0 = t }; d.withUnsafeBytes { for v in $0.bindMemory(to: Int16.self) { sum += Double(v) * Double(v); n += 1 } }; l.unlock() }
    for k in 1...2 { let s = DispatchSemaphore(value: 0), t = Clock.ms(); n = 0; sum = 0; Task.detached { do { try await e.start() } catch { print("failed: \(error)") }; s.signal() }; s.wait(); let up = Clock.ms() - t; usleep(2_000_000); l.lock(); print(String(format: "start %d: took %.0f ms, first sound after %.0f ms, %.2f s of sound in 2 s, loudness %.0f dB", k, up, at0 - t, Double(n) / 16000, 10 * log10(sum / Double(max(1, n)) / 1.07e9 + 1e-12))); l.unlock(); e.stop(); usleep(300_000) }
    _ = t0; exit(0)

case "lag":                                                   // how long after our last key is the text on the screen?  live lag --window pid   (that window's program only, no server)
    guard let pid = opt("window").flatMap({ pid_t($0) }) else { fail("--window pid") }
    let eyes = Eyes(); let sem = DispatchSemaphore(value: 0); Task { do { try await eyes.start(window: pid) } catch { fail("capture: \(error)") }; sem.signal() }; sem.wait(); usleep(500_000)
    let hands = Hands(area: { eyes.area }, pid: pid); hands.units = (1279, 735); let n = Int(num("count", 20)), at = opt("at") ?? "714,188"
    func go(_ p: String) -> Double { var r = RilReader(), t = 0.0; let g = DispatchGroup(); for x in r.feed(Substring(p)) { g.enter(); hands.run(x) { d in t = d; g.leave() } }; g.wait(); return t }
    Thread.detachNewThread { Thread.current.qualityOfService = .userInteractive; var first: [Double] = [], last: [Double] = []; let c0 = eyes.came             // (the main thread stays free, as in the app)
    for i in 0..<n {
        _ = go("«triple!\(at)>key!delete»"); let e0 = Clock.ms() + 700; while Clock.ms() < e0 { _ = eyes.look(); usleep(4000) }
        let sent = go("«click!\(at)>type!\"Maria Lopez 01 55 50 83 4\(i % 10)\"»"); var f = 0.0, l = 0.0
        while Clock.ms() - sent < 450 { if let x = eyes.look(), x.tiles > 0 { let d = x.shown - sent; if f == 0 { f = d; l = d } else if d - l < 150 { l = d } }; usleep(2000) }
        if f != 0 { first.append(f); last.append(l) }
    }
    func q(_ v: [Double], _ x: Double) -> Double { let s = v.sorted(); return s.isEmpty ? .nan : s[Int(Double(s.count - 1) * x)] }
    print("pictures that came: \(eyes.came - c0)"); print(String(format: "%d of %d seen | counted from our last key: first change on the screen %.0f ms, text complete: median %.0f ms, 9 in 10 under %.0f ms", last.count, n, q(first, 0.5), q(last, 0.5), q(last, 0.9))); eyes.stop(); exit(0) }
    RunLoop.main.run()

case "feel": MainActor.assumeIsolated { Feel.run() }

case "pill": MainActor.assumeIsolated { Preview.run() }
case "pilltest": MainActor.assumeIsolated { Preview.live() }

case "overlay":                                               // the overlay alone, with dry hands (no events, no server): live overlay '«click!500,500»' '«note!300,200,"Hi"»' ...  one program every --every s
    MainActor.assumeIsolated {
        let app = NSApplication.shared; app.setActivationPolicy(.accessory); let area = CGDisplayBounds(CGMainDisplayID()), progs = args.filter { $0.hasPrefix("«") }, every = num("every", 0.8)
        let hands = Hands(area: { area }, dry: true); hands.show = { n, p, t in MainActor.assumeIsolated { Overlay.shared.act(n, p, t) } }
        Overlay.shared.cover(area); Overlay.shared.working(!args.contains("--calm"))
        for (i, p) in progs.enumerated() { DispatchQueue.main.asyncAfter(deadline: .now() + 0.4 + Double(i) * every) { var r = RilReader(); for x in r.feed(Substring(p)) { hands.run(x) { _ in } } } }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4 + Double(progs.count) * every + num("hold", 3)) { exit(0) }
        app.run()
    }

case "modifiers":                                             // does macOS believe a modifier is still held after our shortcuts?  (posts only F19, which nothing uses)
    func held() -> String { String(CGEventSource.flagsState(.hidSystemState).rawValue & 0xFF0000, radix: 16) }
    let hands = Hands(area: { .zero }); print("before:", held()); for k in [["cmd"], ["cmd", "shift"], ["ctrl", "alt", "cmd"], ["shift"]] { hands.perform(.event("key", k + ["f19"], [])); usleep(30_000); print("after \(k.joined(separator: "+"))+F19:", held()) }

case "hands":                                                 // without a server, into that window's program only:  live hands --window pid '«...»'.  With --hid: the REAL mouse and keyboard, whatever is in front gets it
    guard let pid = opt("window").flatMap({ pid_t($0) }), let w = (CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]])?.first(where: { $0[kCGWindowOwnerPID as String] as? pid_t == pid }), let r = CGRect(dictionaryRepresentation: w[kCGWindowBounds as String] as! CFDictionary) else { fail("no such window") }
    let was = CGEvent(source: nil)!.location, real = args.contains("--hid"), hands = Hands(area: { r }, pid: real ? nil : pid); var reader = RilReader(), left = 0, stopped = 0; let key = StopKey { stopped += 1 }; let t0 = Clock.ms()
    for s in reader.feed(Substring(args.last!)) { left += 1; hands.run(s) { _ in DispatchQueue.main.async { left -= 1 } } }
    while left > 0 && Clock.ms() - t0 < 3000 { RunLoop.main.run(until: Date().addingTimeInterval(0.005)) }; print(String(format: "carried out in %.0f ms", Clock.ms() - t0)); usleep(100_000)
    if !real { exit(0) }                                       // (the stop key can only be tested with real keys)
    hands.run(.event("key", ["Escape"], [])) { _ in }; RunLoop.main.run(until: Date().addingTimeInterval(0.2)); let ours = stopped                       // our own Esc must not stop us
    for d in [true, false] { CGEvent(keyboardEventSource: nil, virtualKey: 53, keyDown: d)?.post(tap: .cghidEventTap) }; RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    print("stop key: \(key.works ? "listening" : "NOT allowed"), our own Esc ignored: \(ours == 0), the user's Esc seen: \(stopped == 1)"); CGWarpMouseCursorPosition(was)

case "video":                                                 // H.265 alone:  live video <folder of pictures> [--quality 0.6] [--full] [--out x.h265]: size and time of each
    let dir = args[0], fs = try! FileManager.default.contentsOfDirectory(atPath: dir).filter { $0.hasSuffix(".png") }.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
    let parts = Int(num("parts", 1)), ph = Eyes.h / parts
    let vs = (0..<parts).compactMap { _ in Video(Eyes.w, ph, quality: num("quality", 0.6), full: args.contains("--full"), fast: !args.contains("--slow"), real: !args.contains("--offline"), rate: Int(num("rate", 10)), low: args.contains("--low")) }; guard vs.count == parts else { fail("no encoder") }
    var all = Data(), size: [Int] = [], ms: [Double] = []
    for (i, f) in fs.enumerated() {
        guard let img = NSImage(contentsOfFile: dir + "/" + f)?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { continue }; var ps: [CVPixelBuffer] = []
        for k in 0..<parts { var p: CVPixelBuffer?; CVPixelBufferCreate(nil, Eyes.w, ph, kCVPixelFormatType_32BGRA, [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &p); CVPixelBufferLockBaseAddress(p!, [])
            let c = CGContext(data: CVPixelBufferGetBaseAddress(p!), width: Eyes.w, height: ph, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(p!), space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!; c.draw(img, in: CGRect(x: 0, y: -(Eyes.h - ph * (k + 1)), width: Eyes.w, height: Eyes.h)); CVPixelBufferUnlockBaseAddress(p!, []); ps.append(p!) }
        usleep(90_000); let t = Clock.ms(); var ds = [Data?](repeating: nil, count: parts); ds.withUnsafeMutableBufferPointer { o in let o = UncheckedSendableBox(o.baseAddress!); DispatchQueue.concurrentPerform(iterations: parts) { k in o.v[k] = vs[k].encode(ps[k]) } }
        ms.append(Clock.ms() - t); size.append(ds.reduce(0) { $0 + ($1?.count ?? 0) }); all += ds[0] ?? Data(); if i == 0 { print("first picture: \(size[0] / 1000) KB, \(String(format: "%.1f", ms[0])) ms, full colour: \(vs[0].full)") }
    }
    if let o = opt("out") { try? all.write(to: URL(fileURLWithPath: o)) }; let z = size.dropFirst().sorted(), m = ms.dropFirst().sorted(); func q<T>(_ v: [T], _ p: Double) -> T { v[Int(Double(v.count - 1) * p)] }
    print(String(format: "then: KB median %.1f, p90 %.1f, max %.1f; ms median %.1f, p90 %.1f, max %.1f", Double(q(z, 0.5)) / 1e3, Double(q(z, 0.9)) / 1e3, Double(z.last!) / 1e3, q(m, 0.5), q(m, 0.9), m.last!))

case "look":                                                  // capture alone: how fast, how much changes
    let eyes = Eyes(); eyes.fps = Int(num("fps", 60)); let sem = DispatchSemaphore(value: 0); Task { do { try await eyes.start(window: opt("window").flatMap { pid_t($0) }) } catch { fail("capture: \(error)") }; sem.signal() }; sem.wait(); usleep(500_000); print("area", eyes.area)
    for _ in 0..<Int(num("ticks", 20)) { let t = Clock.ms(); if let f = eyes.look() { print(String(format: "picture is %.1f ms old, took %.2f ms, %d tiles, %d bytes", t - f.shown, Clock.ms() - t, f.tiles, f.payload.count)) } else { print("nothing yet") }; usleep(100_000) }

case "run":                                                   // a session without the pill UI: prefer --window <PID|bundleID> (background postToPid + virtual cursor overlay).
    guard let relay = opt("relay") else { fail("--relay host:port") }
    let useGlobalHID = args.contains("--hid")
    if useGlobalHID && !args.contains("--allow-global-hid") {
        fail("Refusing global --hid without --allow-global-hid. Use --window <PID|bundleID> to avoid stealing focus or mouse.")
    }
    let blockedPrefixes = ["com.openai.", "com.google.antigravity", "ai.opencode.", "com.todesktop.230313mzl4w4u92", "com.microsoft.vscode", "dev.zed.zed", "com.apple.dt.xcode", "com.jetbrains.", "com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp", "com.mitchellh.ghostty", "com.apple.scripteditor2", "com.apple.systempreferences", "com.apple.keychainaccess"]
    var targetApp: NSRunningApplication?
    if let targetArg = opt("window") {
        var resolved: NSRunningApplication?
        if let pid = pid_t(targetArg), pid > 1, pid != getpid() {
            resolved = NSRunningApplication(processIdentifier: pid)
        } else {
            let lower = targetArg.lowercased()
            resolved = NSWorkspace.shared.runningApplications.first {
                ($0.bundleIdentifier?.lowercased() ?? "") == lower && !$0.isTerminated
            }
        }
        if resolved == nil {
            let resolveSem = DispatchSemaphore(value: 0)
            Task { @MainActor in
                resolved = await WindowBinding.resolve(targetArg)
                resolveSem.signal()
            }
            while resolveSem.wait(timeout: .now() + .milliseconds(10)) == .timedOut {
                RunLoop.main.run(until: Date().addingTimeInterval(0.01))
            }
        }
        guard let app = resolved, !app.isTerminated else { fail("could not resolve target window: \(targetArg)") }
        let bid = app.bundleIdentifier?.lowercased() ?? ""
        if blockedPrefixes.contains(where: { bid.hasPrefix($0) }) {
            fail("refusing protected target app: \(bid)")
        }
        targetApp = app
    }
    let eyes = Eyes(), pid = useGlobalHID ? nil : targetApp?.processIdentifier
    if !useGlobalHID && pid == nil && !args.contains("--dry") {
        fail("Specify --window <PID|bundleID> (background mode) or --dry; global --hid requires --allow-global-hid.")
    }
    let sem = DispatchSemaphore(value: 0)
    Task { do { try await eyes.start(window: pid) } catch { fail("capture: \(error)") }; sem.signal() }
    while sem.wait(timeout: .now() + .milliseconds(10)) == .timedOut {
        RunLoop.main.run(until: Date().addingTimeInterval(0.01))
    }
    RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    eyes.truth = opt("truth"); eyes.exactOnly = args.contains("--exact")
    let hands = Hands(area: { eyes.area }, pid: pid, dry: args.contains("--dry"), pointerOnly: pid != nil)
    hands.allowKeys = pid != nil && !args.contains("--dry")
    if let targetApp {
        hands.window = { [eyes] in eyes.window }
        hands.canPost = { !targetApp.isTerminated && WindowBinding.inBackground(targetApp.processIdentifier) }
        Eyes.agent = { hands.pointer }
    }
    if !args.contains("--no-overlay") && eyes.area.width > 1 {
        MainActor.assumeIsolated {
            // CLI 进程必须切为 .accessory 策略，WindowServer 才会把透明虚拟光标 NSPanel 合成显示到屏幕上。
            NSApplication.shared.setActivationPolicy(.accessory)
            Overlay.shared.cover(eyes.area)
            Overlay.shared.working(true)
            hands.show = { n, p, t in MainActor.assumeIsolated { Overlay.shared.act(n, p, t) } }
        }
    }
    let t0 = Clock.ms()
    guard let s = Session(relay: relay, eyes: eyes, hands: hands) else { fail("could not connect") }
    print(String(format: "connected in %.0f ms, round trip %.1f ms", Clock.ms() - t0, s.rtt)); s.onClosed = { print("closed") }
    let early = args.contains("--until-done"); s.onAction = { n, text, fin in if fin { if early, text.contains("done!") { finished = finished ?? Clock.ms() } else { finished = nil }; print(String(format: "%7.0f  %d %@", Clock.ms() - t0, n, text)) } }
    if !useGlobalHID && !args.contains("--dry") {
        nonisolated(unsafe) var currentApp = targetApp
        nonisolated(unsafe) var rebinding = false
        @MainActor func rebindTo(_ app: NSRunningApplication, notify: Bool) async {
            guard !rebinding, !app.isTerminated else { return }
            rebinding = true
            defer { rebinding = false }
            let actual = app.bundleIdentifier?.lowercased() ?? ""
            guard !blockedPrefixes.contains(where: { actual.hasPrefix($0) }) else {
                if notify { s.ctrl(["bound_window": actual, "bound_ok": false, "reason": "protected"]) }
                return
            }
            do {
                hands.drop(keepEditing: true)
                eyes.stop()
                try await eyes.start(window: app.processIdentifier)
                currentApp = app
                hands.rebind(pid: app.processIdentifier,
                             window: { [eyes] in eyes.window },
                             canPost: { !app.isTerminated && WindowBinding.inBackground(app.processIdentifier) })
                s.resetWindowFrames()
                if !args.contains("--no-overlay") && eyes.area.width > 1 {
                    Overlay.shared.cover(eyes.area)
                    Overlay.shared.working(true)
                }
                if notify {
                    print("bound window \(actual) pid=\(app.processIdentifier)")
                    s.ctrl(["bound_window": actual, "bound_ok": true])
                } else {
                    print("recaptured window \(actual) pid=\(app.processIdentifier)")
                }
            } catch {
                if notify {
                    print("bind failed \(actual): \(error)")
                    s.ctrl(["bound_window": actual, "bound_ok": false, "reason": "capture_failed"])
                } else {
                    print("recapture failed \(actual): \(error)")
                }
            }
        }
        eyes.onBlind = {
            Task { @MainActor in
                guard let app = currentApp, !app.isTerminated else { return }
                try? await Task.sleep(for: .milliseconds(160))
                await rebindTo(app, notify: false)
            }
        }
        s.onBindWindow = { bid in
            let lower = bid.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if lower.isEmpty || blockedPrefixes.contains(where: { lower.hasPrefix($0) }) {
                s.ctrl(["bound_window": lower, "bound_ok": false, "reason": "protected_or_empty"])
                return
            }
            Task { @MainActor in
                guard let app = await WindowBinding.resolve(lower), !app.isTerminated else {
                    s.ctrl(["bound_window": lower, "bound_ok": false, "reason": "not_found"])
                    return
                }
                await rebindTo(app, notify: true)
            }
        }
    }
    s.start()
    if let targetApp, let initialBid = targetApp.bundleIdentifier?.lowercased(), !initialBid.isEmpty {
        s.ctrl(["bound_window": initialBid, "bound_ok": true])
    }
    s.ctrl(["settle_ms": num("settle", 0), "after_action": !args.contains("--free")]); if let x = opt("options"), let o = try? JSONSerialization.jsonObject(with: Data(x.utf8)) { s.ctrl(["options": o]) }; usleep(400_000); if let x = opt("say") { s.say(x) }
    let ears = Ears(); ears.limit = num("limit", 200)
    if let x = opt("hear") {                                   // a sound file instead of the microphone; --mac: the recognizer of this Mac, else the server's
        ears.local = args.contains("--mac"); ears.onPcm = { d, t in s.audio(d, t) }; s.onHeard = { t, _ in print(String(format: "%7.0f  heard: %@", Clock.ms() - t0, t)) }
        ears.onSentence = { t, last, end in print(String(format: "%7.0f  heard: %@", Clock.ms() - t0, t)); s.say(t, at: end, after: last) }
        Task { do { try await ears.start(file: URL(fileURLWithPath: x)) } catch { fail("speech: \(error)") } }
    }
    if let x = opt("lose"), let at = Double(x) { DispatchQueue.global().asyncAfter(deadline: .now() + at) { s.loseNext = true } }
    if let x = opt("also"), let k = x.firstIndex(of: ":"), let at = Double(x[..<k]) { let w = String(x[x.index(after: k)...]); DispatchQueue.global().asyncAfter(deadline: .now() + at) { s.say(w) } }
    let over = Clock.ms() + num("seconds", 15) * 1e3; while Clock.ms() < over { RunLoop.main.run(until: Date().addingTimeInterval(0.02)); if let d = finished, Clock.ms() - d > 1500 { break } }; s.stop(); MainActor.assumeIsolated { Overlay.shared.reset() }; RunLoop.main.run(until: Date().addingTimeInterval(0.3)); if let f = opt("log") { save([["offset": s.offset, "rtt": s.bestRtt]] + s.snapshot(), f) }; s.close(); eyes.stop()

case "bg-check":                                              // 无干扰后台自检：验证 postToPid 点击、中英混排输入、keydown! 超时释放，全程不抢鼠标和焦点。
    let frontBefore = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
    let mouseBefore = CGEvent(source: nil)?.location ?? .zero
    guard let targetPid = opt("window").flatMap({ pid_t($0) }) else { fail("usage: live bg-check --window <pid> [--at x,y] [--text \"...\"]") }
    guard let app = NSRunningApplication(processIdentifier: targetPid), !app.isTerminated else { fail("target pid not running") }
    guard WindowBinding.inBackground(targetPid) else { fail("target window must stay in background") }
    guard let win = WindowBinding.visible(targetPid).first else { fail("no visible window for pid \(targetPid)") }
    let hands = Hands(area: { win.frame }, pid: targetPid, dry: false, pointerOnly: true)
    hands.units = (1279, 735)
    hands.window = { win }
    hands.canPost = { !app.isTerminated && WindowBinding.inBackground(targetPid) }
    if !args.contains("--no-overlay") {
        MainActor.assumeIsolated {
            NSApplication.shared.setActivationPolicy(.accessory)
            Overlay.shared.cover(win.frame)
            Overlay.shared.working(true)
            hands.show = { n, p, t in MainActor.assumeIsolated { Overlay.shared.act(n, p, t) } }
        }
    }
    let at = opt("at") ?? "640,360"
    let text = opt("text") ?? "上海2024年平均气温 test"
    let prog = "«click!\(at)>type!\"\(text)\">keydown!Return»"
    var reader = RilReader()
    var pending = 0
    for step in reader.feed(Substring(prog)) {
        pending += 1
        hands.run(step, refused: {
            DispatchQueue.main.async { pending -= 1 }
        }) { _ in
            DispatchQueue.main.async { pending -= 1 }
        }
    }
    let deadline = Clock.ms() + 2600
    while (pending > 0 || Clock.ms() < deadline - 1600) && Clock.ms() < deadline {
        RunLoop.main.run(until: Date().addingTimeInterval(0.02))
    }
    // 等 holdSafety (1.2s) 触发释放，再核查鼠标位置与前台焦点是否零变化。
    RunLoop.main.run(until: Date().addingTimeInterval(1.5))
    var switchedOk = true
    if let pid2 = opt("switch-to").flatMap({ pid_t($0) }) {
        guard let app2 = NSRunningApplication(processIdentifier: pid2), !app2.isTerminated,
              WindowBinding.inBackground(pid2), let win2 = WindowBinding.visible(pid2).first else {
            fail("switch-to window unavailable or not in background: \(pid2)")
        }
        hands.rebind(pid: pid2, window: { win2 }, canPost: { !app2.isTerminated && WindowBinding.inBackground(pid2) })
        if !args.contains("--no-overlay") {
            MainActor.assumeIsolated { Overlay.shared.cover(win2.frame) }
        }
        let prog2 = "«click!\(at)>type!\"\(text)\"»"
        var r2 = RilReader()
        var pending2 = 0
        for step in r2.feed(Substring(prog2)) {
            pending2 += 1
            hands.run(step, refused: {
                DispatchQueue.main.async { pending2 -= 1 }
            }) { _ in
                DispatchQueue.main.async { pending2 -= 1 }
            }
        }
        let d2 = Clock.ms() + 1500
        while pending2 > 0 && Clock.ms() < d2 {
            RunLoop.main.run(until: Date().addingTimeInterval(0.02))
        }
        switchedOk = pending2 == 0 && hands.pid == pid2
        print("bg-switch to pid=\(pid2) window=\(win2.id) ok=\(switchedOk)")
    }
    let frontAfter = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0
    let mouseAfter = CGEvent(source: nil)?.location ?? .zero
    let moved = hypot(mouseAfter.x - mouseBefore.x, mouseAfter.y - mouseBefore.y)
    MainActor.assumeIsolated { Overlay.shared.reset() }
    print(String(format: "bg-check pending=%d focusUnchanged=%@ mouseMovedPx=%.2f window=%u frame=%.0fx%.0f switched=%@",
                 pending, frontBefore == frontAfter ? "true" : "false", moved, win.id, win.frame.width, win.frame.height,
                 switchedOk ? "true" : "false"))
    exit(frontBefore == frontAfter && moved < 0.5 && switchedOk ? 0 : 1)

case "hear":                                                  // speech alone:  live hear [--file x.wav] [--seconds 10] [--limit 200] [--trace]
    let ears = Ears(); ears.limit = num("limit", 200); ears.trace = args.contains("--trace"); ears.onSentence = { t, last, end in print(String(format: "SENTENCE, %.0f ms after the last sound: %@", end - last, t)) }
    Task { do { try await ears.start(file: opt("file").map { URL(fileURLWithPath: $0) }) } catch { fail("speech: \(error)") }; print("listening") }; RunLoop.main.run(until: Date().addingTimeInterval(num("seconds", 10)))

default: fail("live stage | look | hear | run | ril")
}

struct UncheckedSendableBox<T>: @unchecked Sendable { let v: T; init(_ v: T) { self.v = v } }
