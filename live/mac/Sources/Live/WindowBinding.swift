import AppKit

/// Keep a screen frame and its input in the same window coordinate system.
/// Read only WindowServer geometry. No app UI, window names or document data.
struct WindowBinding: Equatable {
    let pid: pid_t
    let id: CGWindowID
    let frame: CGRect

    // A popover can be drawn in the parent's video while still having
    // its own AppKit window number. Keep those surfaces for hit-testing.
    private static func stack(_ pid: pid_t) -> [WindowBinding] {
        guard let entries = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID) as? [[String: Any]] else { return [] }
        return entries.compactMap { info in
            guard info[kCGWindowOwnerPID as String] as? pid_t == pid,
                  let id = info[kCGWindowNumber as String] as? CGWindowID,
                  let bounds = info[kCGWindowBounds as String] as? NSDictionary,
                  let frame = CGRect(dictionaryRepresentation: bounds),
                  !frame.isEmpty else { return nil }
            return WindowBinding(pid: pid, id: id, frame: frame)
        }
    }

    var captureCandidate: Bool { frame.width > 200 && frame.height > 40 }

    static func visible(_ pid: pid_t) -> [WindowBinding] {
        stack(pid).filter(\.captureCandidate)
    }

    /// Narrow child surfaces remain part of the parent's captured video.
    /// Only hit-test in front of this exact parent, within its bounds.
    /// Return nil if the parent moved or a new capture is needed.
    func destination(at point: CGPoint, in windows: [WindowBinding]) -> WindowBinding? {
        guard frame.contains(point), let index = windows.firstIndex(of: self) else { return nil }
        let above = windows[..<index].filter { $0.pid == pid }
        guard !above.contains(where: \.captureCandidate) else { return nil }
        return above.first(where: { frame.contains($0.frame) && $0.frame.contains(point) }) ?? self
    }

    func destination(at point: CGPoint) -> WindowBinding? {
        destination(at: point, in: Self.stack(pid))
    }

    /// The original PID can own both a launcher and a new document. A
    /// transition must invalidate the old frame even at the same size.
    var current: Bool { Self.visible(pid).first == self }

    static func inBackground(_ pid: pid_t) -> Bool {
        guard let front = NSWorkspace.shared.frontmostApplication else { return false }
        return front.processIdentifier != pid
    }

    func local(_ global: CGPoint) -> CGPoint {
        CGPoint(x: global.x - frame.minX, y: global.y - frame.minY)
    }

    // postToPid does not ask WindowServer to hit-test the real cursor.
    // Supply the actual display point, window number, and a separate local
    // position. Never put a window number into the timestamp field.
    private static let windowNumber = unsafeBitCast(UInt32(51), to: CGEventField.self)
    private typealias SetLocal = @convention(c) (CGEvent, CGPoint) -> Void
    private static let setLocal: SetLocal? = {
        // Optional CoreGraphics SPI. Always keep the display location and
        // a monotonic timestamp, including on systems without this symbol.
        guard let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "CGEventSetWindowLocation") else { return nil }
        return unsafeBitCast(symbol, to: SetLocal.self)
    }()

    // AppKit normally ignores the first click sent to an inactive control.
    // Give only the addressed app a local AppKit event. No global focus
    // operation, no raise, no message to the user's active application.
    func localKeyState(_ on: Bool) {
        guard Self.inBackground(pid) else { return }
        let subtype: NSEvent.EventSubtype = on ? .applicationActivated : .applicationDeactivated
        guard let event = NSEvent.otherEvent(with: .appKitDefined, location: .zero,
            modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: Int(id),
            context: nil, subtype: subtype.rawValue, data1: 0, data2: 0)?.cgEvent else { return }
        event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
        event.postToPid(pid)
    }

    func address(_ event: CGEvent) {
        event.timestamp = DispatchTime.now().uptimeNanoseconds
        event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
        event.setIntegerValueField(Self.windowNumber, value: Int64(id))
        switch event.type {
        case .keyDown, .keyUp, .flagsChanged: break
        default:
            // Preserve ordinary mouse events. Subtype 3 describes a touch.
            event.setIntegerValueField(.mouseEventWindowUnderMousePointer, value: Int64(id))
            event.setIntegerValueField(.mouseEventWindowUnderMousePointerThatCanHandleThisEvent, value: Int64(id))
            Self.setLocal?(event, local(event.location))
        }
    }
}

extension WindowBinding {
    /// A PID pins an existing process. An installed app can also be selected
    /// by bundle identifier and, if needed, launched without activation.
    @MainActor static func resolve(_ argument: String) async -> NSRunningApplication? {
        if let pid = pid_t(argument) {
            guard pid > 1, pid != getpid() else { return nil }
            return NSRunningApplication(processIdentifier: pid)
        }
        let workspace = NSWorkspace.shared
        guard !argument.isEmpty, !argument.hasPrefix("-"),
              let url = workspace.urlForApplication(withBundleIdentifier: argument),
              let id = Bundle(url: url)?.bundleIdentifier,
              id.caseInsensitiveCompare(argument) == .orderedSame else { return nil }
        let existing = NSRunningApplication.runningApplications(withBundleIdentifier: id)
        guard existing.isEmpty else { return existing.count == 1 ? existing.first : nil }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = false
        configuration.addsToRecentItems = false
        configuration.promptsUserIfNeeded = false
        return await withCheckedContinuation { continuation in
            workspace.openApplication(at: url, configuration: configuration) { launched, _ in
                continuation.resume(returning: launched?.bundleIdentifier == id ? launched : nil)
            }
        }
    }
}


/// Compare desktop scope at capture and delivery. This is a focus veto only,
/// never a source of coordinates or a selector for the model.
struct DesktopStamp: Equatable {
    let pid: pid_t
    let surface: WindowBinding?
    let permitsText: Bool

    static func current() -> DesktopStamp? {
        guard let app = NSWorkspace.shared.frontmostApplication, !app.isTerminated else { return nil }
        let pid = app.processIdentifier
        let consoles = ["com.apple.Terminal", "com.googlecode.iterm2", "com.apple.ScriptEditor2",
                        "com.mitchellh.ghostty", "dev.warp.Warp-Stable"]
        return DesktopStamp(pid: pid, surface: WindowBinding.visible(pid).first,
                            permitsText: !consoles.contains(app.bundleIdentifier ?? "") && pid != getpid())
    }

    func permits(_ step: Step, current: DesktopStamp?) -> Bool {
        guard current == self else { return false }
        if case .text = step { return permitsText }
        return true
    }
}
