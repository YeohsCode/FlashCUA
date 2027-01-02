import AppKit
import CLiveNet
import IOKit
import SwiftUI

/// The app: a small panel that is never in the picture sent, the microphone, and Esc to stop.
/// Where the server is comes from ~/live/endpoint.json: {"relay": "host:port", "key": "..."}; serve.sh writes it.
@MainActor final class Model: ObservableObject {
    enum State: String { case connecting = "connecting", ready = "listening", working = "working", off = "paused", lost = "no server" }
    var engine: String?
    private(set) var startedAt: Double?
    private var endedAt: Double?
    @Published var stopped = false
    @Published var state = State.off {
        didSet {
            if testWindow == nil { Overlay.shared.working(state == .working) }
            if state != .working, oldValue == .working { endedAt = Clock.ms() }
        }
    }
    var timeLabel: String {
        guard let startedAt else { return "Ready" }
        let seconds = max(0, ((endedAt ?? Clock.ms()) - startedAt) / 1000)
        let status = state == .working ? "Running" : state == .connecting ? "Connecting" :
            (stopped || failed || state == .lost || state == .off) ? "Stopped" : "Ended"
        return String(format: "%@ · %.1f s", status, seconds)
    }
    var boundApp: NSRunningApplication?, testSound: String?
    var testWindow: pid_t? { boundApp?.processIdentifier }
    var typedOnly = false
    var local: LocalEndpoint?
    @Published var words = "" { didSet { fade() } }        // what was asked, or what it answers: under the pill for a while
    @Published var action = ""
    @Published var ms = ""
    @Published var typed = ""
    @Published var mic = true
    @Published private(set) var requestingMic = false
    @Published var problem = ""
    @Published var level = 0.0                                // how loud the microphone is, 0...1
    @Published var result = "" { didSet { if !result.isEmpty { words = "" }; keepResult() } }   // what it did or found, once it is done: under the pill until the next request, or 20 s
    @Published var failed = false
    var listening: Bool { state != .off && mic && (local == nil || session != nil) }
    var chip: (String, Bool)? { !problem.isEmpty ? (problem, true) : words.isEmpty ? nil : (words, false) }
    private var fading: DispatchWorkItem?, resultFading: DispatchWorkItem?
    private(set) var pending: String?
    private func keepResult() { resultFading?.cancel(); guard !result.isEmpty else { return }; let w = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.result = "" } }; resultFading = w; DispatchQueue.main.asyncAfter(deadline: .now() + 20, execute: w) }
    /// done!"text", fail!"text", answer!"text": what to tell the user at the end, and whether it failed.
    static func ending(_ ril: String) -> (String, Bool)? {
        var r = RilReader(), last: Step?; for x in r.feed(Substring(ril)) { last = x }
        guard case .event(let n, let a, _)? = last, ["done", "fail", "answer"].contains(n) else { return nil }
        let t = (a.first ?? "").trimmingCharacters(in: .whitespacesAndNewlines); return (t.isEmpty ? (n == "fail" ? "Could not do it" : "Done") : t, n == "fail")
    }
    private func fade() {
        fading?.cancel(); guard !words.isEmpty else { return }
        let w = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { guard let self else { return }; if self.state == .working { self.fade() } else { self.words = "" } } }
        fading = w; DispatchQueue.main.asyncAfter(deadline: .now() + 8, execute: w)
    }
    private var fresh = true, early: [(Data, Double)] = []     // sound from before the connection is up
    var desktop: Bool { local != nil && testWindow == nil }
    var hasPreview: Bool { desktop || testWindow != nil }
    func boundPreview() -> CGImage? { hasPreview && state != .off ? eyes.windowPreview() : nil }
    private let eyes = Eyes(), ears = Ears(); private var hands: Hands!, session: Session?, key: StopKey?
    private var endpoint: [String: String] {
        if let local { return ["relay": local.relay, "key": local.key, "asr": local.asr] }
        return (try? JSONSerialization.jsonObject(with: Data(contentsOf: FileManager.default.homeDirectoryForCurrentUser.appending(path: "live/endpoint.json")))) as? [String: String] ?? [:]
    }

    func start() {
        if local?.omni == true, local?.voice == true {
            let audio = DuplexAudio()
            audio.onFailure = { [weak self] in Task { @MainActor in
                self?.problem = "Audio output interrupted. Text remains available."
            } }
            ears.duplex = audio
        }
        hands = Hands(area: { [eyes] in eyes.area }, pid: testWindow, dry: local?.execute == false, pointerOnly: local != nil || testWindow != nil)
        hands.allowKeys = testWindow != nil && local?.execute != false
        if desktop, let names = opt("allow-apps") {
            hands.allowedApps = Set(names.lowercased().split(separator: ",").map(String.init))
            NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didActivateApplicationNotification,
                                                               object: nil, queue: .main) { [weak self] note in
                guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
                MainActor.assumeIsolated { _ = self?.session?.checkFocus(app) }
            }
            if args.contains("--protect-open") {
                guard let ids = DesktopGuard.existing(allowed: hands.allowedApps ?? []) else {
                    fail("Unable to protect existing windows")
                }
                hands.protectedWindows = ids
            }
        }
        let d = UserDefaults.standard
        if let _ = boundApp {
            hands.window = { [eyes] in eyes.window }
            hands.canPost = { [weak self] in
                guard let active = self?.boundApp else { return false }
                return !active.isTerminated && WindowBinding.inBackground(active.processIdentifier)
            }
            let center = NSWorkspace.shared.notificationCenter
            // 仅在目标应用真的退出时暂停；用户切到目标应用看一眼时不再把整个客户端强行 Paused，
            // 而是由 hands.canPost() 暂时让出前台操作，切回其他窗口后自动恢复后台投递。
            center.addObserver(forName: NSWorkspace.didTerminateApplicationNotification, object: nil, queue: .main) { [weak self] note in
                guard let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication else { return }
                MainActor.assumeIsolated {
                    guard let self, let active = self.boundApp, app == active, self.state != .off else { return }
                    self.toggle()
                    self.problem = "Paused. Target app closed."
                }
            }
        }
        // 桌面与后台窗口模式均挂载独立虚拟光标叠加层（nonactivating + ignoresMouseEvents，不抢鼠标与焦点）。
        Overlay.shared.glide = (d.object(forKey: "glide") as? Double ?? 120) / 1000
        if d.object(forKey: "overlay") as? Bool ?? true {
            hands.show = { n, p, t in MainActor.assumeIsolated { Overlay.shared.act(n, p, t) } }
        }
        if testWindow == nil {
            hands.keepPointer = d.object(forKey: "keep_pointer") as? Bool ?? true
            hands.lead = d.object(forKey: "lead") as? Double ?? 0
        }
        if testWindow != nil || hands.keepPointer { let h = hands!; Eyes.agent = { h.pointer } }
        ears.limit = UserDefaults.standard.object(forKey: "silence") as? Double ?? 200
        // Merely showing the paused panel must not open a system dialog.
        if !CGPreflightScreenCaptureAccess() || !AXIsProcessTrusted() {
            problem = "FlashCUA · Paused · Needs " + [
                CGPreflightScreenCaptureAccess() ? nil : "Screen Recording",
                AXIsProcessTrusted() ? nil : "Accessibility"
            ].compactMap { $0 }.joined(separator: " and ")
        }
        ears.onWords = { w in Task { @MainActor in if self.listening { self.words = w } } }
        ears.onSentence = { t, last, end in Task { @MainActor in if self.listening { self.say(t, at: end) } } }
        // A local endpoint advertises its own recognizer. Use Live's PCM
        // path regardless of the user's preference for other servers.
        ears.local = local == nil && d.string(forKey: "voice") == "mac"
        ears.onPcm = { d, t in Task { @MainActor in
            guard self.listening else { return }
            if self.local != nil {
                guard let s = self.session, s.acceptsSpeech(t) else { return }
                s.audio(d, t)
            } else if let s = self.session {
                for (buffer, end) in self.early { s.audio(buffer, end) }
                self.early = []
                s.audio(d, t)
            } else {
                self.early.append((d, t))
                if self.early.count > 500 { self.early.removeFirst() }
            }
            self.level = min(1, Model.loudness(d) / 5000)
        } }
        if AXIsProcessTrusted(), testWindow == nil || CGPreflightListenEventAccess() { key = StopKey { [weak self] in self?.stop() } }
        if local != nil && testWindow == nil {
            // Events from the panel itself are local to this app. Do not block corrections.
            takeOver = NSEvent.addGlobalMonitorForEvents(matching: [.keyDown, .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel]) { [weak self] event in
                guard event.cgEvent?.getIntegerValueField(.eventSourceUserData) != Hands.mark else { return }
                MainActor.assumeIsolated {
                    guard let self, self.state == .working else { return }
                    self.stop()
                    self.problem = "Stopped for your input"
                }
            }
        }
        eyes.onBlind = { [weak self] in Task { @MainActor in self?.seeAgain() } }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in MainActor.assumeIsolated { self?.seeAgain(); if opt("shots") == nil, let p = LiveApp.panel, !NSScreen.screens.contains(where: { $0.visibleFrame.intersects(p.frame) }) { LiveApp.home() } } }
        ears.onDead = { [weak self] d in Task { @MainActor in guard let self, self.running, self.listening else { return }; self.micSays(d ? (Model.lidClosed ? "The microphone is off: the Mac's lid is closed. Open it, or choose another microphone. Typing works." : "The microphone gives no sound at all. Typing works.") : nil) } }
        ears.onDevice = { [weak self] in Task { @MainActor in guard let self, self.running, self.listening, self.testSound == nil else { return }; self.deaf(); self.hear() } }
    }
    private var takeOver: Any?
    private var running = false, screenReady = false
    private var connectionEpoch = 0
    /// A typed request can start screen capture while the microphone stays off.
    private func open() async {
        guard !running, state != .off else { return }
        guard CGPreflightScreenCaptureAccess(), AXIsProcessTrusted() else {
            if testWindow != nil || args.contains("--require-access") { /* preflight only */ }
            else if !CGPreflightScreenCaptureAccess() { CGRequestScreenCaptureAccess() }
            else { _ = AXIsProcessTrustedWithOptions(["AXTrustedCheckOptionPrompt": true] as CFDictionary) }
            state = .off
            typed = pending ?? typed
            pending = nil
            problem = "Allow Live in Screen Recording and Accessibility, then reopen Live"
            return
        }
        if key == nil, testWindow == nil || CGPreflightListenEventAccess() { key = StopKey { [weak self] in self?.stop() } }
        if problem.hasPrefix("FlashCUA · Paused") || problem.hasPrefix("Allow Live") || problem.hasPrefix("Could not capture") { problem = "" }
        let epoch = connectionEpoch
        running = true
        do { try await eyes.start(window: testWindow) }
        catch {
            guard epoch == connectionEpoch else { return }
            shut()
            state = .off
            typed = pending ?? typed
            pending = nil
            problem = testWindow == nil ? "Allow Live under Privacy & Security: Screen Recording, then start it again" : "Could not capture the target window. Check that it is visible and retry."
            return
        }
        guard running, state != .off, epoch == connectionEpoch else { return }
        if problem.hasPrefix("Allow Live under Privacy & Security: Screen Recording") { problem = "" }
        Overlay.shared.cover(eyes.area)
        screenReady = true
        hear()
    }
    private var micTask: Task<Void, Never>?, micTurn = 0
    private static var lidClosed: Bool { let s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOPMrootDomain")); defer { IOObjectRelease(s) }; return IORegistryEntryCreateCFProperty(s, "AppleClamshellState" as CFString, kCFAllocatorDefault, 0)?.takeRetainedValue() as? Bool ?? false }
    /// The microphone starts, and stops, on its own: a device that does not answer (seen: 10 s, then an error) holds up nothing else. Tried again until it works or the user pauses.
    static func allowsVoice(local: Bool, endpoint: [String: String]) -> Bool {
        local ? Ears.supportsLocal : endpoint["asr"] != "0"
    }
    private func hear() {
        guard running, screenReady, listening else { return }
        if typedOnly { mic = false; return }
        guard Model.allowsVoice(local: ears.local, endpoint: endpoint) else {
            mic = false
            micSays("The microphone is unavailable on this server. Typing works.")
            return
        }
        if local != nil {
            guard Ears.microphoneStatus == "authorized" else { microphoneDenied(); return }
            session?.microphone(true)
        }
        micTurn += 1; let mine = micTurn, before = micTask, e = ears, f = testSound.map { URL(fileURLWithPath: $0) }
        micTask = Task.detached {
            await before?.value
            while await self.wantsMic(mine) {
                do { try await e.start(file: f); await self.micSays(nil); return } catch { await self.micSays("The microphone does not start, trying again. Typing works."); e.stop(); try? await Task.sleep(for: .seconds(1)) }
            }
        }
    }
    private func deaf() {
        if local?.hasMicrophone == true { session?.microphone(false) }
        micTurn += 1; let before = micTask, e = ears
        micTask = Task.detached { await before?.value; e.stop() }
    }
    private func wantsMic(_ n: Int) -> Bool { running && screenReady && listening && n == micTurn }
    private func micSays(_ t: String?) { if let t { problem = t } else if problem.hasPrefix("The microphone") { problem = "" } }
    private var seeTurn = 0
    /// A display came or went (a lid, a monitor, another resolution), or the capture has ended: the picture and the place of a click no longer belong together. What is pending is dropped,
    /// and it looks afresh, until that works or the user pauses.
    private func seeAgain() {
        guard running, screenReady else { return }; seeTurn += 1; let mine = seeTurn
        // Invalidate coordinates without closing an in-app menu. Stop,
        // disconnect and user interruptions still end the editing session.
        hands.drop(keepEditing: testWindow != nil)
        eyes.stop()
        Task { @MainActor in
            if testWindow == nil { try? await Task.sleep(for: .milliseconds(400)) }
            while running, mine == seeTurn {
                do {
                    try await eyes.start(window: testWindow)
                    guard running, mine == seeTurn else { return }
                    Overlay.shared.cover(eyes.area)
                    if problem.hasPrefix("The screen") { problem = "" }
                    return
                } catch {
                    guard running, mine == seeTurn else { return }
                    eyes.stop()
                    problem = "The screen cannot be seen just now, trying again."
                    try? await Task.sleep(for: .milliseconds(testWindow == nil ? 1000 : 160))
                }
            }
        }
    }
    var seen: String { "\(eyes.came) pictures of \(Int(eyes.area.width))x\(Int(eyes.area.height))" }
    func testLoss() { eyes.blind() }
    /// Paused: the screen is not captured and the microphone is let go.
    static func loudness(_ d: Data) -> Double { d.withUnsafeBytes { b in let v = b.bindMemory(to: Int16.self); var s = 0.0; for x in v { s += Double(x) * Double(x) }; return (s / Double(max(1, v.count))).squareRoot() } }
    private func shut() {
        guard running else { return }
        running = false
        screenReady = false
        seeTurn += 1
        if testWindow == nil { Overlay.shared.reset() }
        level = 0
        eyes.stop()
        deaf()
        early.removeAll()
        micSays(nil)
    }
    private func connect() {
        guard state != .off else { return }
        let e = endpoint
        if !Model.allowsVoice(local: ears.local, endpoint: e) && mic { mute() }
        guard let relay = opt("relay") ?? e["relay"] else { state = .lost; retry(); return }; state = .connecting; setenv("LIVE_KEY", e["key"] ?? "", 1)
        let eyes = eyes, hands = hands!, epoch = connectionEpoch
        Task.detached {
            let s = Session(relay: relay, eyes: eyes, hands: hands)
            await self.connected(s, epoch: epoch)
        }
    }
    private func connected(_ connection: Session?, epoch: Int) {
        guard state == .connecting, connectionEpoch == epoch else {
            connection?.close(inBackground: true)
            return
        }
        guard let s = connection else { state = .lost; retry(); return }
        session = s
        if let local, local.omni {
            s.omni = local
            s.speaker = ears.duplex
            s.onSpeechStart = { [weak s] in Task { @MainActor in
                guard let s, self.session === s, self.listening else { return }
                self.beginRequest()
                self.result = ""
                self.words = "Listening…"
                self.fresh = true
                self.state = .working
            } }
            s.onOmni = { [weak s] stamp, event in Task { @MainActor in
                guard let s, self.session === s, s.acceptsIntent(stamp) else { return }
                if let summary = event["summary"] as? String, let outcome = event["outcome"] as? String {
                    self.failed = outcome == "blocked"
                    self.stopped = outcome == "stopped"
                    self.result = summary
                    self.state = .ready
                } else if event["halted"] as? Bool == true {
                    self.state = .ready
                } else if let p = event["proposal"] as? String {
                    self.result = "Proposed " + p + (local.pixelCoordinates == true ? " px" : " / 999")
                    self.endedAt = Clock.ms()
                    self.state = .ready
                } else if event["reply_end"] as? Bool == true, local.execute != true {
                    self.state = .ready
                } else if let spoken = event["spoken"] as? String {
                    if self.fresh { self.words = ""; self.fresh = false }
                    self.words = String((self.words + spoken).suffix(350))
                }
            } }
        }
        state = .ready
        ms = String(format: "%.0f ms away", s.rtt)
        // An event queued on the old connection must not change a paused or
        // reconnected panel. Check identity inside each main-actor task.
        s.onClosed = { [weak s] in Task { @MainActor in
            guard let s, self.session === s else { return }
            if self.local?.omni == true {
                self.stopped = true
                self.toggle()
                self.problem = "Paused. Local stream closed. Send a new request to reconnect."
                return
            }
            self.session = nil
            if self.local != nil { self.level = 0; self.deaf() }
            s.close(inBackground: true)
            self.state = .lost
            self.retry()
        } }
        s.onAction = { [weak s] id, text, fin in Task { @MainActor in
            guard let s, self.session === s, s.currentAction(id) else { return }
            if text != "«noop!»" { self.action = text }
            if fin {
                if let e = Model.ending(text) {
                    self.failed = e.1
                    self.result = e.0
                    self.state = .ready
                } else if !self.stopped {
                    self.state = .working
                }
            }
        } }
        s.onWords = { [weak s] w in Task { @MainActor in
            guard let s, self.session === s else { return }
            if self.fresh { self.words = ""; self.fresh = false }
            self.words += w
        } }
        s.onHeard = { [weak s] t, end in Task { @MainActor in
            guard let s, self.session === s, self.listening, s.acceptsSpeech(end) else { return }
            self.beginRequest()
            self.result = ""; self.words = t; self.fresh = true; self.state = .working
        } }
        s.onFocusLost = { [weak s] in Task { @MainActor in
            guard let s, self.session === s, self.desktop else { return }
            self.stopped = true
            self.toggle()
            self.problem = "Paused. A different application took focus."
        } }
        s.onBindWindow = { [weak s] bid in Task { @MainActor in
            guard let s, self.session === s, self.local?.omni != true else { return }
            let blocked = ["com.openai.", "com.google.antigravity", "ai.opencode.", "com.todesktop.230313mzl4w4u92", "com.microsoft.vscode", "dev.zed.zed", "com.apple.dt.xcode", "com.jetbrains.", "com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp", "com.mitchellh.ghostty", "com.apple.scripteditor2", "com.apple.systempreferences", "com.apple.keychainaccess"]
            let lower = bid.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            guard !lower.isEmpty, !blocked.contains(where: { lower.hasPrefix($0) }) else {
                s.ctrl(["bound_window": lower, "bound_ok": false, "reason": "protected"])
                return
            }
            var target = NSWorkspace.shared.runningApplications.first {
                guard !$0.isTerminated && $0.activationPolicy == .regular else { return false }
                let id = ($0.bundleIdentifier ?? "").lowercased()
                let name = ($0.localizedName ?? "").lowercased()
                return id == lower || name == lower
            }
            if target == nil && lower.contains(".") {
                target = await WindowBinding.resolve(lower)
            }
            guard let app = target, !app.isTerminated,
                  let actual = app.bundleIdentifier?.lowercased(),
                  !blocked.contains(where: { actual.hasPrefix($0) }) else {
                s.ctrl(["bound_window": lower, "bound_ok": false, "reason": "not_found"])
                return
            }
            do {
                self.hands.drop(keepEditing: false)
                self.eyes.stop()
                try await self.eyes.start(window: app.processIdentifier)
                self.boundApp = app
                self.hands.rebind(pid: app.processIdentifier,
                                  window: { [eyes = self.eyes] in eyes.window },
                                  canPost: { !app.isTerminated && WindowBinding.inBackground(app.processIdentifier) })
                s.resetWindowFrames()
                Overlay.shared.cover(self.eyes.area)
                Overlay.shared.working(self.state == .working)
                s.ctrl(["bound_window": actual, "bound_ok": true])
                FileHandle.standardError.write(Data("gui bound window \(actual) pid=\(app.processIdentifier)\n".utf8))
            } catch {
                s.ctrl(["bound_window": actual, "bound_ok": false, "reason": "capture_failed"])
                FileHandle.standardError.write(Data("gui bind failed \(actual): \(error)\n".utf8))
            }
        } }
        s.onBlocked = { [weak s] in Task { @MainActor in
            guard let s, self.session === s, self.desktop else { return }
            self.stopped = true
            self.toggle()
            self.problem = "Paused. Input to a protected window was blocked."
        } }
        s.onVoiceError = { [weak s] in Task { @MainActor in
            guard let s, self.session === s, self.local != nil, self.mic else { return }
            self.mute()
            self.micSays("The microphone is off. Local speech recognition failed. Typing works.")
        } }
        s.onStuck = { [weak s] limit, reason in Task { @MainActor in
            guard let s, self.session === s else { return }
            self.stopped = true
            if self.local?.omni == true {
                self.toggle()
                switch reason {
                case "overloaded": self.problem = "Paused. Local inference fell behind the screen."
                case "no_video": self.problem = "Paused. No fresh video."
                case "no_receipt": self.problem = "Paused. No input confirmation."
                default: self.problem = "Paused. Local model session ended."
                }
                return
            }
            self.state = .ready
            if let limit {
                self.problem = "Stopped at the \(limit)-token limit. Check the window before continuing."
            }
            self.action = "no effect, stopped: " + self.action
        } }
        s.onTurn = { [weak s] t in
            let t = (t["first"] as? Double ?? 0) - max(t["got"] as? Double ?? 0, t["p"] as? Double ?? 0)
            Task { @MainActor in
                guard let s, self.session === s, t > 0 else { return }
                self.ms = String(format: "%.0f ms away, answers in %.0f", s.rtt, t)
            }
        }
        s.start()
        if let boundApp, let bid = boundApp.bundleIdentifier?.lowercased(), !bid.isEmpty {
            s.ctrl(["bound_window": bid, "bound_ok": true])
        }
        s.ctrl(["after_action": true])
        if local?.hasMicrophone == true {
            if listening { hear() } else { s.microphone(false) }
        }
        if let t = pending { pending = nil; say(t) }
    }
    private func retry() {
        let epoch = connectionEpoch
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            if self.session == nil, self.state == .lost, self.connectionEpoch == epoch { self.connect() }
        }
    }
    func say(_ t: String, at: Double = Clock.ms()) { guard !t.isEmpty else { return }; fresh = true; result = ""; words = t; session?.say(t, at: at); if session != nil { state = .working } }
    /// Typed: said at once, or as soon as it is connected (started, without the microphone, if it was paused).
    func send() {
        if let boundApp, boundApp.isTerminated {
            problem = "Target app is not running."
            return
        }
        if problem.hasPrefix("Paused.") { problem = "" }
        let t = typed.trimmingCharacters(in: .whitespacesAndNewlines); typed = ""; guard !t.isEmpty else { return }; LiveApp.giveBackKeys()
        beginRequest()
        if session != nil { say(t) } else { pending = pending.map { $0 + "\n" + t } ?? t; result = ""; words = t; if state == .off { mic = false; toggle() } }
    }
    private func beginRequest() {
        if problem.hasPrefix("Stopped at the ") || problem == "Stopped for your input" || (desktop && problem.hasPrefix("Paused.")) { problem = "" }
        if !mic { micSays(nil) }
        if state != .working && pending == nil {
            startedAt = Clock.ms()
            endedAt = nil
            stopped = false
            failed = false
        }
    }
    private func mute() {
        mic = false
        level = 0
        early.removeAll()
        deaf()
        micSays(nil)
    }
    func micButton() {
        guard !typedOnly, !requestingMic else { return }
        if state != .off && mic { mute(); return }
        guard Model.allowsVoice(local: local == nil && ears.local, endpoint: endpoint) else {
            mic = false
            micSays("The microphone is unavailable on this server. Typing works.")
            return
        }
        requestingMic = true
        let epoch = connectionEpoch
        Task {
            let allowed = await Ears.allowMicrophone()
            guard requestingMic, epoch == connectionEpoch else { return }
            requestingMic = false
            guard allowed else { microphoneDenied(); return }
            micSays(nil)
            mic = true
            if state == .off { toggle() } else { hear() }
        }
    }
    private func microphoneDenied() {
        mute()
        micSays("The microphone is off. Allow microphone access in Privacy & Security to use voice. Typing works.")
    }
    func close() { if state == .off { NSApp.terminate(nil) } else { toggle() } }
    func stop() {
        requestingMic = false
        stopped = true
        // Escape is global, including while the panel is paused. Only a
        // connection failure schedules a retry and can enter .lost.
        guard state != .off else { return }
        pending = nil
        if let session { session.stop(); state = .ready }
        action = "stopped"
        if testWindow == nil { Overlay.shared.reset() }
    }
    func toggle() {
        requestingMic = false
        connectionEpoch += 1
        if state == .off {
            let epoch = connectionEpoch
            state = .connecting
            Task {
                guard epoch == connectionEpoch else { return }
                await open()
                guard epoch == connectionEpoch else { return }
                if state == .off { shut() } else { connect() }
            }
        } else {
            let s = session
            if local?.hasMicrophone == true { s?.microphone(false) }
            session = nil
            state = .off
            pending = nil
            s?.stop()
            shut()
            s?.close(inBackground: true)
        }
    }

}

/// Esc pressed by the user (not by us) stops everything at once, whatever is in front.
final class StopKey {
    private var tap: CFMachPort?; fileprivate let hit: () -> Void
    init(_ hit: @escaping () -> Void) {
        self.hit = hit
        tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly, eventsOfInterest: 1 << CGEventType.keyDown.rawValue, callback: { _, _, e, me in
            if e.getIntegerValueField(.keyboardEventKeycode) == 53, e.getIntegerValueField(.eventSourceUserData) != Hands.mark { let m = Unmanaged<StopKey>.fromOpaque(me!).takeUnretainedValue(); DispatchQueue.main.async { m.hit() } }
            return Unmanaged.passUnretained(e) }, userInfo: Unmanaged.passUnretained(self).toOpaque())
        if let tap { CFRunLoopAddSource(CFRunLoopGetMain(), CFMachPortCreateRunLoopSource(nil, tap, 0), .commonModes); CGEvent.tapEnable(tap: tap, enable: true) }
    }
    var works: Bool { tap != nil }
}

/// The pill at the top of the screen, in glass, as small as it can be: what to do (typed, or said), the microphone, and stop while it works.
/// It widens while you type. Under it, for a while, what was asked or what it answers. The × (on hover) pauses, and quits when paused.
struct Pill: View {
    @ObservedObject var m: Model
    var preview = false                                       // (pictures of it: as if the pointer were on it, and the field in use)
    @FocusState private var focused: Bool
    @State private var showingWindow = false
    private var previewWidth: CGFloat {
        guard m.desktop, m.local?.execute == false, let screen = NSScreen.screens.first else { return 544 }
        let available = screen.visibleFrame
        return min(CGFloat(Eyes.w), available.width * 0.85,
                   max(260, available.height - 210) * CGFloat(Eyes.w) / CGFloat(Eyes.h))
    }
    @State private var hover = false
    private var editing: Bool { focused || (preview && !m.typed.isEmpty) }
    private var wide: Bool { editing || !m.typed.isEmpty }
    private var working: Bool { m.state == .working }
    private let shape = RoundedRectangle(cornerRadius: 20, style: .continuous)
    /// How wide a text is on one line, at most `most` (then it wraps): every text here gets a width of its own, or its height comes out as if it were one line.
    static func width(_ s: String, _ f: NSFont, most: CGFloat) -> CGFloat { min(most, ceil((s as NSString).boundingRect(with: CGSize(width: 100_000, height: 100_000), options: [.usesLineFragmentOrigin], attributes: [.font: f]).width) + 2) }
    var body: some View {
        GlassEffectContainer(spacing: 10) {
            VStack(spacing: 8) {
                HStack(alignment: m.typed.count > 44 ? .bottom : .center, spacing: 10) {
                    TextField("", text: $m.typed, prompt: Text(m.local?.execute == false ? "Ask about the screen" : "Control computer").foregroundStyle(.white.opacity(0.55)), axis: .vertical).textFieldStyle(.plain).font(.system(size: 14)).foregroundStyle(.white.opacity(0.92))
                        .lineLimit(1...8).focused($focused).focusEffectDisabled().onSubmit { focused = false; m.send() }
                    if !m.typed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Button { focused = false; m.send() } label: {
                            Image(systemName: "arrow.up.circle.fill").font(.system(size: 24))
                                .foregroundStyle(.white).frame(width: 26, height: 26)
                        }.buttonStyle(.plain).accessibilityLabel("Send").help("Send (Return)")
                    } else if m.typedOnly {
                        Button { LiveApp.panel?.makeKey(); focused = true } label: {
                            Image(systemName: "keyboard").font(.system(size: 15))
                                .foregroundStyle(.white.opacity(0.7)).frame(width: 26, height: 26)
                        }.buttonStyle(.plain).accessibilityLabel("Type a request").help("Microphone off")
                    } else {
                        Button { focused = false; m.micButton(); LiveApp.giveBackKeys() } label: {
                            ZStack {
                                if m.listening { Circle().fill(.white.opacity(0.16)).frame(width: 26, height: 26).scaleEffect(0.75 + m.level * 0.6) }
                                Image(systemName: m.listening ? "mic.fill" : "mic").font(.system(size: 15, weight: .regular)).foregroundStyle(m.listening ? Color.white : Color.white.opacity(0.6))
                            }.frame(width: 26, height: 26).contentShape(Circle())
                        }.buttonStyle(.plain).disabled(m.requestingMic).accessibilityLabel(m.listening ? "Mute" : "Talk").help(m.listening ? "Stop listening" : "Talk")
                    }
                    if working || (m.typedOnly && m.state == .connecting) {
                        Button { m.stop() } label: { RoundedRectangle(cornerRadius: 2.5, style: .continuous).fill(.black).frame(width: 9, height: 9).frame(width: 26, height: 26).background(Circle().fill(.white)) }
                            .buttonStyle(.plain).accessibilityLabel("Stop").help("Stop (Esc)").transition(.scale(scale: 0.6).combined(with: .opacity))
                    }
                }
                .padding(.leading, 16).padding(.trailing, working ? 7 : 10).padding(.vertical, 7).frame(width: wide ? 430 : 250).frame(minHeight: 40)
                .contentShape(shape).onTapGesture { LiveApp.panel?.makeKey(); focused = true }
                .background(shape.fill(.black.opacity(0.42))).glassEffect(.regular.tint(.black.opacity(0.5)), in: shape)
                .overlay(shape.strokeBorder(Color(red: 0.15, green: 0.45, blue: 0.86), lineWidth: 2).opacity(editing ? 1 : 0))
                .overlay(alignment: .topLeading) {
                    if hover || preview {
                        Button { m.close() } label: { Image(systemName: "xmark").font(.system(size: 9, weight: .semibold)).foregroundStyle(.white.opacity(0.8)).frame(width: 22, height: 22).contentShape(Circle()) }
                            .buttonStyle(.plain).background(Circle().fill(.black.opacity(0.42))).glassEffect(.regular.tint(.black.opacity(0.5)), in: Circle()).offset(x: -7, y: -7).help(m.state == .off ? "Quit Live" : "Pause: nothing leaves this Mac")
                            .transition(.opacity)
                    }
                }
                .onHover { h in withAnimation(.easeOut(duration: 0.12)) { hover = h } }.help(m.ms)
                if let engine = m.engine {
                    TimelineView(.periodic(from: .now, by: working ? 0.25 : 1)) { _ in
                        HStack(spacing: 7) {
                            Circle().fill(working ? Color.green : (m.stopped || m.failed) ? Color.orange : Color.gray)
                                .frame(width: 6, height: 6)
                            Text(engine).fontWeight(.semibold).lineLimit(1).fixedSize()
                            if m.desktop {
                                Image(systemName: m.state == .off ? "display" : "rectangle.dashed.badge.record")
                                    .accessibilityLabel(m.state == .off ? "Paused" : "Screen sharing")
                                Image(systemName: m.listening ? "mic.fill" : "mic.slash")
                                    .accessibilityLabel(m.listening ? "Microphone on" : "Microphone off")
                                if m.state != .off {
                                    Button { m.toggle() } label: {
                                        Image(systemName: "pause.fill").frame(width: 20, height: 18)
                                    }.buttonStyle(.plain).accessibilityLabel("Pause")
                                }
                            }
                            Text(m.timeLabel).lineLimit(1).fixedSize().monospacedDigit().foregroundStyle(.white.opacity(0.8))
                            if m.desktop && m.state != .off {
                                // An indicator for the human operator. Never sent as model context.
                                Text(NSWorkspace.shared.frontmostApplication?.localizedName ?? "Desktop")
                                    .lineLimit(1).frame(maxWidth: 115)
                            }
                            if m.hasPreview {
                                Button { showingWindow.toggle() } label: {
                                    Image(systemName: showingWindow ? "eye.slash" : "eye")
                                        .frame(width: 24, height: 16).contentShape(Rectangle())
                                }.buttonStyle(.plain).accessibilityLabel(showingWindow ? "Hide video" : "Show video")
                                    .help(showingWindow ? "Hide preview" : "Preview the captured video")
                            }
                        }.font(.system(size: 12)).foregroundStyle(.white)
                            .padding(.horizontal, 13).padding(.vertical, 6)
                            .background(Capsule().fill(.black.opacity(0.8)))
                    }
                }
                if showingWindow && m.hasPreview && m.engine != nil && m.state != .off {
                    TimelineView(.periodic(from: .now, by: 0.5)) { _ in
                        Group {
                            if let image = m.boundPreview() {
                                Image(decorative: image, scale: 1).resizable().interpolation(.high)
                            } else {
                                Text("Waiting for video").font(.system(size: 13)).foregroundStyle(.white)
                            }
                        }
                        .frame(width: previewWidth, height: previewWidth * CGFloat(Eyes.h) / CGFloat(Eyes.w))
                        .background(Color.black.opacity(0.86))
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.white.opacity(0.26)))
                        .allowsHitTesting(false)
                    }
                }
                if !m.result.isEmpty {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        // A response can be a plan or a question. A finished turn
                        // alone provides no evidence of a completed desktop task.
                        if (m.testWindow != nil || m.desktop) && !m.failed {
                            Image(systemName: "bubble.left.fill").font(.system(size: 13))
                                .foregroundStyle(Color.secondary).accessibilityLabel("Model response")
                        } else {
                            Image(systemName: m.failed ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                                .font(.system(size: 13)).foregroundStyle(m.failed ? Color.orange : Color.green)
                        }
                        Text(m.result).font(.system(size: 13, weight: .medium)).foregroundStyle(.white.opacity(0.92)).lineLimit(14).multilineTextAlignment(.leading).textSelection(.enabled)
                            .frame(width: Pill.width(m.result, .systemFont(ofSize: 13, weight: .medium), most: 330), alignment: .leading).fixedSize(horizontal: false, vertical: true)
                        Button { m.result = "" } label: { Image(systemName: "xmark").font(.system(size: 8, weight: .bold)).foregroundStyle(.white.opacity(0.6)).frame(width: 16, height: 16).contentShape(Circle()) }
                            .buttonStyle(.plain).help("Close").alignmentGuide(.firstTextBaseline) { $0[VerticalAlignment.center] + 4 }
                    }
                    .padding(.leading, 14).padding(.trailing, 8).padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.black.opacity(0.42))).glassEffect(.regular.tint(.black.opacity(0.5)), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .transition(.opacity.combined(with: .offset(y: -6)))
                } else if let c = m.chip {
                    Text(c.0).font(.system(size: 12, weight: .semibold)).foregroundStyle(c.1 ? Color.orange : Color.white.opacity(0.85)).lineLimit(4).truncationMode(.tail).multilineTextAlignment(.center)
                        .frame(width: Pill.width(c.0, .systemFont(ofSize: 12, weight: .semibold), most: 350)).fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 14).padding(.vertical, 6).background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.black.opacity(0.42))).glassEffect(.regular.tint(.black.opacity(0.5)), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .transition(.opacity.combined(with: .offset(y: -6)))
                }
            }
            .padding(14)
        }
        .fixedSize().onGeometryChange(for: CGSize.self, of: { $0.size }) { s in if !preview { LiveApp.fit(s) } }
        .environment(\.colorScheme, .dark)
        .animation(.spring(response: 0.32, dampingFraction: 0.86), value: wide).animation(.spring(response: 0.3, dampingFraction: 0.8), value: working).animation(.easeOut(duration: 0.2), value: m.chip?.0).animation(.easeOut(duration: 0.2), value: m.result)
        .onChange(of: working) { _, active in
            if active && m.desktop && m.local?.execute != false { showingWindow = false }
        }
        .contextMenu { Button("Quit Live") { NSApp.terminate(nil) } }
    }
}

final class KeyPanel: NSPanel { override var canBecomeKey: Bool { true } }
@MainActor enum LiveApp {
    static let model = Model(); static var panel: KeyPanel?
    /// The pill's place: the middle of its top edge, which stays where it is while it grows and shrinks.
    static var anchor = CGPoint.zero
    static func home() { let s = NSScreen.screens[0].visibleFrame; anchor = CGPoint(x: s.midX, y: s.maxY - 2); place() }
    static func place() { if let p = panel { fit(p.frame.size) } }
    /// The window as large as what is in it, no larger (around it, clicks go to what is below), its top edge where it was.
    /// It grows at once, and shrinks only once the pill has (its animations take up to 0.4 s): smaller at once, it would cut the pill.
    static func fit(_ s: CGSize) {
        guard let p = panel else { return }; shrink?.cancel()
        func set(_ s: CGSize) { let f = CGRect(x: (anchor.x - s.width / 2).rounded(), y: (anchor.y - s.height).rounded(), width: s.width, height: s.height); if p.frame != f { p.setFrame(f, display: true) } }
        let now = CGSize(width: max(s.width, p.frame.width), height: max(s.height, p.frame.height)); set(now)
        if now != s { let w = DispatchWorkItem { MainActor.assumeIsolated { set(s) } }; shrink = w; DispatchQueue.main.asyncAfter(deadline: .now() + 0.5, execute: w) }
    }
    private static var shrink: DispatchWorkItem?
    /// After typing into the pill, the keyboard goes back to the app in front (where the agent types next).
    static func giveBackKeys() {
        guard let p = panel else { return }
        if p.isKeyWindow { p.orderOut(nil); p.orderFrontRegardless() }
        // A click via an accessibility client can activate even a nonactivating panel.
        // Relinquish our own activation without choosing an app or raising any window.
        if NSApp.isActive && model.desktop { NSApp.deactivate() }
    }
    /// The pill's window: as large as the pill, at the top in the middle, on every space, and beside whatever app is in front (with Stage Manager on,
    /// a window of an app not on the stage is made all but transparent: the pill vanished as soon as another app came to the front).
    static func makePanel(level: NSWindow.Level = .statusBar) -> KeyPanel {
        let p = KeyPanel(contentRect: .init(x: 0, y: 0, width: 278, height: 68), styleMask: [.nonactivatingPanel, .borderless], backing: .buffered, defer: false); let v = NSHostingView(rootView: Pill(m: model)); v.sizingOptions = []
        p.contentView = v; p.isOpaque = false; p.backgroundColor = .clear; p.hasShadow = false; p.level = level; p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .canJoinAllApplications]; p.isMovableByWindowBackground = true; p.hidesOnDeactivate = false; p.becomesKeyOnlyIfNeeded = true
        panel = p; home(); p.appearance = NSAppearance(named: .darkAqua)
        NotificationCenter.default.addObserver(forName: NSWindow.didMoveNotification, object: p, queue: .main) { _ in MainActor.assumeIsolated { anchor = CGPoint(x: p.frame.midX, y: p.frame.maxY) } }
        return p
    }
    static func run() {
        let app = NSApplication.shared; app.setActivationPolicy(.accessory); model.testSound = opt("hear")
        if let path = opt("endpoint") {
            guard let endpoint = LocalEndpoint.read(path) else { fail("Invalid or insecure local endpoint") }
            if endpoint.omni && (!args.contains("--desktop") || (args.contains("--typed-only") && endpoint.voice == true)) {
                fail("Use --desktop for O5. Configure audio at the local server.")
            }
            model.local = endpoint
            guard setenv("LIVE_LOOPBACK", "1", 1) == 0, ln_loopback() == 1 else {
                fail("Local transport is unavailable")
            }
        }
        if (opt("window") != nil || args.contains("--require-access")) && (!CGPreflightScreenCaptureAccess() || !AXIsProcessTrusted()) {
            fail("Missing existing Screen Recording or Accessibility grant. No permission requested.")
        }
        if let argument = opt("window") {
            Task { @MainActor in
                let lower = argument.lowercased()
                var resolved = pid_t(argument).flatMap { $0 > 1 && $0 != getpid() ? NSRunningApplication(processIdentifier: $0) : nil }
                if resolved == nil {
                    resolved = NSWorkspace.shared.runningApplications.first {
                        ($0.bundleIdentifier?.lowercased() ?? "") == lower && !$0.isTerminated && $0.activationPolicy == .regular
                    }
                }
                if resolved == nil {
                    resolved = await WindowBinding.resolve(argument)
                }
                guard let target = resolved,
                      target.activationPolicy == .regular, !target.isTerminated else {
                    fail("Select one running GUI app by PID, or an installed app by bundle ID")
                }
                model.boundApp = target
                showPanel()
            }
        } else { showPanel() }
        app.run()
    }
    private static func showPanel() {
        model.typedOnly = model.boundApp != nil || args.contains("--typed-only") || model.local?.hasMicrophone == false
        if let endpoint = model.local, endpoint.omni {
            model.engine = "MiniCPM-o 5.5 · " + (endpoint.execute == true ? "Control" : "Observe") +
                (endpoint.gallery == true ? " · Gallery" : endpoint.marks == true ? " · Marks" : "")
        } else { model.engine = opt("engine") ?? (model.local == nil ? nil : "MLX") }
        if model.typedOnly || model.local != nil { model.mic = false }
        let p = makePanel(); let v = p.contentView!
        if opt("shots") == nil && !args.contains("--fuzz") { p.orderFrontRegardless() }; panel = p; model.start()
        if args.contains("--fuzz"), let w = model.testWindow, let i = (CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]])?.first(where: { $0[kCGWindowOwnerPID as String] as? pid_t == w && (($0[kCGWindowBounds as String] as? [String: Double])?["Width"] ?? 0) > 200 }), let r = CGRect(dictionaryRepresentation: i[kCGWindowBounds as String] as! CFDictionary) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { Fuzz.run(pid: w, area: r, count: Int(num("count", 3000))) { exit(0) } }
        }
        if let d = opt("shots") {                              // a test: play at once, off the screen, the panel saved as a picture now and then
            p.setFrameOrigin(.init(x: -5000, y: -5000)); p.orderFrontRegardless(); model.toggle(); var k = 0
            Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in MainActor.assumeIsolated { k += 1; if let r = v.bitmapImageRepForCachingDisplay(in: v.bounds) { v.cacheDisplay(in: v.bounds, to: r); try? r.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: "\(d)/panel\(k).png")) }
                if args.contains("--displays"), k == 6 || k == 7 { NotificationCenter.default.post(name: NSApplication.didChangeScreenParametersNotification, object: nil) }; if args.contains("--displays"), k == 14 { model.testLoss() }      // (a test: displays change, then the capture ends)
                if args.contains("--pausing"), k % 8 == 0 { model.toggle() }      // (a test of pause: off, on, off, ...)
                print("\(k) \(model.state.rawValue) | \(model.ms) | \(model.words) | \(model.action) | \(model.problem) | \(model.seen)"); if Double(k) * 0.5 > num("seconds", 12) { exit(0) } } }
        }
    }
}
