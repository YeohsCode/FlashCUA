import CLiveNet
import Foundation
import AppKit

/// Audio timestamps, including the server's echoed "end", are in the
/// client's monotonic clock. Never replay speech from an earlier listen.
struct MicrophoneGate {
    private(set) var since: Double?
    mutating func change(_ listening: Bool, at: Double) -> [String: Any] {
        since = listening ? at : nil
        return ["mic": listening, "mic_at": at]
    }
    func accepts(_ timestamp: Double?) -> Bool {
        guard let since, let timestamp else { return false }
        return timestamp.isFinite && timestamp >= since
    }
    mutating func discardBefore(_ timestamp: Double) {
        if let since { self.since = max(since, timestamp) }
    }
}

/// The connection to the server: a frame every 100 ms up, actions down and into the hands.
final class Session {
    enum Kind { static let frame: UInt32 = 1, audio: UInt32 = 130, say: UInt32 = 131, ctrl: UInt32 = 132, log: UInt32 = 133, speech: UInt32 = 134, command: UInt32 = 135, tokens: UInt32 = 193 }
    private let link: OpaquePointer, eyes: Eyes, hands: Hands
    /// Every use of the connection goes through here: closing waits until nobody uses it, and afterwards nobody can.
    private final class Gate { private let l = UnsafeMutablePointer<pthread_rwlock_t>.allocate(capacity: 1); private var gone = false; init() { pthread_rwlock_init(l, nil) }; deinit { pthread_rwlock_destroy(l); l.deallocate() }
        func use<T>(_ none: T, _ f: () -> T) -> T { pthread_rwlock_rdlock(l); defer { pthread_rwlock_unlock(l) }; return gone ? none : f() }
        func shut(_ f: () -> Void) { pthread_rwlock_wrlock(l); if !gone { gone = true; f() }; pthread_rwlock_unlock(l) } }
    private let gate = Gate()
    private var timer: DispatchSourceTimer?, n: UInt32 = 0, last: UInt32 = .max, acted: UInt32 = 0, closed = false
    private struct Act { var bad = false; var used = 0; var reader = RilReader(); var final = false; var rec: [String: Any] = [:]; var open = 0 }
    private var acts: [UInt32: Act] = [:], order: UInt32 = 1
    private let lock = NSLock()
    private(set) var log: [[String: Any]] = [], offset = 0.0, bestRtt = Double.infinity
    var onAction: ((UInt32, String, Bool) -> Void)?, onTurn: (([String: Any]) -> Void)?, onClosed: (() -> Void)?
    private var sentAt: [UInt32: Double] = [:], sentT = -1e9, sentActed: UInt32 = .max
    /// ms between looks at the screen. A look that finds nothing new sends nothing, unless the last picture is 100 ms old or an action was finished since.
    nonisolated(unsafe) static var every = 100.0

    init?(relay: String, eyes: Eyes, hands: Hands) { guard let l = ln_connect(relay) else { return nil }; link = l; self.eyes = eyes; self.hands = hands }
    private func rate() -> Double {
        let r = Double(gate.use(0) { ln_rate(link) }) * 8
        return r >= 0.99e9 ? 50e6 : r
    }
    var rtt: Double { gate.use(0) { Double(ln_rtt_us(link)) / 1e3 } }
    private func send(_ k: UInt32, _ d: Data) { gate.use(()) { _ = d.withUnsafeBytes { ln_send(link, k, $0.bindMemory(to: UInt8.self).baseAddress ?? UnsafePointer(bitPattern: 1)!, UInt64(d.count)) } } }
    func ctrl(_ o: [String: Any]) { if let d = try? JSONSerialization.data(withJSONObject: o) { send(Kind.ctrl, d) } }
    private var mic = MicrophoneGate()
    private var onset = SpeechOnset()
    private var intent = 0.0
    var omni: LocalEndpoint?
    var speaker: DuplexAudio?
    var onOmni: ((Double, [String: Any]) -> Void)?
    var onSpeechStart: (() -> Void)?
    func acceptsIntent(_ stamp: Double) -> Bool {
        lock.withLock { stamp > 0 && intent == stamp && !closed }
    }
    var onVoiceError: (() -> Void)?
    var onBlocked: (() -> Void)?
    var onFocusLost: (() -> Void)?
    var onBindWindow: ((String) -> Void)?
    private var desktopFocus = DesktopFocus()

    func resetWindowFrames() {
        lock.withLock {
            windowFrames.interrupt(stop: true)
            desktopFrames.removeAll()
        }
    }

    /// Listen for app changes and independently recheck on every frame and
    /// immediately before delivery. Never disclose app identity to inference.
    @discardableResult func checkFocus(_ activation: NSRunningApplication? = nil) -> Bool {
        guard hands.pointerOnly, hands.pid == nil, !hands.dry, let allowed = hands.allowedApps else { return true }
        let app = activation ?? NSWorkspace.shared.frontmostApplication
        let (ok, first) = lock.withLock { () -> (Bool, Bool) in
            if desktopFocus.paused { return (false, false) }
            let accepted = desktopFocus.accepts(app?.processIdentifier, bundle: app?.bundleIdentifier, allowed: allowed)
            return (accepted, !accepted)
        }
        if first {
            _ = DesktopGuard.deniedInput("foreground_departed")
            stop()
            onFocusLost?()
        }
        return ok
    }

    func microphone(_ listening: Bool) {
        onset = SpeechOnset()
        ctrl(lock.withLock { mic.change(listening, at: Clock.ms()) })
    }
    func acceptsSpeech(_ end: Double?) -> Bool {
        !hands.pointerOnly || lock.withLock { mic.accepts(end) }
    }
    func currentAction(_ id: UInt32) -> Bool {
        !hands.pointerOnly || lock.withLock { windowFrames.current(id) }
    }
    private func interrupt(stop: Bool = false, at stamp: Double = 0) {
        lock.withLock {
            intent = stamp
            windowFrames.interrupt(stop: stop)
            mic.discardBefore(Clock.ms())
        }
        speaker?.cancel(stamp)
        hands.drop()
    }
    func say(_ text: String, at: Double = Clock.ms(), after: Double? = nil) {
        if hands.pointerOnly { interrupt(at: at) }
        var t = at; send(Kind.say, Data(bytes: &t, count: 8) + Data(text.utf8)); note(["said": text, "at": at, "lastSound": after ?? at]) }
    private var windowFrames = WindowFrames()
    private var desktopFrames: [UInt32: DesktopStamp] = [:]
    private var lastWindowCheck = 0.0
    private var pieces: UInt32 = 0
    func audio(_ pcm: Data, _ at: Double) {
        guard acceptsSpeech(at) else { return }
        if omni != nil && onset.push(pcm) {
            // Suspend even while a tool is still generating. Keep the continuous PCM.
            interrupt(at: at)
            ctrl(["voice_begin": at])
            onSpeechStart?()
        }
        var n = pieces, t = at; pieces += 1
        send(Kind.audio, Data(bytes: &n, count: 4) + Data(bytes: &t, count: 8) + pcm)
    }
    var loseNext = false                       // for a test: the next H.265 picture never leaves
    var onStuck: ((Int?, String?) -> Void)?, onWords: ((String) -> Void)?, onHeard: ((String, Double) -> Void)?
    private func note(_ r: [String: Any]) { lock.lock(); log.append(r); lock.unlock() }

    func start() {
        guard checkFocus() else { return }
        if hands.pointerOnly { lock.withLock { windowFrames.interrupt(stop: true) } }
        if let omni {
            let handshake = omni.omniHandshake(width: Eyes.w, height: Eyes.h)
            hands.units = handshake.units
            ctrl(handshake.control)
        }
        eyes.forget()
        ctrl(["utc_base_ms": Date().timeIntervalSince1970 * 1000 - Clock.ms()])
        Thread.detachNewThread { Thread.current.qualityOfService = .userInteractive; self.receive() }
        for k in 0..<10 { DispatchQueue.global().asyncAfter(deadline: .now() + .milliseconds(30 * k)) { self.ctrl(["ping": Clock.ms()]) } }
        let t = DispatchSource.makeTimerSource(flags: .strict, queue: DispatchQueue(label: "clock", qos: .userInteractive)); t.schedule(deadline: .now() + .milliseconds(50), repeating: .microseconds(Int(Session.every * 1000)), leeway: .nanoseconds(0)); t.setEventHandler { self.tick() }; t.resume(); timer = t
    }
    private func tick() {
        if closed || !checkFocus() { return }; if gate.use(0, { ln_waiting(link) }) > 0 { note(["skipped": Clock.ms()]); return }                                // the last frame is still leaving; the next one carries its changes
        // A completion during look() belongs to a subsequent frame, even
        // when encoding takes longer than the action itself.
        let acted = lock.withLock { self.acted }
        let t = Clock.ms(), version = eyes.version
        if hands.pointerOnly {
            let inspect = t - lastWindowCheck >= 175
            if inspect { lastWindowCheck = t }
            guard eyes.valid(version, checkWindow: inspect) else { return }
        }
        guard let f = eyes.look(rate: rate) else { return }
        if f.payload.isEmpty && acted == sentActed && t - sentT < 95 { return }; sentT = t; sentActed = acted
        if hands.pointerOnly {
            guard eyes.valid(version, checkWindow: false) else { return }
            let desktop = hands.pid == nil ? DesktopStamp.current() : nil
            lock.withLock {
                windowFrames.sent(n, version: version)
                desktopFrames[n] = desktop
                desktopFrames[n &- 600] = nil
            }
        }
        var d = Data(capacity: 32 + f.payload.count); func put<T>(_ v: T) { withUnsafeBytes(of: v) { d.append(contentsOf: $0) } }
        put(n); put(t); put(f.whole ? UInt32.max : last); put(UInt16(Eyes.w)); put(UInt16(Eyes.h)); put(acted); let c = eyes.pointer(); put(c?.0 ?? UInt16.max); put(c?.1 ?? UInt16.max); d.append(f.payload); if loseNext, f.payload.starts(with: Data("H265".utf8)) { loseNext = false; note(["lost on purpose": n]) } else { send(Kind.frame, d) }
        lock.lock(); sentAt[n] = t; sentAt[n &- 600] = nil; lock.unlock(); note(["frame": n, "t": t, "acted": acted, "shown": f.shown, "ready": Clock.ms(), "bytes": f.payload.count, "tiles": f.tiles, "film": f.payload.starts(with: Data("H265".utf8))]); last = n; n += 1
        if n % 20 == 0 { ctrl(["ping": t]) }
    }
    private func receive() {
        let cap = 1 << 20, buf = UnsafeMutablePointer<UInt8>.allocate(capacity: cap)
        defer { buf.deallocate() }
        var i = LnInfo()
        while !closed {
            let r = gate.use(-1) { ln_recv(link, buf, UInt64(cap), 20_000, &i) }; if r == -1 { let mine = closed; closed = true; timer?.cancel(); if !mine { if hands.pointerOnly || hands.pid != nil { interrupt(stop: true) }; onClosed?() }; return }; if r != 1 || closed { continue }
            let t = Clock.ms(), d = Data(bytes: buf, count: Int(i.len))
            if i.kind == Kind.speech {
                if omni?.voice == true { speaker?.enqueue(d) }
                continue
            }
            if i.kind == Kind.command {
                guard omni != nil, d.count >= 20, d[8] == 1 else { continue }
                let stamp = d.withUnsafeBytes { $0.loadUnaligned(as: Double.self) }
                tokens(Data(d.dropFirst(8)), t, stamp: stamp)
                continue
            }
            if i.kind == Kind.tokens {
                if omni == nil { tokens(d, t) }
            } else if let o = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] {
                if let stamp = o["omni_at"] as? Double, omni != nil {
                    if acceptsIntent(stamp) { onOmni?(stamp, o) }
                    continue
                }
                if let p = o["pong"] as? Double, let at = o["at"] as? Double { if t - p < bestRtt { bestRtt = t - p; offset = at - (t + p) / 2; ctrl(["clock": Date().timeIntervalSince1970 * 1000 - Clock.ms(), "offset": offset, "rtt": bestRtt]) } }      // (for the server's log: wall clock = ours + clock, the server's = ours + offset)
                else if o["voice_error"] as? Bool == true { onVoiceError?() }
                else if let w = o["words"] as? String { onWords?(w) }
                else if let x = o["heard"] as? String {
                    let end = o["end"] as? Double
                    if hands.pointerOnly {
                        guard lock.withLock({
                            guard mic.accepts(end) else { return false }
                            windowFrames.interrupt()
                            return true
                        }) else { continue }
                        hands.drop()
                    }
                    note(["said": x, "at": end ?? t, "lastSound": o["last"] ?? t]); onHeard?(x, end ?? t)
                }
                // Omni input limits are pinned locally, even if a later message supplies units.
                else if omni == nil, let u = o["units"] as? [Double], u.count == 2 { hands.units = (u[0], u[1]) }
                else if o["resync"] != nil { note(["resync": t]); eyes.forget() }
                else if let target = o["bind_window"] as? String { onBindWindow?(target) }
                else if o["stuck"] != nil { if hands.pointerOnly || hands.pid != nil { interrupt(stop: true) }; note(["stuck": t]); onStuck?(o["token_limit"] as? Int, o["omni_stop"] as? String) }
                else if let turn = o["turn"] as? [String: Any] { note(["turn": turn]); onTurn?(turn) } else { note(o) }
            }
        }
    }
    private func tokens(_ d: Data, _ t: Double, stamp: Double? = nil) {
        func u32(_ i: Int) -> UInt32 { UInt32(d[i]) | UInt32(d[i + 1]) << 8 | UInt32(d[i + 2]) << 16 | UInt32(d[i + 3]) << 24 }
        guard let count = d.first else { return }
        var i = 1
        for _ in 0..<Int(count) {
            guard i + 11 <= d.count else { return }
            let n = u32(i), frame = u32(i + 4), fin = d[i + 8] != 0
            let len = Int(d[i + 9]) | Int(d[i + 10]) << 8
            guard i + 11 + len <= d.count else { return }
            let text = String(decoding: d[i + 11..<i + 11 + len], as: UTF8.self)
            i += 11 + len
            guard n >= order else { continue }
            let (had, sent, version) = lock.withLock { (acts[n], sentAt[frame] ?? 0, windowFrames.observe(n, frame: frame)) }
            var a = had ?? { var a = Act(); a.rec = ["n": n, "frame": frame, "first": t, "t": sent, "steps": [[String: Any]]()]; return a }()
            if text.count > a.used {
                let steps = a.reader.feed(text.dropFirst(a.used)); a.used = text.count
                if let stamp, (!acceptsIntent(stamp) || omni?.execute != true || !fin ||
                               i != d.count || !DuplexCommand.valid(text, steps: steps, units: hands.units)) {
                    a.bad = true
                    ctrl(["error": "refused command", "act": Int(n), "did": Int(n), "done": Clock.ms()])
                }
                for s in steps {
                    if a.bad { continue }
                    if let e = hands.problem(s) {
                        a.bad = true
                        var error: [String: Any] = ["error": e, "act": Int(n)]
                        if hands.pointerOnly { error["did"] = Int(n); error["done"] = Clock.ms() }
                        ctrl(error)
                        note(["error": e, "of": Int(n)])
                        continue
                    }
                    let desktop = lock.withLock { desktopFrames[frame] }
                    hands.run(s, valid: {
                        if !self.hands.pointerOnly { return true }
                        guard self.checkFocus() else { return false }
                        if let stamp, !self.acceptsIntent(stamp) { return false }
                        guard let version, self.eyes.valid(version) else { return false }
                        if self.hands.pid == nil, desktop?.permits(s, current: DesktopStamp.current()) != true { return false }
                        return self.lock.withLock { self.windowFrames.version(n, frame: frame) == version }
                    }, refused: {
                        guard self.hands.pointerOnly else { return }
                        let blocked = self.hands.blockedByPolicy
                        if blocked { self.interrupt(stop: true) }
                        let reason = blocked ? "protected target" : "capture changed or target left background"
                        self.ctrl(["error": reason, "act": Int(n), "did": Int(n), "done": Clock.ms()])
                        self.note(["error": reason, "of": Int(n)])
                        if blocked { self.onBlocked?() }
                    }) { done in
                        self.ctrl(["did": Int(n), "got": t, "done": done])
                        self.lock.withLock {
                            if var r = self.acts[n]?.rec["steps"] as? [[String: Any]] {
                                r.append(["step": "\(s)", "got": t, "done": done])
                                self.acts[n]?.rec["steps"] = r
                            }
                        }
                    }
                }
                a.rec["text"] = text
            }
            if (!hands.pointerOnly || (!a.bad && version == eyes.version)) && (text.count > (had?.used ?? 0) || (fin && !a.final)) {
                onAction?(n, text, fin)
            }
            if fin && !a.final { a.final = true; a.rec["last"] = t }
            lock.lock(); let kept = acts[n]?.rec["steps"]; if let kept { a.rec["steps"] = kept }; acts[n] = a; lock.unlock()
        }
        while let a = lock.withLock({ acts[order] }), a.final {
            let k = order
            order += 1
            hands.afterInputs { done in
                self.lock.withLock {
                    self.acted = k
                    var record = self.acts.removeValue(forKey: k)?.rec ?? a.rec
                    record["done"] = done
                    self.log.append(["act": record])
                }
            }
        }
    }
    func stop() {
        let stamp = Clock.ms()
        interrupt(stop: true)
        ctrl(["stop": true, "stop_at": stamp])
        note(["stopped": stamp])
    }
    // Detach synchronously before another session can start using the same hands.
    // A superseded connection that never started owns only the link.
    func close(inBackground: Bool = false) {
        if let timer {
            closed = true
            timer.cancel()
            self.timer = nil
            interrupt(stop: true)
            speaker?.cancel(0, close: true)
        }
        if inBackground { DispatchQueue.global().async { self.finishClose() } }
        else { finishClose() }
    }
    private func finishClose() { usleep(100_000); gate.shut { ln_close(link) } }
    func snapshot() -> [[String: Any]] { lock.lock(); defer { lock.unlock() }; return log }
}
