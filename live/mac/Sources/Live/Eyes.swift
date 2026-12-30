import AppKit
import CLiveNet
import CoreImage
import ScreenCaptureKit

/// The newest picture of a display (without our own windows) or of one window, and what changed in it since the last one sent.
final class Eyes: NSObject, SCStreamOutput, SCStreamDelegate {
    nonisolated(unsafe) static var w = 1280, h = 736                 // the size of the pictures sent, the whole screen squeezed to it; --size / defaults "size" WxH, multiples of 32
    static let tile = 32
    static func use(_ s: String?) { let x = (s ?? "").split(separator: "x").compactMap { Int($0) }; if x.count == 2, x.allSatisfy({ (32...65504).contains($0) && $0 % tile == 0 }) { w = x[0]; h = x[1] } }
    private var stream: SCStream?, newest: CVPixelBuffer?, shownAt = 0.0
    private let lock = NSLock(), q = DispatchQueue(label: "eyes", qos: .userInteractive)
    var exactOnly = false, fps = 60
    /// For checking the transport: what was really on the screen, one picture per frame sent, as <folder>/<n>.jpg
    var truth: String?, count = 0
    private func keep(_ p: CVPixelBuffer) { guard let truth else { return }; let i = CIImage(cvPixelBuffer: p), n = count; count += 1; try? CIContext().writeJPEGRepresentation(of: i, to: URL(fileURLWithPath: "\(truth)/\(n).jpg"), colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!, options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.85]) }
    private var prev = [UInt8](repeating: 0, count: w * h * 4), have = false
    private var video: Video?, alone = true   // H.265 for large changes; `alone`: the next one must not refer to an earlier one
    /// For a new connection: the other side knows nothing yet.
    func forget() { lock.lock(); again = true; lock.unlock() }
    private var again = true, filmed: UInt16 = 0, open = false
    private(set) var came = 0                 // pictures so far
    private var visibleArea = CGRect.zero, bound: WindowBinding?
    var area: CGRect { lock.withLock { visibleArea } }
    var window: WindowBinding? { lock.withLock { open && newest != nil ? bound : nil } }
    private var firstFrame: CheckedContinuation<Void, Error>?
    private var visibleFrames: [CGRect] = []
    private var previousBinding: WindowBinding?
    private var enclosingFrame: CGRect?
    private var projection: CGRect?
    var version: Int { lock.withLock { captureID } }

    // Called by the frame clock and just before input, including when a
    // camera is still producing valid frames of a now-obscured old window.
    func valid(_ version: Int, checkWindow: Bool = true) -> Bool {
        let snapshot = lock.withLock { (open && version == captureID && (bound == nil || newest != nil), bound) }
        guard snapshot.0 else { return false }
        if checkWindow, let window = snapshot.1, !window.current {
            blind(ifCurrent: version)
            return false
        }
        return lock.withLock { open && version == captureID && (bound == nil || newest != nil) }
    }

    // A pause or display change can arrive while either ScreenCaptureKit call
    // is suspended. Only the current start may publish a frame or its geometry.
    private var captureID = 0
    private func begin() -> Int {
        lock.lock(); defer { lock.unlock() }
        captureID += 1
        return captureID
    }
    private func install(_ source: SCStream, in frame: CGRect, window: WindowBinding?, frames: [CGRect], parent: CGRect?, for id: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        guard id == captureID else { return false }
        stream = source
        visibleArea = frame
        bound = window
        visibleFrames = frames
        enclosingFrame = parent
        projection = nil
        newest = nil
        open = true
        return true
    }
    private func current(_ source: SCStream) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return stream === source
    }
    // WindowServer lists windows front to back. A hidden helper can be
    // larger than every document. Never fall back to the user's display.
    static func windowID(for pid: pid_t, ordered: [CGWindowID], candidates: [(id: CGWindowID, owner: pid_t?, visible: Bool, frame: CGRect)]) -> CGWindowID? {
        let eligible = Set(candidates.filter {
            $0.owner == pid && $0.visible && $0.frame.width > 200 && $0.frame.height > 40
        }.map(\.id))
        return ordered.first(where: eligible.contains)
    }
    func start(window pid: pid_t?) async throws {
        let id = begin()
        let frame: CGRect
        var binding: WindowBinding?
        var frames = [CGRect]()
        var parent: CGRect?
        let c = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: pid != nil); let filter: SCContentFilter
        if let pid {
            let windows = WindowBinding.visible(pid)
            frames = windows.map(\.frame)
            let order = windows.map(\.id)
            let candidates = c.windows.map { ($0.windowID, $0.owningApplication?.processID, $0.isOnScreen, $0.frame) }
            guard let chosen = Eyes.windowID(for: pid, ordered: order, candidates: candidates),
                  let first = windows.first, first.id == chosen,
                  let win = c.windows.first(where: { $0.windowID == chosen }) else {
                throw NSError(domain: "No visible target window", code: 1)
            }
            binding = first
            // Several equally sized documents may lie beneath a sheet.
            // Trust the previous stream only if it still occupies the
            // immediately adjacent position with the same PID and bounds.
            if let behind = windows.dropFirst().first,
               behind == lock.withLock({ previousBinding }) { parent = behind.frame }
            filter = SCContentFilter(desktopIndependentWindow: win); frame = first.frame
        } else {
            let main = CGMainDisplayID(); guard let d = c.displays.first(where: { $0.displayID == main }) ?? c.displays.first else { throw NSError(domain: "no display", code: 1) }
            filter = SCContentFilter(display: d, excludingApplications: c.applications.filter { $0.processID == getpid() }, exceptingWindows: []); frame = d.frame
        }
        let s = SCStreamConfiguration(); s.width = Eyes.w; s.height = Eyes.h; s.scalesToFit = true; s.preservesAspectRatio = false; s.pixelFormat = kCVPixelFormatType_32BGRA; s.colorSpaceName = CGColorSpace.sRGB
        s.minimumFrameInterval = CMTime(value: 1, timescale: CMTimeScale(fps)); s.queueDepth = 4; s.showsCursor = Eyes.agent == nil; s.ignoreShadowsSingleWindow = true; s.capturesAudio = false
        if pid != nil { s.showsCursor = false; s.includeChildWindows = true }
        let st = SCStream(filter: filter, configuration: s, delegate: self)
        try st.addStreamOutput(self, type: .screen, sampleHandlerQueue: q)
        guard install(st, in: frame, window: binding, frames: frames, parent: parent, for: id) else { throw CancellationError() }
        if pid == nil { try await st.startCapture() }
        else {
            // A transient window may disappear between enumeration and capture.
            // Starting a stream does not guarantee a usable frame. Keep the
            // panel's existing retry loop alive until we have one.
            try await withCheckedThrowingContinuation { (ready: CheckedContinuation<Void, Error>) in
                let installed = lock.withLock {
                    guard open, captureID == id, stream === st else { return false }
                    firstFrame = ready
                    return true
                }
                guard installed else { ready.resume(throwing: CancellationError()); return }
                let timeout = DispatchWorkItem { [weak self] in
                    self?.blind(ifCurrent: id, waitingOnly: true)
                }
                q.asyncAfter(deadline: .now() + 2, execute: timeout)
                st.startCapture { [weak self] error in
                    if let error { self?.blind(ifCurrent: id, reason: error) }
                }
            }
        }
        if !current(st) || !valid(id, checkWindow: false) {
            try? await st.stopCapture()
            throw CancellationError()
        }
    }
    func stream(_ s: SCStream, didOutputSampleBuffer b: CMSampleBuffer, of t: SCStreamOutputType) {
        guard t == .screen, let a = (CMSampleBufferGetSampleAttachmentsArray(b, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
              let status = a[.status] as? Int, let st = SCFrameStatus(rawValue: status) else { return }
        switch st {
        case .blank, .suspended, .stopped:
            blind(source: s)
            return
        case .complete: break
        default: return // Idle windows can keep their last valid image.
        }
        guard let p = b.imageBuffer else { return }
        let at = (a[.displayTime] as? UInt64).map { Clock.ms($0) } ?? Clock.ms()
        lock.lock()
        guard open, s === stream else { lock.unlock(); return }
        if let bound {
            guard let rect = a[.contentRect] as? NSDictionary, let content = CGRect(dictionaryRepresentation: rect),
                  let scale = a[.contentScale] as? NSNumber, let display = a[.scaleFactor] as? NSNumber,
                  let crop = WindowProjection.crop(active: bound.frame, visible: visibleFrames,
                      content: content, contentScale: CGFloat(scale.doubleValue), displayScale: CGFloat(display.doubleValue),
                      pixels: CGSize(width: CVPixelBufferGetWidth(p), height: CVPixelBufferGetHeight(p)),
                      preceding: enclosingFrame), projection == nil || projection == crop else {
                newest = nil
                lock.unlock()
                blind(source: s)
                return
            }
            projection = crop
        }
        newest = p
        shownAt = at
        came += 1
        let ready = firstFrame
        firstFrame = nil
        lock.unlock()
        ready?.resume()
    }
    func stream(_ s: SCStream, didStopWithError e: Error) { blind(source: s, reason: e) }
    /// The system has ended the capture (a display has gone, the screen is locked). The last picture is not the screen any more: none is sent, so nothing is clicked either.
    func blind(ifCurrent version: Int? = nil, source: SCStream? = nil, waitingOnly: Bool = false, reason: Error? = nil) {
        var pending: CheckedContinuation<Void, Error>?
        let notify = lock.withLock {
            guard open, version == nil || version == captureID, source == nil || source === stream,
                  !waitingOnly || firstFrame != nil else { return false }
            open = false
            newest = nil
            again = true
            pending = firstFrame
            firstFrame = nil
            return true
        }
        guard notify else { return }
        if let reason { FileHandle.standardError.write(Data("capture stopped: \((reason as NSError).code)\n".utf8)) }
        if waitingOnly { FileHandle.standardError.write(Data("Timed out waiting for the first usable window frame.\n".utf8)) }
        // A failure during start belongs to the awaiting caller. Once live,
        // notify the panel instead. Never start two retries for one loss.
        if let pending { pending.resume(throwing: reason ?? CancellationError()) }
        else { onBlind?() }
    }
    var onBlind: (() -> Void)?
    /// Nothing is captured any more; `start` begins afresh.
    func stop() {
        lock.lock()
        captureID += 1
        let pending = firstFrame
        firstFrame = nil
        let previous = stream
        stream = nil
        if let bound, newest != nil || projection != nil { previousBinding = bound }
        bound = nil
        open = false
        newest = nil
        again = true
        lock.unlock()
        pending?.resume(throwing: CancellationError())
        previous?.stopCapture { _ in }
    }

    // Read only the bound window surface. The panel never requests a
    // separate display capture or keeps frames on disk.
    private lazy var previewContext = CIContext(options: [.cacheIntermediates: false])
    @MainActor func windowPreview() -> CGImage? {
        let (raw, crop, id, usable, single) = lock.withLock { (newest, projection, captureID, open, bound != nil) }
        guard usable, let raw else { return nil }
        let image: CIImage
        if single {
            guard let crop, let projected = WindowProjection.project(raw, crop: crop) else { return nil }
            image = CIImage(cvPixelBuffer: projected)
        } else {
            image = CIImage(cvPixelBuffer: raw)
        }
        let pixels = previewContext.createCGImage(image, from: image.extent)
        return valid(id, checkWindow: false) ? pixels : nil
    }

    /// What to send: nil before the first picture; `whole`: not a difference; an empty payload: nothing changed. `shown`: when the picture was on the screen.
    func look(rate: () -> Double = { 1e9 }) -> (payload: Data, whole: Bool, shown: Double, tiles: Int)? {
        lock.lock()
        let raw = newest, crop = projection, at = shownAt, fresh = again, id = captureID
        if raw != nil { again = false }
        lock.unlock()
        guard let raw else { return nil }
        let p: CVPixelBuffer
        if let crop {
            guard let converted = WindowProjection.project(raw, crop: crop) else { blind(ifCurrent: id); return nil }
            p = converted
        } else { p = raw }
        if fresh { have = false; alone = true }
        keep(p)
        CVPixelBufferLockBaseAddress(p, .readOnly); defer { CVPixelBufferUnlockBaseAddress(p, .readOnly) }
        let (w, h, t) = (Eyes.w, Eyes.h, Eyes.tile), tw = w / t, th = h / t, stride = CVPixelBufferGetBytesPerRow(p); let src = CVPixelBufferGetBaseAddress(p)!.assumingMemoryBound(to: UInt8.self)
        var mask = [UInt8](repeating: 0, count: tw * th); let first = !have; have = true
        return prev.withUnsafeMutableBufferPointer { prev in mask.withUnsafeMutableBufferPointer { mask in
            let old = prev.baseAddress!, m = mask.baseAddress!
            DispatchQueue.concurrentPerform(iterations: th) { y in                     // a band of tiles each
                for r in y * t..<(y + 1) * t { let a = src + r * stride, b = old + r * w * 4
                    if memcmp(a, b, w * 4) != 0 { for x in 0..<tw where m[y * tw + x] == 0 { if Eyes.differs(a + x * t * 4, b + x * t * 4) { m[y * tw + x] = 1 } } } }
                for x in 0..<tw where first || m[y * tw + x] != 0 { for r in y * t..<(y + 1) * t { memcpy(old + (r * w + x * t) * 4, src + r * stride + x * t * 4, t * 4) } }
            }
            let list = (0..<tw * th).filter { first || m[$0] != 0 }; if list.isEmpty { return (Data(), false, at, 0) }
            var bits = [UInt8](repeating: 0, count: (tw * th + 7) / 8); for i in list { bits[i >> 3] |= 1 << UInt8(i & 7) }
            // Exact tiles, or H.265? Whichever is there sooner: tiles are about 1,000 bytes each and quick to pack, H.265 takes ~13 ms on both ends but at most ~80 KB.
            let mbit = max(1, rate() / 1e6), c = Double(list.count), exact = c * (0.0077 + 8 / mbit), film = 13 + 0.3 * Double(list.count) / mbit
            if first || (film < exact && !exactOnly) {
                if video == nil { video = Video(w, h, quality: 0.75, full: true, real: false) }
                if let x = video?.encode(p, alone: alone) { let a = alone; alone = false; if a { filmed = 0 }; var d = Data("H265".utf8); d.append(a ? 1 : 0); d.append(UInt8(t)); d.append(UInt8(filmed & 255)); d.append(UInt8(filmed >> 8)); filmed &+= 1; d.append(contentsOf: bits); d.append(x); return (d, first, at, list.count) }
                video = nil; alone = true
            }
            if first { var rgb = [UInt8](repeating: 0, count: w * h * 3); rgb.withUnsafeMutableBufferPointer { o in var k = 0; for i in 0..<w * h { o[k] = old[i * 4 + 2]; o[k + 1] = old[i * 4 + 1]; o[k + 2] = old[i * 4]; k += 3 } }; return (Data("KEY1".utf8) + Eyes.deflate(rgb), true, at, tw * th) }
            var rgb = [UInt8](repeating: 0, count: list.count * t * t * 3)
            rgb.withUnsafeMutableBufferPointer { o in let o = o.baseAddress!
                DispatchQueue.concurrentPerform(iterations: list.count) { n in let i = list[n], y = i / tw, x = i % tw; var k = n * t * t * 3
                    for r in 0..<t { var s = old + ((y * t + r) * w + x * t) * 4; for _ in 0..<t { o[k] = s[2]; o[k + 1] = s[1]; o[k + 2] = s[0]; k += 3; s += 4 } } } }
            var d = Data("RTD1".utf8); func u16(_ v: Int) { d.append(UInt8(v & 255)); d.append(UInt8(v >> 8)) }
            let z = rgb.count > 2048 ? Eyes.deflate(rgb) : Data(); let use = !z.isEmpty && z.count < rgb.count * 9 / 10
            u16(t); u16(use ? 1 : 0); u16(list.count & 0xFFFF); u16(list.count >> 16); d.append(contentsOf: bits); d.append(use ? z : Data(rgb)); return (d, false, at, list.count)
        } }
    }
    /// 32 pixels: is any value more than 3 away?
    @inline(__always) static func differs(_ a: UnsafePointer<UInt8>, _ b: UnsafePointer<UInt8>) -> Bool {
        var far: UInt64 = 0
        for k in stride(from: 0, to: 128, by: 16) { let x = UnsafeRawPointer(a + k).loadUnaligned(as: SIMD16<UInt8>.self), y = UnsafeRawPointer(b + k).loadUnaligned(as: SIMD16<UInt8>.self); let d = (pointwiseMax(x, y) &- pointwiseMin(x, y)) & SIMD16(repeating: 0xFC); let u = unsafeBitCast(d, to: SIMD2<UInt64>.self); far |= u[0] | u[1] }
        return far != 0
    }
    /// Where the pointer is in the picture, in RIL's 0...999; nil if it is on another screen.
    /// The agent's own pointer, when it has one apart from the user's (Hands.keepPointer): the model is told where that one is, and the real one is left out of the picture.
    nonisolated(unsafe) static var agent: (() -> CGPoint)?
    func pointer() -> (UInt16, UInt16)? { guard let p = Eyes.agent?() ?? CGEvent(source: nil)?.location, area.width > 1, area.contains(p) else { return nil }; return (UInt16((p.x - area.minX) / (area.width - 1) * 999), UInt16((p.y - area.minY) / (area.height - 1) * 999)) }
    static func deflate(_ b: [UInt8]) -> Data { var n = compressBound(UInt(b.count)); var o = Data(count: Int(n)); _ = o.withUnsafeMutableBytes { compress2($0.bindMemory(to: UInt8.self).baseAddress!, &n, b, UInt(b.count), 1) }; return o.prefix(Int(n)) }
}
