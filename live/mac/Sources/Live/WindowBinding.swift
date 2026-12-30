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
        guard current == self else { return DesktopGuard.deniedInput("focus_or_window_changed") }
        if case .text = step, !permitsText { return DesktopGuard.deniedInput("protected_keyboard") }
        return true
    }
}

/// The first foreground app is allowed to *remain* during startup. It still
/// cannot receive input unless it is on the event allowlist. Entering the
/// allowed set closes this exception. A departure latches until reconnect.
struct DesktopFocus {
    private var starting: pid_t?
    private var entered = false
    private(set) var paused = false

    mutating func accepts(_ pid: pid_t?, bundle: String?, allowed: Set<String>) -> Bool {
        guard !paused else { return false }
        guard let pid, pid > 0 else { paused = true; return false }
        if pid == getpid() { return true }  // the user's Live panel
        if let id = bundle?.lowercased(), allowed.contains(id) {
            if id != "com.apple.dock" { entered = true }
            return true
        }
        if !entered {
            if starting == nil { starting = pid }
            if starting == pid { return true }
        }
        paused = true
        return false
    }

    static func launcherNeeded(_ allowed: Set<String>, front: String?) -> Bool {
        let targets = allowed.subtracting(["com.apple.dock"])
        guard targets.count == 1, let front else { return true }
        return !targets.contains(front.lowercased())
    }
}

/// A local veto, never an input to inference. Test runs can limit which apps
/// may receive input without selecting, opening or locating anything for the model.
enum DesktopGuard {
    // These fixed diagnostics contain neither screen content nor window names.
    static func deniedInput(_ reason: StaticString) -> Bool {
        print("desktop veto=\(reason)")
        return false
    }
    private static let denied: Set<String> = [
        "com.apple.securityagent", "com.apple.authorizationhost", "com.apple.securityuiagent",
        "com.apple.usernotificationcenter", "com.apple.notificationcenterui",
        "com.apple.systempreferences", "com.apple.systemsettings", "com.apple.loginwindow",
        "com.apple.keychainaccess", "com.apple.passwords", "com.apple.terminal",
        "com.googlecode.iterm2", "com.apple.scripteditor2", "com.mitchellh.ghostty", "dev.warp.warp-stable"
    ]
    static func permits(_ bundle: String?, owner: String, keyboard: Bool, allow: Set<String>?) -> Bool {
        guard !["UserNotificationCenter", "SecurityAgent", "SecurityUIAgent",
                "CoreServicesUIAgent", "loginwindow", "NotificationCenter"].contains(owner) else { return deniedInput("system_surface") }
        let id = bundle?.lowercased()
        if let id, denied.contains(id) || id.hasPrefix("com.apple.security.") { return deniedInput("system_or_terminal") }
        if keyboard && id == "com.apple.dock" { return deniedInput("launcher_text") }
        guard let allow else { return true }
        guard let id else { return deniedInput("unidentified_owner") }
        return allow.contains(id) || deniedInput("outside_scope")
    }

    /// Protect old documents by their original window IDs, even when minimized.
    /// No names or locations are forwarded to the model.
    static func existing(allowed: Set<String>) -> Set<CGWindowID>? {
        guard let list = CGWindowListCopyWindowInfo(.optionAll, kCGNullWindowID) as? [[String: Any]] else { return nil }
        return Set(list.compactMap { info -> CGWindowID? in
            guard info[kCGWindowLayer as String] as? Int == 0,
                  let pid = info[kCGWindowOwnerPID as String] as? pid_t,
                  let app = NSRunningApplication(processIdentifier: pid), app.activationPolicy == .regular,
                  let id = app.bundleIdentifier?.lowercased(), allowed.contains(id) else { return nil }
            return info[kCGWindowNumber as String] as? CGWindowID
        })
    }

    static func permitsKeyboard(allow: Set<String>?, protected: Set<CGWindowID>) -> Bool {
        guard let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier != getpid() else { return false }
        if !protected.isEmpty {
            guard let top = WindowBinding.visible(app.processIdentifier).first,
                  !protected.contains(top.id) else { return deniedInput("protected_document") }
        }
        return permits(app.bundleIdentifier, owner: app.localizedName ?? "", keyboard: true, allow: allow)
    }

    // WindowServer owns the main menu bar surface. Only the front app's
    // enabled menu items may stand in for it, never status extras or Apple.
    static func appMenuRole(_ role: String?, pid: pid_t, front: pid_t, index: Int) -> Bool {
        role == "AXMenuBarItem" && pid > 1 && pid == front && index > 0
    }

    private static func menuOwner(at p: CGPoint, allow: Set<String>) -> String? {
        guard let app = NSWorkspace.shared.frontmostApplication, !app.isTerminated,
              let bundle = app.bundleIdentifier, allow.contains(bundle.lowercased()),
              app.activationPolicy == .regular else { return nil }
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.12)
        var node: AXUIElement?, pid = pid_t(0)
        guard AXUIElementCopyElementAtPosition(sys, Float(p.x), Float(p.y), &node) == .success, let node,
              AXUIElementGetPid(node, &pid) == .success, pid == app.processIdentifier else { return nil }
        func get(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
            var value: CFTypeRef?
            return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
        }
        let target = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(target, 0.12)
        guard let bar = get(target, "AXMenuBar"), CFGetTypeID(bar) == AXUIElementGetTypeID(),
              let items = get(bar as! AXUIElement, "AXChildren") as? [AXUIElement],
              let i = items.firstIndex(where: { CFEqual($0, node) }),
              get(node, "AXEnabled") as? Bool == true,
              let front = NSWorkspace.shared.frontmostApplication,
              appMenuRole(get(node, "AXRole") as? String, pid: pid, front: front.processIdentifier, index: i)
        else { return nil }
        return bundle
    }

    // A full-screen Dock layer can sit above a document in the window list
    // even when hit testing at the point returns a real control in that app.
    // Never approve the click based solely on that fact. The next surface
    // must independently pass the original document/owner checks.
    static func dockOverlay(_ bounds: CGRect, screen: CGRect, layer: Int, hit: pid_t, front: pid_t) -> Bool {
        bounds == screen && layer == Int(CGWindowLevelForKey(.dockWindow)) && hit > 1 && hit == front
    }

    private static func underlyingApp(_ p: CGPoint, bounds: CGRect, layer: Int, allow: Set<String>) -> pid_t? {
        guard let app = NSWorkspace.shared.frontmostApplication, app.activationPolicy == .regular,
              let bundle = app.bundleIdentifier?.lowercased(), allow.contains(bundle),
              bundle != "com.apple.dock" else { return nil }
        let sys = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(sys, 0.12)
        var hit: AXUIElement?, pid = pid_t(0)
        guard AXUIElementCopyElementAtPosition(sys, Float(p.x), Float(p.y), &hit) == .success, let hit,
              AXUIElementGetPid(hit, &pid) == .success,
              dockOverlay(bounds, screen: CGDisplayBounds(CGMainDisplayID()), layer: layer,
                          hit: pid, front: app.processIdentifier) else { return nil }
        return pid
    }

    static func permits(point: CGPoint, allow: Set<String>?, protected: Set<CGWindowID>) -> Bool {
        var requiredOwner: pid_t?
        guard let entries = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID) as? [[String: Any]] else { return false }
        for info in entries {
            guard let bounds = info[kCGWindowBounds as String] as? NSDictionary,
                  let frame = CGRect(dictionaryRepresentation: bounds), frame.contains(point),
                  let pid = info[kCGWindowOwnerPID as String] as? pid_t,
                  (info[kCGWindowAlpha as String] as? Double ?? 1) > 0 else { continue }
            if pid == getpid() {
                // The full-screen cursor overlay is transparent to input, the panel is not.
                if info[kCGWindowLayer as String] as? Int == NSWindow.Level.screenSaver.rawValue { continue }
                return deniedInput("live_panel")
            }
            guard let id = info[kCGWindowNumber as String] as? CGWindowID, !protected.contains(id) else { return deniedInput("protected_window") }
            let owner = info[kCGWindowOwnerName as String] as? String ?? ""
            if let requiredOwner {
                guard pid == requiredOwner, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
                      info[kCGWindowLayer as String] as? Int == 0 else { return deniedInput("overlay_owner_mismatch") }
            }
            var bundle = NSRunningApplication(processIdentifier: pid)?.bundleIdentifier
            if let allow, bundle?.lowercased() == "com.apple.dock",
               let layer = info[kCGWindowLayer as String] as? Int,
               let verified = underlyingApp(point, bounds: frame, layer: layer, allow: allow) {
                requiredOwner = verified
                continue
            }
            if let allow, bundle == nil, owner == "Window Server",
               info[kCGWindowLayer as String] as? Int == Int(CGWindowLevelForKey(.mainMenuWindow)) {
                bundle = menuOwner(at: point, allow: allow)
            }
            if let allow, bundle?.lowercased() == "com.apple.dock",
               !DesktopFocus.launcherNeeded(allow, front: NSWorkspace.shared.frontmostApplication?.bundleIdentifier) {
                return deniedInput("launcher_after_activation")
            }
            return permits(bundle, owner: owner, keyboard: false, allow: allow)
        }
        return false
    }
}
