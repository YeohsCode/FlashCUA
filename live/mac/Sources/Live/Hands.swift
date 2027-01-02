import AppKit
import Carbon.HIToolbox

/// Carries out RIL steps, in order, on its own queue.
final class Hands {
    let area: () -> CGRect                    // what the picture shows, in global points
    var units = (999.0, 999.0)                // the largest X and Y; the server says which
    private var _pid: pid_t?                  // 仅指向目标进程，不移动真实鼠标；受 lock 保护以支持后台多应用热切换
    var pid: pid_t? { lock.withLock { _pid } }
    var window: (() -> WindowBinding?)?
    var canPost: (() -> Bool)?
    let pointerOnly: Bool
    /// 后台绑定模式（postToPid）下是否放行安全的单次快捷键与 type 事件（仍拦截退出/切焦点/孤立 keydown!）。
    var allowKeys = false
    var allowedApps: Set<String>?
    var protectedWindows = Set<CGWindowID>()
    private var target: WindowBinding?
    private var desktopFrameValid: (() -> Bool)?
    private var desktopRelease: CGEventType?
    private var rejected = false
    // Accessed only from the serial input queue, including the refusal callback.
    private(set) var blockedByPolicy = false
    private func blockInput() {
        rejected = true
        blockedByPolicy = true
    }
    private var inputEpoch = 0  // only accessed on q
    private var inputCurrent: Bool {
        guard let target else {
            return !pointerOnly || (!rejected && lock.withLock { epoch == inputEpoch } && desktopFrameValid?() == true)
        }
        return !rejected && lock.withLock { epoch == inputEpoch } && target == window?() && (canPost?() ?? true)
    }
    private var editing: WindowBinding?
    // 后台窗口模式下缓存最近一次 click! 命中的 AX 输入框，解决后台 Chrome kAXFocusedUIElementAttribute 返回 -25212 的问题。
    private var axFocusedElement: AXUIElement?
    private var axFocusedPid: pid_t?
    private func endEditing() {
        editing?.localKeyState(false)
        editing = nil
        axFocusedElement = nil
        axFocusedPid = nil
    }
    // Keep AppKit's local editing state for this binding until a real
    // task boundary. A fixed timeout can expire during a model turn,
    // turning each intended edit into another activation-only click.
    private func prepareForInput(_ w: WindowBinding) {
        if let active = editing, active.pid == w.pid {
            // Activation belongs to the application. Deactivating it when
            // its own menu becomes the new surface dismisses that menu.
            editing = w
            return
        }
        endEditing()
        w.localKeyState(true)
        editing = w
        gap(40)
    }
    let dry: Bool
    static let mark: Int64 = 0x4C495645       // on every event of ours, so that the stop key only reacts to the user's
    private let q = DispatchQueue(label: "hands", qos: .userInteractive), src: CGEventSource?
    // 独立的私有事件源，避免中文输入法与物理修饰键状态污染 Unicode 文本注入。
    private let unicodeSrc: CGEventSource?
    private var at = CGPoint.zero, epoch = 0
    /// What keydown! and mousedown! hold down until keyup! and mouseup! (only touched on q). Dropping lets go of all of it.
    private var heldKeys: [(String, CGKeyCode)] = [], heldFlags: CGEventFlags = [], mouseHeld = false, repeating: DispatchSourceTimer?
    // 安全阀：防止模型漏发 keyup! 造成孤立 keydown!（如 Return）每 33ms 无限连发。
    private var holdSafety: DispatchWorkItem?
    // 仅在串行队列 q 上读写：缓存桌面模式流式 type! 期间临时切出的原输入源，避免每字符反复切换输入法。
    private var savedInputSource: TISInputSource?
    private var asciiRestoreWork: DispatchWorkItem?
    private let lock = NSLock()
    /// The overlay: each step before it is carried out (on the main thread), with its places in global points and its text.
    var show: ((String, [CGPoint], String) -> Void)?
    /// keepPointer: after a click or a scroll the real pointer goes back to where the user left it; the agent's own is drawn by the overlay.
    /// lead: ms the hands wait for the drawn cursor to get there first.
    var keepPointer = false, lead = 0.0
    var pointer: CGPoint { at }
    private var userAt: CGPoint?, steps = 0
    private static let pointing: Set<String> = ["click", "right", "middle", "double", "triple", "move", "mousedown", "drag", "scroll"], restoring: Set<String> = ["click", "right", "middle", "double", "triple", "drag", "scroll"]
    init(area: @escaping () -> CGRect, pid: pid_t? = nil, dry: Bool = false, pointerOnly: Bool = false) {
        self.area = area; self._pid = pid; self.dry = dry; self.pointerOnly = pointerOnly
        src = dry ? nil : CGEventSource(stateID: .hidSystemState)
        unicodeSrc = dry ? nil : CGEventSource(stateID: .privateState)
        at = pid == nil && !dry ? CGEvent(source: nil)?.location ?? .zero : .zero
        src?.localEventsSuppressionInterval = 0
    }

    /// 后台窗口热切换：安全释放旧窗口按住状态后切换目标 PID/WindowBinding，不动物理鼠标与全局焦点。
    func rebind(pid newPid: pid_t?, window newWindow: (() -> WindowBinding?)?, canPost newCanPost: (() -> Bool)?) {
        lock.withLock {
            epoch += 1
            _pid = newPid
        }
        q.async {
            self.letGo()
            self.pressedSurface = nil
            self.endEditing()
            self.window = newWindow
            self.canPost = newCanPost
            self.blockedByPolicy = false
            self.rejected = false
        }
    }

    /// Drops everything that has not been carried out yet.
    func drop(keepEditing: Bool = false) {
        lock.withLock { epoch += 1 }
        q.async {
            self.letGo()
            self.pressedSurface = nil
            if !keepEditing { self.endEditing() }
        }
    }
    // Unlike physical input this bookkeeping must survive a cancellation,
    // or the next task can wait forever for the last frame acknowledgement.
    func afterInputs(_ body: @escaping (Double) -> Void) { q.async { body(Clock.ms()) } }
    func run(_ s: Step, valid: (() -> Bool)? = nil, refused: (() -> Void)? = nil, done: @escaping (Double) -> Void) {
        let e = lock.withLock { epoch }
        q.async {
            self.blockedByPolicy = false
            guard self.lock.withLock({ e == self.epoch }) else { refused?(); return }
            let binding = self.window?()
            guard self.window == nil || binding != nil, valid?() ?? true else { refused?(); return }
            if self.pointerOnly, self.problem(s) != nil { refused?(); return }
            self.inputEpoch = e
            self.target = binding
            self.desktopFrameValid = valid
            self.rejected = false
            defer { self.target = nil; self.desktopFrameValid = nil }
            guard self.inputCurrent else { refused?(); return }
            if self.dry { self.preview(s) } else { self.perform(s) }
            guard !self.rejected, self.lock.withLock({ e == self.epoch }) else { refused?(); return }
            done(Clock.ms())
        }
    }
    private func post(_ e: CGEvent?, to recipient: WindowBinding? = nil, releasing: Bool = false) {
        guard let e else { rejected = true; return }
        e.setIntegerValueField(.eventSourceUserData, value: Hands.mark)
        if let pid {
            if window != nil {
                guard let target, target.pid == pid else { rejected = true; return }
                if !inputCurrent {
                    // A correction can arrive between the two halves of a
                    // keystroke or click. Only finish the release, and only
                    // while that same window is still in the background.
                    rejected = true
                    guard releasing || e.type == .keyUp || e.type == .leftMouseUp ||
                          e.type == .rightMouseUp || e.type == .otherMouseUp,
                          canPost?() == true, target.current else { return }
                }
                (recipient ?? target).address(e)
            }
            e.postToPid(pid)
        } else {
            if pointerOnly {
                // A correction may arrive during a drag or a long text run.
                // Finish only the up event paired with our own down event.
                if e.type == desktopRelease {
                    desktopRelease = nil
                } else {
                    guard inputCurrent else { rejected = true; return }
                    switch e.type {
                    case .mouseMoved, .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel, .leftMouseDragged:
                        guard DesktopGuard.permits(point: e.type == .scrollWheel ? at : e.location, allow: allowedApps, protected: protectedWindows)
                        else { blockInput(); return }
                    case .keyDown:
                        guard DesktopGuard.permitsKeyboard(allow: allowedApps, protected: protectedWindows)
                        else { blockInput(); return }
                    default: break
                    }
                    switch e.type {
                    case .keyDown: desktopRelease = .keyUp
                    case .leftMouseDown: desktopRelease = .leftMouseUp
                    case .rightMouseDown: desktopRelease = .rightMouseUp
                    case .otherMouseDown: desktopRelease = .otherMouseUp
                    case .keyUp, .leftMouseUp, .rightMouseUp, .otherMouseUp, .flagsChanged:
                        rejected = true; return
                    default: break
                    }
                }
            }
            e.post(tap: .cghidEventTap)
        }
    }
    private func gap(_ ms: Double) { usleep(UInt32(ms * 1000)) }
    private func point(_ a: [String], _ i: Int) -> CGPoint? {
        guard a.count >= i + 2, let x = Double(a[i]), let y = Double(a[i + 1]) else { return nil }; let r = area()
        return CGPoint(x: r.minX + min(max(x, 0), units.0) / units.0 * (r.width - 1), y: r.minY + min(max(y, 0), units.1) / units.1 * (r.height - 1))
    }
    // A drag and its release stay with the surface that got mouseDown.
    // A menu item drawn over the parent needs the small window's local
    // coordinates and window number without a new activation event.
    private var pressedSurface: WindowBinding?
    private var pressNumber: Int64 = 0
    private let traceWindow = ProcessInfo.processInfo.environment["LIVE_TRACE_WINDOW"] == "1"
    private func mouse(_ t: CGEventType, _ b: CGMouseButton = .left, _ n: Int64 = 1, _ f: CGEventFlags = []) {
        var recipient: WindowBinding?
        if window != nil {
            guard let target else { return }
            switch t {
            case .leftMouseUp, .rightMouseUp, .otherMouseUp:
                recipient = pressedSurface
                pressedSurface = nil
            case .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
                recipient = pressedSurface
            default:
                recipient = target.destination(at: at)
                if t == .leftMouseDown || t == .rightMouseDown || t == .otherMouseDown {
                    pressedSurface = recipient
                    // A tracked gesture has one number for both button events.
                    pressNumber = pressNumber % 32767 + 1
                    if traceWindow, let recipient {
                        let local = recipient.local(at)
                        let kind = recipient == target ? "window" : "child"
                        let bounds = recipient.frame
                        let entry = "mouse \(pressNumber) \(kind) \(Int(bounds.width))x\(Int(bounds.height)) at \(Int(local.x)),\(Int(local.y))\n"
                        FileHandle.standardError.write(Data(entry.utf8))
                    }
                }
            }
            guard recipient != nil else { rejected = true; return }
        }
        let e = CGEvent(mouseEventSource: src, mouseType: t, mouseCursorPosition: at, mouseButton: b)
        if recipient != nil, t != .mouseMoved {
            e?.setIntegerValueField(.mouseEventNumber, value: pressNumber)
            e?.setDoubleValueField(.mouseEventPressure, value: pressedSurface == nil ? 0 : 1)
        }
        e?.setIntegerValueField(.mouseEventClickState, value: n)
        e?.flags = f
        post(e, to: recipient)
    }
    /// 后台窗口模式下优先通过 AXUIElementCopyElementAtPosition 直接触发原生控件动作
    /// （AXPress / 后台输入框聚焦），避免激活目标应用或依赖 WindowServer 鼠标命中。
    private func tryAXClick(at p: CGPoint, pid: pid_t) -> Bool {
        let appAX = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(appAX, 0.25)
        var hitRef: AXUIElement?
        guard AXUIElementCopyElementAtPosition(appAX, Float(p.x), Float(p.y), &hitRef) == .success,
              let hit = hitRef else { return false }
        let pressRoles: Set<String> = [
            kAXButtonRole as String, "AXLink", "AXTab", kAXRadioButtonRole as String,
            kAXCheckBoxRole as String, kAXMenuButtonRole as String, kAXPopUpButtonRole as String,
        ]
        let inputRoles: Set<String> = [
            kAXTextFieldRole as String, "AXSearchField", kAXComboBoxRole as String, kAXTextAreaRole as String,
        ]
        var cur: AXUIElement? = hit
        for _ in 0..<3 {
            guard let el = cur else { break }
            var owner: pid_t = 0
            if AXUIElementGetPid(el, &owner) != .success || owner != pid { break }
            var roleRef: CFTypeRef?
            let role = (AXUIElementCopyAttributeValue(el, kAXRoleAttribute as CFString, &roleRef) == .success)
                ? (roleRef as? String ?? "") : ""
            if inputRoles.contains(role) {
                axFocusedElement = el
                axFocusedPid = pid
                _ = AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
                FileHandle.standardError.write(Data("bg path=ax_focus\n".utf8))
                return true
            }
            if pressRoles.contains(role) {
                if AXUIElementPerformAction(el, kAXPressAction as CFString) == .success {
                    axFocusedElement = nil
                    axFocusedPid = nil
                    FileHandle.standardError.write(Data("bg path=ax_press\n".utf8))
                    return true
                }
            }
            var parentRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(el, kAXParentAttribute as CFString, &parentRef) == .success,
               let parentRef, CFGetTypeID(parentRef) == AXUIElementGetTypeID() {
                cur = (parentRef as! AXUIElement)
            } else {
                break
            }
        }
        return false
    }

    private func tryAXType(_ text: String, pid: pid_t) -> Bool {
        guard let el = (axFocusedPid == pid ? axFocusedElement : nil) else { return false }
        var owner: pid_t = 0
        guard AXUIElementGetPid(el, &owner) == .success, owner == pid else { return false }
        var settable = DarwinBoolean(false)
        if AXUIElementIsAttributeSettable(el, kAXSelectedTextAttribute as CFString, &settable) == .success,
           settable.boolValue,
           AXUIElementSetAttributeValue(el, kAXSelectedTextAttribute as CFString, text as CFString) == .success {
            return true
        }
        return false
    }

    private func click(_ p: CGPoint?, _ b: CGMouseButton, _ n: Int, _ f: CGEventFlags) {
        if let pid, b == .left, n == 1, f.isEmpty, let p, tryAXClick(at: p, pid: pid) {
            at = p
            return
        }
        let (d, u): (CGEventType, CGEventType) = b == .left ? (.leftMouseDown, .leftMouseUp) : b == .right ? (.rightMouseDown, .rightMouseUp) : (.otherMouseDown, .otherMouseUp)
        if let p { at = p; mouse(.mouseMoved, .left, 0, f); gap(target == nil ? 1 : 15) }
        for k in 1...n { mouse(d, b, Int64(k), f); gap(target == nil ? 4 : 24); mouse(u, b, Int64(k), f); if k < n { gap(target == nil ? 20 : 52) } }
    }
    /// What is wrong with a step, in words for the model; nil if it can be carried out. A step with an error is not carried out at all.
    func problem(_ s: Step) -> String? {
        if let base = Self.problem(s) { return base }
        if pointerOnly && !allowKeys { return WindowInput.problem(s, units: units) }
        if pointerOnly && allowKeys {
            if case .event(let name, let args, _) = s {
                if name == "key" {
                    let norm = Set(args.map { $0.lowercased() })
                    if (norm.contains("cmd") || norm.contains("command")) &&
                        !norm.isDisjoint(with: ["q", "tab", "space", "h", "m"]) {
                        return "Global app-control shortcuts are disabled in background window mode"
                    }
                } else if name == "keydown" {
                    let mods: Set<String> = ["cmd", "command", "ctrl", "control", "alt", "option", "shift", "fn", "super", "meta", "win"]
                    if args.contains(where: { !mods.contains($0.lowercased()) }) {
                        return "Use key! instead of standalone keydown!"
                    }
                } else if ["click", "right", "middle", "double", "triple", "move", "drag", "scroll"].contains(name) {
                    let coords = name == "scroll" ? args.dropFirst() : args[...]
                    for (i, v) in coords.enumerated() {
                        guard let n = Double(v), n.isFinite, n >= 0, n <= (i % 2 == 0 ? units.0 : units.1) else {
                            return "Target outside the captured image"
                        }
                    }
                }
            }
        }
        return nil
    }
    static func problem(_ s: Step) -> String? {
        if case .bad(let t) = s { return "\(t) is not a RIL event" }
        guard case .event(let n, let a, let held) = s else { return nil }
        func numbers(_ k: ClosedRange<Int>, _ what: String) -> String? { k.contains(a.count) && a.allSatisfy { Double($0).map { $0.isFinite && abs($0) < 1e5 } ?? false } ? nil : "\(n)!\(a.joined(separator: ",")) is not valid" + (a.first { Double($0).map { !$0.isFinite || abs($0) >= 1e5 } ?? true }.map { ": \"\($0)\" is not a number" } ?? "") + ", \(n) takes \(what)" }
        if let h = held.first(where: { modifiers[$0.lowercased()] == nil }) { return "\(h) is not a key that can be held" }
        switch n {
        case "click", "right": return a.isEmpty ? nil : numbers(2...2, "X,Y")
        case "middle", "double", "triple", "move": return numbers(2...2, "X,Y")
        case "drag": return numbers(4...4, "X1,Y1,X2,Y2")
        case "scroll": return a.count == 1 || a.count == 3 ? numbers(1...3, "N or N,X,Y") : "scroll takes N or N,X,Y"
        case "key": return a.isEmpty ? "key needs the name of a key" : a.first { modifiers[$0.lowercased()] == nil && codes[$0.lowercased()] == nil && character($0) == nil }.map { "there is no key \($0)" }
        case "keydown": return a.isEmpty ? "keydown needs the name of a key" : a.first { modifiers[$0.lowercased()] == nil && codes[$0.lowercased()] == nil && character($0) == nil }.map { "there is no key \($0)" }
        case "keyup": return a.first { modifiers[$0.lowercased()] == nil && codes[$0.lowercased()] == nil && character($0) == nil }.map { "there is no key \($0)" }
        case "mousedown", "mouseup": return a.isEmpty ? nil : numbers(2...2, "X,Y")
        case "point": return numbers(2...2, "X,Y")
        case "note": return a.count == 3 && Double(a[0]) != nil && Double(a[1]) != nil ? nil : "note takes X,Y,\"text\""
        case "mark", "arrow": return numbers(4...4, "X1,Y1,X2,Y2")
        case "type", "answer", "pause", "noop", "done", "fail", "clear": return nil
        default: return "there is no event \(n)"
        }
    }
    func perform(_ s: Step) {
        steps += 1
        let local: WindowBinding?
        switch s {
        case .event(let name, _, _) where Hands.pointing.contains(name) || name == "key" || name == "type": local = target
        case .text: local = target
        default: local = nil
        }
        if let local { prepareForInput(local); guard inputCurrent else { rejected = true; return } }
        guard case .event(let name, let a, let held) = s else { if case .text(let t) = s { tell("type", [], t); type(t) }; return }
        // 遇到非文本动作（如 key!return、click!、done!）时立即恢复原输入源，避免影响快捷键或后续用户操作。
        restoreInputSourceNow()
        let p = places(name, a); tell(name, p, label(name, a, held))
        if lead > 0, !p.isEmpty, Hands.pointing.contains(name) { gap(lead) }
        let user = keepPointer && Hands.restoring.contains(name) ? userPointer() : nil
        let f = flags(held).union(heldFlags)
        if !held.isEmpty, name != "key" { hold(f) { act(name, a, f) } } else { act(name, a, f) }
        if let user { giveBack(user) }
    }
    /// Dry hands: only what the overlay shows of a step.
    private func preview(_ s: Step) {
        guard case .event(let name, let a, let held) = s else { if case .text(let t) = s { tell("type", [], t) }; return }
        let p = places(name, a); tell(name, p, label(name, a, held)); if Hands.pointing.contains(name), let l = p.last { at = l }
    }
    private func label(_ n: String, _ a: [String], _ held: [String]) -> String { n == "note" ? (a.count > 2 ? a[2] : "") : n == "key" || n == "keydown" ? (held + a).joined(separator: "+") : a.first ?? "" }
    private func tell(_ n: String, _ p: [CGPoint], _ t: String) { if let show { DispatchQueue.main.async { show(n, p, t) } } }
    private func places(_ n: String, _ a: [String]) -> [CGPoint] {
        switch n {
        case "click", "right", "middle", "double", "triple", "move", "mousedown", "mouseup", "point", "note": return [point(a, 0) ?? at]
        case "drag", "mark", "arrow": return [point(a, 0), point(a, 2)].compactMap { $0 }
        case "scroll": return [a.count == 3 ? point(a, 1) ?? at : at]
        default: return []
        }
    }
    /// Where the user's pointer is: where it was before our first step, unless the user has moved it since (then it is not where we left it).
    private func userPointer() -> CGPoint? {
        guard !mouseHeld, let now = CGEvent(source: nil)?.location else { return nil }
        if userAt == nil || hypot(now.x - at.x, now.y - at.y) > 2 { userAt = now }
        return userAt
    }
    /// The real pointer back to the user, a moment after the click (the program reads where it is), unless more steps came or the user took it.
    private func giveBack(_ u: CGPoint) {
        let k = steps
        q.asyncAfter(deadline: .now() + .milliseconds(60)) { [self] in
            guard k == steps, !mouseHeld, let now = CGEvent(source: nil)?.location, hypot(now.x - at.x, now.y - at.y) <= 2 else { return }
            CGWarpMouseCursorPosition(u); CGAssociateMouseAndMouseCursorPosition(1)
        }
    }
    private func act(_ name: String, _ a: [String], _ f: CGEventFlags) {
        switch name {
        case "click": click(point(a, 0), .left, 1, f)
        case "right": click(point(a, 0), .right, 1, f)
        case "middle": click(point(a, 0), .center, 1, f)
        case "double": click(point(a, 0), .left, 2, f)
        case "triple": click(point(a, 0), .left, 3, f)
        case "move": if let p = point(a, 0) { if mouseHeld { glide(p, f) } else { at = p; mouse(.mouseMoved, .left, 0, f) } }
        case "mousedown": if let p = point(a, 0) { at = p; mouse(.mouseMoved, .left, 0, f); gap(1) }; mouse(.leftMouseDown, .left, 1, f); mouseHeld = true
        case "mouseup": if let p = point(a, 0) { glide(p, f) }; mouse(.leftMouseUp, .left, 1, f); mouseHeld = false
        case "keydown": keyDown(a)
        case "keyup": keyUp(a)
        case "done", "fail", "answer": letGo(); endEditing()
        case "drag":
            guard let p = point(a, 0), let to = point(a, 2) else { return }
            at = p; mouse(.mouseMoved, .left, 0, f); gap(2); mouse(.leftMouseDown, .left, 1, f); gap(10)
            for k in 1...10 { at = CGPoint(x: p.x + (to.x - p.x) * Double(k) / 10, y: p.y + (to.y - p.y) * Double(k) / 10); mouse(.leftMouseDragged, .left, 1, f); gap(4) }
            gap(10); mouse(.leftMouseUp, .left, 1, f)
        case "scroll":
            guard let n = a.first.flatMap(Double.init) else { return }
            if let p = point(a, 1) { at = p; mouse(.mouseMoved, .left, 0, f); gap(1) }
            let recipient = target?.destination(at: at)
            guard target == nil || recipient != nil else { rejected = true; return }
            let e = CGEvent(scrollWheelEvent2Source: src, units: .line, wheelCount: 1, wheel1: Int32(min(max(n * 3, -300), 300)), wheel2: 0, wheel3: 0); e?.location = at; e?.flags = f; post(e, to: recipient)
        case "key": press(a)
        default: break                        // noop, pause, answer: nothing for the hands
        }
    }
    /// 优先通过无障碍 kAXSelectedTextAttribute 写入含非 ASCII（如中文）的文本，
    /// 避免被当前激活的中文输入法（如 SCIM.ITABC 拼音）将 virtualKey 0 (A) 吞掉或转成拼音。
    private func insertUnicodeViaAX(_ text: String) -> Bool {
        let root: AXUIElement
        if let pid {
            root = AXUIElementCreateApplication(pid)
        } else {
            root = AXUIElementCreateSystemWide()
        }
        AXUIElementSetMessagingTimeout(root, 0.2)
        var focusedRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(root, kAXFocusedUIElementAttribute as CFString, &focusedRef) == .success,
              let focusedRef, CFGetTypeID(focusedRef) == AXUIElementGetTypeID() else { return false }
        let focused = focusedRef as! AXUIElement
        if let pid {
            var owner: pid_t = 0
            guard AXUIElementGetPid(focused, &owner) == .success, owner == pid else { return false }
        } else if pointerOnly {
            guard DesktopGuard.permitsKeyboard(allow: allowedApps, protected: protectedWindows) else {
                blockInput()
                return false
            }
        }
        var settable = DarwinBoolean(false)
        guard AXUIElementIsAttributeSettable(focused, kAXSelectedTextAttribute as CFString, &settable) == .success,
              settable.boolValue else { return false }
        let ok = AXUIElementSetAttributeValue(focused, kAXSelectedTextAttribute as CFString, text as CFString) == .success
        if ok { FileHandle.standardError.write(Data("type path=ax\n".utf8)) }
        return ok
    }
    /// 在流式 type! 期间保持临时 ASCII 输入源（如 ABC），避免中文拼音输入法
    /// （如 SCIM.ITABC）把 CGEvent virtualKey 0 (A) 吞掉或转成拼音。
    /// 同一段文本只切换一次输入源；非文本动作、drop() 或空闲 250ms 后自动切回原输入源。
    /// Carbon TIS API 必须在主线程调用，因此用 DispatchQueue.main.sync 封装。
    private func ensureASCIIInputSource() {
        asciiRestoreWork?.cancel()
        asciiRestoreWork = nil
        if savedInputSource != nil { return }
        var original: TISInputSource?
        var switched = false
        func prepare() {
            guard let current = TISCopyCurrentKeyboardInputSource()?.takeRetainedValue() else { return }
            if let prop = TISGetInputSourceProperty(current, kTISPropertyInputSourceIsASCIICapable) {
                let capable = Unmanaged<CFBoolean>.fromOpaque(prop).takeUnretainedValue()
                if CFBooleanGetValue(capable) { return }
            }
            let filter = [
                kTISPropertyInputSourceCategory as String: kTISCategoryKeyboardInputSource as Any,
                kTISPropertyInputSourceIsASCIICapable as String: true,
                kTISPropertyInputSourceIsSelectCapable as String: true,
            ] as CFDictionary
            guard let list = TISCreateInputSourceList(filter, false)?.takeRetainedValue() as? [TISInputSource],
                  let target = list.first(where: { src in
                      guard let raw = TISGetInputSourceProperty(src, kTISPropertyInputSourceID) else { return false }
                      let id = Unmanaged<CFString>.fromOpaque(raw).takeUnretainedValue() as String
                      return id == "com.apple.keylayout.ABC" || id == "com.apple.keylayout.US"
                  }) ?? list.first else { return }
            original = current
            if TISSelectInputSource(target) == noErr {
                switched = true
                FileHandle.standardError.write(Data("type path=tis_ascii\n".utf8))
            }
        }
        if Thread.isMainThread { prepare() } else { DispatchQueue.main.sync { prepare() } }
        if switched {
            savedInputSource = original
            gap(60)
        }
    }
    private func scheduleASCIIRestore() {
        asciiRestoreWork?.cancel()
        guard savedInputSource != nil else { return }
        let work = DispatchWorkItem { [weak self] in
            self?.restoreInputSourceNow()
        }
        asciiRestoreWork = work
        q.asyncAfter(deadline: .now() + .milliseconds(250), execute: work)
    }
    private func restoreInputSourceNow() {
        asciiRestoreWork?.cancel()
        asciiRestoreWork = nil
        guard let original = savedInputSource else { return }
        savedInputSource = nil
        gap(20)
        if Thread.isMainThread {
            _ = TISSelectInputSource(original)
        } else {
            DispatchQueue.main.sync { _ = TISSelectInputSource(original) }
        }
    }
    private func type(_ t: String) {
        for line in t.split(separator: "\n", omittingEmptySubsequences: false).enumerated() {
            guard inputCurrent else { rejected = true; return }
            if line.offset > 0 { tap(CGKeyCode(kVK_Return), []) }
            let segment = String(line.element)
            if segment.isEmpty { continue }
            // 后台窗口隔离模式（pid != nil）：严禁切换全局系统输入源 TISSelectInputSource。
            // 优先走上次点击缓存的后台 AX 输入框写入，否则回退至私有事件源 postToPid 直接投递 Unicode。
            if let pid {
                if tryAXType(segment, pid: pid) {
                    gap(4)
                    continue
                }
                for c in segment {
                    guard inputCurrent else { rejected = true; return }
                    let scalars = Array(c.utf16)
                    for down in [true, false] {
                        let event = CGEvent(keyboardEventSource: unicodeSrc ?? src, virtualKey: 0, keyDown: down)
                        event?.flags = []
                        event?.keyboardSetUnicodeString(stringLength: scalars.count, unicodeString: scalars)
                        post(event)
                    }
                    gap(4)
                }
                continue
            }
            let hasUnicode = segment.contains(where: { !$0.isASCII })
            // 桌面模式下仅在尚未进入 ASCII 会话时尝试无障碍直写中文，
            // 避免中英混排流式输入（如 "上海2024..."）在 ax 与 tis_ascii 之间来回切换覆写文字。
            if hasUnicode, savedInputSource == nil, insertUnicodeViaAX(segment) {
                gap(8)
                continue
            }
            if rejected { return }
            ensureASCIIInputSource()
            for c in segment {
                guard inputCurrent else { rejected = true; return }
                let scalars = Array(c.utf16)
                for down in [true, false] {
                    let event = CGEvent(keyboardEventSource: unicodeSrc ?? src, virtualKey: 0, keyDown: down)
                    event?.flags = []
                    event?.keyboardSetUnicodeString(stringLength: scalars.count, unicodeString: scalars)
                    post(event)
                }
                gap(hasUnicode ? 6 : 4)
            }
            scheduleASCIIRestore()
        }
    }
    /// While the button is held: the pointer goes there in steps, as a drag.
    private func glide(_ p: CGPoint, _ f: CGEventFlags) { let s = at; for k in 1...10 { at = CGPoint(x: s.x + (p.x - s.x) * Double(k) / 10, y: s.y + (p.y - s.y) * Double(k) / 10); mouse(.leftMouseDragged, .left, 1, f); gap(4) } }
    private func keyCode(_ x: String) -> CGKeyCode? { Hands.codes[x.lowercased()] ?? Hands.character(x)?.0 }
    private func modifierDown(_ m: CGEventFlags, _ down: Bool) {
        guard let k = Hands.modifierKeys.first(where: { $0.0 == m })?.1 else { return }; if down { heldFlags.insert(m) } else { heldFlags.remove(m) }
        let e = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: down); e?.type = .flagsChanged; e?.flags = heldFlags; post(e)
    }
    private func keyDown(_ a: [String]) {
        for x in a {
            if let m = Hands.modifiers[x.lowercased()] { if !heldFlags.contains(m) { modifierDown(m, true) }; continue }
            guard let c = keyCode(x), !heldKeys.contains(where: { $0.1 == c }) else { continue }
            let e = CGEvent(keyboardEventSource: src, virtualKey: c, keyDown: true); e?.flags = heldFlags; post(e); heldKeys.append((x.lowercased(), c))
        }
        autorepeat()
    }
    private func keyUp(_ a: [String]) {
        let all = a.isEmpty, codes = a.compactMap { Hands.modifiers[$0.lowercased()] == nil ? keyCode($0) : nil }, mods = a.compactMap { Hands.modifiers[$0.lowercased()] }
        for (_, c) in heldKeys.reversed() where all || codes.contains(c) { let e = CGEvent(keyboardEventSource: src, virtualKey: c, keyDown: false); e?.flags = heldFlags; post(e) }
        heldKeys.removeAll { all || codes.contains($0.1) }
        for (m, _) in Hands.modifierKeys.reversed() where heldFlags.contains(m) && (all || mods.contains(m)) { modifierDown(m, false) }
        autorepeat()
    }
    /// As a real keyboard: the key pressed last repeats while it is held, after a short delay.
    /// 最多自动按住 1.2s，防止漏发 keyup! 导致按键无限连发。
    private func autorepeat() {
        repeating?.cancel(); repeating = nil
        holdSafety?.cancel(); holdSafety = nil
        guard let c = heldKeys.last?.1 else { return }
        let t = DispatchSource.makeTimerSource(queue: q); t.schedule(deadline: .now() + .milliseconds(300), repeating: .milliseconds(33))
        t.setEventHandler { [weak self] in guard let self else { return }; let e = CGEvent(keyboardEventSource: self.src, virtualKey: c, keyDown: true); e?.flags = self.heldFlags; e?.setIntegerValueField(.keyboardEventAutorepeat, value: 1); self.post(e) }
        t.resume(); repeating = t
        let safety = DispatchWorkItem { [weak self] in self?.letGo() }
        holdSafety = safety
        q.asyncAfter(deadline: .now() + .milliseconds(1200), execute: safety)
    }
    /// Lets go of every key and button still held (on q).
    private func letGo() { holdSafety?.cancel(); holdSafety = nil; keyUp([]); if mouseHeld { mouse(.leftMouseUp, .left, 1, heldFlags); mouseHeld = false }; restoreInputSourceNow() }
    private func tap(_ k: CGKeyCode, _ f: CGEventFlags) { hold(f) { for down in [true, false] { let e = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: down); e?.flags = f; post(e); if down { gap(4) } } } }
    private static let modifierKeys: [(CGEventFlags, CGKeyCode)] = [(.maskControl, 59), (.maskAlternate, 58), (.maskShift, 56), (.maskCommand, 55), (.maskSecondaryFn, 63)]
    /// Modifiers go down before and up after, as keys of their own. With flags on the other key alone macOS goes on believing that they are held, for everything the user does next.
    private func hold(_ f: CGEventFlags, _ body: () -> Void) {
        let m = Hands.modifierKeys.filter { f.contains($0.0) && !heldFlags.contains($0.0) }; var now = heldFlags
        for (g, k) in m { now.insert(g); let e = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: true); e?.type = .flagsChanged; e?.flags = now; post(e) }
        if !m.isEmpty { gap(1) }; body()
        for (g, k) in m.reversed() { now.remove(g); let e = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: false); e?.type = .flagsChanged; e?.flags = now; post(e, releasing: true) }
    }
    private func flags(_ k: [String]) -> CGEventFlags { var f: CGEventFlags = []; for x in k { if let m = Hands.modifiers[x.lowercased()] { f.insert(m) } }; return f }
    private func tryAXConfirm(pid: pid_t) -> Bool {
        guard let el = (axFocusedPid == pid ? axFocusedElement : nil) else { return false }
        var owner: pid_t = 0
        guard AXUIElementGetPid(el, &owner) == .success, owner == pid else { return false }
        if AXUIElementPerformAction(el, kAXConfirmAction as CFString) == .success {
            FileHandle.standardError.write(Data("bg path=ax_confirm\n".utf8))
            return true
        }
        return false
    }

    private func press(_ k: [String]) {
        let f = flags(k).union(heldFlags); let plain = k.filter { Hands.modifiers[$0.lowercased()] == nil }
        if let pid, f.isEmpty, plain.count == 1, ["return", "enter"].contains(plain[0].lowercased()), tryAXConfirm(pid: pid) {
            return
        }
        for x in plain { if let c = Hands.codes[x.lowercased()] { tap(c, f) } else if let (c, shift) = Hands.character(x) { tap(c, shift ? f.union(.maskShift) : f) } else { type(x) } }
    }
    static let modifiers: [String: CGEventFlags] = ["ctrl": .maskControl, "control": .maskControl, "control_l": .maskControl, "shift": .maskShift, "shift_l": .maskShift, "alt": .maskAlternate, "alt_l": .maskAlternate, "option": .maskAlternate, "cmd": .maskCommand, "command": .maskCommand, "super": .maskCommand, "super_l": .maskCommand, "win": .maskCommand, "meta": .maskCommand, "fn": .maskSecondaryFn]
    static let codes: [String: CGKeyCode] = ["return": 36, "enter": 36, "kp_enter": 76, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "forwarddelete": 117, "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "page_up": 116, "pageup": 116, "page_down": 121, "pagedown": 121, "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79, "f19": 80]
    /// The usual names of the keys with a sign on them.
    static let names: [String: String] = ["minus": "-", "hyphen": "-", "plus": "+", "equal": "=", "equals": "=", "underscore": "_", "period": ".", "dot": ".", "comma": ",", "slash": "/", "backslash": "\\", "semicolon": ";", "colon": ":", "apostrophe": "'", "quote": "'", "quotedbl": "\"", "grave": "`", "backtick": "`", "asciitilde": "~", "tilde": "~", "bracketleft": "[", "bracketright": "]", "braceleft": "{", "braceright": "}", "parenleft": "(", "parenright": ")", "asterisk": "*", "ampersand": "&", "percent": "%", "dollar": "$", "numbersign": "#", "at": "@", "exclam": "!", "question": "?", "less": "<", "greater": ">", "bar": "|", "pipe": "|", "asciicircum": "^"]
    /// The key that writes a character on the current keyboard layout.
    static func character(_ key: String) -> (CGKeyCode, Bool)? { let s = names[key.lowercased()] ?? key; layoutLock.lock(); defer { layoutLock.unlock() }; return s.count == 1 ? layout[s] ?? layout[s.lowercased()].map { ($0.0, true) } : nil }
    nonisolated(unsafe) private static var layout: [String: (CGKeyCode, Bool)] = [:]
    private static let layoutLock = NSLock()
    /// macOS lets only the main thread ask for the keyboard layout (it ends the app otherwise): read once at the start, and again whenever the user changes it.
    @MainActor static func readLayout(watch: Bool = true) {
        var t: [String: (CGKeyCode, Bool)] = [:]
        if let src = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue(), let p = TISGetInputSourceProperty(src, kTISPropertyUnicodeKeyLayoutData) {
            let d = Unmanaged<CFData>.fromOpaque(p).takeUnretainedValue() as Data, kind = UInt32(LMGetKbdType())
            d.withUnsafeBytes { b in let l = b.bindMemory(to: UCKeyboardLayout.self).baseAddress!
                for shift in [false, true] { for k in 0..<UInt16(51) { var dead: UInt32 = 0, n = 0, c = [UniChar](repeating: 0, count: 4)
                    if UCKeyTranslate(l, k, UInt16(kUCKeyActionDown), shift ? 2 : 0, kind, OptionBits(kUCKeyTranslateNoDeadKeysBit), &dead, 4, &n, &c) == noErr, n == 1 { let s = String(utf16CodeUnits: c, count: 1); if t[s] == nil { t[s] = (k, shift) } } } } }
        }
        layoutLock.lock(); layout = t; layoutLock.unlock()
        if watch { DistributedNotificationCenter.default().addObserver(forName: .init(kTISNotifySelectedKeyboardInputSourceChanged as String), object: nil, queue: .main) { _ in MainActor.assumeIsolated { readLayout(watch: false) } } }
    }
}

enum Clock {
    private static let base: Double = { var t = mach_timebase_info(); mach_timebase_info(&t); return Double(t.numer) / Double(t.denom) / 1e6 }()
    static func ms() -> Double { Double(mach_absolute_time()) * base }
    static func ms(_ t: UInt64) -> Double { Double(t) * base }
}
